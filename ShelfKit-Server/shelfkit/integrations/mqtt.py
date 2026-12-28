"""The connection to the MQTT broker: paho-mqtt with its own thread, which reconnects by itself."""

from __future__ import annotations

import importlib.util
import ssl
import threading
from typing import Callable

_paho_mod = None
_paho_loaded = False
_paho_available: bool | None = None

MISSING = "paho-mqtt is not installed: close ShelfKit and start it again with start.cmd (or start.sh)"
MAX_PAYLOAD = 16 * 1024


def available() -> bool:
    """Whether paho-mqtt is installed, without importing it until MQTT is actually used."""
    global _paho_available
    if _paho_loaded:
        return _paho_mod is not None
    if _paho_available is None:
        _paho_available = importlib.util.find_spec("paho.mqtt.client") is not None
    return _paho_available


def _load_paho():
    global _paho_mod, _paho_loaded, _paho_available
    if not _paho_loaded:
        try:
            import paho.mqtt.client as _mod
            _paho_mod = _mod
        except ImportError:
            _paho_mod = None
        _paho_loaded = True
        _paho_available = _paho_mod is not None
    return _paho_mod


def __getattr__(name: str):
    if name == "paho":
        return _load_paho()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _client(cfg: dict, client_id: str):
    mod = _load_paho()
    client = mod.Client(mod.CallbackAPIVersion.VERSION2, client_id=client_id)
    if cfg["username"]:
        client.username_pw_set(cfg["username"], cfg["password"] or None)
    if cfg["tls"]:
        client.tls_set()                # checks the broker's certificate
    return client


def why(exc: BaseException) -> str:
    if isinstance(exc, ssl.SSLError):
        return f"no secure connection: {getattr(exc, 'reason', None) or exc}"
    if isinstance(exc, TimeoutError):
        return "no answer from that address"
    if isinstance(exc, ConnectionRefusedError):
        return "nothing is listening on that address and port"
    return str(exc) or type(exc).__name__


def check(cfg: dict, timeout: float = 8.0) -> str | None:
    """Sign in once. None when it works, else what is wrong."""
    if _load_paho() is None:
        return MISSING
    done, answer = threading.Event(), {}

    def on_connect(_client, _data, _flags, reason, _props):
        answer["why"] = str(reason) if reason.is_failure else None
        done.set()

    client = _client(cfg, "")
    client.connect_timeout = timeout
    client.on_connect = on_connect
    try:
        client.connect(cfg["host"], cfg["port"], keepalive=15)
    except (OSError, ValueError) as exc:
        return why(exc)
    client.loop_start()
    try:
        if not done.wait(timeout):
            return "the broker did not answer"
        return answer["why"]
    finally:
        client.disconnect()
        client.loop_stop()


class Connection:
    """on_up() after every (re)connect, on_message(topic, payload, retained) for what comes in.
    Both run on paho's thread and must return quickly."""

    def __init__(self, cfg: dict, client_id: str, will_topic: str, topics: list[str],
                 on_up: Callable[[], None], on_message: Callable[[str, bytes, bool], None]) -> None:
        self.cfg, self.will_topic, self.topics = cfg, will_topic, topics
        self.on_up, self.on_message = on_up, on_message
        self.followed: set[str] = set()         # topics of linked fields, on top of our own
        self.up = False
        self.error: str | None = None
        self.client = _client(cfg, client_id)
        self.client.will_set(will_topic, "offline", qos=1, retain=True)
        self.client.reconnect_delay_set(1, 60)
        self.client.on_connect = self._connected
        self.client.on_connect_fail = self._failed
        self.client.on_disconnect = self._lost
        self.client.on_message = self._message

    def start(self) -> None:
        self.client.connect_async(self.cfg["host"], self.cfg["port"], keepalive=60)
        self.client.loop_start()

    def _connected(self, client, _data, _flags, reason, _props) -> None:
        if reason.is_failure:
            self.up, self.error = False, str(reason)
            return
        self.up, self.error = True, None
        client.subscribe([(topic, 1) for topic in [*self.topics, *self.followed]])
        self.on_up()

    def follow(self, topic: str) -> None:
        self.followed.add(topic)
        if self.up:
            self.client.subscribe(topic, 1)

    def unfollow(self, topic: str) -> None:
        self.followed.discard(topic)
        if self.up and topic not in self.topics:
            self.client.unsubscribe(topic)

    def _failed(self, _client, _data) -> None:
        self.up, self.error = False, "can't reach the broker, trying again"

    def _lost(self, _client, _data, _flags, reason, _props) -> None:
        self.up = False
        if reason.is_failure:
            self.error = self.error or f"connection lost ({reason}), trying again"

    def _message(self, _client, _data, message) -> None:
        if len(message.payload) <= MAX_PAYLOAD:
            self.on_message(message.topic, bytes(message.payload), bool(message.retain))

    def publish(self, topic: str, payload: str | bytes, retain: bool = True) -> bool:
        if not self.up:
            return False
        mod = _load_paho()
        return self.client.publish(topic, payload, qos=1, retain=retain).rc == mod.MQTT_ERR_SUCCESS

    def stop(self) -> None:
        """Say goodbye properly: after a clean disconnect the broker does not send the will."""
        if self.up:
            info = self.client.publish(self.will_topic, "offline", qos=1, retain=True)
            try:
                info.wait_for_publish(2.0)
            except (RuntimeError, ValueError):
                pass
        self.client.disconnect()
        self.client.loop_stop()
        self.up = False

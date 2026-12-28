"""Integrations: tags as MQTT devices, webhooks, and template fields that follow Home Assistant,
an MQTT topic or a web address.

Two threads of its own, so neither a slow broker nor a slow Home Assistant ever holds up the
serial reader or a web request:

    worker   publishes what changed and handles what comes in. The App only calls changed(),
             tapped() and pressed(), which leave a note and return.
    links    asks Home Assistant for its values once a minute, when there are links, and web
             addresses at their own pace. What an MQTT topic says is handled here too.

Publishing works by comparison: everything a tag should have on the broker is worked out again
and only the differences are sent. So a new alias, id, app or template needs no code of its own.
What was published is remembered in the database, which is how a tag that was forgotten, or
renamed while the broker was away, is still cleaned up.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections import deque
from urllib.parse import urlparse

from ..inkservices.screen import AppError
from ..templates.variables import WORKED_OUT, TemplateError, check_value, data_of
from . import discovery, mqtt, sources, webhooks
from .homeassistant import HomeAssistant, SourceError, clean_url, search, title, value_for
from .pacer import Pacer

SETTING, DEVICES = "integrations", "integrations.devices"
DEFAULT_MQTT = {"enabled": False, "host": "", "port": 1883, "tls": False, "username": "",
                "password": "", "prefix": "shelfkit", "discovery_prefix": "homeassistant"}
SYNC_S = 10.0             # a silent tag makes no event, so look again this often
APP = "app:"              # a link of an app's setting has "app:<id>" where a template has its id
LINKS_S = 60.0
LINK_WARN_S = 3600.0      # how long a link may fail before it is news
URL_RETRY_S = 300.0       # a web address that failed is tried again after this
PEEK_S = 3.0              # how long the picker waits for a topic to say something
REFRESH_S = 60.0          # a tag is not redrawn on request more often than this
INTERVAL_MIN = (0, 1440)
_LEAF = re.compile(r"[A-Za-z0-9_-]{1,64}")      # what may be a part of a topic
_PREFIX = re.compile(r"[A-Za-z0-9_-]{1,40}(/[A-Za-z0-9_-]{1,40}){0,3}")


class IntegrationError(Exception):
    """Something to show the owner."""


class Integrations:
    def __init__(self, app, connect=mqtt.Connection, check=mqtt.check, fetch=None,
                 clock=time.monotonic) -> None:
        self.app, self.store = app, app.store
        self._connect, self._check, self.clock = connect, check, clock
        self.ha = HomeAssistant(fetch) if fetch else HomeAssistant()
        self._lock = threading.RLock()           # the settings and the connection
        self.cfg = self._load()
        self.pacer = Pacer(self.cfg["interval_min"] * 60, clock)
        self.link: mqtt.Connection | None = None
        self._inbox: deque = deque(maxlen=500)
        self._wake, self._links_wake, self._stop = (threading.Event() for _ in range(3))
        self._sent: dict[str, object] = {}       # topic -> what this connection last published
        self._refreshed: dict[str, float] = {}
        self.link_state: dict[tuple[str, str], dict] = {}
        self._complained: str | None = None
        self._ha_now = threading.Event()         # don't wait out the minute
        self._topics: dict[str, bytes] = {}      # linked topic -> what it last said
        self._peeks: dict[str, float] = {}       # topics the picker listens to, until when
        self._said = threading.Condition()
        self._urls: dict[tuple, tuple] = {}      # (url, token) -> (when, value, error)
        self.fetch_url = sources.fetch_url
        self.sender = webhooks.Sender(self._delivered)
        self.watch: webhooks.Watch | None = None
        self.hook_state: dict[str, dict] = {}
        self._threads: list[threading.Thread] = []

    # ── settings ───────────────────────────────────────────────────────────
    def _load(self) -> dict:
        saved = self.store.setting(SETTING) or {}
        return {"client_id": saved.get("client_id") or f"shelfkit-{uuid.uuid4().hex[:8]}",
                "mqtt": {**DEFAULT_MQTT, **(saved.get("mqtt") or {})},
                "ha": {"url": "", "token": "", **(saved.get("ha") or {})},
                "interval_min": saved.get("interval_min", 15),
                "hooks_out": saved.get("hooks_out") or [],
                "hooks_in": saved.get("hooks_in") or [],
                "share_apps": saved.get("share_apps") or [],          # nothing until ticked
                "hide_templates": saved.get("hide_templates") or []}

    def _save(self) -> None:
        self.store.set_setting(SETTING, self.cfg)

    @staticmethod
    def _secret(changes: dict, name: str, old: dict, moved: bool) -> str:
        """A new secret, or the saved one. The saved one only ever goes to the address it was
        entered for: anybody who can open this page could point it at their own computer."""
        if changes.get(name) is not None:
            return str(changes[name]).strip() if name == "token" else str(changes[name])
        if moved and old[name]:
            raise IntegrationError(f"the address changed: enter the {name} again")
        return old[name]

    def mqtt_config(self, changes: dict) -> dict:
        old = self.cfg["mqtt"]
        new = {**old, **{k: changes[k] for k in DEFAULT_MQTT if k in changes and k != "password"}}
        new["host"] = str(new["host"] or "").strip()
        new["username"] = str(new["username"] or "").strip()
        new["enabled"], new["tls"] = bool(new["enabled"]), bool(new["tls"])
        try:
            new["port"] = int(new["port"])
        except (TypeError, ValueError):
            new["port"] = 0
        if not 0 < new["port"] < 65536:
            raise IntegrationError("the port is a number, usually 1883")
        if new["host"] and not re.fullmatch(r"[A-Za-z0-9._:-]{1,253}", new["host"]):
            raise IntegrationError("the address is only a name or number, such as 192.168.1.10")
        for name, what in (("prefix", "topic prefix"), ("discovery_prefix", "discovery prefix")):
            new[name] = str(new[name] or "").strip().strip("/") or DEFAULT_MQTT[name]
            if not _PREFIX.fullmatch(new[name]):
                raise IntegrationError(f"the {what} has letters, digits, - and _ only, such as shelfkit")
        moved = (new["host"], new["port"]) != (old["host"], old["port"])
        new["password"] = self._secret(changes, "password", old, moved)
        if new["enabled"] and not new["host"]:
            raise IntegrationError("enter the address of the MQTT broker")
        return new

    def save_mqtt(self, changes: dict) -> None:
        with self._lock:
            new = self.mqtt_config(changes)
            if new == self.cfg["mqtt"] and (self.link is not None) == new["enabled"]:
                return
            self.cfg["mqtt"] = new
            self._save()
            self._reconnect()
        self._wake.set()

    def test_mqtt(self, changes: dict) -> str | None:
        cfg = self.mqtt_config(changes)
        if not cfg["host"]:
            raise IntegrationError("enter the address of the MQTT broker")
        return self._check(cfg)

    def ha_config(self, changes: dict) -> dict:
        old = self.cfg["ha"]
        try:
            url = clean_url(changes["url"]) if "url" in changes else old["url"]
        except SourceError as exc:
            raise IntegrationError(str(exc)) from None
        return {"url": url, "token": self._secret(changes, "token", old, url != old["url"])}

    def save_ha(self, changes: dict) -> None:
        with self._lock:
            self.cfg["ha"] = self.ha_config(changes)
            self._save()
        self._follow_now()

    def test_ha(self, changes: dict) -> int:
        """How many entities it has."""
        cfg = self.ha_config(changes)
        try:
            return len(self.ha.states(cfg["url"], cfg["token"]))
        except SourceError as exc:
            raise IntegrationError(str(exc)) from None

    def save_options(self, changes: dict) -> None:
        with self._lock:
            if "interval_min" in changes:
                try:
                    minutes = int(changes["interval_min"])
                except (TypeError, ValueError):
                    minutes = -1
                if not INTERVAL_MIN[0] <= minutes <= INTERVAL_MIN[1]:
                    raise IntegrationError("the time between pictures is 0 to 1440 minutes")
                self.cfg["interval_min"] = minutes
                self.pacer.interval_s = minutes * 60
            for name in ("share_apps", "hide_templates"):
                if name in changes:
                    if not isinstance(changes[name], list):
                        raise IntegrationError(f"{name} is a list")
                    self.cfg[name] = sorted({str(x) for x in changes[name]})
            self._save()
        self.changed()

    # ── start and stop ─────────────────────────────────────────────────────
    def start(self) -> None:
        with self._lock:
            self._save()                         # keeps the client id
            self._reconnect()
        for name, run in (("integrations", self._work), ("links", self._follow)):
            thread = threading.Thread(target=run, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        self._links_wake.set()
        self.sender.close()
        for thread in self._threads:
            thread.join(timeout=5)
        with self._lock:
            link, self.link = self.link, None
        if link is not None:
            link.stop()

    def _reconnect(self) -> None:
        """Called under the lock."""
        old, self.link = self.link, None
        if old is not None:
            old.stop()
        self._topics.clear()                     # another broker, or it moved on meanwhile
        cfg = self.cfg["mqtt"]
        if not cfg["enabled"] or (not mqtt.available() and self._connect is mqtt.Connection):
            return
        p = cfg["prefix"]
        link = self._connect(
            cfg, self.cfg["client_id"], f"{p}/status",
            [f"{p}/tag/+/set", f"{p}/tag/+/set/+", f"{p}/tag/+/refresh", f"{p}/tag/+/do/+",
             f"{cfg['discovery_prefix']}/status"],
            on_up=lambda: self._note("up"),
            on_message=self._heard)
        for topic in self._wanted_topics():
            link.follow(topic)
        self.link = link
        link.start()

    def remove_devices(self) -> int:
        """Take every tag out of the smart home and switch MQTT off."""
        with self._lock:
            if self.link is None or not self.link.up:
                raise IntegrationError("connect to the broker first: the tags are remembered there")
            record = self._record()
            for device in record["devices"].values():
                self._clear(device, whole=True)
            self._save_record({"broker": record["broker"], "devices": {}})
            self.cfg["mqtt"]["enabled"] = False
            self._save()
            self._reconnect()
            return len(record["devices"])

    # ── what the App tells it (any thread, must return at once) ────────────
    def _note(self, *item) -> None:
        self._inbox.append(item)
        self._wake.set()

    def _heard(self, topic: str, payload: bytes, retained: bool) -> None:
        """A message, on the connection's own thread."""
        cfg = self.cfg["mqtt"]
        if topic.startswith(cfg["prefix"] + "/") or topic == f"{cfg['discovery_prefix']}/status":
            self._note("message", topic, payload, retained)
            return
        with self._said:
            self._topics[topic] = payload
            self._said.notify_all()
        self._links_wake.set()

    def changed(self) -> None:
        self._note("changed")

    def _follow_now(self) -> None:
        self._ha_now.set()
        self._links_wake.set()

    def tapped(self, hex_id: str) -> None:
        self.pacer.tapped(hex_id)
        self._note("event", hex_id, {"event_type": "tap"})
        self._follow_now()                       # its next check-in is seconds away
        self._note("hook", "tap", hex_id, {})

    def pressed(self, hex_id: str, button: str) -> None:
        """A button on the tag's phone page, for apps the owner shares."""
        binding = self.store.app_binding(hex_id)
        if binding and binding["app_id"] in self.cfg["share_apps"]:
            self._note("event", hex_id, {"event_type": "button", "button": button})
            self._note("hook", "button", hex_id, {"button": button})

    def emitted(self, hex_id: str, app_id: str, event: str, details: dict) -> None:
        """An app said that something happened, tag.emit()."""
        if app_id in self.cfg["share_apps"]:
            self._note("event", hex_id, {**details, "event_type": event}, f"event/{event}")
            self._note("hook", "app_event", hex_id, {**details, "event": event})

    # ── the worker ─────────────────────────────────────────────────────────
    def _work(self) -> None:
        self._guard(self._catch_up)
        next_sync = next_step = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if self._inbox:
                timeout = 0.0
            elif self.pacer.has_pending():
                timeout = 1.0
            elif self.cfg["mqtt"]["enabled"] or self.cfg["hooks_out"]:
                timeout = max(0.05, min(next_sync, next_step) - now)
            else:
                timeout = max(0.05, next_step - now)
            if timeout > 0.0:
                self._wake.wait(timeout)
            self._wake.clear()
            dirty = False
            while self._inbox and not self._stop.is_set():
                dirty = True
                item = self._inbox.popleft()
                self._guard(self._handle, *item)
            now = time.monotonic()
            if dirty or now >= next_sync:
                self._guard(self.watch_tags)
                self._guard(self.sync)
                next_sync = now + SYNC_S
            if now >= next_step:
                self._guard(self.step_charts)
                next_step = now + 60.0
            if self.pacer.has_pending():
                self._guard(self.draw_due)

    def _guard(self, fn, *args) -> None:
        try:
            fn(*args)
        except Exception as exc:  # noqa: BLE001 - one bad tag or message must not stop the rest
            if not self._stop.is_set():
                self._complain(None, f"{type(exc).__name__}: {exc}")

    def _complain(self, hex_id: str | None, text: str) -> None:
        """Into the event log, but not the same line over and over."""
        line = f"{hex_id}: {text}"
        if line != self._complained:
            self._complained = line
            self.app._event("smarthome", hex_id, text[:200])

    def _handle(self, kind: str, *args) -> None:
        if kind == "up":
            self._sent.clear()                   # the broker may have lost everything
            self._publish(f"{self.cfg['mqtt']['prefix']}/status", "online")
        elif kind == "event":
            hex_id, payload, leaf = (*args, "event")[:3]
            topic = discovery.tag_topic(self.cfg["mqtt"]["prefix"], hex_id, leaf)
            link = self.link
            if link is not None:
                link.publish(topic, discovery.dumps(payload), retain=False)
        elif kind == "message":
            self.receive(*args)
        elif kind == "hook":
            self.tell(*args)

    def _catch_up(self) -> None:
        """The queue does not survive a restart, the values do: send what a tag still misses. Only
        over an older picture of the same template, never over something the owner put there."""
        templates = {t["id"]: t for t in self.store.templates()}
        for row in self.store.tag_templates():
            t = templates.get(row["template_id"])
            if t and t["rev"] == row["rev"] and any(v["source"] != "manual" for v in row["values"].values()):
                self.app.templates.redraw(row["hex_id"], only_over=f"template-{row['hex_id']}-")

    def step_charts(self) -> None:
        """What the clock changes: schedules, charts of the last hours, and words like "in 3 days"."""
        for hex_id, error in self.app.templates.run_schedules():
            self._complain(hex_id, f"its schedule: {error}")
        for hex_id in self.app.templates.moved_on() + (self.app.inkhost.moved_on() if self.app.inkhost else []):
            self.pacer.want(hex_id)

    def draw_due(self) -> None:
        for hex_id in self.pacer.take(self.app.picture_waiting):
            if self.store.tag_template(hex_id):
                result = self.app.templates.redraw(hex_id)
            elif self.store.app_binding(hex_id) and self.app.inkhost is not None:
                result = self.app.inkhost.refresh(hex_id)
            else:
                continue                         # what it showed was taken off meanwhile
            if not result["ok"]:
                self._complain(hex_id, result["error"])
            elif result["pushed"]:
                self.pacer.drawn(hex_id)

    # ── out: every tag as a device ─────────────────────────────────────────
    def _apps(self) -> dict[str, str]:
        host = self.app.inkhost
        return {a.id: a.app.title if a.app else a.id for a in host.loaded.values()} if host else {}

    def _app_side(self, hex_id: str) -> dict | None:
        """What the shared app on this tag offers: its sensors, events, controls and settings."""
        host = self.app.inkhost
        app = host.app_of(hex_id) if host else None
        if app is None:
            return None
        settings, readings = host.settings_of(hex_id), host.readings(hex_id)
        linked = {link["name"] for link in self._links_of(hex_id)}      # those are not set from outside
        return {"id": app.id,
                "sensors": [{**s.as_dict(), "value": readings.get(s.id)} for s in app.sensors],
                "events": [{"id": i, "label": label} for i, label in app.events.items()],
                "controls": [c.as_dict() for c in app.controls if _LEAF.fullmatch(c.id)],
                "settings": [{**f.as_dict(), "value": settings.get(f.key)} for f in app.config_fields
                             if _LEAF.fullmatch(f.key) and f.key not in linked]}

    def _tags(self) -> dict[str, dict]:
        """{uid: everything discovery.py wants to know}"""
        templates = {t["id"]: t for t in self.store.templates()}
        shown = {r["hex_id"]: r for r in self.store.tag_templates()}
        bound = {b["hex_id"]: b for b in self.store.app_bindings()}
        linked = {(link["hex_id"], link["name"]) for link in self.store.links() if link["shown"]}
        uids = {row["hex_id"]: row["uid"] for row in self.store.tags()}
        names, out = self._apps(), {}
        for hex_id, facts in self.app.tag_facts().items():
            if not uids.get(hex_id):
                continue
            tag = {**facts, "hex": hex_id, "uid": uids[hex_id], "owner": None, "fields": [], "app": None,
                   "buttons": False, "image": False,
                   "screen": "Picture" if facts["push"] else None}
            row, app = shown.get(hex_id), bound.get(hex_id)
            picture = facts["push"][0] if facts["push"] else ""
            settled = facts["picture"] != "waiting" and bool(facts["push"] and facts["push"][2])
            t = templates.get(row["template_id"]) if row else None
            if t:
                share = t["id"] not in self.cfg["hide_templates"]
                tag.update(owner="template", screen=t["name"] if share else "Template",
                           image=share and settled and picture.startswith("template-"))
                if share:
                    data = data_of(t["variables"], row["values"])
                    tag["fields"] = [{**v, "value": data[v["name"]], "linked": (hex_id, v["name"]) in linked}
                                     for v in t["variables"] if v["type"] not in (*WORKED_OUT, "list")]
            elif app:
                share = app["app_id"] in self.cfg["share_apps"]
                # the picture may still be the previous app's, which may not be shared
                own = bool(app["last_push_at"] and facts["push"] and facts["push"][1] >= app["last_push_at"])
                tag.update(owner="app", buttons=share, app=self._app_side(hex_id) if share else None,
                           screen=names.get(app["app_id"], app["app_id"]) if share else "App",
                           image=share and settled and own and picture == f"{hex_id}.png")
            out[tag["uid"]] = tag
        return out

    def _record(self) -> dict:
        cfg = self.cfg["mqtt"]
        broker = f"{cfg['host']}:{cfg['port']}"
        record = self.store.setting(DEVICES) or {}
        if record.get("broker") != broker:       # another broker knows none of it
            record = {"broker": broker, "devices": {}}
        return record

    def _save_record(self, record: dict) -> None:
        if record != self.store.setting(DEVICES):
            self.store.set_setting(DEVICES, record)

    def _publish(self, topic: str, payload: str | bytes) -> None:
        """A retained message, unless this connection already sent exactly that."""
        if self._sent.get(topic) != payload and self.link is not None and self.link.publish(topic, payload):
            self._sent[topic] = payload

    def _clear(self, device: dict, whole: bool = False) -> None:
        for leaf in ("availability", "state", "values", "sensors", "image"):
            self._publish(discovery.tag_topic(device["prefix"], device["hex"], leaf), "")
        if whole:
            self._publish(discovery.config_topic(device["discovery"], device["uid"]), "")

    def sync(self) -> None:
        """Make the broker say what is true now."""
        with self._lock:
            if self.link is None or not self.link.up:
                return
            self._sync_topics()
            cfg = self.cfg["mqtt"]
            prefix, disc = cfg["prefix"], cfg["discovery_prefix"]
            tags, record = self._tags(), self._record()
            before = record["devices"]
            for uid, old in before.items():      # first, as a new tag may have an old one's id
                now = tags.get(uid)
                moved = (old["prefix"], old["discovery"]) != (prefix, disc)
                if now is None or moved:
                    self._clear(old, whole=True)
                elif old["hex"] != now["hex"]:
                    self._clear(old)
            devices = {}
            for uid, tag in tags.items():
                old = before.get(uid) or {}
                config = discovery.config_topic(disc, uid)
                message = discovery.device(tag, prefix)
                have = {key: c["p"] for key, c in message["components"].items()}
                gone = {k: p for k, p in (old.get("components") or {}).items() if have.get(k) != p}
                if gone:
                    self._publish(config, discovery.dumps(discovery.device(tag, prefix, gone)))
                self._publish(config, discovery.dumps(message))

                def topic(leaf: str, hex_id: str = tag["hex"]) -> str:
                    return discovery.tag_topic(prefix, hex_id, leaf)

                self._publish(topic("state"), discovery.dumps(discovery.state(tag)))
                self._publish(topic("values"), discovery.dumps(discovery.values(tag)))
                if tag["app"] or old.get("app"):
                    self._publish(topic("sensors"), discovery.dumps(discovery.sensors(tag)) if tag["app"] else "")
                self._publish(topic("availability"),
                              "offline" if tag["presence"] == "silent" else "online")
                if tag["image"]:
                    png = self.app.bitmap_png(tag["push"][2], "device")
                    if png:
                        self._publish(topic("image"), png)
                elif old.get("image"):
                    self._publish(topic("image"), "")
                devices[uid] = {"uid": uid, "hex": tag["hex"], "prefix": prefix, "discovery": disc,
                                "components": have, "image": tag["image"], "app": bool(tag["app"])}
            if self.link.up:                     # else it did not all arrive: compare again later
                self._save_record({"broker": record["broker"], "devices": devices})

    # ── in: the only door ──────────────────────────────────────────────────
    def receive(self, topic: str, payload: bytes, retained: bool) -> None:
        cfg = self.cfg["mqtt"]
        if topic == f"{cfg['discovery_prefix']}/status":
            if payload == b"online":             # Home Assistant started: tell it again
                self._sent.clear()
            return
        parts = topic.removeprefix(f"{cfg['prefix']}/tag/").split("/")
        # a retained command would be carried out again at every reconnect
        if retained or topic.startswith(f"{cfg['prefix']}/tag/") is False:
            return
        hex_id = parts[0].upper()
        try:
            if hex_id not in self.app.tag_facts():
                raise IntegrationError("there is no such tag")
            text = payload.decode("utf-8")
            if parts[1:] == ["refresh"]:
                self.refresh(hex_id)
            elif parts[1:] == ["set"]:
                values = json.loads(text)
                if not isinstance(values, dict):
                    raise IntegrationError('send an object such as {"title": "Milk"}')
                urgent = values.pop("_urgent", False) is True
                self.set_values(hex_id, values, "MQTT", urgent)
            elif len(parts) == 3 and parts[1] == "set":
                self.set_values(hex_id, {parts[2]: text}, "MQTT")
            elif len(parts) == 3 and parts[1] == "do":
                self.do(hex_id, parts[2], text)
        except UnicodeDecodeError:
            self._complain(hex_id, "a message was refused: it is not text")
        except ValueError:
            self._complain(hex_id, 'a message was refused: send an object such as {"title": "Milk"}')
        except (IntegrationError, TemplateError, AppError) as exc:
            self._complain(hex_id, f"a message was refused: {exc}")

    def set_values(self, hex_id: str, values: dict, source: str, urgent: bool = False) -> bool:
        """Set template fields or an app's settings from outside. The picture follows when the
        pacer allows it."""
        row = self.store.tag_template(hex_id)
        if row and row["template_id"] in self.cfg["hide_templates"]:
            raise IntegrationError("its template is not shared with the smart home")
        of_app = row is None and self.store.app_binding(hex_id) is not None
        if of_app:
            self._shared_app(hex_id)
        linked = {link["name"]: link["source"] for link in self._links_of(hex_id)}
        taken = sorted(set(linked) & set(values))
        if taken:
            raise IntegrationError(f"{', '.join(taken)} follows {linked[taken[0]]['title']}: unlink it first")
        if of_app:
            return self._set_app(hex_id, values, source, urgent)
        changed = self.app.templates.store_values(hex_id, values, source)
        if changed:
            self.pacer.want(hex_id, urgent)
            self._wake.set()
        return changed

    def _shared_app(self, hex_id: str):
        """The app on this tag, if the owner lets the smart home at it."""
        binding, host = self.store.app_binding(hex_id), self.app.inkhost
        if binding is None or host is None:
            raise IntegrationError("it runs no app")
        if binding["app_id"] not in self.cfg["share_apps"]:
            raise IntegrationError("its app is not shared with the smart home")
        app = host.app_of(hex_id)
        if app is None:
            raise IntegrationError("its app is off or did not load")
        return app

    def _set_app(self, hex_id: str, values: dict, source: str, urgent: bool) -> bool:
        clean = self._for_app(self._shared_app(hex_id), values)
        try:
            changed = self.app.inkhost.change_config(hex_id, clean)
        except ValueError as exc:
            raise IntegrationError(str(exc)) from None
        if changed:
            self.app._event("smarthome", hex_id, f"{source} set {', '.join(sorted(clean))}"[:200])
            self.pacer.want(hex_id, urgent)
            self._wake.set()
        return changed

    @staticmethod
    def _for_app(app, values: dict) -> dict:
        """Values from elsewhere as the app's settings are written."""
        fields, clean = {f.key: f for f in app.config_fields}, {}
        for key, value in values.items():
            field = fields.get(key)
            if isinstance(value, (dict, list)):
                raise IntegrationError(f"{key} is one value, not a list or object")
            if field and field.type == "choice":     # a select sends the name, not the value
                names = {name: v for v, name in discovery.option_names(field.options).items()}
                value = names.get(str(value), value)
            elif field and field.type == "time" and re.fullmatch(r"\d{1,2}:\d{2}:\d{2}", str(value)):
                value = str(value)[:-3]              # Home Assistant's own way to write a time
            elif isinstance(value, float) and value.is_integer():
                value = int(value)
            clean[key] = value
        return clean

    def _members(self, hex_id: str) -> list[str]:
        """The tags that share this one's settings: its set, the first tag first."""
        binding, host = self.store.app_binding(hex_id), self.app.inkhost
        return host._set_of(binding["app_id"], hex_id)[1] if binding and host else [hex_id]

    def _links_of(self, hex_id: str) -> list[dict]:
        mine = self._members(hex_id)
        return [link for link in self.store.links() if link["hex_id"] in mine and link["shown"]]

    def do(self, hex_id: str, action: str, text: str = "") -> None:
        """Press a button of the tag's app, or send it a text."""
        app = self._shared_app(hex_id)
        control = app.action(action)
        if control is None:
            raise IntegrationError(f"{app.title} has no button {action}")
        result = self.app.inkhost.run_action(hex_id, action, text, refresh=False)
        if not result.get("ok"):
            raise IntegrationError(f"{control.label}: {result.get('error')}")
        self.app._event("smarthome", hex_id, f"MQTT used {control.label}"[:200])
        self.pacer.want(hex_id)
        self._wake.set()

    def refresh(self, hex_id: str) -> None:
        now = self.clock()
        if (self.app.picture_waiting(hex_id)
                or now - self._refreshed.get(hex_id, float("-inf")) < REFRESH_S):
            return                               # one is already on its way
        if self.store.tag_template(hex_id):
            result = self.app.templates.redraw(hex_id, force=True)
        elif self.store.app_binding(hex_id) and self.app.inkhost is not None:
            result = self.app.inkhost.refresh(hex_id, force=True)
        else:
            raise IntegrationError("it has no template or app to draw")
        if not result.get("ok"):
            raise IntegrationError(result.get("error") or "it could not be drawn")
        self._refreshed[hex_id] = now
        self.pacer.drawn(hex_id)

    # ── webhooks ───────────────────────────────────────────────────────────
    def _uids(self) -> dict[str, str]:
        return {row["hex_id"]: row["uid"] for row in self.store.tags() if row["uid"]}

    def _hook_fields(self, body: dict, taken: list[dict]) -> dict:
        """What both kinds share: a name, and which tags (by uid, as an id can change; [] = all)."""
        if len(taken) >= webhooks.MAX_HOOKS:
            raise IntegrationError(f"{webhooks.MAX_HOOKS} webhooks is the most")
        name = str(body.get("name") or "").strip()[:60]
        if not name:
            raise IntegrationError("give the webhook a name")
        tags, uids = body.get("tags") or [], self._uids()
        if not isinstance(tags, list):
            raise IntegrationError("tags is a list of tag ids")
        wanted = [str(t).strip().upper() for t in tags]
        unknown = [t for t in wanted if t not in uids]
        if unknown:
            raise IntegrationError(f"there is no tag {', '.join(unknown)}"[:120])
        return {"id": uuid.uuid4().hex[:8], "name": name, "tags": sorted({uids[t] for t in wanted})}

    def add_hook_out(self, body: dict) -> dict:
        """-> {id, secret}: the secret is shown this once."""
        try:
            url = sources.clean_link_url(body.get("url"))
        except SourceError as exc:
            raise IntegrationError(str(exc)) from None
        events = [e for e in webhooks.EVENTS if e in (body.get("events") or [])]
        if not events:
            raise IntegrationError("choose what it is for")
        with self._lock:
            hook = {**self._hook_fields(body, self.cfg["hooks_out"]), "url": url, "events": events,
                    "secret": uuid.uuid4().hex + uuid.uuid4().hex}
            self.cfg["hooks_out"] = [*self.cfg["hooks_out"], hook]
            self._save()
        self._wake.set()
        return {"id": hook["id"], "secret": hook["secret"]}

    def add_hook_in(self, body: dict) -> dict:
        """-> {id, path}: the path holds the token and is shown this once."""
        token, hashed = webhooks.new_token()
        with self._lock:
            hook = {**self._hook_fields(body, self.cfg["hooks_in"]), "hash": hashed}
            self.cfg["hooks_in"] = [*self.cfg["hooks_in"], hook]
            self._save()
        return {"id": hook["id"], "path": f"/hook/{token}"}

    def remove_hook(self, hook_id: str) -> None:
        with self._lock:
            for kind in ("hooks_out", "hooks_in"):
                self.cfg[kind] = [h for h in self.cfg[kind] if h["id"] != hook_id]
            self._save()
        self.sender.drop(hook_id)
        self.hook_state.pop(hook_id, None)

    def test_hook(self, hook_id: str) -> str | None:
        hook = next((h for h in self.cfg["hooks_out"] if h["id"] == hook_id), None)
        if hook is None:
            raise IntegrationError("there is no such webhook")
        error, _again = webhooks.post(hook["url"], hook["secret"], webhooks.body_of("test", None, {}))
        self._delivered(hook_id, error)
        return error

    def _delivered(self, hook_id: str, error: str | None) -> None:
        hook = next((h for h in self.cfg["hooks_out"] if h["id"] == hook_id), None)
        if hook is None:
            return                               # removed meanwhile
        before = (self.hook_state.get(hook_id) or {}).get("error")
        self.hook_state[hook_id] = {"at": time.time(), "error": error}
        if error and error != before:            # once, not for every event
            self.app._event("smarthome", None, f"webhook {hook['name']}: {error}"[:200])

    def tell(self, event: str, hex_id: str, data: dict) -> None:
        """Something happened: to every webhook that wants it."""
        hooks = [h for h in self.cfg["hooks_out"] if event in h["events"]]
        if not hooks:
            return
        uid = self._uids().get(hex_id)
        alias = (self.app.tag_facts().get(hex_id) or {}).get("alias")
        body = webhooks.body_of(event, {"id": hex_id, "name": alias or hex_id}, data)
        for hook in hooks:
            if (not hook["tags"] or uid in hook["tags"]) and not self.sender.put(hook, body):
                self._complain(None, f"webhook {hook['name']}: too much is waiting, an event was dropped")

    def watch_tags(self) -> None:
        if not self.cfg["hooks_out"]:
            self.watch = None                    # starts afresh with the next webhook
            return
        if self.watch is None:
            self.watch = webhooks.Watch()
        low_v = float(self.app.prefs.get("low_battery_v") or 2.5)
        for event, hex_id, data in self.watch.look(self.app.tag_facts(), self._uids(), low_v):
            self.tell(event, hex_id, data)

    def hook(self, token: str, body: dict) -> dict | None:
        """POST /hook/<token>. None when there is no such webhook. -> {ok, tags: {id: {ok, ...}}}"""
        hook = webhooks.find(self.cfg["hooks_in"], token)
        if hook is None:
            return None
        self.hook_state[hook["id"]] = {"at": time.time(), "error": None}
        uids = self._uids()
        allowed = {h for h, uid in uids.items() if not hook["tags"] or uid in hook["tags"]}
        wanted = body.get("tags") if "tags" in body else body.get("tag")
        if wanted is None and hook["tags"]:
            wanted = sorted(allowed)             # it is for these tags only: no need to name them
        wanted = [wanted] if isinstance(wanted, str) else wanted
        values = body.get("values") or {}
        refresh = body.get("refresh") is True
        if not isinstance(wanted, list) or not wanted or len(wanted) > 500:
            raise IntegrationError('say which tags: {"tags": ["B0CD"], "values": {"title": "Milk"}}')
        if not isinstance(values, dict) or not values and not refresh:
            raise IntegrationError('say what to set: {"tags": ["B0CD"], "values": {"title": "Milk"}}')
        out = {}
        for hex_id in dict.fromkeys(str(t).strip().upper() for t in wanted):
            try:
                if hex_id not in allowed:
                    raise IntegrationError("this webhook has no such tag")
                changed = bool(values) and self.set_values(hex_id, values, f"Webhook {hook['name']}",
                                                           body.get("urgent") is True)
                if refresh and not changed:
                    self.refresh(hex_id)
                out[hex_id] = {"ok": True, "changed": changed}
            except (IntegrationError, TemplateError, AppError) as exc:
                out[hex_id] = {"ok": False, "error": str(exc)}
        self.changed()
        bad = next((f"{h}: {r['error']}" for h, r in out.items() if not r["ok"]), None)
        self.hook_state[hook["id"]]["error"] = bad
        return {"ok": bad is None, "tags": out}

    # ── links: fields that follow a value somewhere else ───────────────────
    def _source(self, body: dict) -> dict:
        """The body of a link request, checked. Home Assistant's have no "kind"."""
        kind, options = body.get("kind") or "ha", self._source_options(body)
        try:
            if kind == "mqtt":
                topic, path = sources.clean_topic(body.get("topic"), self.cfg["mqtt"]["prefix"]), \
                    sources.clean_path(body.get("path"))
                return {"kind": "mqtt", "topic": topic, "path": path,
                        "title": " ".join([topic, *map(str, path)])[:80], **options}
            if kind == "url":
                url, path = sources.clean_link_url(body.get("url")), sources.clean_path(body.get("path"))
                try:
                    every = int(body.get("every_min") or 60)
                except (TypeError, ValueError):
                    every = 0
                if every not in sources.EVERY_MIN:
                    raise IntegrationError("read it every 15 minutes, hour, 6 hours or day")
                return {"kind": "url", "url": url, "path": path, "every_min": every,
                        "token": str(body.get("token") or "").strip() or None,
                        "title": " ".join([urlparse(url).hostname, *map(str, path)])[:80], **options}
        except SourceError as exc:
            raise IntegrationError(str(exc)) from None
        entity = str(body.get("entity") or "").strip()
        if kind != "ha" or not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", entity):
            raise IntegrationError("choose an entity from Home Assistant")
        return {"entity": entity, "attribute": str(body.get("attribute") or "").strip()[:80] or None, **options}

    @staticmethod
    def _source_options(body: dict) -> dict:
        digits = body.get("round")
        if digits in (None, ""):
            digits = None
        elif digits in (0, 1, 2, 3, "0", "1", "2", "3"):
            digits = int(digits)
        else:
            raise IntegrationError("round to 0, 1, 2 or 3 decimals")
        return {"round": digits, "unit": bool(body.get("unit")), "urgent": bool(body.get("urgent"))}

    # MQTT topics
    def _wanted_topics(self) -> set[str]:
        now = time.monotonic()
        self._peeks = {t: end for t, end in self._peeks.items() if end > now}
        return set(self._peeks) | {link["source"]["topic"] for link in self.store.links()
                                   if link["source"].get("kind") == "mqtt"}

    def _sync_topics(self) -> None:
        """Listen to the linked topics and no others. Called under the lock."""
        wanted = self._wanted_topics()
        for topic in wanted - set(self.link.followed):
            self.link.follow(topic)
        for topic in set(self.link.followed) - wanted:
            self.link.unfollow(topic)
            with self._said:
                self._topics.pop(topic, None)

    def _message(self, topic: str, wait_s: float = 0.0):
        """What a topic last said; None when it said nothing yet."""
        with self._lock:
            link = self.link
            if link is None or not link.up:
                raise SourceError("not connected to the MQTT broker (Settings, Smart home)")
            if wait_s and topic not in self._topics:
                self._peeks[topic] = time.monotonic() + 120.0
                if topic not in link.followed:
                    link.follow(topic)
        with self._said:
            if wait_s:
                self._said.wait_for(lambda: topic in self._topics, wait_s)
            raw = self._topics.get(topic)
        return None if raw is None else sources.read(raw)

    # web addresses
    def _web(self, source: dict, max_age: float):
        key, now = (source["url"], source["token"]), time.monotonic()
        at, value, error = self._urls.get(key) or (float("-inf"), None, None)
        if now - at >= (min(max_age, URL_RETRY_S) if error else max_age):
            value = error = None
            try:
                value = self.fetch_url(*key)
            except SourceError as exc:
                error = str(exc)
            self._urls[key] = (now, value, error)
        if error:
            raise SourceError(error)
        return value

    def explore(self, body: dict) -> dict:
        """What a topic or web address holds now, to choose from: {choices, silent}. `list`: its
        lists, for a list variable."""
        source = self._source({**body, "path": None})
        if source.get("kind") not in ("mqtt", "url"):
            raise IntegrationError("a topic or a web address")
        try:
            if source["kind"] == "mqtt":
                value = self._message(source["topic"], PEEK_S)
                if value is None:
                    return {"choices": [], "silent": True}
            else:
                value = self._web(source, 30.0)
        except SourceError as exc:
            raise IntegrationError(str(exc)) from None
        return {"choices": sources.choices(value, bool(body.get("list"))), "silent": False}

    def _read_source(self, source: dict, var: dict, max_age: float, wait_s: float = 0.0):
        """What the field gets from a topic or web address. None: a topic that said nothing yet."""
        if source["kind"] == "mqtt":
            value = self._message(source["topic"], wait_s)
            if value is None:
                return None
        else:
            value = self._web(source, max_age)
        return value_for({"state": sources.pick(value, source["path"], var["type"] == "list")}, source, var)

    def _states(self, max_age: float) -> dict[str, dict]:
        cfg = self.cfg["ha"]
        return self.ha.states(cfg["url"], cfg["token"], max_age)

    def entities(self, words: str) -> list[dict]:
        try:
            return search(self._states(30.0), words)
        except SourceError as exc:
            raise IntegrationError(str(exc)) from None

    def _field(self, app_id: str, name) -> tuple:
        """(app, setting) of an app that is loaded."""
        item = self.app.inkhost.loaded.get(app_id) if self.app.inkhost else None
        app = item.app if item else None
        field = next((f for f in app.config_fields if f.key == name), None) if app else None
        if field is None:
            raise IntegrationError(f"this app has no setting {name!r}" if app else "the app is not loaded")
        return app, field

    def _variable(self, template_id, name) -> dict:
        """What a link can fill: a template's variable, or an app's setting ("app:<id>") as if it were one."""
        if str(template_id).startswith(APP):
            _, f = self._field(str(template_id)[len(APP):], name)
            return {"name": f.key, "label": f.label, "options": [v for v, _ in f.options],
                    "type": {"toggle": "bool", "time": "text"}.get(f.type, f.type)}
        t = self.app.templates.get(template_id)
        var = next((v for v in t["variables"] if v["name"] == name), None)
        if var is None:
            raise IntegrationError(f"this template has no variable {name!r}")
        if var["type"] in WORKED_OUT:
            raise IntegrationError(f"{var['label']} is worked out from other variables, so it can't be linked")
        return var

    def _fits(self, template_id, var: dict, value):
        """The value as the variable or setting stores it, or why it can't."""
        if not str(template_id).startswith(APP):
            return check_value(var, value)
        app, field = self._field(str(template_id)[len(APP):], var["name"])
        try:
            return field.clean(self._for_app(app, {field.key: value})[field.key])
        except ValueError as exc:
            raise IntegrationError(str(exc)) from None

    def look(self, body: dict) -> dict:
        """What a link would give right now: {value, title}. Saves nothing."""
        of = body.get("template")
        source, var = self._source(body), self._variable(body.get("template"), body.get("name"))
        if source.get("kind"):
            try:
                value = self._read_source(source, var, 30.0, PEEK_S)
            except SourceError as exc:
                raise IntegrationError(str(exc)) from None
            return {"value": None if value is None else self._fits(of, var, value), "title": source["title"],
                    "source": self._public(source)}
        try:
            state = self._states(30.0).get(source["entity"])
            value = value_for(state, source, var)
        except SourceError as exc:
            raise IntegrationError(str(exc)) from None
        return {"value": self._fits(of, var, value), "title": title(state), "source": source}

    @staticmethod
    def _public(source: dict) -> dict:
        """A link without its token."""
        if "token" not in source:
            return source
        return {**{k: v for k, v in source.items() if k != "token"}, "has_token": bool(source["token"])}

    def add_link(self, hexes: list[str], body: dict) -> None:
        source, name = self._source(body), str(body.get("name") or "")
        state = None
        try:
            if source.get("kind") == "mqtt":
                self._message(source["topic"])
            elif source.get("kind") == "url":
                sources.pick(self._web(source, 30.0), source["path"], True)     # one value or a list: see below
            else:
                state = self._states(30.0).get(source["entity"])
                if state is None:
                    raise SourceError(f"Home Assistant has no {source['entity']}")
        except SourceError as exc:
            raise IntegrationError(str(exc)) from None
        owners = {}
        for hex_id in hexes:                     # all of them or none
            row, binding = self.store.tag_template(hex_id), self.store.app_binding(hex_id)
            if row is None and binding is None:
                raise IntegrationError(f"tag {hex_id} shows no template and runs no app")
            owner = row["template_id"] if row else APP + binding["app_id"]
            self._variable(owner, name)
            owners[hex_id if row else self._members(hex_id)[0]] = owner
        if state is not None:
            source["title"] = title(state)[:80]
        for hex_id, owner in owners.items():
            for other in self._members(hex_id):  # from before they were a set
                self.store.drop_link(other, name, owner)
            self.store.put_link(hex_id, name, owner, source)
            self.link_state.pop((hex_id, name), None)
        self._follow_now()
        self.changed()

    def remove_link(self, hexes: list[str], name: str) -> None:
        """The field keeps its last value and can be typed in again."""
        for hex_id in dict.fromkeys(m for h in hexes for m in self._members(h)):
            for link in self.store.links():
                if (link["hex_id"], link["name"], link["shown"]) == (hex_id, name, True):
                    self.store.drop_link(hex_id, name, link["template_id"])
            self.link_state.pop((hex_id, name), None)
        self.changed()

    def _follow(self) -> None:
        next_ha = 0.0
        while not self._stop.is_set():
            ha = self._ha_now.is_set() or time.monotonic() >= next_ha
            if ha:
                self._ha_now.clear()
                next_ha = time.monotonic() + LINKS_S
            self._guard(self.follow_links, ha)
            self._stop.wait(1.0)                 # a chatty topic is looked at once a second
            self._links_wake.wait(max(0.0, next_ha - time.monotonic()))
            self._links_wake.clear()

    def follow_links(self, ha: bool = True) -> None:
        """`ha` False: only topics and web addresses, because one of them has news."""
        links = [link for link in self.store.links() if (ha or link["source"].get("kind"))
                 and (link["shown"] or not link["template_id"].startswith(APP))]      # an app reads it when it is back
        if not links:
            return
        states, problem = {}, None
        if any(not link["source"].get("kind") for link in links):
            try:
                states = self._states(0.0)
            except SourceError as exc:
                problem = str(exc)
        templates = {t["id"]: {v["name"]: v for v in t["variables"]} for t in self.store.templates()}
        for link in links:
            hex_id, name, source = link["hex_id"], link["name"], link["source"]
            of_app = link["template_id"].startswith(APP)
            try:
                var = (self._variable(link["template_id"], name) if of_app
                       else templates.get(link["template_id"], {}).get(name))
            except IntegrationError:
                var = None
            kind = source.get("kind")
            error, quiet = None if kind else problem, False
            if var is None:
                error = (f"the {'app is off or' if of_app else 'template'} no longer has this "
                         f"{'setting' if of_app else 'field'}")
            elif error is None:
                try:
                    value = (self._read_source(source, var, source.get("every_min", 0) * 60 - 5)
                             if kind else value_for(states.get(source["entity"]), source, var))
                    if value is None:            # a topic may well be silent for days
                        error, quiet = "waiting for its first message", True
                    elif self._follow_one(hex_id, link["template_id"], name, value, "MQTT" if kind == "mqtt"
                                          else "Web" if kind else "Home Assistant", source["title"]):
                        for member in () if not link["shown"] else self._members(hex_id) if of_app else [hex_id]:
                            self.pacer.want(member, source["urgent"])
                        self.changed()
                except (SourceError, TemplateError, AppError, ValueError) as exc:
                    error = str(exc)
            if link["shown"]:
                self._link_result((hex_id, name), source, error, quiet)

    def _follow_one(self, hex_id: str, owner: str, name: str, value, via: str, title_: str) -> bool:
        """Store what a link read. -> whether it is new"""
        if owner.startswith(APP):
            app, _ = self._field(owner[len(APP):], name)
            return self.app.inkhost.change_config(hex_id, self._for_app(app, {name: value}))
        return self.app.templates.store_values(hex_id, {name: value}, f"{via}: {title_}", owner)

    def _link_result(self, key: tuple[str, str], source: dict, error: str | None, quiet: bool = False) -> None:
        now = time.time()
        state = self.link_state.setdefault(key, {"ok_at": None, "since": now, "error": None, "told": False})
        if error is None:
            state.update(ok_at=now, since=now, error=None, told=False)
            return
        state["error"] = error
        if quiet:
            state["since"] = now
        if not state["told"] and now - state["since"] >= LINK_WARN_S:
            # e-paper looks current forever, so say that it is not
            state["told"] = True
            self.app._event("smarthome", key[0], f"{source['title']} is not updating: {error}"[:200])

    def links_view(self) -> dict[str, dict]:
        """{tag: {field: {entity, title, ..., ok_at, error}}}"""
        out: dict[str, dict] = {}
        for link in self.store.links():
            if not link["shown"]:
                continue
            state = self.link_state.get((link["hex_id"], link["name"])) or {}
            shown = {**self._public(link["source"]), "ok_at": state.get("ok_at"), "error": state.get("error")}
            for hex_id in self._members(link["hex_id"]) if link["template_id"].startswith(APP) else [link["hex_id"]]:
                out.setdefault(hex_id, {})[link["name"]] = shown
        return out

    # ── for the page ───────────────────────────────────────────────────────
    def view(self) -> dict:
        """Everything Settings shows. Passwords and tokens never leave the server."""
        with self._lock:
            cfg, link = self.cfg, self.link
            m = {k: v for k, v in cfg["mqtt"].items() if k != "password"}
            if not mqtt.available():
                status, text = "missing", mqtt.MISSING
            elif not m["enabled"]:
                status, text = "off", None
            elif link is not None and link.up:
                status, text = "up", None
            else:
                status, text = "down", (link.error if link is not None else None) or "connecting"
            names, hexes = self._apps(), {uid: h for h, uid in self._uids().items()}

            def hook(h: dict) -> dict:
                """Without its secret or token."""
                state = self.hook_state.get(h["id"]) or {}
                return {**{k: v for k, v in h.items() if k not in ("secret", "hash")},
                        "tags": [hexes.get(uid, "forgotten") for uid in h["tags"]],
                        "at": state.get("at"), "error": state.get("error")}

            return {
                "hooks_out": [hook(h) for h in cfg["hooks_out"]],
                "hooks_in": [hook(h) for h in cfg["hooks_in"]],
                "hook_events": [{"id": i, "label": label} for i, label in webhooks.EVENTS.items()],
                "mqtt": {**m, "has_password": bool(cfg["mqtt"]["password"]), "status": status, "text": text,
                         "devices": len(self._record()["devices"])},
                "ha": {"url": cfg["ha"]["url"], "has_token": bool(cfg["ha"]["token"]),
                       "ready": bool(cfg["ha"]["url"] and cfg["ha"]["token"]), "error": self.ha.error},
                "interval_min": cfg["interval_min"],
                "apps": [{"id": i, "name": n, "shared": i in cfg["share_apps"]}
                         for i, n in sorted(names.items(), key=lambda x: x[1].lower())],
                "templates": [{"id": t["id"], "name": t["name"], "shared": t["id"] not in cfg["hide_templates"]}
                              for t in self.store.templates()],
                "links": self.links_view(),
            }

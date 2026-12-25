"""Integrations: tags as MQTT devices, and template fields that follow Home Assistant.

Two threads of its own, so neither a slow broker nor a slow Home Assistant ever holds up the
serial reader or a web request:

    worker   publishes what changed and handles what comes in. The App only calls changed(),
             tapped() and pressed(), which leave a note and return.
    links    asks Home Assistant for its values once a minute, when there are links.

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

from ..inkservices.screen import AppError
from ..templates.service import TemplateError, data_of
from . import discovery, mqtt
from .homeassistant import HomeAssistant, SourceError, clean_url, search, title, value_for
from .pacer import Pacer

SETTING, DEVICES = "integrations", "integrations.devices"
DEFAULT_MQTT = {"enabled": False, "host": "", "port": 1883, "tls": False, "username": "",
                "password": "", "prefix": "shelfkit", "discovery_prefix": "homeassistant"}
SYNC_S = 10.0             # a silent tag makes no event, so look again this often
LINKS_S = 60.0
LINK_WARN_S = 3600.0      # how long a link may fail before it is news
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
        self._threads: list[threading.Thread] = []

    # ── settings ───────────────────────────────────────────────────────────
    def _load(self) -> dict:
        saved = self.store.setting(SETTING) or {}
        return {"client_id": saved.get("client_id") or f"shelfkit-{uuid.uuid4().hex[:8]}",
                "mqtt": {**DEFAULT_MQTT, **(saved.get("mqtt") or {})},
                "ha": {"url": "", "token": "", **(saved.get("ha") or {})},
                "interval_min": saved.get("interval_min", 15),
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
        self._links_wake.set()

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
        cfg = self.cfg["mqtt"]
        if not cfg["enabled"] or mqtt.paho is None and self._connect is mqtt.Connection:
            return
        p = cfg["prefix"]
        link = self._connect(
            cfg, self.cfg["client_id"], f"{p}/status",
            [f"{p}/tag/+/set", f"{p}/tag/+/set/+", f"{p}/tag/+/refresh", f"{p}/tag/+/do/+",
             f"{cfg['discovery_prefix']}/status"],
            on_up=lambda: self._note("up"),
            on_message=lambda topic, payload, retained: self._note("message", topic, payload, retained))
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

    def changed(self) -> None:
        self._note("changed")

    def tapped(self, hex_id: str) -> None:
        self.pacer.tapped(hex_id)
        self._note("event", hex_id, {"event_type": "tap"})
        self._links_wake.set()                   # its next check-in is seconds away

    def pressed(self, hex_id: str, button: str) -> None:
        """A button on the tag's phone page, for apps the owner shares."""
        binding = self.store.app_binding(hex_id)
        if binding and binding["app_id"] in self.cfg["share_apps"]:
            self._note("event", hex_id, {"event_type": "button", "button": button})

    def emitted(self, hex_id: str, app_id: str, event: str, details: dict) -> None:
        """An app said that something happened, tag.emit()."""
        if app_id in self.cfg["share_apps"]:
            self._note("event", hex_id, {**details, "event_type": event}, f"event/{event}")

    # ── the worker ─────────────────────────────────────────────────────────
    def _work(self) -> None:
        self._guard(self._catch_up)
        next_sync = 0.0
        while not self._stop.is_set():
            self._wake.wait(1.0)
            self._wake.clear()
            dirty = False
            while self._inbox and not self._stop.is_set():
                dirty = True
                item = self._inbox.popleft()
                self._guard(self._handle, *item)
            if dirty or time.monotonic() >= next_sync:
                self._guard(self.sync)
                next_sync = time.monotonic() + SYNC_S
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

    def _catch_up(self) -> None:
        """The queue does not survive a restart, the values do: send what a tag still misses. Only
        over an older picture of the same template, never over something the owner put there."""
        templates = {t["id"]: t for t in self.store.templates()}
        for row in self.store.tag_templates():
            t = templates.get(row["template_id"])
            if t and t["rev"] == row["rev"] and any(v["source"] != "manual" for v in row["values"].values()):
                self.app.templates.redraw(row["hex_id"], only_over=f"template-{row['hex_id']}-")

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
        return {"id": app.id,
                "sensors": [{**s.as_dict(), "value": readings.get(s.id)} for s in app.sensors],
                "events": [{"id": i, "label": label} for i, label in app.events.items()],
                "controls": [c.as_dict() for c in app.controls if _LEAF.fullmatch(c.id)],
                "settings": [{**f.as_dict(), "value": settings.get(f.key)} for f in app.config_fields
                             if _LEAF.fullmatch(f.key)]}

    def _tags(self) -> dict[str, dict]:
        """{uid: everything discovery.py wants to know}"""
        templates = {t["id"]: t for t in self.store.templates()}
        shown = {r["hex_id"]: r for r in self.store.tag_templates()}
        bound = {b["hex_id"]: b for b in self.store.app_bindings()}
        linked = {(link["hex_id"], link["name"]) for link in self.store.links()}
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
                                     for v in t["variables"]]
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
        if row is None and self.store.app_binding(hex_id):
            return self._set_app(hex_id, values, source, urgent)
        if row and row["template_id"] in self.cfg["hide_templates"]:
            raise IntegrationError("its template is not shared with the smart home")
        linked = {link["name"] for link in self.store.links() if link["hex_id"] == hex_id}
        taken = sorted(linked & set(values))
        if taken:
            raise IntegrationError(f"{', '.join(taken)} follows Home Assistant: unlink it first")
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
        app, clean = self._shared_app(hex_id), {}
        fields = {f.key: f for f in app.config_fields}
        for key, value in values.items():
            field = fields.get(key)
            if isinstance(value, (dict, list)):
                raise IntegrationError(f"{key} is one value, not a list or object")
            if field and field.type == "choice":     # a select sends the name, not the value
                names = {name: v for v, name in discovery.option_names(field.options).items()}
                value = names.get(str(value), value)
            elif field and field.type == "time" and re.fullmatch(r"\d{1,2}:\d{2}:\d{2}", str(value)):
                value = str(value)[:-3]              # Home Assistant's own way to write a time
            clean[key] = value
        try:
            changed = self.app.inkhost.change_config(hex_id, clean)
        except ValueError as exc:
            raise IntegrationError(str(exc)) from None
        if changed:
            self.app._event("smarthome", hex_id, f"{source} set {', '.join(sorted(clean))}"[:200])
            self.pacer.want(hex_id, urgent)
            self._wake.set()
        return changed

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

    # ── links: fields that follow Home Assistant ───────────────────────────
    @staticmethod
    def _source(body: dict) -> dict:
        entity = str(body.get("entity") or "").strip()
        if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", entity):
            raise IntegrationError("choose an entity from Home Assistant")
        digits = body.get("round")
        if digits in (None, ""):
            digits = None
        elif digits in (0, 1, 2, 3, "0", "1", "2", "3"):
            digits = int(digits)
        else:
            raise IntegrationError("round to 0, 1, 2 or 3 decimals")
        return {"entity": entity, "attribute": str(body.get("attribute") or "").strip()[:80] or None,
                "round": digits, "unit": bool(body.get("unit")), "urgent": bool(body.get("urgent"))}

    def _states(self, max_age: float) -> dict[str, dict]:
        cfg = self.cfg["ha"]
        return self.ha.states(cfg["url"], cfg["token"], max_age)

    def entities(self, words: str) -> list[dict]:
        try:
            return search(self._states(30.0), words)
        except SourceError as exc:
            raise IntegrationError(str(exc)) from None

    def _variable(self, template_id, name) -> dict:
        t = self.app.templates.get(template_id)
        var = next((v for v in t["variables"] if v["name"] == name), None)
        if var is None:
            raise IntegrationError(f"this template has no variable {name!r}")
        return var

    def look(self, body: dict) -> dict:
        """What a link would give right now: {value, title}. Saves nothing."""
        source, var = self._source(body), self._variable(body.get("template"), body.get("name"))
        try:
            state = self._states(30.0).get(source["entity"])
            value = value_for(state, source, var)
        except SourceError as exc:
            raise IntegrationError(str(exc)) from None
        from ..templates.service import check_value
        return {"value": check_value(var, value), "title": title(state), "source": source}

    def add_link(self, hexes: list[str], body: dict) -> None:
        source, name = self._source(body), str(body.get("name") or "")
        try:
            state = self._states(30.0).get(source["entity"])
        except SourceError as exc:
            raise IntegrationError(str(exc)) from None
        if state is None:
            raise IntegrationError(f"Home Assistant has no {source['entity']}")
        rows = {}
        for hex_id in hexes:                     # all of them or none
            rows[hex_id] = self.store.tag_template(hex_id)
            if rows[hex_id] is None:
                raise IntegrationError(f"tag {hex_id} shows no template")
            self._variable(rows[hex_id]["template_id"], name)
        source["title"] = title(state)[:80]
        for hex_id, row in rows.items():
            self.store.put_link(hex_id, name, row["template_id"], source)
            self.link_state.pop((hex_id, name), None)
        self._links_wake.set()
        self.changed()

    def remove_link(self, hexes: list[str], name: str) -> None:
        """The field keeps its last value and can be typed in again."""
        for hex_id in hexes:
            self.store.drop_link(hex_id, name)
            self.link_state.pop((hex_id, name), None)
        self.changed()

    def _follow(self) -> None:
        while not self._stop.is_set():
            self._guard(self.follow_links)
            self._links_wake.wait(LINKS_S)
            self._links_wake.clear()

    def follow_links(self) -> None:
        links = self.store.links()
        if not links:
            return
        states, problem = {}, None
        try:
            states = self._states(0.0)
        except SourceError as exc:
            problem = str(exc)
        templates = {t["id"]: {v["name"]: v for v in t["variables"]} for t in self.store.templates()}
        for link in links:
            hex_id, name, source = link["hex_id"], link["name"], link["source"]
            var = templates.get(link["template_id"], {}).get(name)
            error = problem
            if var is None:
                error = "the template no longer has this field"
            elif error is None:
                try:
                    value = value_for(states.get(source["entity"]), source, var)
                    if self.app.templates.store_values(hex_id, {name: value},
                                                       f"Home Assistant: {source['title']}"):
                        self.pacer.want(hex_id, source["urgent"])
                        self.changed()
                except (SourceError, TemplateError) as exc:
                    error = str(exc)
            self._link_result((hex_id, name), source, error)

    def _link_result(self, key: tuple[str, str], source: dict, error: str | None) -> None:
        now = time.time()
        state = self.link_state.setdefault(key, {"ok_at": None, "since": now, "error": None, "told": False})
        if error is None:
            state.update(ok_at=now, since=now, error=None, told=False)
            return
        state["error"] = error
        if not state["told"] and now - state["since"] >= LINK_WARN_S:
            # e-paper looks current forever, so say that it is not
            state["told"] = True
            self.app._event("smarthome", key[0], f"{source['title']} is not updating: {error}"[:200])

    def links_view(self) -> dict[str, dict]:
        """{tag: {field: {entity, title, ..., ok_at, error}}}"""
        out: dict[str, dict] = {}
        for link in self.store.links():
            state = self.link_state.get((link["hex_id"], link["name"])) or {}
            out.setdefault(link["hex_id"], {})[link["name"]] = {
                **link["source"], "ok_at": state.get("ok_at"), "error": state.get("error")}
        return out

    # ── for the page ───────────────────────────────────────────────────────
    def view(self) -> dict:
        """Everything Settings shows. Passwords and tokens never leave the server."""
        with self._lock:
            cfg, link = self.cfg, self.link
            m = {k: v for k, v in cfg["mqtt"].items() if k != "password"}
            if mqtt.paho is None:
                status, text = "missing", mqtt.MISSING
            elif not m["enabled"]:
                status, text = "off", None
            elif link is not None and link.up:
                status, text = "up", None
            else:
                status, text = "down", (link.error if link is not None else None) or "connecting"
            names = self._apps()
            return {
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

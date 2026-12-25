#!/usr/bin/env python3
"""Tests for the smart home connection: MQTT devices for Home Assistant and Gladys, and links.

    python ShelfKit-Server/tests/integrations_test.py

No pytest, no hardware, no broker and no Home Assistant: both are stand-ins. Exit code 0 =
everything passed.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from shelfkit import store as store_mod, webapp  # noqa: E402
from shelfkit.app import App  # noqa: E402
from shelfkit.integrations import discovery, homeassistant  # noqa: E402
from shelfkit.integrations.homeassistant import SourceError, value_for  # noqa: E402
from shelfkit.integrations.pacer import Pacer  # noqa: E402
from shelfkit.integrations.service import IntegrationError, Integrations  # noqa: E402
from shelfkit.serial_link import PortSpec  # noqa: E402

FAILED: list[str] = []
EUROPA = "vusion-2.6-bwr"
LAYOUT = ('<screen padding="6"><col gap="4"><text size="20" fit="shrink">{{ data.title }}</text>'
          '<text size="32">{{ data.temp }}</text><text if="data.open" color="red">OPEN</text>'
          '<text>{{ data.day }} {{ data.mood }}</text></col></screen>')
VARS = [{"name": "title", "label": "Title", "type": "text", "default": "Kitchen"},
        {"name": "temp", "label": "Temperature", "type": "number", "default": 20},
        {"name": "open", "label": "Window open", "type": "bool", "default": False},
        {"name": "day", "label": "Day", "type": "date", "default": ""},
        {"name": "mood", "label": "Mood", "type": "choice", "options": ["good", "bad"], "default": "good"}]


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  PASS {name}")
        return
    FAILED.append(name)
    print(f"  FAIL {name}" + (f"  <<< {detail}" if detail is not None else ""))


def refused(fn, *args, **kw) -> str | None:
    try:
        fn(*args, **kw)
    except (IntegrationError, SourceError) as exc:
        return str(exc)
    return None


class Broker:
    """Stands in for mqtt.Connection: remembers what is retained, as a broker does."""

    made: list["Broker"] = []

    def __init__(self, cfg, client_id, will_topic, topics, on_up, on_message) -> None:
        self.cfg, self.topics, self.on_up, self.on_message = cfg, topics, on_up, on_message
        self.up, self.error, self.stopped = False, None, False
        self.retained: dict[str, object] = {}
        self.log: list[tuple[str, object, bool]] = []
        Broker.made.append(self)

    def start(self) -> None:
        self.up = True
        self.on_up()

    def publish(self, topic, payload, retain=True) -> bool:
        if not self.up:
            return False
        self.log.append((topic, payload, retain))
        if retain and payload in ("", b""):
            self.retained.pop(topic, None)
        elif retain:
            self.retained[topic] = payload
        return True

    def stop(self) -> None:
        self.up, self.stopped = False, True

    def json(self, topic):
        return json.loads(self.retained[topic])


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class Bench:
    """An App without ports, with its integrations worked by hand instead of by threads."""

    def __init__(self, tmp: Path, name: str = "t.db", states=None) -> None:
        self.tmp = tmp
        self.store = store_mod.Store(tmp / name)
        self.app = App([PortSpec("hub", ""), PortSpec("tag", "")], [], store=self.store)
        self.app.start_inkservices(root=tmp / "apps", image_dir=tmp / "img")
        self.states = states or []
        self.asked = 0
        self.clock = Clock()
        self.home = Integrations(self.app, connect=Broker, check=lambda cfg: None, fetch=self.fetch,
                                 clock=self.clock)
        self.app.integrations = self.home

    def fetch(self, url, token):
        self.asked += 1
        if isinstance(self.states, Exception):
            raise self.states
        return self.states

    def tag(self, hex_id: str, board: int = 0x11, alias: str | None = None) -> None:
        addr = int(hex_id, 16)
        self.store.touch_tag(hex_id)
        with self.app.lock:
            self.app.tags[addr] = 1
            self.app.tag_seen[addr] = time.time()
            self.app.tag_meta[addr] = {"alias": alias, "notes": None, "row": None, "col": None,
                                       "board": board, "rssi": -61, "load": {"temp_c": 21}}

    def template(self, hexes, name="Room", layout=LAYOUT) -> dict:
        t = self.app.templates.save({"name": name, "display": EUROPA, "layout": layout, "variables": VARS})
        out = self.app.templates.apply(hexes, t["id"], {})
        assert all(r["ok"] for r in out.values()), out
        return t

    def connect(self, **extra) -> Broker:
        self.home.save_mqtt({"enabled": True, "host": "broker", "password": "hunter2", **extra})
        self.run()
        return Broker.made[-1]

    def run(self) -> None:
        """What the worker does in one round."""
        while self.home._inbox:
            self.home._handle(*self.home._inbox.popleft())
        self.home.sync()
        self.home.draw_due()

    def jobs(self, hex_id: str) -> list[dict]:
        return [j for j in self.app.queue if j["addr"] == int(hex_id, 16) and j["kind"] == "image"]

    def deliver(self, hex_id: str) -> None:
        """The queue sent the tag its picture."""
        with self.app.lock:
            job = self.jobs(hex_id)[-1]
            job["state"] = "done"
            self.app.tag_push[int(hex_id, 16)] = (Path(job["params"]["path"]).name, time.time(),
                                                  job["params"]["staged"][1])

    def value(self, hex_id: str, name: str):
        return self.store.tag_template(hex_id)["values"].get(name, {}).get("value")


def test_store(tmp: Path) -> None:
    print("the permanent id, and links in the database")
    path = tmp / "old.db"
    s = store_mod.Store(path)
    s.touch_tag("0101")
    s.close()
    db = sqlite3.connect(path)
    db.executescript("DROP TABLE links; ALTER TABLE tags DROP COLUMN uid; PRAGMA user_version=14;")
    db.close()
    s = store_mod.Store(path)
    s.touch_tag("0102")
    uid = {r["hex_id"]: r["uid"] for r in s.tags()}
    check("an older database gets an id for every tag", len(set(uid.values())) == 2 and all(uid.values()), uid)
    s.rename_tag("0101", "0A01")
    check("it follows the tag to its new hex id", {r["hex_id"]: r["uid"] for r in s.tags()}["0A01"] == uid["0101"])
    for hex_id in ("0A01", "0102"):
        s.set_tag_template(hex_id, "t1", {}, 1)
        s.put_link(hex_id, "temp", "t1", {"entity": "sensor.a"})
    s.rename_tag("0A01", "0A02")
    check("a link follows too", [x["hex_id"] for x in s.links()] == ["0102", "0A02"], s.links())
    s.set_tag_template("0A02", "t1", {"x": 1}, 2)
    check("and survives new values", len(s.links()) == 2)
    s.set_tag_template("0A02", "t2", {}, 1)
    s.bind_app("0102", "hello")
    check("another template or an app ends it", s.links() == [], s.links())
    s.close()


def test_pacer() -> None:
    print("pacer: how often a tag may be redrawn")
    clock = Clock()
    p = Pacer(900, clock)
    p.want("0101")
    check("the first change is drawn at once", p.take() == ["0101"] and p.take() == [])
    p.drawn("0101")
    clock.now += 60
    p.want("0101")
    check("the next one waits", p.take() == [])
    check("unless an older picture is still in the queue", p.take(lambda h: True) == ["0101"])
    p.want("0101")
    p.tapped("0101")
    check("or somebody just tapped the tag", p.take() == ["0101"])
    clock.now += 31
    p.want("0101")
    check("but not for long", p.take() == [])
    p.want("0101", urgent=True)
    p.want("0101")
    check("or it is urgent, also when a later change is not", p.take() == ["0101"])
    p.want("0101")
    clock.now += 900
    check("after the interval it is drawn", p.take() == ["0101"])


def test_discovery(tmp: Path) -> None:
    print("a tag as a device")
    b = Bench(tmp)
    b.tag("0101", alias="Kitchen")
    b.tag("0201", board=0x13)
    b.template(["0101"])
    mq = b.connect()
    uid = {r["hex_id"]: r["uid"] for r in b.store.tags()}
    config = f"homeassistant/device/shelfkit_{uid['0101']}/config"
    d = mq.json(config)
    c = d["components"]
    check("one message with everything", {"battery", "voltage", "rssi", "last_seen", "firmware", "screen",
          "online", "event", "refresh", "field_title", "field_temp", "field_open"} <= set(c), sorted(c))
    check("named after the tag", d["device"]["name"] == "Kitchen" and d["device"]["serial_number"] == "0101")
    check("every entity has its own permanent id",
          len({x["unique_id"] for x in c.values()}) == len(c) and all(uid["0101"] in x["unique_id"] for x in c.values()))
    check("fields by type", [c[f"field_{n}"]["p"] for n in ("title", "temp", "open", "day", "mood")]
          == ["text", "number", "switch", "date", "select"])
    check("Checking in works while the tag is away",
          c["online"]["availability"] == [{"topic": "shelfkit/status"}])
    other = mq.json(f"homeassistant/device/shelfkit_{uid['0201']}/config")["components"]
    check("no tap for a tag that cannot report one, no refresh without a screen owner",
          "event" not in other and "refresh" not in other, sorted(other))
    state = mq.json("shelfkit/tag/0101/state")
    check("the state", state["rssi"] == -61 and state["temperature"] == 21 and state["screen"] == "Room", state)
    check("the time of the last check-in has a time zone",
          datetime.fromisoformat(state["last_seen"]).tzinfo == timezone.utc, state)
    check("yes and no are ON and OFF", mq.json("shelfkit/tag/0101/values")["open"] == "OFF")
    check("online", mq.retained["shelfkit/tag/0101/availability"] == "online"
          and mq.retained["shelfkit/status"] == "online")
    check("no picture before the tag has it", "shelfkit/tag/0101/image" not in mq.retained)
    b.deliver("0101")
    b.run()
    check("then it is shared, as PNG", mq.retained.get("shelfkit/tag/0101/image", b"")[:4] == b"\x89PNG"
          and "image" in mq.json(config)["components"])

    n = len(mq.log)
    b.run()
    check("nothing new, nothing sent", len(mq.log) == n, mq.log[n:])
    with b.app.lock:
        b.app.tag_seen[0x101] = time.time() - 5000
    b.run()
    check("a silent tag goes offline", mq.retained["shelfkit/tag/0101/availability"] == "offline")

    b.app.set_tag("0101", alias="Pantry")
    b.app._rename_tag(0x101, 0x1AA)
    b.run()
    check("a new name and hex id: the same device", mq.json(config)["device"]["name"] == "Pantry"
          and "/01AA/" in mq.json(config)["components"]["battery"]["state_topic"])
    check("the old topics are gone", not [t for t in mq.retained if "/0101/" in t], list(mq.retained))

    b.app.templates.release("01AA")
    n = len(mq.log)
    b.run()
    sent = [json.loads(p) for t, p, _r in mq.log[n:] if t == config]
    check("an entity that is gone is first sent empty, as Home Assistant wants it",
          sent[0]["components"]["field_title"] == {"p": "text"} and "field_title" not in sent[-1]["components"], sent)
    check("and the picture is taken back", "shelfkit/tag/01AA/image" not in mq.retained)
    b.app.forget_tags(["01AA"])
    b.run()
    check("a forgotten tag leaves nothing behind", config not in mq.retained
          and not [t for t in mq.retained if "/01AA/" in t], list(mq.retained))

    b.home.save_mqtt({"prefix": "labels"})
    b.run()
    new = Broker.made[-1]
    check("a new prefix: old topics cleared, new ones filled", mq.stopped
          and ("shelfkit/tag/0201/state", "", True) in new.log and "labels/tag/0201/state" in new.retained)
    check("removing all tags", b.home.remove_devices() == 1 and not b.home.cfg["mqtt"]["enabled"]
          and not [t for t in new.retained if "/tag/" in t or "/device/" in t], list(new.retained))
    b.store.close()


def test_forgotten_while_away(tmp: Path) -> None:
    print("a tag forgotten while the broker was away")
    b = Bench(tmp)
    b.tag("0101")
    mq = b.connect()
    mq.up = False
    b.app.forget_tags(["0101"])
    b.run()
    mq.up = True
    mq.on_up()
    b.run()
    check("is cleaned up when it is back", list(mq.retained) == ["shelfkit/status"], list(mq.retained))
    b.store.close()


def test_set(tmp: Path) -> None:
    print("setting a tag from outside")
    b = Bench(tmp)
    b.tag("0101")
    b.tag("0102")
    t = b.template(["0101"])
    mq = b.connect()
    b.deliver("0101")

    def say(leaf: str, payload, retained: bool = False) -> None:
        raw = payload if isinstance(payload, bytes) else (
            payload if isinstance(payload, str) else json.dumps(payload)).encode()
        mq.on_message(f"shelfkit/tag/{leaf}", raw, retained)
        b.run()

    def complaints() -> list:
        return [r for r in b.app.events(0) if "smarthome" in r]

    say("0101/set/title", "Milk")
    check("one value as plain text", b.value("0101", "title") == "Milk" and len(b.jobs("0101")) == 2)
    b.deliver("0101")
    say("0101/set", {"temp": 21.5, "open": True})
    check("more at once: stored, but the picture waits", b.value("0101", "temp") == 21.5
          and b.value("0101", "open") is True and len(b.jobs("0101")) == 2)
    b.run()
    check("the smart home sees the new value already", mq.json("shelfkit/tag/0101/values")["temp"] == 21.5)
    say("0101/set/temp", "22")
    b.clock.now += 901
    b.run()
    check("then one picture with the newest values", len(b.jobs("0101")) == 3)
    b.deliver("0101")
    say("0101/set", {"title": "Now", "_urgent": True})
    check("urgent is drawn at once", len(b.jobs("0101")) == 4)
    b.deliver("0101")
    say("0101/set/open", "OFF")
    check("a switch's own word", b.value("0101", "open") is False)

    say("0101/set/title", "Old", retained=True)
    check("a retained command is ignored", b.value("0101", "title") == "Now")
    n = len(complaints())
    for leaf, payload in (("0101/set/nope", "x"), ("0101/set/temp", "warm"), ("0101/set", "not json"),
                          ("0101/set", "[1]"), ("0101/set/title", b"\xff\xfe"), ("0102/set/title", "x"),
                          ("0999/set/title", "x")):
        say(leaf, payload)
    check("what it cannot use is refused and logged, the same line once", len(complaints()) == n + 6
          and b.value("0101", "title") == "Now" and b.value("0101", "temp") == 22, complaints()[n:])

    jobs = len(b.jobs("0101"))
    b.clock.now += 100
    say("0101/refresh", "PRESS")
    say("0101/refresh", "PRESS")
    check("refresh sends the picture again, once", len(b.jobs("0101")) == jobs + 1)
    before = [j["kind"] for j in b.app.queue]
    for leaf in ("wipe", "id", "firmware", "forget", "set/title/x"):
        say(f"0101/{leaf}", "1")
    check("nothing else is listened to", [j["kind"] for j in b.app.queue] == before and 0x101 in b.app.tags)

    b.home.save_options({"hide_templates": [t["id"]]})
    say("0101/set/title", "Spy")
    comps = mq.json(next(k for k in mq.retained if "/device/" in k
                         and mq.json(k)["device"]["serial_number"] == "0101"))["components"]
    check("a template that is not shared can't be read or set", b.value("0101", "title") == "Now"
          and mq.json("shelfkit/tag/0101/values") == {} and "field_title" not in comps
          and mq.json("shelfkit/tag/0101/state")["screen"] == "Template"
          and "shelfkit/tag/0101/image" not in mq.retained)
    b.store.close()


def test_events(tmp: Path) -> None:
    print("taps and buttons")
    app_dir = tmp / "apps" / "pills"
    app_dir.mkdir(parents=True)
    (app_dir / "app.py").write_text(
        "from shelfkit.inkservices import InkApp\n"
        "app = InkApp('pills', 'Pills', layout='layout.xml')\n"
        "@app.button('Taken', id='took')\n"
        "def took(tag):\n    tag.data['n'] = tag.data.get('n', 0) + 1\n"
        "@app.data\n"
        "def data(tag):\n    return {'n': tag.data.get('n', 0)}\n", encoding="utf-8")
    (app_dir / "layout.xml").write_text("<screen><text>{{ data.n }}</text></screen>", encoding="utf-8")
    b = Bench(tmp)
    loaded = b.app.inkhost.loaded.get("pills")
    if not loaded or loaded.error:
        check("the test app loads", False, loaded and loaded.error)
        return
    b.tag("0101")
    mq = b.connect()
    bound = b.app.inkhost.bind("0101", "pills")
    check("the test app runs", bound["ok"], bound)
    b.deliver("0101")
    b.home.tapped("0101")
    b.home.pressed("0101", "took")
    b.run()
    events = [(p, r) for t, p, r in mq.log if t == "shelfkit/tag/0101/event"]
    check("a tap is an event, and not retained", events == [('{"event_type":"tap"}', False)], events)
    check("an app says nothing until it is shared", mq.json("shelfkit/tag/0101/state")["screen"] == "App"
          and "shelfkit/tag/0101/image" not in mq.retained)
    b.home.save_options({"share_apps": ["pills"]})
    b.home.pressed("0101", "took")
    b.run()
    events = [p for t, p, _r in mq.log if t == "shelfkit/tag/0101/event"]
    check("then its buttons, name and picture are there", json.loads(events[-1]) == {"event_type": "button", "button": "took"}
          and mq.json("shelfkit/tag/0101/state")["screen"] == "Pills"
          and "shelfkit/tag/0101/image" in mq.retained, (events, list(mq.retained)))
    b.store.close()


SDK_APP = """
from shelfkit.inkservices import InkApp
app = InkApp('jar', 'Jar', layout='layout.xml')
app.config_field('size', 'Size', type='number', default='30', min=1, max=90, step=1)
app.config_field('at', 'Time', type='time', default='20:00')
app.config_field('unit', 'Unit', type='choice', default='c', options=[('c', 'Celsius'), ('f', 'Fahrenheit')])
app.config_field('loud', 'Loud', type='toggle')
app.config_field('a/b', 'No topic', default='x')
app.event('taken', 'Pill taken')

@app.sensor('Pills left', unit='pills')
def left(tag):
    return int(tag.config['size']) - tag.data.get('n', 0)

@app.sensor('Empty', type='yesno')
def empty(tag):
    return left(tag) <= 0

@app.sensor('Broken', type='text')
def broken(tag):
    raise RuntimeError('oops')

@app.button('Take one', id='take')
def take(tag):
    tag.data['n'] = tag.data.get('n', 0) + 1
    tag.emit('taken', count=tag.data['n'])

@app.button('Wrong')
def wrong(tag):
    tag.emit('nope')

@app.text_input('Note')
def note(tag, text):
    tag.data['note'] = text

@app.data
def data(tag):
    return {'n': tag.data.get('n', 0), 'note': tag.data.get('note', ''), 'size': tag.config['size']}
"""


def test_apps(tmp: Path) -> None:
    print("what an app offers the smart home")
    folder = tmp / "apps" / "jar"
    folder.mkdir(parents=True)
    (folder / "app.py").write_text(SDK_APP, encoding="utf-8")
    (folder / "layout.xml").write_text("<screen><col><text>{{ data.n }}</text><text>{{ data.size }}</text>"
                                       "<text>{{ data.note }}</text></col></screen>", encoding="utf-8")
    b = Bench(tmp)
    host = b.app.inkhost
    check("the app loads", host.loaded["jar"].error is None, host.loaded["jar"].error)
    b.tag("0101")
    mq = b.connect()
    host.bind("0101", "jar")
    b.deliver("0101")
    b.run()
    config = next(k for k in mq.retained if "/device/" in k)

    def comps() -> dict:
        return mq.json(config)["components"]

    def say(leaf: str, payload: str) -> None:
        mq.on_message(f"shelfkit/tag/0101/{leaf}", payload.encode(), False)
        b.run()

    def events() -> list:
        return [json.loads(p) for t, p, _r in mq.log if t == "shelfkit/tag/0101/event/taken"]

    check("nothing before it is shared", not [k for k in comps() if "_jar_" in k]
          and "shelfkit/tag/0101/sensors" not in mq.retained)
    say("do/take", "PRESS")
    say("set/size", "10")
    host.run_action("0101", "take")
    b.run()
    check("nor can it be used, and its events stay here", host.settings_of("0101")["size"] == "30"
          and host.readings("0101")["pills_left"] == 29 and events() == [], host.readings("0101"))
    b.deliver("0101")

    b.home.save_options({"share_apps": ["jar"]})
    b.run()
    c = comps()
    kinds = {k.replace("_jar_", ":"): v["p"] for k, v in c.items() if "_jar_" in k}
    check("sensors, events, buttons and settings by kind", kinds == {
        "sensor:pills_left": "sensor", "sensor:empty": "binary_sensor", "sensor:broken": "sensor",
        "event:taken": "event", "do:take": "button", "do:wrong": "button", "do:note": "text",
        "set:size": "number", "set:at": "text", "set:unit": "select", "set:loud": "switch"}, kinds)
    check("a number with its limits, a choice by name", c["set_jar_size"]["max"] == 90
          and c["set_jar_unit"]["options"] == ["Celsius", "Fahrenheit"])
    check("the sensors; one that fails is unknown", mq.json("shelfkit/tag/0101/sensors")
          == {"pills_left": 29, "empty": "OFF", "broken": None}, mq.retained.get("shelfkit/tag/0101/sensors"))
    check("and its app log says why, once", sum("oops" in line for _, line in host.log("jar")) == 1)
    check("the settings", mq.json("shelfkit/tag/0101/values")
          == {"size": "30", "at": "20:00", "unit": "c", "loud": "OFF"}, mq.retained["shelfkit/tag/0101/values"])

    jobs = len(b.jobs("0101"))
    b.clock.now += 1000
    say("do/take", "PRESS")
    check("a button from outside works and is drawn", len(b.jobs("0101")) == jobs + 1
          and mq.json("shelfkit/tag/0101/sensors")["pills_left"] == 28)
    check("the event, not retained", events() == [{"count": 2, "event_type": "taken"}]
          and "shelfkit/tag/0101/event/taken" not in mq.retained, events())
    b.deliver("0101")
    for _ in range(5):
        say("do/take", "PRESS")
    check("pressing on and on gives no more pictures", len(b.jobs("0101")) == jobs + 1
          and mq.json("shelfkit/tag/0101/sensors")["pills_left"] == 23)
    host.run_action("0101", "take")
    check("a press on the phone page is not held back", len(b.jobs("0101")) == jobs + 2)
    b.deliver("0101")
    say("do/note", "Hello")
    b.clock.now += 1000
    b.run()
    check("a text", host.store_of("jar").state("0101")["note"] == "Hello" and len(b.jobs("0101")) == jobs + 3)

    say("set/size", "40")
    say("set/unit", "Fahrenheit")
    say("set/at", "07:30:00")
    say("set", '{"loud": true}')
    s = host.settings_of("0101")
    check("settings, one at a time", (s["size"], s["unit"], s["at"], s["loud"]) == ("40", "f", "07:30", True), s)
    for leaf, payload in (("set/size", "400"), ("set/size", "many"), ("set/nope", "1"), ("set", '{"size": [1]}'),
                          ("do/nope", "x"), ("do/wrong", "x")):
        n = len(b.app.events(0))
        say(leaf, payload)
        check(f"refused, with a reason: {leaf} {payload}", len(b.app.events(0)) > n)
    check("and nothing changed", host.settings_of("0101") == s)

    host.unbind("0101")
    b.home.changed()
    n = len(mq.log)
    b.run()
    sent = [json.loads(p) for t, p, _r in mq.log[n:] if t == config]
    check("without the app its entities go", sent[0]["components"]["do_jar_take"] == {"p": "button"}
          and not [k for k in comps() if "_jar_" in k] and "shelfkit/tag/0101/sensors" not in mq.retained)
    b.store.close()


def entity(eid: str, state, **attributes) -> dict:
    return {"entity_id": eid, "state": state, "attributes": attributes}


def test_values() -> None:
    print("Home Assistant's values in a field")
    var = {v["name"]: {"options": [], **v} for v in VARS}
    temp = entity("sensor.t", "21.4267", unit_of_measurement="°C", friendly_name="Kitchen temp")
    check("a number, rounded", value_for(temp, {"round": 1}, var["temp"]) == 21.4)
    check("as text with its unit", value_for(temp, {"round": 1, "unit": True}, var["title"]) == "21.4 °C")
    check("text as it is", value_for(entity("a.b", "Playing"), {}, var["title"]) == "Playing")
    check("an attribute", value_for(entity("climate.x", "heat", current_temperature=19.5),
                                    {"attribute": "current_temperature"}, var["temp"]) == 19.5)
    check("on, open and home are yes", all(value_for(entity("a.b", s), {}, var["open"]) is True
                                            for s in ("on", "open", "home")))
    check("off and closed are no", all(value_for(entity("a.b", s), {}, var["open"]) is False
                                       for s in ("off", "closed")))
    check("a date", value_for(entity("a.b", "2026-12-31"), {}, var["day"]) == "2026-12-31")
    check("a moment becomes a day", len(value_for(entity("a.b", "2026-12-31T12:00:00+00:00"), {}, var["day"])) == 10)
    for state in ("unavailable", "unknown"):
        check(f"{state} gives nothing", refused(value_for, entity("a.b", state), {}, var["title"]) is not None)
    check("a word is no number", refused(value_for, entity("a.b", "warm"), {}, var["temp"]) is not None)
    check("nor is nan", refused(value_for, entity("a.b", "nan"), {}, var["temp"]) is not None)
    check("an entity that is gone", refused(value_for, None, {}, var["temp"]) is not None)


def test_links(tmp: Path) -> None:
    print("a field that follows Home Assistant")
    b = Bench(tmp, states=[entity("sensor.kitchen", "21.44", friendly_name="Kitchen temp", unit_of_measurement="°C"),
                           entity("binary_sensor.window", "off", friendly_name="Kitchen window")])
    b.tag("0101")
    b.tag("0102")
    t = b.template(["0101", "0102"])
    check("not before it is set up", "not set up" in (refused(b.home.entities, "x") or ""))
    b.home.save_ha({"url": "homeassistant.local:8123/", "token": " abc "})
    check("the address is tidied", b.home.cfg["ha"] == {"url": "http://homeassistant.local:8123", "token": "abc"})
    found = b.home.entities("temp kit")
    check("search by words", [f["entity"] for f in found] == ["sensor.kitchen"], found)
    body = {"template": t["id"], "name": "temp", "entity": "sensor.kitchen", "round": 1}
    check("a look before linking", b.home.look(body)["value"] == 21.4)
    b.home.add_link(["0101", "0102"], body)
    for h in ("0101", "0102"):
        b.deliver(h)
    b.home.follow_links()
    b.run()
    check("both tags get the value and a picture", b.value("0101", "temp") == 21.4 == b.value("0102", "temp")
          and len(b.jobs("0101")) == 2)
    b.deliver("0101")
    b.states = [entity("sensor.kitchen", "21.41", friendly_name="Kitchen temp")]
    b.home.follow_links()
    b.clock.now += 1000
    b.run()
    check("rounded the same: no new picture", len(b.jobs("0101")) == 2)
    mq = b.connect()
    comps = [mq.json(k) for k in mq.retained if "/device/" in k][0]["components"]
    check("it can be seen but not set", comps["link_temp"]["p"] == "sensor"
          and "command_topic" not in comps["link_temp"] and "field_temp" not in comps)
    check("a set from outside is refused", "unlink" in (refused(b.home.set_values, "0101", {"temp": 3}, "MQTT") or ""))

    b.states = SourceError("can't reach Home Assistant: timed out")
    b.home.follow_links()
    view = b.home.links_view()["0101"]["temp"]
    check("without Home Assistant the value stays, and the page says so",
          b.value("0101", "temp") == 21.4 and "reach" in view["error"], view)
    n = len(b.app.events(0))
    b.home.link_state[("0101", "temp")]["since"] -= 4000
    b.home.follow_links()
    b.home.follow_links()
    news = [r for r in b.app.events(0)[n:] if "not updating" in str(r)]
    check("after an hour it is in the log, once", len(news) == 1, news)

    b.home.remove_link(["0101"], "temp")
    check("unlinked: the value stays and can be set", "0101" not in b.home.links_view()
          and b.home.set_values("0101", {"temp": 3}, "MQTT") is True)
    check("a wrong entity is refused", refused(b.home.add_link, ["0101"], {**body, "entity": "http://x"}) is not None)
    b.store.close()


def test_restart(tmp: Path) -> None:
    print("after a restart")
    b = Bench(tmp)
    for h in ("0101", "0102", "0103"):
        b.tag(h)
    b.template(["0101", "0102", "0103"])
    for h in ("0101", "0102", "0103"):
        b.deliver(h)
    b.app.templates.store_values("0101", {"title": "New"}, "MQTT")      # stored, never drawn
    b.app.templates.store_values("0103", {"title": "New"}, "MQTT")
    with b.app.lock:
        b.app.tag_push[0x103] = ("holiday.png", time.time(), "x")       # the owner sent a photo since
    b.home._catch_up()
    check("a tag that is behind is redrawn", len(b.jobs("0101")) == 2)
    check("one that is not, is left alone", len(b.jobs("0102")) == 1)
    check("so is a picture the owner put there", len(b.jobs("0103")) == 1)
    b.store.close()


def test_secrets(tmp: Path) -> None:
    print("passwords and tokens")
    b = Bench(tmp)
    b.home.save_mqtt({"enabled": True, "host": "broker", "username": "me", "password": "hunter2"})
    b.home.save_ha({"url": "http://ha:8123", "token": "s3cret"})
    text = json.dumps(b.home.view())
    check("never shown again", "hunter2" not in text and "s3cret" not in text)
    b.home.save_mqtt({"username": "you"})
    check("kept when something else changes", b.home.cfg["mqtt"]["password"] == "hunter2")
    check("not sent to another broker", "again" in (refused(b.home.test_mqtt, {"host": "evil"}) or ""))
    check("nor to another Home Assistant", "again" in (refused(b.home.test_ha, {"url": "http://evil"}) or ""))
    for bad in ({"port": "x"}, {"host": "a b"}, {"prefix": "a/#"}, {"prefix": "+"}):
        check(f"refused: {bad}", refused(b.home.mqtt_config, {"password": "x", **bad}) is not None)
    check("an address with a login in it is refused", refused(b.home.ha_config, {"url": "http://a:b@c", "token": "x"}) is not None)
    b.store.close()


def test_http(tmp: Path) -> None:
    print("over HTTP, with threads and a stand-in Home Assistant")
    seen: list[str | None] = []

    class Ha(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            seen.append(self.headers.get("Authorization"))
            if self.path == "/moved/api/states":
                self.send_response(302)
                self.send_header("Location", "/api/states")
                self.end_headers()
                return
            ok = self.headers.get("Authorization") == "Bearer good"
            raw = json.dumps([entity("sensor.kitchen", "18", friendly_name="Kitchen temp")] if ok else {}).encode()
            self.send_response(200 if ok else 401)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    ha = HTTPServer(("127.0.0.1", 0), Ha)
    threading.Thread(target=ha.serve_forever, daemon=True).start()
    ha_url = f"http://127.0.0.1:{ha.server_port}"
    b = Bench(tmp)
    b.tag("0101")
    t = b.template(["0101"])
    b.app.integrations = None
    home = b.app.start_integrations(connect=Broker, check=lambda cfg: "Not authorized")
    server = webapp.make_server(b.app, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path: str, body=None):
        request = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def until(fn, seconds: float = 8.0) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if fn():
                return True
            time.sleep(0.05)
        return False

    status, view = call("/api/integrations")
    check("off until set up", status == 200 and view["mqtt"]["status"] == "off" and not view["ha"]["ready"], view)
    check("a failing test says why", call("/api/integrations/mqtt/test", {"host": "x"})[1]
          == {"ok": False, "text": "Not authorized"})
    check("a wrong token", "token" in call("/api/integrations/ha/test", {"url": ha_url, "token": "bad"})[1]["error"])
    check("a right one", call("/api/integrations/ha/test", {"url": ha_url, "token": "good"})[1]["ok"])
    seen.clear()
    check("the token does not follow a redirect", refused(homeassistant.fetch_states, ha_url + "/moved", "good")
          is not None and len(seen) == 1, seen)
    call("/api/integrations/ha", {"url": ha_url, "token": "good"})
    call("/api/integrations/mqtt", {"enabled": True, "host": "broker"})
    mq = Broker.made[-1]
    check("the worker publishes by itself", until(lambda: "shelfkit/tag/0101/state" in mq.retained))
    check("search", call("/api/integrations/entities?q=kitchen")[1]["entities"][0]["title"] == "Kitchen temp")
    link = {"tags": ["0101"], "name": "temp", "entity": "sensor.kitchen"}
    check("look", call("/api/integrations/look", {**link, "template": t["id"]})[1]["value"] == 18)
    check("link", call("/api/integrations/link", link)[0] == 200)
    check("the value arrives by itself", until(lambda: b.value("0101", "temp") == 18))
    check("the popout knows the link", call("/api/templates")[1]["links"]["0101"]["temp"]["entity"] == "sensor.kitchen")
    check("unlink", call("/api/integrations/unlink", link)[1]["links"] == {})
    check("nonsense is refused", call("/api/integrations/nope", {})[0] == 404
          and call("/api/integrations/link", {"tags": ["0101"], "name": "temp"})[0] == 400)
    check("the page's script is served", urllib.request.urlopen(base + "/integrations.js").status == 200)
    t0 = time.time()
    for _ in range(500):
        b.app._event("sync", "0101")
    check("a busy log never waits for the broker", time.time() - t0 < 5)
    home.close()
    check("closing ends the connection", mq.stopped)
    server.shutdown()
    ha.shutdown()
    b.store.close()


def main() -> int:
    tests = [test_store, test_discovery, test_forgotten_while_away, test_set, test_events, test_apps, test_links,
             test_restart, test_secrets, test_http]
    test_pacer()
    test_values()
    for test in tests:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            test(Path(tmp))
    print("\nall passed" if not FAILED else f"\n{len(FAILED)} FAILED: {FAILED}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

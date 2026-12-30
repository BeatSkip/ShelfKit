#!/usr/bin/env python3
"""Tests for InkServices (the mini-app platform), chunk by chunk.

    python ShelfKit-Server/tests/inkservices_test.py

The tests run in a few processes at the same time; names behind it (plant_app panels) run only those.
No pytest, no hardware, same style as smoke.py. Exit code 0 = everything passed.
"""

from __future__ import annotations

import math
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from shelfkit import store as store_mod  # noqa: E402
from shelfkit.inkservices import appstore  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  PASS {name}")
        return
    FAILED.append(name)
    print(f"  FAIL {name}" + (f"  <<< {detail}" if detail is not None else ""))


def test_store(tmp: Path) -> None:
    print("store (bindings)")
    s = store_mod.Store(tmp / "a.db")
    s.bind_app("0101", "hello")
    check("binding stored", (s.app_binding("0101") or {}).get("app_id") == "hello")
    s.set_app_pushed("0101", "abc", 1.0)
    check("push recorded", s.app_binding("0101")["last_hash"] == "abc")
    s.bind_app("0101", "other")
    check("rebind replaces app", s.app_binding("0101")["app_id"] == "other")
    check("rebind clears last_hash", s.app_binding("0101")["last_hash"] is None)
    check("bindings listed", [b["hex_id"] for b in s.app_bindings()] == ["0101"])

    s.rename_tag("0101", "0102")
    check("rename moves binding",
          s.app_binding("0102") is not None and s.app_binding("0101") is None)
    s.forget_tags(["0102"])
    check("forget drops binding", s.app_binding("0102") is None)

    s.bind_app("0201", "hello")
    s.unbind_app("0201")
    check("unbind", s.app_binding("0201") is None)
    s.close()

    # a version-4 database opens as version 5 with the new tables
    old = tmp / "v4.db"
    s = store_mod.Store(old)
    s.close()
    db = sqlite3.connect(str(old))
    db.execute("DROP TABLE IF EXISTS app_bindings")
    db.execute("PRAGMA user_version=4")
    db.commit()
    db.close()
    s = store_mod.Store(old)
    version = s._db.execute("PRAGMA user_version").fetchone()[0]
    check("migrates to the current schema", version == store_mod.SCHEMA_VERSION, version)
    s.bind_app("0301", "hello")
    check("migrated db takes bindings", s.app_binding("0301") is not None)
    s.close()


def test_appstore(tmp: Path) -> None:
    print("app store (one database per app)")
    path = appstore.app_db_path(tmp / "inkapps" / "pill")
    check("db sits in the app's data folder", path == tmp / "inkapps" / "pill" / "data" / "app.db")
    a = appstore.AppStore(path, "pill")
    a.set_config("0101", {"start": "2026-11-01"})
    a.set_state("0101", {"taken": [1, 2]})
    a.set_state("", {"shared": 1})
    check("per-tag config", a.config("0101") == {"start": "2026-11-01"})
    check("per-tag state", a.state("0101") == {"taken": [1, 2]})
    check("app-wide state", a.state("") == {"shared": 1})
    check("missing is {}", a.config("0999") == {} and a.state("0999") == {})
    check("tags with data", a.tags() == ["0101"])

    a.sql.execute("CREATE TABLE IF NOT EXISTS doses (hex_id TEXT, at REAL)")
    a.sql.execute("INSERT INTO doses VALUES ('0101', 1.5)")
    a.sql.commit()

    a.rename_tag("0101", "0102")
    check("rename moves config and state",
          a.config("0102") == {"start": "2026-11-01"} and a.state("0102") == {"taken": [1, 2]}
          and a.config("0101") == {})
    a.set_state("0103", {"x": 1})
    a.forget_tag("0103")
    check("forget drops the tag", a.state("0103") == {})
    a.forget_tag("")
    check("forget never drops shared data", a.state("") == {"shared": 1})
    a.close()

    # the folder is the app: a copy elsewhere opens with everything in it
    import shutil
    copy = tmp / "other-server" / "inkapps" / "pill"
    shutil.copytree(tmp / "inkapps" / "pill", copy)
    b = appstore.AppStore(appstore.app_db_path(copy), "pill")
    check("copied app keeps its data", b.state("0102") == {"taken": [1, 2]})
    check("copied app keeps its own tables",
          b.sql.execute("SELECT COUNT(*) FROM doses").fetchone()[0] == 1)
    b.close()

    # apps cannot open each other's database
    try:
        appstore.AppStore(path, "weather").close()
        check("another app's db refused", False)
    except appstore.AppStoreError:
        check("another app's db refused", True)


def test_displays(tmp: Path) -> None:
    print("display presets")
    from shelfkit import displays
    p = displays.preset(displays.DEFAULT_PRESET)
    check("default preset is the Vusion 2.6 BWR", p.id == "vusion-2.6-bwr")
    check("its size", (p.width, p.height) == (152, 296))
    check("its colours", p.colors == {"black": (0, 0, 0), "white": (255, 255, 255),
                                      "red": (255, 0, 0)})
    check("unknown preset falls back to the default",
          displays.preset("no-such-panel").id == displays.DEFAULT_PRESET)
    check("presets listed", [x["id"] for x in displays.presets()]
          == ["vusion-2.6-bwr", "vusion-2.2-bwr", "vusion-7.4-bwry", "g1-4.4-bwr"])


def test_sdk(tmp: Path) -> None:
    print("sdk")
    from shelfkit import displays
    from shelfkit.inkservices import BLACK, RED, Canvas, InkApp, TagContext

    a = InkApp("t1", title="T")

    @a.button("Press me")
    def _p(tag):
        pass

    check("button slug id", (a.action("press-me") or {}) and a.action("press-me").kind == "button")
    try:
        @a.button("Press me")
        def _p2(tag):
            pass
        check("duplicate action rejected", False)
    except ValueError:
        check("duplicate action rejected", True)

    @a.text_input("Message", placeholder="Say something")
    def _m(tag, text):
        pass

    check("text input", a.action("message").kind == "text"
          and a.action("message").placeholder == "Say something")
    a.config_field("greeting", label="Greeting", default="Hello")
    check("config field", a.config_fields[0].key == "greeting"
          and a.config_defaults() == {"greeting": "Hello"})

    @a.render
    def _r(tag, canvas):
        pass

    @a.on_open
    def _o(tag):
        pass

    check("render and on_open registered", a.render_fn is _r and a.on_open_fn is _o)

    c = Canvas()
    check("canvas defaults to the default preset", c.image.size == (152, 296)
          and c.display.id == displays.DEFAULT_PRESET)
    check("canvas exposes its size", (c.width, c.height) == (152, 296))
    y = c.text((4, 4), "x" * 200, size=14, max_width=60)
    beyond = c.image.crop((4 + 60 + 2, 0, c.width, 40)).getcolors()
    check("long text is cut at max_width", beyond is not None and len(beyond) == 1
          and beyond[0][1] == (255, 255, 255), beyond)
    check("text returns next y", y > 4)
    y2 = c.wrap((4, y), "word " * 60, size=12, max_lines=3)
    check("wrap stops at max_lines", y < y2 < y + 3 * 20)
    c.rect((0, 100, 20, 120), fill=RED)
    c.line([(0, 130), (151, 130)], color=BLACK)
    colours = {col for _, col in c.image.getcolors(1 << 16)}
    check("only panel colours", colours <= {(0, 0, 0), (255, 0, 0), (255, 255, 255)}, colours)

    # a canvas follows whatever preset it is given
    wide = displays.DisplayPreset("test-wide", "Test 400x300 BW", 400, 300,
                                  {"black": (0, 0, 0), "white": (255, 255, 255)})
    w = Canvas(wide)
    check("canvas takes the preset's size", w.image.size == (400, 300))
    try:
        w.rect((0, 0, 10, 10), fill=RED)
        w.rect((20, 0, 30, 10), fill="red/white")
        check("a colour the panel lacks is drawn in its stand-in, or in the other one asked for",
              w.image.getpixel((5, 5)) == (0, 0, 0) and w.image.getpixel((25, 5)) == (255, 255, 255))
        w.rect((0, 0, 10, 10), fill="green")
        check("colour the panel lacks is refused", False)
    except ValueError:
        check("colour the panel lacks is refused", True)

    t = TagContext(hex_id="0101", alias="A1", notes=None, config={}, data={}, shared={},
                   db=None, battery=3.0, display=displays.preset(displays.DEFAULT_PRESET))
    t.log("hello")
    check("tag context logs", t.logs and t.logs[-1][1] == "hello")
    check("tag context has a time", t.now is not None)

    @a.every(minutes=30)
    def tick(tag):
        pass

    check("timer registered", a.timers[0].id == "tick" and a.timers[0].minutes == 30
          and a.describe()["timers"] == [{"id": "tick", "minutes": 30.0}])
    try:
        a.every(minutes=0.1)
        check("timer faster than a minute refused", False)
    except ValueError:
        check("timer faster than a minute refused", True)
    seen = []
    t.fetch = lambda url, params, timeout: seen.append((url, params)) or {"ok": 1}
    check("fetch_json goes through the host's fetcher",
          t.fetch_json("https://x.test/a", {"q": 1}) == {"ok": 1}
          and seen == [("https://x.test/a", {"q": 1})])
    from shelfkit.inkservices.sdk import http_json
    try:
        http_json("file:///etc/passwd")
        check("fetch_json refuses non-http URLs", False)
    except ValueError:
        check("fetch_json refuses non-http URLs", True)


def write_app(root: Path, app_id: str, source: str) -> None:
    folder = root / app_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "app.py").write_text(source, encoding="utf-8")


def test_loader(tmp: Path) -> None:
    print("loader")
    from shelfkit.inkservices import loader
    root = tmp / "loader-apps"
    write_app(root, "good", "from shelfkit.inkservices import InkApp\napp = InkApp('good')\n")
    write_app(root, "broken", "def (\n")
    write_app(root, "noapp", "x = 1\n")
    write_app(root, "wrongid", "from shelfkit.inkservices import InkApp\napp = InkApp('other')\n")
    write_app(root, "raises", "raise RuntimeError('at import')\n")
    write_app(root, "_skipped", "raise SystemExit\n")
    (root / "notanapp").mkdir()

    apps = loader.load_apps(root)
    check("good app loads", apps["good"].app is not None and apps["good"].error is None)
    check("syntax error reported",
          apps["broken"].app is None and "SyntaxError" in (apps["broken"].error or ""),
          apps["broken"].error)
    check("missing app object reported",
          apps["noapp"].app is None and "app" in (apps["noapp"].error or ""))
    check("id must match the folder", apps["wrongid"].app is None
          and "other" in (apps["wrongid"].error or ""))
    check("import exception reported", "at import" in (apps["raises"].error or ""))
    check("_ folders and folders without app.py skipped",
          "_skipped" not in apps and "notanapp" not in apps)

    # a reload picks up an edited file
    write_app(root, "good", "from shelfkit.inkservices import InkApp\n"
                            "app = InkApp('good', title='Edited')\n")
    check("reload sees edits", loader.load_apps(root)["good"].app.title == "Edited")

    bundled = loader.load_apps()
    check("bundled hello loads", "hello" in bundled and bundled["hello"].error is None,
          bundled.get("hello") and bundled["hello"].error)


HOST_APPS = {
    "ctr": """
from shelfkit.inkservices import InkApp, RED
app = InkApp("ctr", title="Counter")
app.config_field("label", default="N")

@app.render
def draw(tag, canvas):
    canvas.text((4, 4), tag.config["label"], size=14)
    canvas.text((4, 30), str(tag.data.get("n", 0)), size=40, color=RED)

@app.button("Add")
def add(tag):
    tag.data["n"] = tag.data.get("n", 0) + 1
    tag.shared["total"] = tag.shared.get("total", 0) + 1

@app.text_input("Label")
def label(tag, text):
    tag.data["label"] = text

@app.button("Half")
def half(tag):
    tag.data["n"] = 99
    raise ValueError("half done")

@app.on_open
def opened(tag):
    tag.data["opened"] = tag.data.get("opened", 0) + 1

@app.on_tap
def tapped(tag):
    tag.data["tapped"] = tag.data.get("tapped", 0) + 1
""",
    "bad": """
from shelfkit.inkservices import InkApp
app = InkApp("bad")

@app.render
def draw(tag, canvas):
    raise RuntimeError("boom")
""",
    "same": """
from shelfkit.inkservices import InkApp
app = InkApp("same")

@app.render
def draw(tag, canvas):
    canvas.rect((10, 10, 40, 40), fill="black")
""",
}


def test_host(tmp: Path) -> None:
    print("host")
    from shelfkit.inkservices.host import AppHost
    root = tmp / "host-apps"
    for app_id, source in HOST_APPS.items():
        write_app(root, app_id, source)
    s = store_mod.Store(tmp / "host.db")
    calls = []

    def enqueue(kind, addr, label, **params):
        calls.append((kind, addr, label, params))
        return {"ok": True, "queued": len(calls)}

    def info(hex_id):
        return {"alias": "A1", "notes": None, "battery": 3.0, "display": None}

    h = AppHost(s, enqueue=enqueue, tag_info=info, root=root, image_dir=tmp / "img")
    listed = {a["id"]: a for a in h.apps()}
    check("apps listed with controls", [c["id"] for c in listed["ctr"]["controls"]]
          == ["add", "label", "half"])

    r = h.bind("0101", "ctr", {"label": "Count"})
    check("bind pushes once", r.get("ok") and len(calls) == 1, r)
    check("push is an app image", calls[-1][0] == "image" and calls[-1][1] == 0x0101
          and calls[-1][3]["source"] == "app" and calls[-1][3]["dither"] == "threshold"
          and calls[-1][3]["fit"] == "stretch")
    check("bind stores config in the app's own db",
          h.store_of("ctr").config("0101") == {"label": "Count"})
    check("binding in the main store", s.app_binding("0101")["app_id"] == "ctr")

    r = h.refresh("0101")
    check("identical render is not pushed", r.get("skipped") == "identical" and len(calls) == 1, r)
    r = h.refresh("0101", force=True)
    check("forced refresh pushes", r.get("pushed") and len(calls) == 2, r)

    r = h.run_action("0101", "add")
    check("action changes the screen and pushes", r.get("ok") and r.get("pushed")
          and len(calls) == 3, r)
    check("action state persisted", h.store_of("ctr").state("0101").get("n") == 1)
    check("shared state persisted", h.store_of("ctr").state("") == {"total": 1})
    r = h.run_action("0101", "label", "hi")
    check("text action gets its value", h.store_of("ctr").state("0101").get("label") == "hi", r)
    check("unknown action refused", h.run_action("0101", "nope").get("ok") is False)
    check("actions are logged with what they did",
          any("action 'add': screen queued" in line for _, line in h.log("ctr")), h.log("ctr"))

    r = h.run_action("0101", "half")
    check("callback error reported", r.get("ok") is False and "half done" in r.get("error", ""), r)
    check("state saved even when the callback raised",
          h.store_of("ctr").state("0101").get("n") == 99)

    r = h.opened("0101")
    check("on_open runs", h.store_of("ctr").state("0101").get("opened") == 1, r)
    r = h.tapped("0101")
    check("on_tap runs for the tag's own app", h.store_of("ctr").state("0101").get("tapped") == 1
          and h.store_of("ctr").state("0101").get("opened") == 1, r)
    check("a tap on an unbound tag reaches no app", h.tapped("0999").get("skipped") == "no app")
    r = h.simulate_tap("0101")
    st0 = h.store_of("ctr").state("0101")
    check("Simulate NFC tap runs on_tap and on_open", r.get("ok")
          and st0.get("tapped") == 2 and st0.get("opened") == 2, (r, st0))

    # the screen's orientation, per app, from the Apps page
    from PIL import Image as _Img
    import io as _io
    size = lambda: _Img.open(_io.BytesIO(h.preview_png("ctr", "0101"))).size  # noqa: E731
    check("an app is portrait unless it says otherwise", size() == (152, 296), size())
    r = h.set_orientation("ctr", "landscape")
    ctr = {a["id"]: a for a in h.apps()}["ctr"]
    check("landscape draws 296 x 152 and redraws its tags", r.get("ok") and size() == (296, 152)
          and ctr["screen_orientation"] == "landscape" and ctr["orientation_set"] == "landscape", r)
    upright = _Img.open(_io.BytesIO(h.preview_png("ctr", "0101"))).convert("RGB")
    h.set_orientation("ctr", "landscape-flipped")
    sent = _Img.open(h.image_dir / "0101.png").convert("RGB")
    check("upside down: drawn upright, sent turned over",
          size() == (296, 152) and sent.tobytes() == upright.rotate(180).tobytes())
    real_info = h.tag_info
    h.tag_info = lambda hex_id: {**(real_info(hex_id) or {}), "display": "vusion-7.4-bwry"}
    for way, turn in (("portrait", -90), ("portrait-flipped", 90), ("landscape", 0)):
        h.set_orientation("ctr", way)
        drawn = _Img.open(_io.BytesIO(h.preview_png("ctr", "0101"))).convert("RGB")
        sent = _Img.open(h.image_dir / "0101.png").convert("RGB")
        check(f'{way} on the 7.4": sent as drawn, not stretched', sent.size == (800, 480)
              and sent.tobytes() == drawn.rotate(turn, expand=True).tobytes(), (drawn.size, sent.size))
    h.tag_info = real_info
    check("an unknown orientation is refused", not h.set_orientation("ctr", "diagonal").get("ok"))
    r = h.set_orientation("ctr", "")
    check("back to what the app says", r.get("orientation") == "portrait" and size() == (152, 296)
          and {a["id"]: a for a in h.apps()}["ctr"]["orientation_set"] is None, r)

    before = len(calls)
    h.bind("0102", "bad")
    r = h.refresh("0102", force=True)
    check("render error is contained", r.get("ok") is False and len(calls) == before, r)
    check("error in the app log", any("boom" in line for _, line in h.log("bad")))
    check("other tag still works", h.run_action("0101", "add").get("ok"))
    r = h.tapped("0102")
    check("a tap goes only to the app on that tag", r.get("skipped") == "no on_tap"
          and h.store_of("ctr").state("0101").get("tapped") == 2, r)

    check("unbound tag", h.refresh("0999").get("ok") is False)
    check("bind unknown app", h.bind("0103", "missing").get("ok") is False)

    png = h.render_png("0101")
    check("render_png gives a PNG", png[:8] == b"\x89PNG\r\n\x1a\n")
    preview = h.preview_png("ctr", "0101")
    check("preview of an app on a tag", preview[:8] == b"\x89PNG\r\n\x1a\n")

    own = h.store_of("ctr").sql
    own.execute("CREATE TABLE IF NOT EXISTS history (at REAL, what TEXT)")
    own.executemany("INSERT INTO history VALUES (?, ?)", [(1, "a"), (2, "b")])
    own.commit()
    d = h.app_data("ctr")
    tags = {t["hex_id"]: t for t in d.get("tags", [])}
    check("app data: each tag's settings and data", d.get("ok") and "0101" in tags
          and tags["0101"]["config"].get("label") == "Count"
          and tags["0101"]["state"].get("opened") == 2 and tags["0101"]["bound"], d)
    check("app data: shared document", d.get("shared", {}).get("total", 0) >= 1, d.get("shared"))
    check("app data: the app's own tables with row counts",
          d.get("tables") == [{"name": "history", "rows": 2}], d.get("tables"))
    check("app data: where the file is", d.get("size", 0) > 0 and d["path"].endswith("app.db"), d)
    r = h.app_data("same")
    check("looking at an app that stored nothing creates no database",
          r.get("ok") and r["tags"] == [] and r["size"] == 0
          and not (root / "same" / "data").exists(), r)
    h.forget_tags(["0999"])
    h.rename_tag("0998", "0997")
    h.preview_png("same", "0101")
    check("forgetting, renaming or previewing creates no database in other apps",
          not (root / "same" / "data").exists())
    r = h.app_data("missing")
    check("app data of an unknown app", r.get("ok") is False
          and not (root / "missing").exists(), r)

    h.bind("0104", "same")
    before_rename = h.store_of("ctr").state("0101")
    h.rename_tag("0101", "0105")
    check("rename moves app data", before_rename.get("n") and
          h.store_of("ctr").state("0105") == before_rename
          and h.store_of("ctr").state("0101") == {})
    h.forget_tags(["0105"])
    check("forget drops app data", h.store_of("ctr").state("0105") == {}
          and h.store_of("ctr").state("") != {})

    h.unbind("0104")
    check("unbind", s.app_binding("0104") is None)
    h.close()
    s.close()


TIMER_APP = """
from shelfkit.inkservices import InkApp
app = InkApp("tick", title="Tick")

@app.render
def draw(tag, canvas):
    canvas.text((4, 4), str(tag.data.get("shown", 0)), size=40)

@app.every(minutes=10)
def count(tag):
    tag.data["ticks"] = tag.data.get("ticks", 0) + 1
    if tag.config.get("change") == "yes":
        tag.data["shown"] = tag.data["ticks"]

@app.every(minutes=60)
def fetch(tag):
    tag.data["got"] = tag.fetch_json("https://x.test/w", {"tag": tag.hex_id})
"""

BAD_TIMER_APP = """
from shelfkit.inkservices import InkApp
app = InkApp("badtick")

@app.render
def draw(tag, canvas):
    pass

@app.every(minutes=5)
def boom(tag):
    tag.data["tries"] = tag.data.get("tries", 0) + 1
    raise RuntimeError("network down")
"""


def test_timers(tmp: Path) -> None:
    print("timers (@app.every)")
    from datetime import datetime

    from shelfkit.inkservices.host import AppHost
    root = tmp / "timer-apps"
    write_app(root, "tick", TIMER_APP)
    write_app(root, "badtick", BAD_TIMER_APP)
    s = store_mod.Store(tmp / "timers.db")
    calls, fetched = [], []
    clock = [datetime(2026, 11, 12, 8, 0)]
    h = AppHost(s, enqueue=lambda *a, **k: calls.append(a) or {"ok": True},
                tag_info=lambda hx: {}, root=root, image_dir=tmp / "timer-img",
                fetch=lambda url, params, timeout: fetched.append(params) or {"t": 1},
                clock=lambda: clock[0])
    st = h.store_of("tick")
    check("timers listed", [t["id"] for t in h.apps()[[a["id"] for a in h.apps()].index("tick")]
                            ["timers"]] == ["count", "fetch"])

    r = h.bind("0101", "tick")
    check("timers run once when the app is put on a tag",
          r.get("ok") and st.state("0101").get("ticks") == 1
          and st.state("0101").get("got") == {"t": 1} and fetched == [{"tag": "0101"}], r)
    check("...and the tag gets one push", len(calls) == 1, calls)

    t0 = 1000.0
    check("first scheduler pass only learns the timers", h.run_due(t0) == 0)
    check("nothing due before its time", h.run_due(t0 + 9 * 60) == 0
          and st.state("0101").get("ticks") == 1)
    n = h.run_due(t0 + 10 * 60)
    check("a timer runs when due", n == 1 and st.state("0101").get("ticks") == 2, n)
    check("an unchanged screen is not pushed", len(calls) == 1, calls)
    check("an unchanged timer run is not logged",
          not any("count" in line for _, line in h.log("tick")), h.log("tick"))

    h.set_config("0101", {"change": "yes"})
    pushes = len(calls)
    h.run_due(t0 + 20 * 60)
    check("a timer that changes the screen pushes it", len(calls) == pushes + 1
          and any("timer count: screen queued" in line for _, line in h.log("tick")),
          h.log("tick"))
    h.run_due(t0 + 60 * 60)
    check("the hourly timer runs on its own beat", len(fetched) == 2, fetched)

    clock[0] = datetime(2026, 11, 12, 9, 0)
    h.bind("0102", "badtick")
    bst = h.store_of("badtick")
    tries = bst.state("0102").get("tries")
    h.run_due(t0 + 61 * 60)              # learns the new tag's timer: due in 5 min
    h.run_due(t0 + 66 * 60)
    h.run_due(t0 + 66 * 60 + 1)
    check("a failing timer is retried at its interval, not in a loop",
          bst.state("0102").get("tries") == tries + 1, (tries, bst.state("0102")))
    check("timer failure is logged", any("network down" in line for _, line in h.log("badtick")))

    h.unbind("0101")
    before = st.state("0101").get("ticks")
    h.run_due(t0 + 999 * 60)
    check("a tag without the app gets no timer runs", st.state("0101").get("ticks") == before)

    before = len(fetched)
    h.bind("0103", "tick")
    r = h.update_now("0103")
    check("update now runs the timers at once", len(fetched) == before + 2 and r.get("ok"), r)

    h.start_scheduler(interval=0.05)
    h.close()
    check("close stops the scheduler", h._scheduler is None or not h._scheduler.is_alive())
    s.close()


def test_history(tmp: Path) -> None:
    print("values an app remembers (tag.keep, config_field keep=)")
    from datetime import datetime, timedelta

    from shelfkit.inkservices.host import AppHost
    from shelfkit.inkservices.sdk import InkApp
    root = tmp / "history-apps"
    write_app(root, "hist", """
from shelfkit.inkservices import InkApp
app = InkApp("hist", layout="layout.xml")
app.config_field("level", "Level", type="number", default=0, keep=4, every=60)

@app.button("Add", id="add")
def add(tag):
    tag.data["n"] = tag.data.get("n", 0) + 1
    tag.keep("n", tag.data["n"], points=3, every=60)

@app.data
def data(tag):
    return {"n": tag.history("n"), "level": tag.history("level"), "none": tag.history("nope")}
""")
    (root / "hist" / "layout.xml").write_text(
        '<screen><chart if="data.n" values="data.n" h="60"/>'
        '<chart values="data.level" h="60"/></screen>', encoding="utf-8")
    clock = [datetime(2026, 11, 12, 8, 0)]
    s = store_mod.Store(tmp / "history.db")
    h = AppHost(s, enqueue=lambda *a, **k: {"ok": True}, tag_info=lambda hx: {}, root=root,
                image_dir=tmp / "history-img", clock=lambda: clock[0])
    drawn = []
    data_fn = h.loaded["hist"].app.data_fn
    h.loaded["hist"].app.data_fn = lambda tag: drawn.append(data_fn(tag)) or drawn[-1]
    r = h.bind("0101", "hist", {"level": 7})
    check("the app runs", r.get("ok") and not _layout_noise(h, "hist"), (r, h.log("hist")))
    check("a setting is remembered from the start", drawn[-1]["level"] == [None, None, None, 7], drawn[-1])
    check("a name never kept is empty", drawn[-1]["n"] == [] == drawn[-1]["none"])
    h.run_action("0101", "add")
    clock[0] += timedelta(hours=1)
    h.run_action("0101", "add")
    h.set_config("0101", {"level": 9})
    check("both go on", (drawn[-1]["n"], drawn[-1]["level"]) == ([None, 1, 2], [None, None, 7, 9]), drawn[-1])
    h.moved_on()
    check("still in the same step", h.moved_on() == [])
    clock[0] += timedelta(hours=1)
    check("the next step asks for a new picture, once", (h.moved_on(), h.moved_on()) == (["0101"], []))
    h.refresh("0101")
    check("which has moved on", drawn[-1]["n"] == [1, 2, 2], drawn[-1])
    app = InkApp("x")
    for bad in ({"type": "text", "keep": 5}, {"type": "number", "keep": 1}, {"type": "number", "keep": 5, "every": 1}):
        try:
            app.config_field("f", **bad)
            check(f"refused: {bad}", False)
        except ValueError:
            check(f"refused: {bad}", True)
    h.close()
    s.close()


FORECAST = {   # the shape Open-Meteo answers with (trimmed)
    "current": {"time": "2026-11-12T08:30", "temperature_2m": 7.6, "weather_code": 61,
                "wind_speed_10m": 18.4, "is_day": 1},
    "daily": {"time": ["2026-11-12", "2026-11-13", "2026-11-14", "2026-11-15"],
              "weather_code": [61, 3, 0, 80],
              "temperature_2m_max": [9.1, 10.4, 12.0, 8.2],
              "temperature_2m_min": [4.2, 5.0, 3.1, 2.9]},
}


# tags of _reference_host with another panel than the usual 2.6"
PANELS = {"0A22": "vusion-2.2-bwr", "0A74": "vusion-7.4-bwry"}


def _reference_host(tmp: Path, name: str, clock, fetch=None):
    """The real apps from inkapps/, copied so a test run never writes into their data/."""
    import shutil

    from shelfkit.inkservices.host import AppHost
    from shelfkit.inkservices.loader import INKAPPS_DIR
    root = tmp / name
    for app_id in ("pill", "weather", "meds", "slogan", "door", "plant", "climate"):
        shutil.copytree(INKAPPS_DIR / app_id, root / app_id,
                        ignore=shutil.ignore_patterns("data", "__pycache__"))
    s = store_mod.Store(tmp / f"{name}.db")
    calls = []
    h = AppHost(s, enqueue=lambda *a, **k: calls.append(a) or {"ok": True},
                tag_info=lambda hx: {"alias": "Bathroom", "display": PANELS.get(hx)}, root=root,
                image_dir=tmp / f"{name}-img", clock=lambda: clock[0],
                fetch=fetch or (lambda *a: (_ for _ in ()).throw(OSError("offline"))))
    return h, s, calls


def _layout_noise(h, app_id) -> list:
    return [line for _, line in h.log(app_id) if "layout warn" in line or "layout error" in line
            or "failed" in line]


def test_panels(tmp: Path) -> None:
    print("panels: layouts per size and colours")
    from shelfkit import inklayout
    from shelfkit.inkservices import develop, scaffold
    from shelfkit.inkservices.host import AppHost

    root = tmp / "panel-apps"
    write_app(root, "pan", """
from shelfkit.inkservices import InkApp
app = InkApp("pan", layout="layout.xml")

@app.data
def data(tag):
    return {"n": 1}
""")
    folder = root / "pan"
    (folder / "layout.xml").write_text("<screen><text>main</text></screen>", encoding="utf-8")
    s = store_mod.Store(tmp / "panels.db")
    pushed = []
    tags = {"0101": "vusion-2.6-bwr", "0202": "vusion-2.2-bwr", "0303": "vusion-7.4-bwry"}
    h = AppHost(s, lambda *a, **k: pushed.append((a, k)) or {"ok": True},
                lambda hx: {"display": tags.get(hx)}, root=root, image_dir=tmp / "panel-img")
    text = lambda hx: h.layout_result(hx, "pan").boxes  # noqa: E731

    check("one layout for every panel", all("main" in text(hx) for hx in tags))
    for name, word in (("layout.bwry.xml", "colours"), ("layout.104x212.xml", "size"),
                       ("layout.480x800.xml", "size7"), ("layout.480x800-bwry.xml", "panel7")):
        (folder / name).write_text(f"<screen><text>{word}</text></screen>", encoding="utf-8")
        if name == "layout.bwry.xml":
            check("a layout for the colours", "colours" in text("0303") and "main" in text("0202"))
    check("the most precise name wins", "panel7" in text("0303") and "size" in text("0202") and "main" in text("0101"))
    rows = {r["display"]: r for r in h.sizes("pan")}
    check("every panel at once", rows["vusion-2.2-bwr"]["layout"] == "layout.104x212.xml"
          and rows["vusion-2.2-bwr"]["own"] and rows["vusion-2.2-bwr"]["size"] == [104, 212]
          and not rows["vusion-2.6-bwr"]["own"] and all(r["png"] for r in rows.values()), rows.keys())
    check("a panel that can't be sent pictures is left out", "g1-4.4-bwr" not in rows)
    check("nothing is sent for it", not pushed)
    draft = develop.sizes(h, "pan", files={"layout.152x296-bwr.xml": "<screen><nope/></screen>"})
    row = next(r for r in draft if r["display"] == "vusion-2.6-bwr")
    check("an unsaved layout counts for its own panel only", row["layout"] == "layout.152x296-bwr.xml" and row["error"]
          and not any(r["error"] for r in draft if r is not row), draft)
    r = develop.virtual(h, "pan", display="vusion-7.4-bwry")
    check("the virtual tag takes a panel", r["size"] == [480, 800] and r["display"] == "vusion-7.4-bwry"
          and r["tag"]["display"] == "vusion-7.4-bwry", r["size"])

    job = {"app": "pan", "display": "vusion-2.2-bwr", "steps": [], "proposal": None}
    current = {f["name"]: f["text"] for f in develop.files(h, "pan")["files"]}
    problems = develop._propose(h, job, current, {"layout.xml": "<screen><text>new</text></screen>",
                                                  "layout.480x800-bwry.xml": "<screen><nope/></screen>"})
    check("a proposal is checked on the panels it changes, not on the others",
          sorted(job["previews"]) == ["vusion-2.6-bwr", "vusion-7.4-bwry"] and any("nope" in p for p in problems), problems)
    check("the agent knows the panels", "480x800-bwry" in develop._rules(develop.devconfig.DEFAULTS))

    def used(xml, display):
        r = inklayout.render(xml, {}, display=display)
        return {c for _, c in r.image.getcolors()}, [d["level"] for d in r.diagnostics]

    black, red, yellow = (0, 0, 0), (255, 0, 0), (255, 255, 0)
    xml = '<screen bg="{}"/>'
    check("yellow where there is yellow", used(xml.format("yellow/black"), "vusion-7.4-bwry") == ({yellow}, []))
    check("the other choice where there is none", used(xml.format("yellow/black"), "vusion-2.6-bwr") == ({black}, []))
    check("no choice given: a stand-in and a warning", used(xml.format("yellow"), "vusion-2.6-bwr") == ({red}, ["warn"]))
    check("a name that is no colour is an error", used(xml.format("purple"), "vusion-7.4-bwry")[1] == ["error"])
    flag = '<screen><col if="tag.colors.yellow" bg="black" w="fill" h="fill"/></screen>'
    check("a part only where there is yellow", black in used(flag, "vusion-7.4-bwry")[0]
          and black not in used(flag, "vusion-2.6-bwr")[0])

    files = scaffold.files({"id": "x", "title": "X", "panels": ["104x212-bwr", "480x800-bwry"], "on_open": True})
    ok = all(inklayout.render(files[n], {"title": "X", "taps": 3}, tag={"alias": "Desk"}, display=d).ok for n, d in (
        ("layout.104x212-bwr.xml", "vusion-2.2-bwr"), ("layout.480x800-bwry.xml", "vusion-7.4-bwry")))
    check("the wizard writes a layout per ticked panel", ok and len(files) == 4, list(files))
    try:
        scaffold.files({"id": "x", "title": "X", "panels": ["../evil"]})
        check("only panels there are", False)
    except scaffold.SpecError:
        check("only panels there are", True)
    h.close()
    s.close()

    from shelfkit.inkservices.loader import INKAPPS_DIR
    s = store_mod.Store(tmp / "bundled.db")
    apps = tmp / "bundled"
    import shutil
    for name in ("hello", "pill", "weather", "slogan", "meds", "trash_day", "door", "plant", "climate"):
        shutil.copytree(INKAPPS_DIR / name, apps / name, ignore=shutil.ignore_patterns("data", "__pycache__"))
    h = AppHost(s, lambda *a, **k: {"ok": True}, lambda hx: {}, root=apps, image_dir=tmp / "b-img")
    for name in ("hello", "pill", "weather", "slogan", "meds", "trash_day", "door", "plant", "climate"):
        bad = [(r["display"], r["error"], r["cut"]) for r in h.sizes(name) if r["error"] or r["cut"]]
        check(f"{name} fits every panel", not bad, bad)
        if name == "plant":      # drawn in Python, for every size
            continue
        files = {p.name for p in (apps / name).glob("layout*.xml")}
        check(f"{name} has a layout for the small panel",
              any("104x212" in f for f in files) or name == "meds", files)      # meds' layout.xml is the 2.2" one
        check(f"{name} has one for the large panel", any("480x800" in f for f in files), files)
    h.close()
    s.close()


def test_sets(tmp: Path) -> None:
    print("sets: several tags as one view")
    from shelfkit.inkservices import develop
    from shelfkit.inkservices.host import SETS_KEY, AppHost

    root = tmp / "set-apps"
    write_app(root, "duo", """
from shelfkit.inkservices import InkApp, BLACK
app = InkApp("duo", spreads=True)
app.config_field("who", default="nobody")
app.event("pressed", "Pressed")
seen = []

@app.render
def draw(tag, canvas):
    seen.append((tag.hex_id, tag.alias, tag.screen_index, tag.screen_count, [p.id for p in tag.screens],
                 tag.config["who"], tag.data.get("n", 0)))
    if tag.data.get("n", 0) > tag.screen_index:      # one more tag changes per press
        canvas.rect((0, 0, 20 + tag.data["n"] if tag.screen_index == 0 else 20, 20), fill=BLACK)

@app.on_tap
@app.button("Press", id="press")
def press(tag):
    tag.data["n"] = tag.data.get("n", 0) + 1
    tag.emit("pressed")

@app.every(minutes=5)
def tick(tag):
    tag.data["ticks"] = tag.data.get("ticks", 0) + 1

@app.sensor("Presses", id="n")
def presses(tag):
    return tag.data.get("n", 0)
""")
    write_app(root, "other", "from shelfkit.inkservices import InkApp\napp = InkApp('other')\n"
              "@app.render\ndef d(tag, canvas): pass\n")
    s = store_mod.Store(tmp / "sets.db")
    calls, emitted, changed = [], [], []
    kinds = {"0202": "vusion-2.2-bwr"}
    h = AppHost(s, lambda kind, addr, *a, **k: calls.append(f"{addr:04X}") or {"ok": True},
                lambda hx: {"display": kinds.get(hx), "alias": "Tag " + hx}, root=root, image_dir=tmp / "set-img")
    h.on_emit = lambda *a: emitted.append(a[:3])
    h.on_change = changed.append
    seen, st = h.loaded["duo"].app.render_fn.__globals__["seen"], h.store_of("duo")
    key = lambda: s.setting(SETS_KEY)["duo"][0]["key"]  # noqa: E731
    for hx, who in (("0101", "ann"), ("0202", "bob"), ("0303", "cat")):
        h.bind(hx, "duo", {"who": who})
    h.run_action("0202", "press")
    check("not linked: each its own data", st.state("0202")["n"] == 1 and "n" not in st.state("0101"))

    for bad in ([["0101"]], [["0101", "0101"]], [["0101", "0999"]], [["0101", "0202"], ["0202", "0303"]], "x", [1]):
        check(f"refused: {bad}", not h.set_sets("duo", bad)["ok"] and not s.setting(SETS_KEY, {}))
    r = h.set_sets("duo", [["0101", "0202"]])
    seen.clear()
    h.refresh("0202")
    check("both are drawn, as the first tag, with their own place",
          [x[:4] for x in seen] == [("0101", "Tag 0101", 0, 2), ("0101", "Tag 0101", 1, 2)] and r["ok"], seen)
    check("each knows the displays of all", seen[0][4] == ["vusion-2.6-bwr", "vusion-2.2-bwr"], seen[0])
    check("a new set starts with what the first tag had", seen[1][5:] == ("ann", 0), seen[1])

    calls.clear(), emitted.clear(), changed.clear()
    r = h.tapped("0202")
    check("a tap on the second counts for the set", r["pushed"] and st.state(key())["n"] == 1 and calls == ["0101"], (r, calls))
    check("one event, from the first tag; both sensors follow", emitted == [("0101", "duo", "pressed")]
          and set(changed) == {"0101", "0202"} and h.readings("0202") == h.readings("0101") == {"n": 1}, (emitted, changed))
    calls.clear()
    h.run_action("0101", "press")
    check("only pictures that changed are sent", sorted(calls) == ["0101", "0202"], calls)
    calls.clear()
    h.refresh("0101", force=True)
    check("force sends the asked tag only", calls == ["0101"], calls)
    h.change_config("0202", {"who": "dan"})
    check("settings are the set's", h.settings_of("0101")["who"] == "dan" and st.config("0101")["who"] == "ann")
    data = {t["hex_id"]: t for t in h.app_data("duo")["tags"]}
    check("stored data shows it on both", set(data) == {"0101", "0202", "0303"}
          and data["0101"]["state"] == data["0202"]["state"] and data["0202"]["config"]["who"] == "dan", data)
    check("the app list has the set", next(a for a in h.apps() if a["id"] == "duo")["sets"] == [["0101", "0202"]])

    before = st.state(key()).get("ticks", 0)
    h.run_due(0)
    ran = h.run_due(301)
    check("timers run once per set", ran == 2 and st.state(key())["ticks"] == before + 1, (ran, st.state(key())))

    was = key()
    h.set_sets("duo", [["0202", "0101", "0303"]])
    check("another order and one more tag: the same set", key() == was and st.state(was)["n"] == 2)
    h.unbind("0202")
    check("the first tag leaves: the rest goes on", s.setting(SETS_KEY)["duo"][0]["tags"] == ["0101", "0303"]
          and h.settings_of("0303")["who"] == "dan" and h._context(h.loaded["duo"].app, "0101").screen_count == 2)
    check("and it has a copy", st.state("0202")["n"] == 2)

    h.rename_tag("0303", "0404")            # the binding moves in the store
    s.bind_app("0404", "duo"), s.unbind_app("0303")
    check("a new id stays in the set", h._set_of("duo", "0404")[1] == ["0101", "0404"])
    h.bind("0101", "other")
    check("a set of one is no set, and keeps the data", not s.setting(SETS_KEY) and st.state("0404")["n"] == 2
          and h.settings_of("0404")["who"] == "dan" and not [t for t in st.tags() if t.startswith("set:")], st.tags())

    h.bind("0101", "duo"), h.bind("0202", "duo")
    h.set_sets("duo", [["0101", "0202", "0404"]])
    s.unbind_app("0202")                    # it got a template
    h.run_due(400)
    check("a tag that lost its app elsewhere is taken out", h._set_of("duo", "0101")[1] == ["0101", "0404"]
          and s.setting(SETS_KEY)["duo"][0]["tags"] == ["0101", "0404"])
    s.forget_tags(["0404"]), s.unbind_app("0404")
    h.forget_tags(["0404"])
    check("a forgotten tag leaves nothing behind", not s.setting(SETS_KEY) and not st.state("0404"), st.tags())

    h.bind("0202", "duo")
    h.set_sets("duo", [["0101", "0202"]])
    h.set_sets("duo", [])
    check("unlinked: both keep the data", st.state("0101") == st.state("0202") and not s.setting(SETS_KEY))
    h.set_sets("duo", [["0101", "0202"]])
    calls.clear()
    h.disable("duo")
    check("stopping the app ends the set, and sends nothing", not s.setting(SETS_KEY) and not calls, calls)
    h.enable("duo")

    r = develop.virtual(h, "duo", screens=3)
    check("the virtual tag can be a set", len(r["set"]) == 2 and all(x["png"] for x in r["set"])
          and r["tag"]["screen_count"] == 3 and not develop.virtual(h, "duo")["set"], r["set"])
    h.close()
    s.close()

    # the medicine app: everything is on one of the tags, or the last one says what is not
    from datetime import datetime
    clock = [datetime(2026, 12, 25, 12, 5)]
    h, s, _ = _reference_host(tmp, "meds-set", clock)
    app, module = h.loaded["meds"].app, h.loaded["meds"].app.render_fn.__globals__
    real, shown = module["_spread"], []

    def spy(tag, *a):
        out = list(real(tag, *a))
        shown.append(out)
        return iter(out)

    module["_spread"] = spy
    tags = ["0101", "0A22", "0A74"]
    for screen in ("portrait", "landscape"):
        for n in (0, 1, 3, 8):
            for count in (2, 3):
                h.set_sets("meds", [])
                conf = {"screen": screen, **{f"med{i}": f"Medicine {i} | am 500 mg, noon 1 tab, pm 2" if i <= n else ""
                                             for i in range(1, 9)}}
                for hx in tags:
                    h.bind(hx, "meds", conf)
                shown.clear(), h._logs.clear()
                r = h.set_sets("meds", [tags[:count]])
                screens = [x[0] for x in shown[-count:]]
                name = f"meds {screen}, {n} medicines on {count} tags"
                check(f"{name}: drawn with nothing cut", r["ok"] and not _layout_noise(h, "meds"), (r, _layout_noise(h, "meds")))
                due = [f"{slot['slot']} {m['text']}" for slot in app.data_fn(h._context(app, "0101"))["focus"] for m in slot["meds"]]
                on = [f"{slot['slot']} {m['text']}" for x in screens for slot in (x["big"] if screen == "landscape" else x["focus"])
                      for m in slot["meds"]]
                told = str([x["small"] if screen == "landscape" else x["also"] for x in screens]) + str(on)
                left = [x for x in due if x not in on]
                check(f"{name}: in order, and nothing left out unsaid", on == due if not left else
                      on[:3] == due[:3] and ("Also due" in told or " more" in told), (due, on, told))
                if n == 0:
                    check(f"{name}: the others say there is nothing", screens[1]["footer"] == "Nothing more now", screens[1])
    module["_spread"] = real
    h.close()
    s.close()


def test_pill_app(tmp: Path) -> None:
    print("reference app: pill tracker")
    from datetime import datetime
    clock = [datetime(2026, 11, 12, 7, 55)]
    h, s, calls = _reference_host(tmp, "pill-apps", clock)
    check("pill app loads", h.loaded["pill"].error is None, h.loaded["pill"].error)
    app = h.loaded["pill"].app
    check("pill app redraws on a timer", app.timers and app.timers[0].minutes <= 30)
    st = h.store_of("pill")

    r = h.bind("0101", "pill", {"remind_at": "20:00"})
    check("bind draws without layout problems", r.get("ok") and not _layout_noise(h, "pill"),
          (r, _layout_noise(h, "pill")))
    d = app.data_fn(h._context(app, "0101"))
    check("not taken yet, before the reminder", d["status"] == "due", d["status"])
    days = [c for c in d["cells"] if c["n"]]
    check("a cell per day of the month", len(days) == 30
          and len(d["cells"]) % 7 == 0, len(days))
    check("november 2026 starts on a sunday (monday-first grid)",
          d["cells"][6]["n"] == 1 and not d["cells"][5]["n"])

    clock[0] = datetime(2026, 11, 12, 8, 2)
    r = h.tapped("0101")
    check("an NFC tap logs the pill, without the phone page", r.get("ok") and r.get("pushed")
          and st.state("0101")["taken"] == ["2026-11-12T08:02"], (r, st.state("0101")))
    clock[0] = datetime(2026, 11, 12, 8, 4)
    h.opened("0101")
    check("a second tap the same day logs nothing", st.state("0101")["taken"] == ["2026-11-12T08:02"])
    d = app.data_fn(h._context(app, "0101"))
    today = next(c for c in d["cells"] if c["n"] == 12)
    check("today shows as taken", d["status"] == "taken" and today["bg"] == "black", today)
    check("last taken date and time", d["last_time"] == "08:02" and "12" in d["last_date"], d)
    check("no layout problems after a tap", not _layout_noise(h, "pill"), _layout_noise(h, "pill"))

    clock[0] = datetime(2026, 11, 13, 20, 30)
    d = app.data_fn(h._context(app, "0101"))
    check("after the reminder time an untaken pill is late", d["status"] == "late", d["status"])
    r = h.update_now("0101")
    check("the late screen renders cleanly", r.get("ok") and not _layout_noise(h, "pill"),
          (r, _layout_noise(h, "pill")))
    clock[0] = datetime(2026, 11, 15, 9, 0)
    d = app.data_fn(h._context(app, "0101"))
    missed = [c["n"] for c in d["cells"] if c.get("missed")]
    check("days without a pill since tracking began are marked missed",
          missed == [13, 14], missed)
    check("days before tracking began are not missed", 11 not in missed)
    cells = {c["n"]: c for c in d["cells"] if c["n"]}
    check("every taken day is solid black with a white number",
          all(c["bg"] == "black" and c["fg"] == "white" for c in cells.values() if c["taken"])
          and cells[12]["taken"], cells[12])
    check("missed days are solid red", all(cells[n]["bg"] == "red" for n in (13, 14)))
    check("days still to come stay quiet", cells[20]["bg"] == "white"
          and cells[20]["border"] == "none")
    check("the month's tally", d["taken_count"] == 1 and d["missed_count"] == 2,
          (d["taken_count"], d["missed_count"]))

    h.run_action("0101", "undo")
    check("undo removes the last pill", st.state("0101")["taken"] == [])

    h.set_config("0101", {"pack_start": "2026-11-01", "break_days": "7"})
    d = app.data_fn(h._context(app, "0101"))
    brk = [c["n"] for c in d["cells"] if c.get("brk")]
    check("a 21+7 pack marks the pill-free week", brk == [22, 23, 24, 25, 26, 27, 28], brk)
    check("pill-free days are dotted and carry no number (no text on a pattern)",
          all(c["bg"] == "dots" and not c["show"] for c in d["cells"] if c.get("brk")))
    clock[0] = datetime(2026, 11, 23, 21, 0)
    d = app.data_fn(h._context(app, "0101"))
    check("a pill-free day is never late", d["status"] == "break", d["status"])
    h.update_now("0101")
    check("pill-free week renders cleanly", not _layout_noise(h, "pill"), _layout_noise(h, "pill"))

    r = h.set_config("0101", {"remind_at": "25:99"})
    check("a reminder that is no time is refused", not r.get("ok") and "Remind after" in r["error"], r)
    # what an older version of the app could have stored
    h.store_of("pill").set_config("0101", {"remind_at": "25:99", "pack_start": "soon", "break_days": "x"})
    r = h.update_now("0101")
    check("nonsense settings do not break the app", r.get("ok"), r)
    h.close()
    s.close()


def test_meds_app(tmp: Path) -> None:
    print("reference app: medicine reminders")
    from datetime import datetime, timedelta

    from shelfkit import inklayout
    clock = [datetime(2026, 12, 25, 7, 5)]          # a friday
    h, s, calls = _reference_host(tmp, "meds-apps", clock)
    check("meds app loads", h.loaded["meds"].error is None, h.loaded["meds"].error)
    app = h.loaded["meds"].app
    st = h.store_of("meds")
    few = {"person": "Oma", "med1": "Metformin | am 500 mg, pm 1000 mg",
           "med2": "Vitamin D | am 1000 IU | Mon Wed Fri", "med3": "Omeprazole | am, bed 20 mg",
           "med4": "Methotrexate | am 2.5 mg | Sun"}
    many = {f"med{n}": f"Medicine number {n} | am 500 mg, noon 1 tab, pm 1000 mg" for n in range(1, 9)}

    drawn, real = [], inklayout.render

    def spy(source, data, **kw):
        drawn.append((data, real(source, data, **kw)))
        return drawn[-1][1]

    # what the last picture shows, and whether anything in it was cut
    def shown():
        d, result = drawn[-1]
        return d, [x["msg"] for x in result.diagnostics if x["level"] == "warn"]

    inklayout.render = spy
    try:
        for hx in ("0101", "0A22", "0A74"):
            for screen in ("portrait", "landscape"):
                for hour in (7, 8, 19, 23):
                    clock[0] = datetime(2026, 12, 25, hour, 5)
                    for name, meds in (("few", few), ("many", many)):
                        r = h.bind(hx, "meds", {**{f"med{n}": "" for n in range(1, 9)}, **meds,
                                                "screen": screen})
                        d, cuts = shown()
                        what = f"{hx} {screen} {hour}h {name}"
                        check(f"{what}: drawn with nothing cut",
                              r.get("ok") and not cuts and not _layout_noise(h, "meds"),
                              (r, cuts, _layout_noise(h, "meds")))
                        full = app.data_fn(h._context(app, hx))["focus"]
                        if screen == "portrait":
                            told = [s["short"] for s in d["focus"]]
                            check(f"{what}: every due time is on the screen",
                                  all(s["short"] in told or s["short"] in d["also"] for s in full), d)
                        slot = (d["focus"] if screen == "portrait" else d["big"])[0]
                        left = len(full[0]["meds"]) - len(slot["meds"]) + 1
                        check(f"{what}: medicines left out are counted", slot["meds"] == full[0]["meds"]
                              or slot["meds"][-1]["text"] == f"+{left} more", slot)
        h.bind("0A74", "meds", {**few, "screen": "portrait"})
        big = shown()[0]["z"]["text"]
        h.bind("0101", "meds", {**few, "screen": "portrait"})
        check("larger print on a larger panel", big > shown()[0]["z"]["text"], big)
    finally:
        inklayout.render = real

    d = app.data_fn(h._context(app, "0101"))
    check("a medicine shows only on its days", "Methotrexate" not in str(d["focus"]), d["focus"])

    # one tap reaches the app twice: the tag's radio report and the phone's page
    def taken():
        return st.state("0101").get("taken", {}).get("2026-12-25", [])

    clock[0] = datetime(2026, 12, 25, 8, 10)
    r = h.tapped("0101")
    check("a radio tap marks the due doses, without the phone page",
          r.get("ok") and r.get("pushed") and taken() == ["am"], (r, taken()))
    clock[0] += timedelta(seconds=5)
    h.opened("0101")
    page = str(h.phone_blocks(app, "0101"))
    check("the page of the same tap says what was marked", "Your tap marked Morning 8am" in page, page)
    h.run_action("0101", "undo")
    check("undo", taken() == [], taken())
    clock[0] += timedelta(seconds=20)
    h.tapped("0101")
    check("a late report of the same tap does not undo the undo", taken() == [], taken())
    clock[0] += timedelta(minutes=5)
    h.opened("0101")
    check("a later tap marks again, through the page too", taken() == ["am"], taken())
    clock[0] = datetime(2026, 12, 25, 17, 40)
    h.run_action("0101", "took")
    check("a dose due within half an hour can be marked", taken() == ["am", "pm"], taken())
    clock[0] = datetime(2026, 12, 25, 21, 5)
    h.set_config("0101", {**few, "tap": False})
    h.tapped("0101")
    check("with the setting off a tap marks nothing", taken() == ["am", "pm"], taken())
    h.run_action("0101", "took")
    check("all done", app.data_fn(h._context(app, "0101"))["footer"] == "All done today")
    clock[0] = datetime(2026, 12, 26, 8, 5)
    r = h.update_now("0101")
    d = app.data_fn(h._context(app, "0101"))
    check("a new day starts over", r.get("pushed") and d["any_due"], (r, d))
    r = h.set_config("0101", {**few, "med1": "Metformin | someday 1"})
    h.update_now("0101")
    check("an unreadable line shows on the tag and in the log",
          app.data_fn(h._context(app, "0101"))["footer"] == "Check settings"
          and any("unknown time" in line for _, line in h.log("meds")), r)
    h.close()
    s.close()


def test_slogan_app(tmp: Path) -> None:
    print("reference app: slogans")
    from datetime import datetime, timedelta
    clock = [datetime(2026, 12, 25, 12, 0)]
    h, s, calls = _reference_host(tmp, "slogan-apps", clock)
    check("slogan app loads", h.loaded["slogan"].error is None, h.loaded["slogan"].error)
    app = h.loaded["slogan"].app
    st = h.store_of("slogan")
    slogans = app.data_fn.__globals__["SLOGANS"]
    for hx in ("0101", "0A22", "0A74"):
        r = h.bind(hx, "slogan", {})
        for slogan in slogans:
            ctx = h._context(app, hx)
            ctx.data = {"text": slogan}
            h._draw(app, ctx)
        check(f"{hx}: every slogan fits", r.get("ok") and not _layout_noise(h, "slogan"),
              (r, _layout_noise(h, "slogan")))
    h.update_now("0101")
    first = st.state("0101")["text"]
    clock[0] += timedelta(minutes=30)
    r = h.update_now("0101")
    check("no new slogan within the hour", st.state("0101")["text"] == first and not r.get("pushed"), r)
    clock[0] += timedelta(minutes=30)
    r = h.update_now("0101")
    second = st.state("0101")["text"]
    check("a new one after an hour", second != first and r.get("pushed"), (first, second, r))
    clock[0] = datetime(2026, 12, 25, 23, 0)
    r = h.update_now("0101")
    check("quiet at night", st.state("0101")["text"] == second and not r.get("pushed"), r)
    h.close()
    s.close()


def test_weather_app(tmp: Path) -> None:
    print("reference app: weather and moon")
    from datetime import datetime, timezone
    clock = [datetime(2026, 11, 12, 8, 30)]
    fetched = []

    def fetch(url, params, timeout):
        fetched.append((url, params))
        return FORECAST

    h, s, calls = _reference_host(tmp, "wx-apps", clock, fetch)
    check("weather app loads", h.loaded["weather"].error is None, h.loaded["weather"].error)
    app = h.loaded["weather"].app
    st = h.store_of("weather")

    r = h.bind("0201", "weather")
    check("without a place it asks for one and fetches nothing",
          r.get("ok") and fetched == [] and app.data_fn(h._context(app, "0201")).get("setup"), r)
    check("setup screen renders cleanly", not _layout_noise(h, "weather"), _layout_noise(h, "weather"))

    r = h.bind("0202", "weather", {"place": "Utrecht", "latitude": "52.09",
                                   "longitude": "5.12"})
    check("bind fetches the forecast once", r.get("ok") and len(fetched) == 1, (r, fetched))
    url, params = fetched[0]
    check("asks Open-Meteo for this place", "open-meteo.com" in url
          and params["latitude"] == 52.09 and params["longitude"] == 5.12, fetched[0])
    d = app.data_fn(h._context(app, "0202"))
    check("current weather", d["temp"] == 8 and d["icon"] == "rain" and d["wind"] == 18, d)
    check("three days ahead", [x["day"] for x in d["days"]] == ["Today", "Fri", "Sat"]
          and d["days"][1]["hi"] == 10 and d["days"][2]["icon"] == "sun", d["days"])
    check("weather screen renders cleanly", not _layout_noise(h, "weather"),
          _layout_noise(h, "weather"))

    h.bind("0203", "weather", {"place": "Utrecht", "latitude": "52.09", "longitude": "5.12"})
    check("a second tag at the same place uses the cached forecast", len(fetched) == 1, fetched)
    clock[0] = datetime(2026, 11, 12, 9, 10)
    h.update_now("0203")
    check("the cache expires", len(fetched) == 2, fetched)

    clock[0] = datetime(2026, 11, 12, 13, 0)
    h.fetch = lambda *a: (_ for _ in ()).throw(OSError("offline"))
    r = h.update_now("0202")
    d = app.data_fn(h._context(app, "0202"))
    check("offline keeps the last forecast and says how old it is",
          d["temp"] == 8 and "09:10" in d.get("stale", ""), d.get("stale"))
    check("stale screen renders cleanly", r.get("ok") or "offline" in str(r))

    def moon_at(when):
        clock[0] = when
        return app.data_fn(h._context(app, "0202"))["moon"]

    full = moon_at(datetime(2024, 1, 25, 18, 0, tzinfo=timezone.utc))
    new = moon_at(datetime(2024, 1, 11, 12, 0, tzinfo=timezone.utc))
    check("moon phase: full", full["name"] == "Full moon" and full["lit"] >= 99, full)
    check("moon phase: new", new["name"] == "New moon" and new["lit"] <= 1, new)

    h.store_of("weather").set_config("0202", {"place": "X", "latitude": "north", "longitude": "5"})
    d = app.data_fn(h._context(app, "0202"))
    check("a bad latitude asks for numbers", d.get("setup") and "number" in d.get("why", ""), d)
    h.close()
    s.close()


def _hourly(day, **series) -> dict:
    """Two days as Open-Meteo answers, each series a function of the hour of the day. As there, rain,
    snow, gusts and UV belong to the hour before their time."""
    from datetime import timedelta
    all_ = {"apparent_temperature": lambda h: 18, "precipitation": lambda h: 0, "precipitation_probability": lambda h: 0,
            "snowfall": lambda h: 0, "weather_code": lambda h: 2, "wind_gusts_10m": lambda h: 15,
            "uv_index": lambda h: 0, **series}
    return {"utc_offset_seconds": 3600,
            "hourly": {"time": [(day + timedelta(hours=i)).isoformat(timespec="minutes") for i in range(48)],
                       **{k: [f(i % 24) for i in range(48)] for k, f in all_.items()}},
            "daily": {"sunset": [(day + timedelta(days=d, hours=16, minutes=32)).isoformat(timespec="minutes")
                                 for d in range(2)]}}


def test_door_app(tmp: Path) -> None:
    print("reference app: door tag")
    from datetime import datetime, timedelta, timezone
    cet = timezone(timedelta(hours=1))
    day = datetime(2026, 12, 28)                                        # a Monday
    clock, answer, fetched = [day.replace(hour=7, minute=40, tzinfo=cet)], [_hourly(day)], []

    def fetch(url, params, timeout):
        fetched.append((url, params))
        if answer[0] is None:
            raise OSError("offline")
        return answer[0]

    h, s, calls = _reference_host(tmp, "door-apps", clock, fetch)
    check("door app loads", h.loaded["door"].error is None, h.loaded["door"].error)
    app, st = h.loaded["door"].app, h.store_of("door")
    code = app.data_fn.__globals__
    home = {"latitude": "52.0912", "longitude": "5.1187"}

    def notes(at=None, series=None, **config):
        """[(text, why)] at a time of this Monday, with this weather."""
        clock[0] = at or day.replace(hour=7, minute=40, tzinfo=cet)
        st.set_config("0301", {**home, **config})
        ctx = h._context(app, "0301")
        ctx.shared["forecasts"] = {"52.09,5.12": {"at": clock[0].timestamp(), "data": _hourly(day, **(series or {}))}}
        v = code["view"](ctx)
        return [(n["text"], n["why"]) for n in v["notes"]]

    r = h.bind("0301", "door")
    check("without a place it asks for one and fetches nothing", r.get("ok") and not fetched
          and app.data_fn(h._context(app, "0301"))["setup"], r)
    r = h.bind("0301", "door", home)
    check("it sends only a rounded place", r.get("ok") and len(fetched) == 1 and "open-meteo.com" in fetched[0][0]
          and (fetched[0][1]["latitude"], fetched[0][1]["longitude"]) == (52.09, 5.12), fetched)
    h.bind("0302", "door", home)
    check("a second tag at the same place uses the same forecast", len(fetched) == 1, len(fetched))

    check("a mild dry day asks for nothing", notes() == [], notes())
    wet = {"precipitation": lambda i: 1.2 if 8 < i <= 11 else 0, "precipitation_probability": lambda i: 80 if 8 < i <= 11 else 5}
    check("rain names the hours it falls in, not the times it is reported at",
          notes(series=wet) == [("Umbrella", "Rain 8:00-11:00")], notes(series=wet))
    check("rain that is over is not mentioned", notes(day.replace(hour=11, minute=5, tzinfo=cet), wet) == [])
    check("while it rains: until when", notes(day.replace(hour=9, minute=5, tzinfo=cet), wet)[0][1] == "Rain until 11:00")
    check("by bike no umbrella", notes(series=wet, bike=True)[0][0] == "Rain gear")
    windy = {**wet, "wind_gusts_10m": lambda i: 60}
    check("in hard wind no umbrella either", notes(series=windy)[0][0] == "Raincoat")
    maybe = {"precipitation": lambda i: 0.3, "precipitation_probability": lambda i: 30}
    check("a small chance of drizzle is no umbrella", notes(series=maybe) == [], notes(series=maybe))
    showers = {"precipitation": lambda i: 1 if i in (9, 13, 18) else 0, "precipitation_probability": lambda i: 70}
    check("showers", notes(series=showers) == [("Umbrella", "Rain on and off")], notes(series=showers))

    def coldest(t, **config):
        return notes(series={"apparent_temperature": lambda i: t if i == 8 else 18}, **config)

    check("clothes by how cold it feels, one note", [[n[0] for n in coldest(t)] for t in (-8, 2, 9, 15, 17)]
          == [["Hat, scarf, gloves"], ["Hat and gloves"], ["Warm coat"], ["Jacket"], []])
    check("in Fahrenheit", coldest(9, units="f") == [("Warm coat", "50°F or colder")], coldest(9, units="f"))
    ice = {"weather_code": lambda i: 66 if i == 9 else 3, "apparent_temperature": lambda i: -3, **wet}
    check("slippery roads come first", notes(series=ice)[0] == ("Slippery roads", "Ice 8:00-9:00"), notes(series=ice))
    snow = {"snowfall": lambda i: 1 if i > 14 else 0, "precipitation": lambda i: 1 if i > 14 else 0,
            "precipitation_probability": lambda i: 90, "weather_code": lambda i: 73 if i > 14 else 3}
    check("snow is boots, not an umbrella", notes(series=snow) == [("Good boots", "Snow from 14:00")], notes(series=snow))
    sun = {"uv_index": lambda i: 5 if 11 < i <= 15 else 0, "apparent_temperature": lambda i: 28 if i == 14 else 20}
    check("summer", notes(series=sun) == [("Bottle of water", "27°C or more"), ("Sun cream", "Sun 11:00-15:00")], notes(series=sun))
    check("bike lights when it gets dark, and once it is", notes(bike=True) == [("Bike lights", "Dark from 16:32")]
          and notes(day.replace(hour=18, tzinfo=cet), bike=True) == [("Bike lights", "It is dark")]
          and notes(day.replace(hour=18, tzinfo=cet)) == [], notes(bike=True))

    text = "Mon Wed: gym bag; weekend: football; daily: keys; at 8:30: call mum; laptop"
    got = {d: code["reminders"](text, day + timedelta(days=d)) for d in (0, 1, 5)}
    check("reminders on their days", got == {0: ["Gym bag", "Keys", "At 8:30: call mum", "Laptop"],
          1: ["Keys", "At 8:30: call mum", "Laptop"], 5: ["Football", "Keys", "At 8:30: call mum", "Laptop"]}, got)
    evening = notes(day.replace(hour=21, minute=5, tzinfo=cet), wet, reminders="Mon: gym bag; Tue: library books")
    check("in the evening it is about tomorrow", evening == [("Umbrella", "Rain 8:00-11:00"), ("Library books", "")], evening)
    late = [notes(day.replace(hour=hr, minute=mi, tzinfo=cet), wet, until=u) for u, hr, mi in
            (("22:50", 22, 48), ("23:59", 23, 50), ("nonsense", 20, 0))]
    check("late in the evening", late == [[], [], []], late)

    # a whole day, with the timer: how many pictures does it cost?
    st.set_config("0301", {**home, "reminders": "daily: keys"})
    answer[0] = _hourly(day, **wet, apparent_temperature=lambda i: 2 + abs(12 - i) * -0.4 + 5)
    pushes, shown = [], []
    clock[0] = day.replace(tzinfo=cet)
    h.update_now("0301")
    calls.clear()
    for step in range(1, 49):
        clock[0] = day.replace(tzinfo=cet) + timedelta(minutes=30 * step)
        if h.update_now("0301").get("pushed"):
            pushes.append(clock[0].strftime("%H:%M"))
        shown.append(app.data_fn(h._context(app, "0301"))["title"])
    check("a day of steady weather costs a few pictures, none at night", 2 <= len(pushes) <= 5
          and all("05:00" <= p <= "22:00" for p in pushes), pushes)
    clock[0] = (day + timedelta(days=1)).replace(hour=2, tzinfo=cet)
    h.run_action("0301", "note", "Back at six")
    check("a note is shown at night too", app.data_fn(h._context(app, "0301"))["note"] == "Back at six")

    answer[0] = None
    clock[0] = (day + timedelta(days=1)).replace(hour=11, tzinfo=cet)
    h.update_now("0301")
    check("offline for a while: the last forecast", not app.data_fn(h._context(app, "0301"))["unknown"])
    clock[0] = (day + timedelta(days=1)).replace(hour=20, tzinfo=cet)
    r = h.update_now("0301")
    d = app.data_fn(h._context(app, "0301"))
    check("offline for long: no weather advice, but still the reminders", r.get("ok") and d["unknown"]
          and d["first"]["text"] == "Keys", d)

    # everything at once, on every panel, in both temperature units
    worst = {"weather_code": lambda i: 66 if i in (9, 10) else 95 if i == 15 else 3, "wind_gusts_10m": lambda i: 90,
             "apparent_temperature": lambda i: -12, "precipitation": lambda i: 2, "precipitation_probability": lambda i: 90,
             "uv_index": lambda i: 4 if i == 12 else 0}
    clock[0] = day.replace(hour=7, minute=40, tzinfo=cet) + timedelta(days=2)
    note = "Back at six, dinner is in the fridge. Feed the cat please!!!"
    for hx in ("0301", "0A22", "0A74"):
        for series in (worst, wet, sun, snow, {}):
            answer[0] = _hourly(day + timedelta(days=2), **series)
            for left in ("", note):
                h.bind(hx, "door", {**home, "units": "f", "bike": True, "reminders": "Wed: gym bag; keys and the garage key"})
                ctx = h._context(app, hx)
                ctx.data["note"] = left
                ctx.shared["forecasts"] = {"52.09,5.12": {"at": clock[0].timestamp(), "data": answer[0]}}
                ctx.data.pop("screen", None)
                h._draw(app, ctx)
        check(f"{hx}: every kind of day fits", not _layout_noise(h, "door"), _layout_noise(h, "door"))
    page = h.page_blocks(app, h._context(app, "0301"))
    check("the phone page has the notes and says whose forecast it is",
          any("Open-Meteo" in b["text"] for b in page) and any(b["kind"] == "fact" for b in page), page)
    h.close()
    s.close()


def test_plant_app(tmp: Path) -> None:
    print("reference app: plant")
    from datetime import date, datetime, timedelta
    clock = [datetime(2026, 7, 6, 9, 0)]
    h, s, calls = _reference_host(tmp, "plant-apps", clock)
    check("plant app loads", h.loaded["plant"].error is None, h.loaded["plant"].error)
    app, st = h.loaded["plant"].app, h.store_of("plant")
    fn = app.render_fn.__globals__
    state = lambda: fn["_state"](h._context(app, "0401"))  # noqa: E731
    red = lambda: (255, 0, 0) in {c for _, c in h._draw(app, h._context(app, "0401"))[0].getcolors()}  # noqa: E731
    sensors = lambda: [x.read(h._context(app, "0401")) for x in app.sensors]  # noqa: E731

    r = h.bind("0401", "plant", {"name": "Monstera", "days": "7", "winter_days": "12"})
    check("no watering yet: a plant and a hint", r.get("ok") and state()["state"] == "new" and sensors() == [None, None], r)
    r = h.tapped("0401")
    h.opened("0401")
    check("a tap waters it, once", r.get("pushed") and st.state("0401")["watered"] == ["2026-07-06T09:00"], st.state("0401"))

    pushed, states = [], []
    for day in range(7, 16):                             # nine days, and the moments that could matter
        for hour, minute in ((0, 0), (5, 45), (6, 0), (6, 15), (13, 0), (23, 45)):
            clock[0] = datetime(2026, 7, day, hour, minute)
            if h.update_now("0401").get("pushed"):
                pushed.append(clock[0])
                states.append(state()["state"])
    check("one picture a day, at six", len(pushed) == 9 and all((p.hour, p.minute) == (6, 0) for p in pushed), pushed)
    check("it droops from two thirds, and hangs when it is due", states == ["fresh"] * 4 + ["thirsty"] * 2 + ["dry"] * 3, states)
    check("red when it is due, and the smart home knows", red() and sensors() == [True, 9], sensors())
    h.set_config("0401", {"name": "Monstera", "count": False})
    pushed = [n for n in range(1, 30) if clock.__setitem__(0, datetime(2026, 7, 15, 9) + timedelta(days=n))
              or h.update_now("0401").get("pushed")]
    check("without counting the picture stays", not pushed, pushed)
    h.set_config("0401", {"name": "Monstera", "days": "7", "winter_days": "12"})

    clock[0] = datetime(2026, 8, 20, 9, 0)
    h.run_action("0401", "watered")
    check("the button waters it too", state()["ago"] == 0 and not red())
    h.run_action("0401", "undo")
    clock[0] += timedelta(seconds=20)
    h.tapped("0401")
    check("undo, and the tap that opened the page does not water it again", len(st.state("0401")["watered"]) == 1)
    r = h.run_action("0401", "on", "yesterday")
    check("a day that was forgotten", r.get("ok") and state()["ago"] == 1, r)
    for text, word in (("tomorrow", "not a day"), ("2026-08-25", "to come")):
        r = h.run_action("0401", "on", text)
        check(f"{text!r} is refused", not r.get("ok") and word in r["error"] and state()["ago"] == 1, r)
    h.run_action("0401", "on", "1 Aug")
    check("an older day changes the list, not the plant", state()["ago"] == 1 and len(st.state("0401")["watered"]) == 3)
    page = h.page_blocks(app, h._context(app, "0401"))
    check("the phone page has the last times, newest first",
          [b["text"] for b in page if b["kind"] == "fact"][2:] == ["Wed 19 Aug", "Sat 1 Aug", "Mon 6 Jul"], page)
    today = date(2026, 1, 3)                             # a Saturday
    for text, day in (("Today", today), ("3 days ago", date(2025, 12, 31)), ("2", date(2026, 1, 1)), ("saturday", date(2025, 12, 27)),
                      ("Friday", date(2026, 1, 2)), ("25 Dec", date(2025, 12, 25)), ("December 25", date(2025, 12, 25)),
                      ("Thu 25 Dec", date(2025, 12, 25)), ("25-12", date(2025, 12, 25)), ("2025-12-25", date(2025, 12, 25))):
        got = fn["read_day"](text, today)
        check(f"reads {text!r}", got == day, got)
    for text in ("", "31 Feb", "soon", "0-0", "99999999"):
        try:
            check(f"refuses {text!r}", fn["read_day"](text, today) is None)
        except ValueError as exc:
            check(f"refuses {text!r}", "is not a day" in str(exc), exc)

    st.set_state("0401", {"watered": ["2026-11-30T20:00", "rubbish"]})
    clock[0] = datetime(2026, 12, 8, 9, 0)
    check("winter has its own number of days", state()["every"] == 12 and state()["state"] == "thirsty", state())
    clock[0] = datetime(2027, 3, 2, 3, 0)
    check("before six it is still yesterday", state()["ago"] == 91 and state()["every"] == 7, state())

    from shelfkit.inkservices.screen import draw_screen
    long = ("Grandma Riet's favourite maidenhair fern by the window", "Schwiegermutterzungenpflanze", "X", "🌵 Spike")
    bad = []
    for hx in ("0401", "0A22", "0A74"):
        for kind in fn["KINDS"]:
            for ago in (0, 5, 40, None):
                for name in long if kind == "leafy" and ago == 0 else ("Monstera",):   # the pot is the same for all
                    for way in ("portrait", "landscape"):
                        ctx = h._context(app, hx)
                        ctx.config.update(kind=kind, name=name, days="7")
                        ctx.data = {} if ago is None else {"watered": [(clock[0] - timedelta(days=ago)).isoformat()]}
                        image = draw_screen(app, ctx, way)[0]
                        allowed = set(ctx.display.colors.values())
                        if (image.width > image.height) != (way == "landscape") or {c for _, c in image.getcolors(9999)} - allowed:
                            bad.append((hx, kind, ago, name, way))
    check("every kind, state, name and panel draws in the panel's own colours", not bad, bad[:3])
    h.close()
    s.close()


def test_climate_app(tmp: Path) -> None:
    print("reference app: climate")
    from datetime import datetime, timedelta
    start = datetime(2026, 7, 6, 9, 0)
    clock = [start]
    h, s, calls = _reference_host(tmp, "climate-apps", clock)
    check("climate app loads", h.loaded["climate"].error is None, h.loaded["climate"].error)
    app, st = h.loaded["climate"].app, h.store_of("climate")
    data = lambda hx="0501": app.data_fn(h._context(app, hx))  # noqa: E731

    r = h.bind("0501", "climate", {"title": "Patio"})
    check("without a sensor it says what to do", r.get("ok") and not data()["ready"], (r, data()))
    h.change_config("0501", {"temp": "20.4"})
    check("a first reading shows at once", h.refresh("0501").get("pushed") and data()["temp"] == 20, data())
    h.update_now("0501")

    def later(minutes, **values):
        clock[0] += timedelta(minutes=minutes)
        if values:
            h.change_config("0501", {k: str(v) for k, v in values.items()})
            if h.refresh("0501").get("pushed"):         # what the server does when a link has news
                return "at once"
        return bool(h.update_now("0501").get("pushed"))

    check("a small change costs no picture", later(40, temp=20.9) is False, data())
    check("a whole degree does", later(5, temp=21.6) is True and data()["temp"] == 22, data())
    check("but not within half an hour", later(10, temp=25) is False)
    check("then it does", later(20) is True and data()["temp"] == 25, data())
    check("humidity appearing is shown", later(5, humidity=61) is True and data()["humidity"] == 61, data())
    check("2 points of it are not, 3 are", (later(30, humidity=63), later(5, humidity=64)) == (False, True), data())
    check("nothing moved for two hours: the line does", [later(30) for _ in range(4)] == [False] * 3 + [True])
    clock[0] += timedelta(minutes=5)
    h.change_config("0501", {"temp": "25.3"})
    r = h.tapped("0501")
    check("a tap shows the newest now", r.get("pushed") and st.state("0501")["shown"]["temp"] == 25.3, r)

    before, pictures = clock[0], 0
    for k in range(24 * 12):                            # a day, up and down 6 degrees, with noise
        t = 24 + 6 * math.sin(k / 288 * 2 * math.pi) + (0.2 if k % 2 else -0.2)
        pictures += later(5, temp=round(t, 1)) is not False
    d = data()
    check("a day costs a picture an hour at most", 12 <= pictures <= 26, pictures)
    check("the line is a day long, with its ends", len(d["values"]) == 49 and None not in d["values"]
          and 17 <= d["low"] <= 19 and 29 <= d["high"] <= 31, d)
    check("four quarters of the day are marked", [x for x in d["labels"] if x] and
          len([x for x in d["labels"] if x]) in (4, 5) and set(filter(None, d["labels"])) <= {"0h", "6h", "12h", "18h"},
          d["labels"])
    h.set_config("0501", {**h.settings_of("0501"), "clock": "12", "unit": "F", "temp": "-3.4"})
    h.tapped("0501")
    check("am and pm", "noon" in data()["labels"] and data()["at"].endswith("M"), data())
    check("below zero", data()["temp"] == -3, data())
    page = h.page_blocks(app, h._context(app, "0501"))
    check("the phone page has the unit", any("-3.4 °F" in str(b) for b in page), page)
    for config in ({"temp": "104", "humidity": "100"}, {"temp": "-22.5", "title": "The greenhouse at the back"}, {}):
        for hx in ("0501", "0A22", "0A74"):
            h.bind(hx, "climate", config)
            h.update_now(hx)
    bad = [(r["display"], r["error"], r["cut"]) for r in h.sizes("climate", "0501") if r["error"] or r["cut"]]
    check("every value fits", not bad and not _layout_noise(h, "climate"), (bad, _layout_noise(h, "climate")))
    h.close()
    s.close()


def test_layout_apps(tmp: Path) -> None:
    print("apps drawn with an InkLayout")
    from shelfkit.inkservices.host import AppHost
    root = tmp / "layout-apps"
    write_app(root, "lay", """
from shelfkit.inkservices import InkApp
app = InkApp("lay", layout="layout.xml")

@app.data
def data(tag):
    return {"n": tag.data.get("n", 0), "who": tag.alias}

@app.button("Add")
def add(tag):
    tag.data["n"] = tag.data.get("n", 0) + 1
""")
    (root / "lay" / "layout.xml").write_text(
        '<screen><text size="24">{{ data.who }}: {{ data.n }}</text>'
        '<text>{{ data.nothing }}</text></screen>', encoding="utf-8")
    write_app(root, "badlay", """
from shelfkit.inkservices import InkApp
app = InkApp("badlay", layout="layout.xml")
""")
    (root / "badlay" / "layout.xml").write_text("<screen><txt>x</txt></screen>",
                                                encoding="utf-8")
    write_app(root, "nolay", """
from shelfkit.inkservices import InkApp
app = InkApp("nolay", layout="missing.xml")
""")

    s = store_mod.Store(tmp / "lay.db")
    calls = []
    h = AppHost(s, enqueue=lambda *a, **k: calls.append(a) or {"ok": True},
                tag_info=lambda hx: {"alias": "Shelf"}, root=root, image_dir=tmp / "lay-img")
    check("layout app loads", h.loaded["lay"].error is None, h.loaded["lay"].error)
    r = h.bind("0101", "lay")
    check("layout app pushes", r.get("ok") and len(calls) == 1, r)
    result = h.layout_result("0101")
    check("data function feeds the layout", "Shelf: 0" in result.boxes, result.boxes)
    h.run_action("0101", "add")
    check("action re-renders the layout", "Shelf: 1" in h.layout_result("0101").boxes)
    check("layout warnings go to the app log",
          any("data.nothing" in line for _, line in h.log("lay")), h.log("lay"))

    r = h.bind("0102", "badlay")
    check("layout errors stop the push", r.get("ok") is False and len(calls) == 2
          and "txt" in r.get("error", ""), r)
    r = h.bind("0103", "nolay")
    check("missing layout file is reported", r.get("ok") is False
          and "missing.xml" in r.get("error", ""), r)
    h.close()
    s.close()


def test_wiring(tmp: Path) -> None:
    print("server wiring")
    import subprocess

    from PIL import Image

    from shelfkit.app import App
    from shelfkit.serial_link import PortSpec

    png = tmp / "plain.png"
    Image.new("RGB", (152, 296), "white").save(png)
    s = store_mod.Store(tmp / "wiring.db")
    a = App([PortSpec("hub", "INKTEST")], False, store=s)    # a hub port, never opened
    try:
        a.enqueue("image", 0x0101, "app x", path=str(png), source="app")
        a.enqueue("image", 0x0101, "app x", path=str(png), source="app")
        a.enqueue("image", 0x0101, "manual", path=str(png))
        a.enqueue("image", 0x0102, "app x", path=str(png), source="app")
        pending = [j for j in a.queue if j["state"] == "pending"]
        mine = [j for j in pending if j["addr"] == 0x0101]
        check("app pushes supersede each other", len(mine) == 2, [j["label"] for j in mine])
        check("manual push untouched", any(j["label"] == "manual" for j in mine))
        check("other tags untouched", any(j["addr"] == 0x0102 for j in pending))

        root = tmp / "wiring-apps"
        write_app(root, "ctr", HOST_APPS["ctr"])
        host = a.start_inkservices(root=root, image_dir=tmp / "wiring-img")
        check("App has an inkhost", a.inkhost is host)
        a.tag_meta[0x0101] = {"alias": "Shelf 1", "notes": "n"}
        info = a.ink_tag_info("0101")
        check("tag info from the App", info["alias"] == "Shelf 1" and "display" in info, info)
        r = host.bind("0101", "ctr")
        check("binding through the App queues an image", r.get("ok") and any(
            j["label"] == "app ctr" for j in a.queue if j["addr"] == 0x0101), r)

        host.run_action("0101", "add")
        a.tags[0x0101] = 1
        a._rename_tag(0x0101, 0x0105)
        check("tag rename reaches the app's data",
              host.store_of("ctr").state("0105").get("n") == 1)
        a.tags[0x0105] = 1
        a.forget_tags(["0105"])
        check("forgetting a tag reaches the app's data",
              host.store_of("ctr").state("0105") == {})
    finally:
        if a.inkhost:
            a.inkhost.close()
        s.close()

    out = tmp / "h.png"
    run = subprocess.run([sys.executable, "-m", "shelfkit.inkservices", "render", "hello",
                          "--out", str(out)], cwd=SERVER, capture_output=True, text=True)
    check("render CLI", run.returncode == 0 and out.is_file()
          and Image.open(out).size == (152, 296), run.stderr[-300:])


def test_web(tmp: Path) -> None:
    print("http routes")
    import base64
    import json
    import threading
    import urllib.error
    import urllib.request

    from shelfkit import webapp
    from shelfkit.app import App
    from shelfkit.serial_link import PortSpec

    s = store_mod.Store(tmp / "web.db")
    a = App([PortSpec("hub", "INKWEB")], False, store=s)
    root = tmp / "web-apps"
    write_app(root, "ctr", HOST_APPS["ctr"])
    a.start_inkservices(root=root, image_dir=tmp / "web-img")
    server = webapp.make_server(a, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                     daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def get(path):
        with urllib.request.urlopen(base + path, timeout=10) as res:
            return res.status, res.headers.get("Content-Type"), res.read()

    def post(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return json.loads(res.read())
        except urllib.error.HTTPError as exc:
            return json.loads(exc.read())

    try:
        status, _, body = get("/inkapps.html")
        check("development page served", status == 200 and b"Layout playground" in body)
        listing = json.loads(get("/api/inkapps")[2])
        check("apps listed", [x["id"] for x in listing["apps"]] == ["ctr"], listing)
        status, ctype, png = get("/api/inkapps/preview.png?app=ctr&tag=0101")
        check("preview png", ctype == "image/png" and png[:4] == b"\x89PNG")
        r = post("/api/inkapps/bind", {"tag": "0101", "app": "ctr"})
        check("bind over http", r.get("ok"), r)
        r = post("/api/inkapps/action", {"tag": "0101", "action": "add"})
        check("action over http", r.get("ok") and r.get("pushed"), r)
        r = post("/api/inkapps/action", {"tag": "zz", "action": "add"})
        check("bad tag refused", "hex" in r.get("error", ""), r)
        r = post("/api/layout/render", {"layout": "<screen><text>Hi</text></screen>"})
        check("layout render over http", r.get("ok") and r["size"] == [152, 296]
              and base64.b64decode(r["png"])[:4] == b"\x89PNG" and "Hi" in r["boxes"], r)
        r = post("/api/layout/render", {"layout": "<screen><nope/></screen>"})
        check("layout errors come back as diagnostics", r.get("ok") is False
              and r["diagnostics"][0]["level"] == "error", r)
        displays_ = json.loads(get("/api/layout/displays")[2])
        check("display presets over http", displays_["default"] == "vusion-2.6-bwr")
        data = json.loads(get("/api/inkapps/data?app=ctr")[2])
        check("app data over http", data.get("ok") and data["tags"][0]["hex_id"] == "0101"
              and data["tags"][0]["state"].get("n") == 1, data)
        src = json.loads(get("/api/inkapps/source?app=ctr")[2])
        check("app source over http", src["files"][0]["name"] == "app.py"
              and "InkApp" in src["files"][0]["text"], src)
        try:
            get("/api/inkapps/source?app=..")
            check("source of an unknown app refused", False)
        except urllib.error.HTTPError as exc:
            check("source of an unknown app refused", exc.code == 404)
        status, _, body = get("/")
        check("main page has the Apps screen", b'data-screen="apps"' in body
              and b'"apps.js":' in body)       # app.js loads it, under this version
        status, ctype, body = get("/apps.js")
        check("apps.js served", status == 200 and "javascript" in ctype and b"renderApps" in body)
        status, ctype, body = get("/api/layout/skill")
        check("skill file over http", "markdown" in ctype and body.startswith(b"---\nname: "))
    finally:
        server.shutdown()
        server.server_close()
        a.inkhost.close()
        s.close()


def test_phone(tmp: Path) -> None:
    print("tag pages (what an NFC tap opens), on the main server")
    import http.client
    import json
    import threading
    import urllib.parse

    from shelfkit import webapp
    from shelfkit.app import App
    from shelfkit.serial_link import PortSpec

    s = store_mod.Store(tmp / "phone.db")
    a = App([PortSpec("hub", "INKPHONE")], False, store=s)
    root = tmp / "phone-apps"
    write_app(root, "ctr", HOST_APPS["ctr"])
    host = a.start_inkservices(root=root, image_dir=tmp / "phone-img")
    a.tag_meta[0x0101] = {"alias": "Pill strip"}
    server = webapp.make_server(a, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                     daemon=True).start()
    port = server.server_address[1]

    def req(method, path, body=None, headers=None, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        hdrs = {"Host": f"127.0.0.1:{port}", **(headers or {})}
        if body is not None:
            body = urllib.parse.urlencode(body)
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(method, path, body=body, headers=hdrs)
        res = conn.getresponse()
        out = (res.status, res.getheader("Location"), res.getheader("Content-Type"), res.read())
        headers_ = dict(res.getheaders())
        conn.close()
        return (out, headers_) if raw else out

    def state():
        return host.store_of("ctr").state("0101")

    try:
        status, loc, _, _ = req("GET", "/tag/0101")
        check("links are relative, so a proxy may mount them anywhere",
              status == 303 and loc == "0101/view", (status, loc))
        status, _, _, body = req("GET", "/tag/0101/view")
        check("unbound tag gets a friendly page", status == 200 and b"no app" in body.lower()
              and b"0101" in body, body[:200])

        host.bind("0101", "ctr")
        status, loc, _, _ = req("GET", "/tag/0101")
        check("opening the tag's link runs on_open, then redirects",
              status == 303 and (loc or "").startswith("0101/view")
              and state().get("opened") == 1, (status, loc))
        status, loc, _, _ = req("GET", "/tag/0101/")
        check("a trailing slash works too", status == 303 and (loc or "").startswith("view"), loc)
        check("a second open within the debounce counts once", state().get("opened") == 1)

        (status, _, _, body), hdrs = req("GET", "/tag/0101/view", raw=True)
        page = body.decode()
        check("view page shows the app and its controls", status == 200
              and "Counter" in page and 'value="add"' in page and "Pill strip" in page
              and 'name="value"' in page, page[:300])
        check("view page needs no script", "<script" not in page)
        check("view page uses relative links only", 'action="do"' in page
              and "src='screen.png" in page and "/tag/" not in page, page[:600])
        csp = hdrs.get("Content-Security-Policy", "")
        check("view page is locked down", "script-src" not in csp and "default-src 'none'" in csp
              and "form-action 'self'" in csp and "frame-ancestors 'none'" in csp, csp)
        check("referrer policy keeps the form's Origin",
              hdrs.get("Referrer-Policy", "").lower() not in ("", "no-referrer"), hdrs)

        status, loc, _, _ = req("POST", "/tag/0101/do", {"action": "add"})
        check("a button press runs the action and redirects back",
              status == 303 and (loc or "").startswith("view?") and state().get("n") == 1,
              (status, loc))
        req("POST", "/tag/0101/do", {"action": "label", "value": "Hi there"})
        check("text is passed to the action", state().get("label") == "Hi there")
        status, _, _, body = req("GET", "/tag/0101/" + loc)
        check("the result is shown after the redirect", status == 200 and b"next check-in" in body,
              body[:400])
        status, _, ctype, png = req("GET", "/tag/0101/screen.png")
        check("current screen as png", status == 200 and png[1:4] == b"PNG")

        status, _, _, _ = req("POST", "/tag/0101/do", {"action": "add"},
                              {"Origin": "http://evil.example"})
        check("cross-site post refused", status == 403 and state().get("n") == 1)
        status, _, _, _ = req("POST", "/tag/0101/do", {"action": "add"},
                              {"Origin": f"http://127.0.0.1:{port}"})
        check("the page's own post is accepted", status == 303 and state().get("n") == 2, status)
        status, _, _, _ = req("POST", "/tag/0101/do", {"action": "add"},
                              {"Origin": "https://shelf.example.org",
                               "X-Forwarded-Host": "shelf.example.org"})
        check("a post through a reverse proxy is accepted", status == 303
              and state().get("n") == 3, status)

        status, loc, _, _ = req("GET", "/t/0101")
        check("old /t/ links still work", status == 301 and loc == "../tag/0101", (status, loc))
        status, loc, _, _ = req("GET", "/t/0101/view")
        check("old /t/ links keep their page", loc == "../../tag/0101/view", loc)
        for path in ("/tag/zzzz", "/tag/0101/x", "/tag/0101/view/x", "/tag/"):
            status, _, _, _ = req("GET", path)
            check(f"{path} is not a tag page", status == 404, status)
        status, _, _, _ = req("POST", "/tag/0101/view", {"action": "add"})
        check("only /do takes a post", status in (404, 405) and state().get("n") == 3, status)

        listing = json.loads(req("GET", "/api/inkapps")[3])
        check("the admin side is on the same server", listing["apps"][0]["id"] == "ctr")
        check("without a public address the links point at this server",
              listing["phone_base"].startswith("http://") and listing.get("phone_base_local"),
              listing.get("phone_base"))
        r = a.set_prefs({"public_url": "https://shelf.example.org/home/"})
        listing = json.loads(req("GET", "/api/inkapps")[3])
        check("the public address from Settings is used for the links",
              listing["phone_base"] == "https://shelf.example.org/home"
              and not listing.get("phone_base_local"), (r, listing.get("phone_base")))
        r = a.set_prefs({"public_url": "javascript:alert(1)"})
        check("a public address must be an http(s) URL",
              a.prefs["public_url"] == "https://shelf.example.org/home", (r, a.prefs))
    finally:
        server.shutdown()
        server.server_close()
        host.close()
        s.close()


def test_manage(tmp: Path) -> None:
    print("managing apps (disable, enable, grid, New app wizard)")
    from shelfkit.inkservices import scaffold
    from shelfkit.inkservices.host import AppHost
    root = tmp / "manage-apps"
    write_app(root, "ctr", HOST_APPS["ctr"])
    s = store_mod.Store(tmp / "manage.db")
    calls = []
    h = AppHost(s, enqueue=lambda *a, **k: calls.append(a) or {"ok": True},
                tag_info=lambda hx: {"alias": "A1", "notes": None, "battery": 3.0, "display": None},
                root=root, image_dir=tmp / "manage-img")
    entry = {a["id"]: a for a in h.apps()}["ctr"]
    check("an app has an install date", isinstance(entry.get("installed_at"), (int, float)))
    check("an app is enabled at first", entry.get("disabled") is False)

    h.bind("0101", "ctr")
    r = h.disable("ctr")
    check("disable stops it on its tags", r.get("stopped") == ["0101"]
          and s.app_binding("0101") is None, r)
    entry = {a["id"]: a for a in h.apps()}["ctr"]
    check("a disabled app is listed, with its title", entry["disabled"]
          and entry["title"] == h.store.setting("inkapps.disabled")["ctr"]["title"], entry)
    check("a disabled app cannot be bound", not h.bind("0101", "ctr").get("ok"))
    h.reload()
    check("a disabled app stays disabled after reload", h.loaded["ctr"].disabled
          and h.loaded["ctr"].app is None)
    r = h.enable("ctr")
    check("enable loads it again", r.get("ok") and h.loaded["ctr"].app is not None, r)
    check("an enabled app can be bound", h.bind("0101", "ctr").get("ok"))

    r = h.set_layout(["ctr", {"id": "g1", "name": "  Daily ", "apps": ["a", "ctr", "b"]}, 5])
    check("grid saved, a duplicate id and junk dropped",
          r.get("layout") == ["ctr", {"id": "g1", "name": "Daily", "apps": ["a", "b"]}], r)
    check("grid read back", h.layout() == r["layout"])
    check("grid must be a list", not h.set_layout({"x": 1}).get("ok"))

    spec = {"id": "bins", "title": 'Bin "day"', "description": "Which bin goes out",
            "icon": "calendar", "draw": "layout", "timer_minutes": 60, "on_open": True,
            "fields": ["Postcode", "Postcode", "1st street"], "buttons": ["Mark done", "class"]}
    files = scaffold.files(spec)
    check("scaffold writes app.py and layout.xml", sorted(files) == ["app.py", "layout.xml"])
    compile(files["app.py"], "app.py", "exec")
    check("generated app.py compiles", True)
    check("duplicate setting labels get distinct keys",
          '"postcode"' in files["app.py"] and '"postcode_2"' in files["app.py"])
    check("a keyword label becomes a valid name", "def button_class(tag)" in files["app.py"])
    check("an hourly timer is written in hours", "@app.every(hours=1)" in files["app.py"])
    check("a daily timer is written in days",
          "@app.every(days=2)" in scaffold.files({**spec, "timer_minutes": 2880})["app.py"])
    check("the wizard's orientation goes into InkApp(...)", 'orientation="landscape"' in
          scaffold.files({**spec, "orientation": "landscape"})["app.py"]
          and "orientation" not in files["app.py"])
    check("odd minutes stay minutes",
          "@app.every(minutes=90)" in scaffold.files({**spec, "timer_minutes": 90})["app.py"])
    for bad, why in (({**spec, "id": "Bad Id"}, "id"), ({**spec, "title": " "}, "title"),
                     ({**spec, "icon": "nope"}, "icon"), ({**spec, "draw": "x"}, "draw"),
                     ({**spec, "timer_minutes": "x"}, "timer"),
                     ({**spec, "timer_minutes": 31 * 1440}, "timer over 30 days")):
        try:
            scaffold.files(bad)
            check(f"scaffold rejects a bad {why}", False)
        except scaffold.SpecError:
            check(f"scaffold rejects a bad {why}", True)

    r = h.create(spec, dry_run=True)
    check("dry run returns files, writes nothing", r.get("ok") and "app.py" in r["files"]
          and not (root / "bins").exists(), r)
    r = h.create(spec)
    check("create writes the folder and loads the app", r.get("ok") and r.get("error") is None
          and (root / "bins" / "app.py").is_file() and h.loaded["bins"].app is not None, r)
    check("created app keeps its icon", {a["id"]: a for a in h.apps()}["bins"]["icon"] == "calendar")
    check("create refuses an existing folder", not h.create(spec).get("ok"))
    png = h.preview_png("bins", "0202")
    check("the new layout app draws", png[:4] == b"\x89PNG")
    r = h.bind("0202", "bins")
    check("the new app runs on a tag", r.get("ok"), r)
    check("its button works", h.run_action("0202", "mark-done").get("ok"),
          [c["id"] for c in h.loaded["bins"].app.describe()["controls"]])
    check("its tap works", h.opened("0202").get("ok"))

    r = h.create({"id": "drawn", "title": "Drawn", "draw": "python", "on_open": True,
                  "fields": ["Name"], "buttons": ["Go"]})
    check("a Python-drawn app is created and draws", r.get("ok") and r.get("error") is None
          and h.preview_png("drawn", "0303")[:4] == b"\x89PNG", r)
    h.close()
    s.close()


def test_develop(tmp: Path) -> None:
    print("develop screen and AI services")
    import json
    import threading
    import time as _time
    import urllib.error
    import urllib.request

    from shelfkit import ai, webapp
    from shelfkit.inkservices import develop as develop_mod
    from shelfkit.app import App
    from shelfkit.serial_link import PortSpec

    s = store_mod.Store(tmp / "dev.db")
    a = App([PortSpec("hub", "INKDEV")], False, store=s)
    root = tmp / "dev-apps"
    write_app(root, "lay", """
from shelfkit.inkservices import InkApp
app = InkApp("lay", layout="layout.xml")
app.config_field("who", label="Who", default="you")

@app.data
def data(tag):
    return {"n": tag.data.get("n", 0), "who": tag.config["who"]}

@app.button("Add")
def add(tag):
    tag.data["n"] = tag.data.get("n", 0) + 1

@app.button("Peek")
def peek(tag):
    tag.data["peek"] = [tag.var("city", "-"), tag.secret("k")]

@app.page
def page(tag):
    return [{"heading": "Count"}, ("n", tag.data.get("n", 0)), "hi <b>there</b>",
            {"link": "Docs", "url": "https://example.org/x"}]

@app.on_open
def opened(tag):
    tag.data["n"] = tag.data.get("n", 0) + 10
""")
    (root / "lay" / "layout.xml").write_text(
        '<screen><text size="24">{{ data.who }}: {{ data.n }}</text></screen>', encoding="utf-8")
    a.start_inkservices(root=root, image_dir=tmp / "dev-img")
    server = webapp.make_server(a, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                     daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def get(path):
        try:
            with urllib.request.urlopen(base + path, timeout=10) as res:
                return json.loads(res.read())
        except urllib.error.HTTPError as exc:
            return json.loads(exc.read())

    def post(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return json.loads(res.read())
        except urllib.error.HTTPError as exc:
            return json.loads(exc.read())

    def wait(job):
        for _ in range(200):
            view = get(f"/api/dev/agent?job={job}")
            if view["status"] != "running":
                return view
            _time.sleep(0.05)
        return view

    real_ask = ai.ask
    try:
        # Settings > AI services
        r = get("/api/ai")
        check("the AI services listed", [p["id"] for p in r["providers"]]
              == ["claude-code", "vibe", "antigravity", "anthropic", "openai", "deepseek", "mistral"] and r["default"] is None, r)
        r = post("/api/ai/account", {"provider": "mistral", "api_key": "sk-test-abcd1234",
                                     "model": "mistral-large-latest"})
        m = next(p for p in r["providers"] if p["id"] == "mistral")
        check("a key is stored and only its end comes back", m["has_key"]
              and m["key_hint"] == "…1234" and "sk-test" not in json.dumps(r), m)
        check("the only service with a key is the default", r["default"] == "mistral", r)
        check("a first key turns the service on", m["enabled"], m)
        r = post("/api/ai/account", {"provider": "openai", "model": "gpt 5!"})
        check("a bad model name is refused", "model" in r.get("error", ""), r)
        r = post("/api/ai/account", {"provider": "nope", "api_key": "x"})
        check("an unknown service is refused", "unknown" in r.get("error", ""), r)
        r = post("/api/ai/account", {"provider": "mistral", "model": "codestral-latest"})
        m = next(p for p in r["providers"] if p["id"] == "mistral")
        check("changing the model keeps the key", m["has_key"] and m["model"] == "codestral-latest", m)
        r = post("/api/ai/token", {"name": "wx_key", "value": "token-9876", "note": "weather"})
        check("an API token is stored, masked", r["tokens"] == [{"name": "wx_key", "hint": "…9876",
              "note": "weather", "at": r["tokens"][0]["at"]}], r)
        check("apps read a token with tag.token()", a.inkhost._context(
              a.inkhost._app("lay"), "0101").token("wx_key") == "token-9876")
        r = post("/api/ai/token", {"name": "9bad", "value": "x"})
        check("a bad token name is refused", "starts with a letter" in r.get("error", ""), r)
        r = post("/api/ai/token", {"name": "wx_key", "remove": True})
        check("a token can be removed", r["tokens"] == [], r)
        check("the key is kept server side",
              s.setting(ai.ACCOUNTS_KEY)["mistral"]["api_key"] == "sk-test-abcd1234")

        # files, virtual tag
        r = get("/api/dev/files?app=lay")
        check("develop lists the app's files",
              [f["name"] for f in r["files"]] == ["app.py", "layout.xml"], r)
        check("an unknown app is refused", "no app" in get("/api/dev/files?app=zz").get("error", ""))
        r = post("/api/dev/virtual", {"app": "lay", "do": "draw"})
        check("virtual tag draws", r.get("ok") and r["png"] and r["data"] == {"n": 0, "who": "you"}, r)
        r = post("/api/dev/virtual", {"app": "lay", "do": "action", "action": "add"})
        check("virtual tag runs a button", r.get("ok") and r["data"]["n"] == 1, r)
        check("@app.page adds a heading, facts, text and links to the phone page, escaped",
              "<h2>Count</h2>" in (r.get("phone") or "") and "<th>n</th><td>1</td>" in r["phone"]
              and "hi &lt;b&gt;there&lt;/b&gt;" in r["phone"] and "href='https://example.org/x'" in r["phone"],
              (r.get("phone") or "")[-700:])
        check("the phone page comes along, as a phone would show it", "<form" in (r.get("phone") or "")
              and "data:image/png;base64," in r["phone"] and "Done." in r["phone"], (r.get("phone") or "")[:200])
        r = post("/api/dev/virtual", {"app": "lay", "do": "open"})
        check("virtual tag simulates an NFC tap", r.get("ok") and r["data"]["n"] == 11, r)
        r = post("/api/dev/virtual", {"app": "lay", "do": "config", "config": {"who": "Oz"}})
        check("virtual tag settings", r["data"]["who"] == "Oz", r)
        r = post("/api/dev/virtual", {"app": "lay", "do": "draw", "now": "2026-12-24T08:00"})
        check("pretend time", r["now"] == "2026-12-24T08:00", r)
        check("the virtual tag is never bound or pushed", s.app_binding("FFF0") is None
              and not (tmp / "dev-img" / "FFF0.png").exists())
        r = post("/api/dev/virtual", {"app": "lay", "do": "reset"})
        check("virtual tag reset", r["data"] == {"n": 0, "who": "you"}, r)

        # the app's own settings: variables and secrets, read at run time, secrets kept from the AI
        r = post("/api/dev/virtual", {"app": "lay", "do": "action", "action": "peek"})
        check("unset variables and secrets give the default and None", r["state"]["peek"] == ["-", None], r["state"])
        post("/api/dev/settings", {"app": "lay", "kind": "var", "name": "city", "value": "Utrecht"})
        r = post("/api/dev/settings", {"app": "lay", "kind": "secret", "name": "k", "value": "s3cret-value-9876"})
        check("a secret is shown masked", r.get("secrets") and r["secrets"][0]["hint"] == "…9876"
              and "value" not in r["secrets"][0], r)
        r = post("/api/dev/virtual", {"app": "lay", "do": "action", "action": "peek"})
        check("the app reads its variable and secret", r["state"]["peek"] == ["Utrecht", "s3cret-value-9876"], r["state"])
        ctx = develop_mod._context_text(a.inkhost, s, "lay", {})
        check("the AI sees the variable and the secret's name, never its value",
              "Utrecht" in ctx and "names only): k" in ctx and "s3cret" not in ctx, ctx[-600:])
        r = post("/api/dev/settings", {"app": "lay", "kind": "var", "name": "1bad", "value": "x"})
        check("a bad setting name is refused", "error" in r, r)
        post("/api/dev/settings", {"app": "lay", "kind": "secret", "name": "k", "remove": True})
        r = post("/api/dev/virtual", {"app": "lay", "do": "action", "action": "peek"})
        check("a removed secret is gone", r["state"]["peek"] == ["Utrecht", None], r["state"])
        post("/api/dev/virtual", {"app": "lay", "do": "reset"})


        # save, checkpoints, revert
        r = post("/api/dev/save", {"app": "lay",
                                   "files": {"layout.xml": "<screen><text>New</text></screen>"}})
        check("save writes and checkpoints", r.get("ok")
              and r["checkpoint"]["files"] == ["app.py", "layout.xml"], r)
        cps = get("/api/dev/checkpoints?app=lay")["checkpoints"]
        check("checkpoint listed", len(cps) == 1, cps)
        r = post("/api/dev/save", {"app": "lay", "files": {"../evil.py": "x"}})
        check("a path outside the app is refused", "not a file name" in r.get("error", ""), r)
        r = post("/api/dev/revert", {"app": "lay", "id": cps[0]["id"]})
        text = (root / "lay" / "layout.xml").read_text(encoding="utf-8")
        check("revert restores the files", r.get("ok") and "data.who" in text, text)

        # the agent, with the AI faked: no real API call
        seen = []

        def fake_ask(store, system, messages, **kw):
            seen.append((system, messages))
            return {"text": json.dumps({
                "summary": "Bigger count", "plan": ["make the number big"],
                "files": {"layout.xml": '<screen><text size="40">{{ data.n }}</text></screen>'},
                "question": None, "suggestions": ["Add a title " + "with several words " * 30]}),
                "provider": "mistral", "label": "Mistral", "model": "codestral-latest",
                "usage": {"output": 10}, "seconds": 0.1}
        ai.ask = fake_ask
        job = post("/api/dev/agent", {"app": "lay", "prompt": "make the number bigger"})["job"]
        view = wait(job)
        check("the agent proposes a change", view["status"] == "proposed"
              and view["proposal"]["stats"][0]["name"] == "layout.xml" and view["preview"],
              view.get("steps"))
        check("the AI is told what the ShelfKit system is", "THE SHELFKIT SYSTEM" in seen[0][0]
              and "def server(self)" in seen[0][0] and "Do you mean the ShelfKit server" in seen[0][0])
        check("a long suggestion is cut between words, and says so", len(view["suggestions"][0]) <= 240
              and view["suggestions"][0].endswith(("with\u2026", "several\u2026", "words\u2026")), view["suggestions"])
        check("the AI saw the files and the InkLayout reference", "InkLayout" in seen[0][0]
              and "data.who" in seen[0][1][-1]["content"])
        check("a proposal is not written until accepted",
              "data.who" in (root / "lay" / "layout.xml").read_text(encoding="utf-8"))
        r = post("/api/dev/agent/apply", {"job": job})
        check("accept writes the proposal", r.get("ok") and 'size="40"' in
              (root / "lay" / "layout.xml").read_text(encoding="utf-8"), r)
        check("accept checkpoints first",
              len(get("/api/dev/checkpoints?app=lay")["checkpoints"]) == 3)

        def bad_ask(store, system, messages, **kw):
            return {"text": json.dumps({"summary": "oops", "files": {"app.py": "def (:"}}),
                    "provider": "mistral", "label": "Mistral", "model": "m", "usage": {},
                    "seconds": 0}
        ai.ask = bad_ask
        job = post("/api/dev/agent", {"app": "lay", "prompt": "break it"})["job"]
        view = wait(job)
        check("broken Python is flagged, not run", view["proposal"]["broken"]
              and "syntax error" in view["steps"][-1]["detail"], view["steps"])
        check("reject leaves the files", post("/api/dev/agent/reject", {"job": job}).get("ok")
              and "def (:" not in (root / "lay" / "app.py").read_text(encoding="utf-8"))
        # the AI's own errors go back to it: a broken first answer, a fixed second one
        calls = []

        def fixing_ask(store, system, messages, **kw):
            calls.append(messages)
            bad = '<screen><txt>{{ data.n }}</txt></screen>'
            good = '<screen><text size="30">{{ data.n }}</text></screen>'
            return {"text": json.dumps({"summary": "s", "files": {"layout.xml": good if len(calls) > 1 else bad}}),
                    "provider": "mistral", "label": "Mistral", "model": "m", "usage": {}, "seconds": 0}
        ai.ask = fixing_ask
        view = wait(post("/api/dev/agent", {"app": "lay", "prompt": "bigger"})["job"])
        check("layout errors go back to the AI to fix", len(calls) == 2
              and "<txt>" in calls[1][-1]["content"] and view["status"] == "proposed"
              and not view["proposal"]["broken"] and 'size="30"' in view["proposal"]["files"]["layout.xml"],
              [st["title"] for st in view["steps"]])
        # reference pictures: they reach the AI, a follow-up keeps them, a new conversation drops them
        import base64, io
        from PIL import Image as PILImage
        raw = io.BytesIO()
        PILImage.new("RGB", (8, 8), "red").save(raw, "PNG")
        ai.ask = fake_ask
        kinds = []
        for images in ([base64.b64encode(raw.getvalue()).decode()], None, None):
            if len(kinds) == 2:
                post("/api/dev/agent/forget", {"app": "lay"})
            wait(post("/api/dev/agent", {"app": "lay", "prompt": "like this", "images": images})["job"])
            # (the repair rounds add messages after the one with the picture)
            kinds.append(any(isinstance(m["content"], list) and m["content"][0]["type"] == "image"
                             for m in seen[-1][1]))
        check("a reference picture reaches the AI until the conversation starts again",
              kinds == [True, True, False], kinds)
        r = post("/api/dev/agent", {"app": "lay", "prompt": "x", "images": ["AAAA"]})
        check("a file that is no picture is refused", "error" in r, r)
        check("the superseded proposal is not offered", sum(1 for st in view["steps"] if st.get("change")) == 1)
        sys_prompt, first = seen[0][0], seen[0][1][-1]["content"]
        check("the AI gets the runtime rules and the API token names", "HOW AN APP RUNS" in sys_prompt
              and "global API tokens" in first)
        bad_src = ("import nosuchmodule" + chr(10) + "from shelfkit.inkservices import InkApp" + chr(10)
                   + 'app = InkApp("other", layout="x.xml")' + chr(10) + "app.evry(1)" + chr(10))
        found = develop_mod._contract("lay", bad_src, {})
        check("bad app ids, layout files and imports are caught without running app.py",
              len(found) == 4 and any("nosuchmodule" in x for x in found)
              and any("evry" in x for x in found), found)
        post("/api/dev/agent/reject", {"job": view["id"]})
        r = post("/api/dev/agent", {"app": "lay", "prompt": ""})
        check("an empty prompt is refused", "say what" in r.get("error", ""), r)
        check("parse_json reads a fenced reply",
              ai.parse_json('Sure:\n```json\n{"a": 1}\n```') == {"a": 1})
        # files: a new one is written by saving it; delete removes one, never app.py
        post("/api/dev/save", {"app": "lay", "files": {"notes.md": "# notes"}})
        r = post("/api/dev/delete", {"app": "lay", "file": "notes.md"})
        check("delete removes a file, with a checkpoint first", r.get("ok") and r.get("checkpoint")
              and not (root / "lay" / "notes.md").exists(), r)
        r = post("/api/dev/delete", {"app": "lay", "file": "app.py"})
        check("app.py cannot be deleted", "error" in r and (root / "lay" / "app.py").exists(), r)
        cid = get("/api/dev/checkpoints?app=lay")["checkpoints"][0]["id"]
        post("/api/dev/save", {"app": "lay", "files": {"extra.md": "x"}})
        post("/api/dev/revert", {"app": "lay", "id": cid})
        check("revert removes files added since and never copies the checkpoint's record",
              not (root / "lay" / "extra.md").exists() and not (root / "lay" / "checkpoint.json").exists())

        # the agent changes settings too: variables at once, secrets typed by the owner on accept
        def settings_ask(store, system, messages, **kw):
            seen.append((system, messages))
            app_py = (root / "lay" / "app.py").read_text(encoding="utf-8").replace(
                'tag.secret("k")', 'tag.secret("k"), tag.secret("forecast_key")')
            return {"text": json.dumps({"summary": "use a city", "files": {"app.py": app_py},
                                        "settings": {"vars": {"city": "Delft"},
                                                     "secrets": {"weather_key": "", "given": "typed-in-prompt-1234"}}}),
                    "provider": "mistral", "label": "Mistral", "model": "m", "usage": {}, "seconds": 0}
        ai.ask = settings_ask
        seen.clear()
        view = wait(post("/api/dev/agent", {"app": "lay", "prompt": "use Delft; my key is typed-in-prompt-1234"})["job"])
        sett = (view.get("proposal") or {}).get("settings") or {}
        check("the agent proposes variables and secrets with its files",
              view["status"] == "proposed" and sett.get("vars") and sett["vars"][-1]["new"] == "Delft"
              and {x["name"]: x["action"] for x in sett["secrets"]} == {"weather_key": "ask", "given": "set",
                                                                        "forecast_key": "ask", "k": "ask"},
              view.get("proposal"))
        check("a secret the code reads but nobody has is asked for",
              any(x["name"] == "forecast_key" and x.get("why") for x in sett.get("secrets", [])), sett)
        check("secret values never appear in the job the browser sees",
              "typed-in-prompt-1234" not in json.dumps({k: v for k, v in view.items() if k != "prompt"}))
        check("the AI is told how to change settings and the phone page",
              '"settings"' in seen[0][0] and "@app.page" in seen[0][0])
        r = post("/api/dev/agent/apply", {"job": view["id"], "secrets": {"weather_key": "typed-by-owner-5678"}})
        st = get("/api/dev/settings?app=lay")
        check("accept applies the variables and secrets",
              {v["name"]: v["value"] for v in st["vars"]}.get("city") == "Delft"
              and {x["name"] for x in st["secrets"]} >= {"weather_key", "given"}
              and r.get("missing_secrets") == ["forecast_key", "k"], (r, st))
        check("the conversation history keeps no secret value",
              "typed-in-prompt-1234" not in json.dumps(develop_mod._HISTORY.get("lay", [])))
        check("the app reads the secret it was given", a.inkhost._context(a.inkhost._app("lay"), "FFF0")
              .secret("weather_key") == "typed-by-owner-5678")

        # Settings › Develop: capabilities, permissions, skill files
        cfg = get("/api/dev/config")
        check("develop settings start as the agent always worked", cfg["file_types"] == cfg["file_types_all"]
              and cfg["allow_network"] and cfg["allow_settings"] and cfg["repair_rounds"] == 2
              and all(cfg["parts"].values()) and cfg["size"]["chars"] > 20000, cfg)
        check("the services that can search are listed",
              [x["id"] for x in cfg["services"] if x["search"]] == ["claude-code", "anthropic", "openai", "deepseek"],
              cfg["services"])
        r = post("/api/dev/config", {"set": {"file_types": ["md"]}})
        check("refusing both .py and .xml is not allowed", "at least" in r.get("error", ""), r)
        r = post("/api/dev/config", {"set": {"web_domains": "https://Docs.Python.org/, open-meteo.com"}})
        check("allowed sites are cleaned", r.get("web_domains") == ["docs.python.org", "open-meteo.com"], r)
        r = post("/api/dev/config", {"set": {"web_domains": "not a site"}})
        check("a bad site is refused", "error" in r, r)
        r = post("/api/dev/config", {"set": {"nope": 1}})
        check("an unknown setting is refused", "no setting" in r.get("error", ""), r)
        r = get("/api/dev/config/part?id=rules")
        check("a built-in skill file can be viewed", "ANSWER with one JSON object" in r.get("text", "")
              and "@@" not in r["text"], r.get("text", "")[:200])
        r = post("/api/dev/config/skill", {"name": "house style", "text": "Always put the date top right."})
        check("an own skill file is added", r.get("skills") == [{"name": "house style",
              "text": "Always put the date top right.", "enabled": True}], r)
        r = post("/api/dev/config/skill", {"name": "../x", "text": "y"})
        check("a bad skill file name is refused", "error" in r, r)
        post("/api/dev/config", {"set": {"file_types": ["xml", "sprite", "md"], "allow_settings": False,
                                         "allow_network": False, "parts": {"examples": False},
                                         "repair_rounds": 0}})

        def py_ask(store, system, messages, **kw):
            seen.append((system, messages, kw))
            app_py = (root / "lay" / "app.py").read_text(encoding="utf-8")
            return {"text": json.dumps({"summary": "both", "files": {
                "layout.xml": '<screen><text>{{ data.n }}!</text></screen>',
                "app.py": app_py + "\n# fetch_json\n"},
                "settings": {"vars": {"city": "Gouda"}}}),
                "provider": "mistral", "label": "Mistral", "model": "m", "usage": {}, "seconds": 0,
                "searches": []}
        ai.ask = py_ask
        seen.clear()
        view = wait(post("/api/dev/agent", {"app": "lay", "prompt": "change both"})["job"])
        system = seen[0][0]
        check("the agent reads the permissions and the owner's skill file",
              "only .xml .md .sprite" in system and "does not allow network" in system
              and "house style" in system and "Always put the date top right." in system
              and "Working apps to learn from" not in system and '"settings"' in system, system[-1500:])
        check("the effort and search limits reach the AI call",
              seen[0][2].get("effort") == "high" and seen[0][2]["web_search"]["domains"] == ["docs.python.org", "open-meteo.com"],
              seen[0][2])
        check("files of a type that is not allowed are left out of the proposal",
              list((view.get("proposal") or {}).get("files", {})) == ["layout.xml"]
              and any("Left out files" in st["title"] for st in view["steps"]), view.get("steps"))
        check("a settings change is left out when not allowed",
              not (view.get("proposal") or {}).get("settings")
              and any("Left out a settings change" in st["title"] for st in view["steps"]), view.get("steps"))

        def net_ask(store, system, messages, **kw):
            app_py = (root / "lay" / "app.py").read_text(encoding="utf-8")
            return {"text": json.dumps({"summary": "net", "files": {"app.py": app_py + "\n# tag.fetch_json\n"}}),
                    "provider": "mistral", "label": "Mistral", "model": "m", "usage": {}, "seconds": 0}
        post("/api/dev/config", {"set": {"file_types": ["py", "xml"]}})
        ai.ask = net_ask
        view = wait(post("/api/dev/agent", {"app": "lay", "prompt": "fetch"})["job"])
        r = post("/api/dev/agent/apply", {"job": view["id"]})
        check("a change that uses the network cannot be accepted when that is off",
              "network" in r.get("error", "") and "fetch_json" not in (root / "lay" / "app.py").read_text(encoding="utf-8"), r)
        post("/api/dev/config", {"set": {"file_types": cfg["file_types_all"], "allow_settings": True,
                                         "allow_network": True, "parts": {"examples": True}, "repair_rounds": 2}})
        post("/api/dev/config/skill", {"name": "house style", "remove": True})

        # web search: a box on each service whose API searches on its own servers
        r = post("/api/ai/account", {"provider": "mistral", "web_search": True})
        check("a service without its own web search cannot switch it on", "no web search" in r.get("error", ""), r)
        r = post("/api/ai/account", {"provider": "deepseek", "api_key": "sk-deep-00001111", "web_search": True})
        dp = next(p for p in r["providers"] if p["id"] == "deepseek")
        check("DeepSeek's web search box is stored", dp["search"] and dp["web_search"], dp)
        check("search_on follows the box", ai.search_on(s, "deepseek") and not ai.search_on(s, "mistral"))

    finally:
        ai.ask = real_ask
        server.shutdown()
        server.server_close()
        a.inkhost.close()
        s.close()


TESTS = (test_store, test_appstore, test_displays, test_sdk, test_loader, test_host, test_timers, test_history,
         test_pill_app, test_weather_app, test_meds_app, test_slogan_app, test_door_app, test_plant_app, test_climate_app,
         test_layout_apps, test_panels, test_sets, test_wiring, test_web, test_develop, test_manage, test_phone)
PARTS = 4                       # processes at the same time


def run(tests) -> int:
    # a failed test can leave a database open, which Windows will not delete
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        for test in tests:
            started = time.monotonic()
            try:
                test(Path(d))
            except Exception as exc:  # noqa: BLE001 - report and keep going
                check(f"{test.__name__} ran", False, f"{type(exc).__name__}: {exc}")
            print(f"  ({test.__name__}: {time.monotonic() - started:.1f} s)")
    print("FAILED: " + ", ".join(FAILED) if FAILED else "ALL PASS")
    return 1 if FAILED else 0


def main() -> int:
    """Everything, in a few processes at the same time; or only the tests named behind it (plant_app)."""
    names = sys.argv[1:]
    if names:
        chosen = [t for t in TESTS if t.__name__.removeprefix("test_") in names]
        if len(chosen) != len(names):
            print("no such test; there are: " + " ".join(t.__name__.removeprefix("test_") for t in TESTS))
            return 2
        return run(chosen)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    parts = []
    for n in range(PARTS):
        out = tempfile.TemporaryFile()
        mine = [t.__name__.removeprefix("test_") for t in TESTS[n::PARTS]]
        parts.append((out, subprocess.Popen([sys.executable, __file__, *mine], stdout=out, stderr=subprocess.STDOUT, env=env)))
    bad = 0
    for out, process in parts:
        bad += process.wait() != 0
        out.seek(0)
        print(out.read().decode("utf-8", "replace"), end="")
        out.close()
    print("SOME PARTS FAILED" if bad else "ALL PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

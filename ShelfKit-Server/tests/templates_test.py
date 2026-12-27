#!/usr/bin/env python3
"""Tests for templates: label layouts with variables, filled in per tag.

    python ShelfKit-Server/tests/templates_test.py

No pytest, no hardware, no AI account. Exit code 0 = everything passed.
"""

from __future__ import annotations

import base64
import io
import json
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from PIL import Image  # noqa: E402
from shelfkit import ai, inklayout, store as store_mod, webapp  # noqa: E402
from shelfkit.ai import refs  # noqa: E402
from shelfkit.app import App  # noqa: E402
from shelfkit.serial_link import PortSpec  # noqa: E402
from shelfkit.templates import draft  # noqa: E402
from shelfkit.templates.service import (TemplateError, TemplateService, check_value,  # noqa: E402
                                        check_variables, variable_problems, variables_read)

FAILED: list[str] = []
EUROPA, GANYMEDE = "vusion-2.6-bwr", "vusion-7.4-bwry"
LAYOUT = ('<screen padding="6"><col gap="4"><text size="20" fit="shrink">{{ data.product }}</text>'
          '<text size="32">{{ data.price | fixed:2 }}</text>'
          '<text if="data.sale" color="red">SALE</text></col></screen>')
VARS = [{"name": "product", "label": "Product", "type": "text", "default": "Coffee"},
        {"name": "price", "type": "number", "default": 2.5},
        {"name": "sale", "type": "bool", "default": False}]
DRAFT = {"name": "Price", "display": EUROPA, "layout": LAYOUT, "variables": VARS}


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  PASS {name}")
        return
    FAILED.append(name)
    print(f"  FAIL {name}" + (f"  <<< {detail}" if detail is not None else ""))


def refused(fn, *args, **kw) -> str | None:
    try:
        fn(*args, **kw)
    except TemplateError as exc:
        return str(exc)
    return None


class Bench:
    """A service with a queue that only remembers what it was given."""

    def __init__(self, tmp: Path) -> None:
        self.store = store_mod.Store(tmp / "t.db")
        self.sent: list[tuple[int, str]] = []
        self.on_tag: dict[str, str] = {}
        self.refuse = None
        self.display = {"0201": GANYMEDE}
        self.service = TemplateService(self.store, self.enqueue, self.info, self.on_tag.get,
                                       image_dir=tmp / "img")

    def info(self, hex_id):
        return {"alias": None, "display": self.display.get(hex_id, EUROPA)}

    def enqueue(self, kind, addr, label, **params):
        if self.refuse:
            return {"ok": False, "error": self.refuse}
        self.sent.append((addr, params["path"]))
        self.on_tag[f"{addr:04X}"] = Path(params["path"]).name
        return {"ok": True}


def test_variables() -> None:
    print("variables")
    got = check_variables(VARS)
    check("a missing label comes from the name", got[1]["label"] == "Price", got[1])
    num, day = got[1], {"name": "d", "label": "Day", "type": "date"}
    check("numbers from text", check_value(num, "2.50") == 2.5 and check_value(num, "3") == 3)
    check("an empty number is a blank, zero is not",
          check_value(num, "") == "" and check_value(num, "0") == 0)
    for bad in ("abc", "nan", "inf", [1]):
        check(f"number refuses {bad!r}", refused(check_value, num, bad) is not None)
    check("dates", check_value(day, "2026-12-25") == "2026-12-25" and refused(check_value, day, "25/12"))
    choice = {"name": "c", "label": "C", "type": "choice", "options": ["a", "b"]}
    check("choices", check_value(choice, "a") == "a" and refused(check_value, choice, "z"))
    flag = {"name": "f", "label": "F", "type": "bool"}
    check("yes and no", check_value(flag, "no") is False and check_value(flag, True) is True)
    for bad in ([{"name": "Price"}], [{"name": "a b"}], [{"name": "a"}, {"name": "a"}],
                [{"name": "a", "type": "list"}], [{"name": "a", "type": "choice"}], "x"):
        check(f"refused: {bad}", refused(check_variables, bad) is not None)
    check("what a layout reads", variables_read(LAYOUT) == {"product", "price", "sale"})
    check("text that only looks like a variable is not one",
          variables_read("<text>data.nope {{ 'data.no' }}</text>") == set())
    problems = " ".join(p["msg"] for p in variable_problems([LAYOUT], got[:2] + [{"name": "extra"}]))
    check("names on one side only are reported", "data.sale" in problems and "extra" in problems, problems)
    r = inklayout.render("<screen><text>{{ data.p | fixed:2 }}</text></screen>", {"p": 2.5})
    check("fixed:2 keeps the zero of a price", "'2.50'" in r.boxes, r.boxes)


def test_service(tmp: Path) -> None:
    print("templates on tags")
    b = Bench(tmp)
    s = b.service
    t = s.save(DRAFT)
    check("saving sends nothing", b.sent == [] and t["rev"] == 1)
    check("a broken layout is not saved", refused(s.save, {**DRAFT, "layout": "<screen><col>"}))
    check("a panel that takes no pictures is refused", refused(s.save, {**DRAFT, "display": "g1-4.4-bwr"}))

    b.store.bind_app("0101", "hello")
    r = s.apply(["0101", "0102", "0201"], t["id"], {"price": "3.5"})
    check("applied to the tags it fits", r["0101"]["pushed"] and r["0102"]["pushed"], r)
    check("not to another tag size", not r["0201"]["ok"] and b.store.tag_template("0201") is None, r["0201"])
    check("the app the tag had is stopped", b.store.app_binding("0101") is None)
    check("the value has its source", b.store.tag_template("0101")["values"]["price"]["source"] == "manual")

    n = len(b.sent)
    r = s.apply(["0101"], t["id"], {"price": 3.5})
    check("the same picture is not sent twice", r["0101"] == {"ok": True, "pushed": False} and len(b.sent) == n)
    b.on_tag["0101"] = "service-0101.png"
    check("but it is when something else is on the tag", s.apply(["0101"], t["id"], {})["0101"]["pushed"])

    s.set_values(["0101"], {"product": "Tea"}, "stock")
    r = s.apply(["0101", "0102"], t["id"], {"sale": True})
    v1, v2 = (b.store.tag_template(h)["values"] for h in ("0101", "0102"))
    check("fields left alone keep each tag's own value",
          v1["product"] == {**v1["product"], "value": "Tea", "source": "stock"} and "product" not in v2)
    s.set_values(["0101"], {"product": None})
    check("null goes back to the default", "product" not in b.store.tag_template("0101")["values"])

    n = len(b.sent)
    check("an unknown variable is refused", not s.set_values(["0101"], {"prise": 1})["0101"]["ok"])
    check("a tag without a template too", not s.set_values(["0999"], {"price": 1})["0999"]["ok"])
    check("one bad value stops a whole set", refused(s.apply, ["0101", "0102"], t["id"], {"price": "x"})
          and len(b.sent) == n)

    print("changing a template")
    t2 = s.save({**t, "name": "Price tag"})
    check("a new name leaves tags up to date", t2["rev"] == 1)
    t3 = s.save({**t2, "layout": LAYOUT.replace('size="32"', 'size="24"')})
    check("a new layout marks them", sorted(s.listing()["templates"][0]["stale"]) == ["0101", "0102"])
    check("and sends nothing by itself", len(b.sent) == n)
    check("an older copy cannot overwrite it", refused(s.save, {**t2, "layout": LAYOUT}))
    r = s.update(t3["id"])
    check("update redraws them", all(x["pushed"] for x in r.values()) and len(r) == 2
          and not s.listing()["templates"][0]["stale"], r)
    check("and has nothing to do after that", s.update(t3["id"]) == {})
    t4 = s.save({**t3, "variables": [{**VARS[0], "type": "choice", "options": ["Coffee"]}, *VARS[1:]]})
    s.set_values(["0102"], {"price": 9})
    check("a stored value that no longer fits becomes the default", s.update(t4["id"])["0101"]["ok"])

    b.refuse = "port closed"
    before = b.store.tag_template("0101")
    check("a refused push changes nothing", not s.set_values(["0101"], {"price": 77})["0101"]["ok"]
          and b.store.tag_template("0101") == before)
    b.refuse = None
    for i in range(6):
        s.set_values(["0101"], {"price": 100 + i})
    check("old pictures are cleaned up", len(list((tmp / "img").glob("template-0101-*"))) == 3)

    print("one owner per screen")
    b.store.bind_app("0102", "weather")
    check("an app ends the template", b.store.tag_template("0102") is None)
    b.store.rename_tag("0101", "0103")
    check("a renamed tag keeps its template", b.store.tag_template("0103") and not b.store.tag_template("0101"))
    b.store.rename_tag("0103", "0102")
    check("an id that has an app keeps the app", b.store.app_binding("0102") and not b.store.tag_template("0102"))
    s.apply(["0104"], t["id"], {})
    b.store.rename_tag("0102", "0104")
    check("an id that has a template keeps the template",
          b.store.tag_template("0104") and not b.store.app_binding("0104"))
    b.store.forget_tags(["0104"])
    check("a forgotten tag loses it", b.store.tag_template("0104") is None)
    s.apply(["0105"], t["id"], {})
    check("deleting a template frees its tags", s.delete(t["id"]) == ["0105"]
          and b.store.tag_template("0105") is None and s.listing()["templates"] == [])
    b.store.close()

    big = Bench(tmp / "big")
    t = big.service.save({**DRAFT, "display": GANYMEDE,
                          "layout": LAYOUT.replace("<screen", '<screen orientation="landscape"')})
    check('the 7.4" panel works too', big.service.apply(["0201"], t["id"], {})["0201"]["pushed"])
    big.store.close()


def test_history(tmp: Path) -> None:
    print("a number that remembers its last values")
    from types import SimpleNamespace

    from shelfkit import series
    from shelfkit.templates import service as service_mod

    hour, t0 = 3600.0, 1_800_000_000.0
    p = series.add(None, 1, t0, 4, 60)
    p = series.add(p, 2, t0 + 1, 4, 60)
    check("within a step the newest counts", series.read(p, t0, 4, 60) == [None, None, None, 2], p)
    p = series.add(p, 5, t0 + 2 * hour, 4, 60)
    check("a step without news has the value before it", series.read(p, t0 + 3 * hour, 4, 60) == [2, 2, 5, 5], p)
    check("long silence keeps the last value", series.read(p, t0 + 90 * hour, 4, 60) == [5] * 4)
    for i in range(50):
        p = series.add(p, i, t0 + (3 + i) * hour, 4, 60)
    check("it does not grow", len(p) <= 5, len(p))

    var = {"name": "t", "type": "number", "default": 20, "keep": 4, "every": 60}
    check("kept with the variable", (check_variables([var])[0]["keep"], check_variables([var])[0]["every"]) == (4, 60))
    check("not for text, nor when it is off", "keep" not in check_variables([{**var, "type": "text", "default": ""}])[0]
          and "keep" not in check_variables([{**var, "keep": 0}])[0])
    for bad in ({"keep": 1}, {"keep": 9999}, {"every": 1}, {"keep": "x"}):
        check(f"refused: {bad}", refused(check_variables, [{**var, **bad}]) is not None)
    check("a variable can't have the name of a history", refused(check_variables, [var, {"name": "t_history"}]))
    layout = '<screen><chart values="data.t_history" h="60"/></screen>'
    check("reading the history is using the variable", variable_problems([layout], check_variables([var])) == [],
          variable_problems([layout], check_variables([var])))

    b = Bench(tmp / "history")
    s, now, real = b.service, [t0], service_mod.time
    service_mod.time = SimpleNamespace(time=lambda: now[0])
    try:
        t = s.save({"name": "Chart", "display": EUROPA, "layout": layout, "variables": [var]})
        s.apply(["0101"], t["id"], {"t": 1})
        for v in (4, 2):
            now[0] += hour
            s.set_values(["0101"], {"t": v})
        past = lambda: service_mod.layout_data(t["variables"], b.store.tag_template("0101")["values"], now[0])["t_history"]  # noqa: E731
        check("each new value is remembered", past() == [None, 1, 4, 2], past())
        check("nothing to redraw in the same step", s.moved_on() in ([], ["0101"]) and s.moved_on() == [])
        now[0] += hour
        check("time alone moves the chart on, once", (s.moved_on(), s.moved_on(), past()) == (["0101"], [], [1, 4, 2, 2]))
        s.set_values(["0101"], {"t": None})
        check("back to the default forgets it", past() == [None] * 4, past())
        s.set_values(["0101"], {"t": 3})
        now[0] += hour
        b.on_tag["0101"] = "service-0101.png"
        check("a picture put over it is left alone", s.moved_on() == [])
    finally:
        service_mod.time = real
        b.store.close()


def test_sharp(tmp: Path) -> None:
    """What a tag is sent is the layout engine's picture, pixel for pixel: nothing in between
    scales, smooths or dithers it."""
    print("pixel-perfect on every panel")
    from PIL import Image, ImageChops
    from shelfkit import displays, preview
    layout = ('<screen orientation="%s" padding="6"><col gap="4"><row gap="4"><icon name="big-sun" size="32"/>'
              '<text size="20" bold="true" fit="shrink">{{ data.product }}</text></row>'
              '<text size="15" color="red">{{ data.price | fixed:2 }}</text><line/>'
              '<col bg="checker" h="fill" border="1 black" radius="4"/></col></screen>')
    for d in displays.presets():
        if d["encoding"] not in ("bwr", "bwry"):
            continue
        for way in ("portrait", "landscape"):
            b = Bench(tmp / f"{d['id']}-{way}")
            b.display["0301"] = d["id"]
            t = b.service.save({"name": "Sharp", "display": d["id"], "layout": layout % way,
                                "variables": VARS[:2]})
            r = b.service.apply(["0301"], t["id"], {"product": "Crème brûlée"})["0301"]
            drawn = b.service._draw(t, b.store.tag_template("0301")["values"], "0301").image.convert("RGB")
            sent = preview.render(b.sent[0][1], "stretch", "threshold", d["id"]) if r["ok"] else None
            glass = Image.open(io.BytesIO(sent.device_png)).convert("RGB") if sent else None
            turned = (drawn if drawn.size == (d["width"], d["height"])
                      else drawn.rotate(-90, expand=True))
            panel = {tuple(c) for c in d["colors"].values()}
            check(f"{d['id']} {way}: only panel colours", {c for _, c in drawn.getcolors()} <= panel)
            check(f"{d['id']} {way}: the tag gets those pixels", glass is not None
                  and glass.size == turned.size and ImageChops.difference(glass, turned).getbbox() is None,
                  (r, glass and glass.size, turned.size))
            b.store.close()


def test_migration(tmp: Path) -> None:
    print("an existing database")
    path = tmp / "v13.db"
    store_mod.Store(path).close()
    db = sqlite3.connect(str(path))
    db.executescript("DROP TABLE templates; DROP TABLE tag_templates; PRAGMA user_version=13;")
    db.close()
    s = store_mod.Store(path)
    check("gets the new tables", s.templates() == [] and s.tag_templates() == [])
    s.close()


def test_ai(tmp: Path) -> None:
    print("the AI draft (a fake service)")
    b = Bench(tmp / "ai")
    good = {k: DRAFT[k] for k in ("name", "layout", "variables")} | {"summary": "A price label."}
    asked = []
    real = ai.ask, ai.describe

    def answers(*texts):
        queue = list(texts)

        def ask(store, system, messages, **kw):
            asked.append((system, messages))
            if kw.get("on_progress"):
                kw["on_progress"]("Receiving reply (42 chars)")
            return {"text": queue.pop(0), "usage": {"input": 100, "output": 25}, "model": "fake", "seconds": 0.4}
        ai.ask = ask
        asked.clear()

    def run(**body):
        job = draft.start(b.service, b.store, {"display": EUROPA, "prompt": "a price label", **body})
        while draft.view(job["id"])["status"] == "running":
            time.sleep(0.01)
        return draft.view(job["id"])

    try:
        ai.describe = lambda store, provider=None: {"label": "Fake", "model": "fake", "effort": "high"}
        answers(json.dumps(good))
        r = run()
        check("a good answer becomes a draft", r["status"] == "done" and r["draft"]["layout"] == LAYOUT, r)
        check("trace records steps, usage, model and raw reply",
              len(r["steps"]) >= 3 and r["model"] == "fake" and r["usage"].get("output") == 25
              and r["raw"] == json.dumps(good) and r["repairs"] == 0, r)
        check("nothing is saved", b.service.listing()["templates"] == [])
        answers(json.dumps({**good, "variables": VARS[:2]}), json.dumps(good))
        r = run(layout="<screen/>", variables=[], name="Old")
        check("problems go back to the AI", len(asked) == 2 and "data.sale" in asked[1][1][-1]["content"], r)
        check("repair count and summed usage are recorded",
              r["repairs"] == 1 and r["usage"].get("output") == 50
              and any("issue" in s["title"] for s in r["steps"]), r)
        check("it sees the current template", "the template now" in asked[0][1][-1]["content"])
        check("and ends with all variables", len(r["draft"]["variables"]) == 3)
        answers(*[json.dumps({**good, "variables": [{"name": "No Good"}]})] * 3)
        r = run()
        check("an unusable answer is an error", r["status"] == "error" and r["error"], r)
        real_link = refs.read_link
        refs.read_link = lambda url: {"url": url, "title": "Kettle", "text": "1.7 litres", "image": None,
                                      "error": "the site answered 404" if "gone" in url else None}
        try:
            out = io.BytesIO()
            Image.new("RGB", (8, 8), "red").save(out, "PNG")
            answers(json.dumps(good))
            r = run(prompt="like this, for https://shop.nl/kettle and https://gone.nl",
                    images=[base64.b64encode(out.getvalue()).decode()])
            sent = asked[0][1][-1]["content"]
            check("the AI gets the picture and the page's text", sent[0]["type"] == "image"
                  and "1.7 litres" in sent[1]["text"], sent)
            check("a link that failed is reported", len(r["notes"]) == 1 and "gone.nl" in r["notes"][0], r["notes"])
            check("a file that is no picture is refused at once", refused(
                draft.start, b.service, b.store, {"display": EUROPA, "prompt": "x", "images": ["AAAA"]}))
        finally:
            refs.read_link = real_link
        answers("sorry")
        r = run()
        check("no JSON is an error, with the raw reply kept", r["status"] == "error" and r["raw"] == "sorry", r)

        # stopping a running job cancels it promptly without changing the draft
        started_ev = threading.Event()
        saw_cancel = threading.Event()

        def slow_ask(store, system, messages, **kw):
            if kw.get("on_progress"):
                kw["on_progress"]("Thinking…")
            started_ev.set()
            cancel = kw.get("cancel")
            if cancel and cancel.wait(5.0):
                saw_cancel.set()
                raise ai.AICancelled("Stopped")
            return {"text": json.dumps(good), "usage": {}, "model": "fake", "seconds": 0}

        ai.ask = slow_ask
        job = draft.start(b.service, b.store, {"display": EUROPA, "prompt": "a price label"})
        started_ev.wait(2.0)
        mid = draft.view(job["id"])
        check("live progress appears on the running step",
              any("Thinking…" in s["detail"] for s in mid["steps"]), mid["steps"])
        stopped = draft.stop(job["id"])
        saw_cancel.wait(2.0)
        check("stop cancels the running request",
              stopped["status"] == "stopped" and saw_cancel.is_set() and stopped["draft"] is None, stopped)
        ai.describe = lambda store, provider=None: {"error": "no AI service is set up"}
        check("no AI service says so", refused(draft.start, b.service, b.store,
                                               {"display": EUROPA, "prompt": "x"}) is not None)
    finally:
        ai.ask, ai.describe = real
    b.store.close()


def test_http(tmp: Path) -> None:
    print("over HTTP, with the real queue")
    store = store_mod.Store(tmp / "http.db")
    app = App([PortSpec("hub", "TPL1"), PortSpec("tag", "TPL2")], store=store)
    (tmp / "apps").mkdir()
    app.start_inkservices(root=tmp / "apps", image_dir=tmp / "pics")
    httpd = webapp.make_server(app, port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def call(path, body=None):
        req = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def waiting():
        return [j for j in app.queue if j["addr"] == 0x0101 and j["state"] == "pending"]

    try:
        code, r = call("/api/templates/render", {**DRAFT, "values": {"product": "Tea"}})
        check("render draws an unsaved draft", code == 200 and r["ok"] and r["size"] == [152, 296] and r["png"])
        _, saved = call("/api/templates/save", DRAFT)
        tid = saved["template"]["id"]
        code, r = call("/api/templates/apply", {"tags": ["101"], "id": tid, "values": {"price": 1}})
        check("apply queues one picture", r["ok"] and len(waiting()) == 1, r)
        _, r = call("/api/templates/values", {"tags": ["0101"], "values": {"price": 1}, "source": "shop"})
        check("the same value queues nothing", r["results"]["0101"] == {"ok": True, "pushed": False}, r)
        _, r = call("/api/templates/values", {"tags": ["0101"], "values": {"price": 2}, "source": "shop"})
        check("a newer value replaces the picture still waiting", r["ok"] and len(waiting()) == 1)
        _, r = call("/api/templates")
        check("the listing has the tag's value and source",
              r["tags"]["0101"]["values"]["price"]["source"] == "shop" and "ai" in r, r["tags"])
        check("a bad tag id is refused", call("/api/templates/apply", {"tags": ["zz"], "id": tid})[0] == 400)
        check("a deleted template too", call("/api/templates/apply", {"tags": ["0101"], "id": "gone"})[0] == 400)
        check("stopping an unknown AI job is refused", call("/api/templates/ai/stop", {"job": "nope"})[0] == 400)
        app.cancel_queue()
        _, r = call("/api/templates/apply", {"tags": ["0101"], "id": tid})
        check("a cancelled picture can be sent again", r["results"]["0101"]["pushed"], r)
        call("/api/templates/release", {"tag": "0101"})
        check("release", call("/api/templates")[1]["tags"] == {})
        with urllib.request.urlopen(base + "/templates.js", timeout=5) as page:
            check("the page's script is served", page.status == 200)
    finally:
        httpd.shutdown()
        httpd.server_close()
        app.inkhost.close()
        store.close()


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        tmp = Path(folder)
        test_variables()
        test_service(tmp)
        test_history(tmp)
        test_sharp(tmp)
        test_migration(tmp)
        test_ai(tmp)
        test_http(tmp)
    print(f"\n{len(FAILED)} failed: {FAILED}" if FAILED else "\nall passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

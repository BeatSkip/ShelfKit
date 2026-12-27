#!/usr/bin/env python3
"""Tests for what templates can do beyond a value per tag: more sizes, rules, sums, lists, pictures
and schedules.

    python ShelfKit-Server/tests/template_features_test.py

No pytest, no hardware. Exit code 0 = everything passed.
"""

from __future__ import annotations

import base64
import io
import json
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from templates_test import DRAFT, EUROPA, FAILED, GANYMEDE, Bench, check, refused  # noqa: E402

from PIL import Image  # noqa: E402
from shelfkit import series, store as store_mod  # noqa: E402
from shelfkit.integrations import sources  # noqa: E402
from shelfkit.integrations.homeassistant import value_for  # noqa: E402
from shelfkit.templates import schedule  # noqa: E402
from shelfkit.templates.variables import check_value, check_variables, daily, data_of  # noqa: E402

CALLISTO = "vusion-2.2-bwr"
ONE = '<screen><text>{{ data.product }} {{ data.price }}</text><text if="data.sale">S</text></screen>'


def test_worked_out() -> None:
    print("rules, sums and lists")
    v = check_variables([
        {"name": "price", "type": "number", "default": 3}, {"name": "grams", "type": "number", "default": 750},
        {"name": "best", "type": "date", "default": ""},
        {"name": "kilo", "type": "calc", "expr": "price / grams * 1000"},
        {"name": "offer", "type": "rule", "of": "kilo", "cases": [
            {"op": "<", "value": "3", "text": "Bargain", "color": "red", "icon": "star"},
            {"op": "<=", "value": 5, "text": "Fair"}], "else": {"text": "Dear"}},
        {"name": "fresh", "type": "rule", "of": "best", "cases": [
            {"op": "empty", "text": "No date"}, {"op": "<", "value": 0, "text": "Over", "color": "red"},
            {"op": "<=", "value": 3, "text": "Soon"}], "else": {"text": "Fine"}}])
    now = datetime(2026, 12, 27, 12).timestamp()

    def data(**values):
        return data_of(v, {k: {"value": x} for k, x in values.items()}, now)

    d = data()
    check("a sum of other variables", d["kilo"] == 4 and d["offer"] == "Fair" and d["offer_color"] == "black", d)
    d = data(price=1)
    check("a rule on a sum", (d["offer"], d["offer_color"], d["offer_icon"]) == ("Bargain", "red", "star"), d)
    check("the words when nothing fits", data(price=9)["offer"] == "Dear")
    d = data(price="")
    check("a sum with a blank in it is a blank", d["kilo"] == "" and d["offer"] == "Dear", d)
    check("a date is compared in days", [data(best=b)["fresh"] for b in ("", "2026-12-26", "2026-12-27", "2026-12-30", "2026-12-31")]
          == ["No date", "Over", "Soon", "Soon", "Fine"])
    check("and that makes it change by itself", daily(ONE, v) and not daily(ONE, v[:5]))
    check("so do words such as 'in 3 days'", daily('<text>{{ data.x | relative }}</text>', [])
          and daily("<text>{{ now | date:'%a' }}</text>", []) and not daily("<text>{{ 'now' }} now {{ data.now }}</text>", []))
    check("they can't be set", refused(check_value, v[3], 5) and refused(check_value, v[4], "x"))
    num, name = {"name": "a", "type": "number", "default": 1}, {"name": "l", "type": "text"}
    for why, bad in (("a sum of an unknown name", [num, {"name": "s", "type": "calc", "expr": "a + zz"}]),
                     ("a sum that is no sum", [num, {"name": "s", "type": "calc", "expr": "a +"}]),
                     ("a rule above what it looks at", [{"name": "r", "type": "rule", "of": "a", "cases": [{"op": "<", "value": 1}]}, num]),
                     ("a rule without cases", [num, {"name": "r", "type": "rule", "of": "a", "cases": []}]),
                     ("a limit that is no number", [num, {"name": "r", "type": "rule", "of": "a", "cases": [{"op": "<", "value": "x"}]}]),
                     ("a colour no panel has", [name, {"name": "r", "type": "rule", "of": "l", "cases": [{"op": "=", "value": "x", "color": "blue"}]}]),
                     ("a name that a rule makes", [name, {"name": "r", "type": "rule", "of": "l", "cases": [{"op": "=", "value": "x"}]},
                                                   {"name": "r_color"}])):
        check(f"refused: {why}", refused(check_variables, bad) is not None)

    menu = check_variables([{"name": "menu", "type": "list", "columns": ["dish", {"name": "at", "from": "start.time"}],
                             "default": "Soup | 12:00\n\nPie"}])[0]
    check("a list typed as lines", menu["default"] == [{"dish": "Soup", "at": "12:00"}, {"dish": "Pie", "at": ""}], menu["default"])
    rows = [{"dish": "Rice", "start": {"time": "18:00"}, "x": 1}, {"dish": None}]
    check("a list of objects", check_value(menu, rows) == [{"dish": "Rice", "at": "18:00"}], check_value(menu, rows))
    check("the same as text, from a topic", check_value(menu, json.dumps(rows)) == check_value(menu, rows))
    check("the stored form is its own input", check_value(menu, check_value(menu, rows)) == check_value(menu, rows))
    check("a long one is cut", len(check_value(menu, [["a"]] * 500)) == 100 and len(check_value(menu, [["b" * 999]])[0]["dish"]) == 200)
    check("a list without columns is refused", refused(check_variables, [{"name": "m", "type": "list"}]))
    message = {"items": rows, "n": 1}
    found = sources.choices(message, True)
    check("the picker offers lists, with their columns", [(c["path"], c["keys"]) for c in found]
          == [(["items"], ["dish", "start.time", "x"])], found)
    check("a link takes a list only for a list", sources.pick(message, ["items"], True) == rows
          and value_for({"state": rows}, {}, menu) == rows)
    try:
        sources.pick(message, ["items"])
        check("and one value for the rest", False)
    except sources.SourceError:
        check("and one value for the rest", True)


def test_times() -> None:
    print("labels under a chart")
    now = datetime(2026, 12, 27, 15, 20).timestamp()
    day = series.times(now, 24, 60)
    check("hours for a day", len(day) == 24 and [t for t in day if t] == ["18:00", "0:00", "6:00", "12:00"], day)
    week = series.times(now, 7, 1440)
    check("weekdays for a week", week == ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"], week)
    month = [t for t in series.times(now, 30, 1440) if t]
    check("dates for a month", 4 <= len(month) <= 6 and "Dec" in month[-1], month)


def test_sizes(tmp: Path) -> None:
    print("one template for several panels")
    b = Bench(tmp)
    s = b.service
    t = s.save({**DRAFT, "layout": ONE})
    r = s.apply(["0101", "0201"], t["id"], {})
    check("no layout for a panel: said so", r["0101"]["ok"] and "size" in r["0201"]["error"], r)
    t = s.save({**t, "layouts": {GANYMEDE: ONE.replace("<text>", '<text size="48">')}})
    check("another size is a new version", t["rev"] == 2 and list(t["layouts"]) == [GANYMEDE])
    r = s.apply(["0201"], t["id"], {})
    check("then it fits", r["0201"]["pushed"], r)
    with Image.open(b.sent[-1][1]) as img:
        check("drawn at that panel's size", sorted(img.size) == [480, 800], img.size)
    check("a mistake names the size", "7.4" in (refused(s.save, {**t, "layouts": {GANYMEDE: "<screen><col>"}}) or ""))
    check("a panel that does not exist", refused(s.save, {**t, "layouts": {"nope": ONE}}))
    _, problems = s.preview({**DRAFT, "layout": "<screen><text>{{ data.price }}</text></screen>", "layouts": {GANYMEDE: ONE}})
    check("a variable that only another size uses is fine", not problems, problems)
    b.store.close()


def test_pictures(tmp: Path) -> None:
    print("pictures in a template")
    b = Bench(tmp)
    out = io.BytesIO()
    Image.new("RGB", (20, 10), "red").save(out, "PNG")
    png = base64.b64encode(out.getvalue()).decode()
    draft = {"name": "Logo", "display": EUROPA, "variables": [{"name": "logo", "type": "choice", "options": ["a.png"], "default": "a.png"}],
             "layout": '<screen><image src="{{ data.logo }}"/></screen>'}
    check("a missing picture is an error", refused(b.service.save, draft))
    t = b.service.save({**draft, "pictures": {"a.png": "data:image/png;base64," + png}})
    check("saved, and only its name is listed", b.service.listing()["templates"][0]["pictures"] == ["a.png"])
    check("it can be fetched", b.service.picture(t["id"], "a.png") == out.getvalue())
    again = b.service.save({**draft, "id": t["id"], "rev": t["rev"], "pictures": ["a.png"]})
    check("keeping it by name changes nothing", again["rev"] == t["rev"] and again["pictures"] == t["pictures"])
    result, problems = b.service.preview({**draft, "id": t["id"], "pictures": {"a.png": True}})
    check("the preview has it", not problems and (255, 0, 0) in set(result.image.getdata()), problems)
    big = io.BytesIO()
    Image.new("RGB", (900, 10)).save(big, "PNG")
    for why, pics in (("a bad name", {"../a.png": png}), ("no picture", {"b.png": "AAAA"}), ("not even base64", {"b.png": "%%"}),
                      ("too large", {"b.png": base64.b64encode(big.getvalue()).decode()})):
        check(f"refused: {why}", refused(b.service.save, {**draft, "pictures": pics}))
    b.store.close()


def test_daily(tmp: Path) -> None:
    print("a new day")
    b = Bench(tmp)
    soon = (date.today() + timedelta(days=3)).isoformat()
    t = b.service.save({"name": "Due", "display": EUROPA, "layout": "<screen><text>{{ data.day | relative }}</text></screen>",
                        "variables": [{"name": "day", "type": "date", "default": soon}]})
    b.service.apply(["0101"], t["id"], {})
    check("nothing to do on the same day", b.service.moved_on() == [])
    real = series.slot
    try:
        series.slot = lambda now, every: real(now + 86400, every)
        check("the next day it is drawn again", b.service.moved_on() == ["0101"] and b.service.moved_on() == [])
    finally:
        series.slot = real
    b.store.close()


def test_schedule(tmp: Path) -> None:
    print("schedules")
    b = Bench(tmp)
    s, bound = b.service, []
    now = [datetime(2026, 12, 28, 6, 0)]             # a Monday
    s.clock = lambda: now[0]

    def show_app(hex_id, app_id):
        bound.append((hex_id, app_id))
        b.store.bind_app(hex_id, app_id)
        return {"ok": True}

    s.show_app, s.apps = show_app, lambda: {"weather": "Weather"}
    one, two = (s.save({**DRAFT, "name": n, "layout": ONE + f"<!-- {n} -->"}) for n in ("Menu", "Table"))
    steps = [{"days": [0, 1, 2, 3, 4], "at": "7:00", "show": one["id"]}, {"days": [0], "at": "17:00", "show": two["id"]},
             {"days": [5, 6], "at": "09:00", "show": "app:weather"}]
    for why, bad in (("no time", [{**steps[0], "at": "25:00"}]), ("no day", [{**steps[0], "days": []}]),
                     ("a template that is gone", [{**steps[0], "show": "x"}]), ("an app that is not there", [{**steps[0], "show": "app:x"}]),
                     ("two at once", [steps[0], {**steps[1], "at": "07:00"}])):
        check(f"refused: {why}", refused(s.set_schedule, ["0101"], bad))
    check("and for a tag of another size", refused(s.set_schedule, ["0201"], steps[:1]))
    s.apply(["0101"], one["id"], {"product": "Soup"})
    r = s.set_schedule(["0101"], steps)
    check("what counts now is shown at once: Sunday's", r["0101"]["ok"] and bound == [("0101", "weather")], (r, bound))
    check("a round without news does nothing", s.run_schedules() == [] and len(bound) == 1)
    now[0] = datetime(2026, 12, 28, 7, 0)
    s.run_schedules()
    row = b.store.tag_template("0101")
    check("Monday morning, with the value it had", row and row["template_id"] == one["id"]
          and row["values"]["product"]["value"] == "Soup", row)
    b.store.put_link("0101", "product", one["id"], {"entity": "sensor.a"})
    s.set_values(["0101"], {"price": 9})
    now[0] = datetime(2026, 12, 28, 17, 5)
    s.run_schedules()
    check("the evening one", b.store.tag_template("0101")["template_id"] == two["id"])
    link = b.store.links()
    check("the link waits", len(link) == 1 and not link[0]["shown"], link)
    b.store.put_link("0101", "product", two["id"], {"entity": "sensor.b"})
    check("both can have one for the same name", [x["shown"] for x in b.store.links()].count(True) == 1 and len(b.store.links()) == 2)
    n = len(b.sent)
    s.store_values("0101", {"product": "Stew"}, "Home Assistant: a", one["id"])
    check("a value for what is not shown waits too", len(b.sent) == n
          and s.listing()["kept"]["0101"][one["id"]]["product"]["value"] == "Stew")
    s.apply(["0101"], one["id"], {})
    check("the owner's own choice brings its values", b.store.tag_template("0101")["values"]["price"]["value"] == 9)
    s.run_schedules()
    check("and stays until the next step", b.store.tag_template("0101")["template_id"] == one["id"])
    now[0] = datetime(2026, 12, 30, 12, 0)
    listing = s.listing()["schedules"]["0101"]
    check("a server that was off catches up", s.run_schedules() == [] and b.store.schedules()["0101"]["applied"] == "2026-12-30T07:00:00")
    check("the page hears what is next", listing["next"] == "2026-12-31T07:00:00", listing)
    now[0] = datetime(2027, 1, 4, 17, 0)
    b.refuse = "the queue is full"
    check("a failure is told once and tried again", len(s.run_schedules()) == 1 and s.run_schedules() == []
          and s.listing()["schedules"]["0101"]["error"] == "the queue is full")
    b.refuse = None
    s.run_schedules()
    check("until it works", b.store.tag_template("0101")["template_id"] == two["id"] and not s.listing()["schedules"]["0101"]["error"])
    b.store.rename_tag("0101", "0A01")
    check("it follows a new id", list(b.store.schedules()) == ["0A01"] and list(b.store.kept_values()) == ["0A01"])
    s.delete(one["id"])
    left = b.store.schedules()["0A01"]
    check("a deleted template leaves the schedule", [x["show"] for x in left["steps"]] == ["app:weather", two["id"]] and left["applied"], left)
    s.set_schedule(["0A01"], [])
    check("no schedule: what is shown stays", b.store.schedules() == {} and b.store.kept_values() == {}
          and b.store.tag_template("0A01")["template_id"] == two["id"] and len(b.store.links()) == 1, b.store.links())
    check("a year of steps keeps its order", schedule.current([steps[0]], datetime(2026, 12, 28, 6, 59))[0] == datetime(2026, 12, 25, 7))
    b.store.close()


def test_migration(tmp: Path) -> None:
    print("a database from 1.4.0")
    path = tmp / "old.db"
    s = store_mod.Store(path)
    s.put_template({**DRAFT, "id": "t1", "rev": 1, "created_at": 1.0, "updated_at": 1.0})
    s.set_tag_template("0101", "t1", {}, 1)
    s.close()
    db = sqlite3.connect(path)
    db.executescript("""ALTER TABLE templates DROP COLUMN layouts; ALTER TABLE templates DROP COLUMN pictures;
        DROP TABLE links; DROP TABLE schedules; DROP TABLE tag_kept;
        CREATE TABLE links (hex_id TEXT NOT NULL, name TEXT NOT NULL, template_id TEXT NOT NULL, source TEXT NOT NULL,
                            PRIMARY KEY (hex_id, name));
        INSERT INTO links VALUES('0101', 'price', 't1', '{"entity": "sensor.a"}');
        PRAGMA user_version=17;""")
    db.close()
    s = store_mod.Store(path)
    t = s.template("t1")
    check("the template is still there", t["layouts"] == {} and t["pictures"] == {} and t["layout"] == DRAFT["layout"])
    check("and its link", len(s.links()) == 1 and s.links()[0]["shown"], s.links())
    s.put_link("0101", "price", "t2", {"entity": "x"})
    check("a link of what the tag does not show is dropped", len(s.links()) == 1)
    s.close()


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        test_worked_out()
        test_times()
        for n, test in enumerate((test_sizes, test_pictures, test_daily, test_schedule, test_migration)):
            tmp = Path(folder) / str(n)
            tmp.mkdir()
            test(tmp)
    print(f"\n{len(FAILED)} failed: {FAILED}" if FAILED else "\nall passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

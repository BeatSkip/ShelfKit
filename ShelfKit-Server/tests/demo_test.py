#!/usr/bin/env python3
"""The browser demo's simulation (Demo/sim) in normal Python: the server with a simulated hub.

    .venv\\Scripts\\python.exe ShelfKit-Server\\tests\\demo_test.py

What a tag shows must be, bit for bit, the picture the server made for it.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "Demo"), str(ROOT / "ShelfKit-Server")]
from sim import turns                                                   # noqa: E402
from sim.world import World                                             # noqa: E402

FAILED: list[str] = []
KITCHEN, DESK = 0xB0CD, 0x4F97
LAYOUT = ('<screen orientation="landscape" padding="6"><text size="14" color="red">Kitchen</text>'
          '<text size="48">{{ data.temp }}</text></screen>')


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'PASS' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f"  <<< {detail}"))
    if not ok:
        FAILED.append(name)


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        run(World("http://demo/ShelfKit/", Path(name) / "demo.db", Path(name) / "apps"))
    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    return 1 if FAILED else 0


def run(w: World) -> None:
    app, (kitchen, desk) = w.app, w.tags

    def get(path):
        status, _head, body = w.request("GET", path, {}, b"")
        return status, body

    def post(path, data):
        status, _head, body = w.request("POST", path, {"Content-Type": "application/json"}, json.dumps(data).encode())
        return status, json.loads(body)

    def pass_time(seconds):
        end = turns.monotonic() + seconds
        while turns.monotonic() < end:
            w.tick()
            turns.sleep(0.25)

    def shows_what_was_sent(tag):
        shown = app.partial.glass.get(tag.addr)
        return bool(shown) and (shown["bw"], shown["red"]) == (tag.bw, tag.red)

    print("start")
    pass_time(12)
    state = json.loads(get("/api/state")[1])
    check("the hub is open and answers", any(p["open"] and p["is_hub"] and p["heartbeat"]["state"] == "ok"
                                             for p in state["panes"]), state["panes"])
    check("both tags checked in", {KITCHEN, DESK} <= {t[0] for t in state["tags"]}
          and all(t.up > 5 for t in w.tags), state["tags"])
    for path in ("/api/poll?c=&e=0", "/api/inkapps", "/api/templates", "/api/integrations", "/api/log",
                 "/api/diag/fleet?since=0&until=9999999999", "/api/ai", "/tag/B0CD/view"):
        check(f"GET {path.split('?')[0]}", get(path)[0] == 200, get(path))

    print("a template on a tag")
    status, made = post("/api/templates/save", {"name": "Temp", "display": "vusion-2.6-bwr", "layout": LAYOUT,
                                                "variables": [{"name": "temp", "type": "text", "default": "21.4"}]})
    check("saved", status == 200, made)
    post("/api/templates/apply", {"tags": ["B0CD"], "id": (made.get("template") or made)["id"]})
    check("it waits for the tag", kitchen.drawn == 0 and any(j["state"] == "pending" for j in app.queue))
    pass_time(30)
    check("on the glass, in full", (kitchen.drawn, kitchen.how) == (1, "full"), (kitchen.drawn, kitchen.how))
    check("exactly what the server made", shows_what_was_sent(kitchen) and kitchen.bw != desk.bw)
    post("/api/templates/values", {"tags": ["B0CD"], "values": {"temp": "21.7"}})
    pass_time(30)
    check("a small change is a quick refresh", (kitchen.drawn, kitchen.how) == (2, "quick"), (kitchen.drawn, kitchen.how))
    check("still exactly right", shows_what_was_sent(kitchen))

    print("an app on a tag")
    status, bound = post("/api/inkapps/bind", {"tag": "4F97", "app": "pill"})
    check("bound", status == 200 and bound.get("ok"), bound)
    pass_time(30)
    check("on the glass", desk.drawn == 1 and shows_what_was_sent(desk))
    status, head, _ = w.request("GET", "/tag/4F97", {}, b"")
    check("a tap goes on to the phone page", status == 303 and "view" in head.get("Location", ""), (status, head))

    print("settings")
    _status, asked = post("/api/tags/B0CD/interval", {"seconds": 1800})
    check("the server takes it", asked["result"]["ok"], asked["result"])
    pass_time(30)
    check("the tag has the new interval", kitchen.poll_s == 1800, kitchen.poll_s)
    check("nothing waits or failed", all(j["state"] == "done" for j in app.queue),
          [(j["kind"], j["state"], j.get("error")) for j in app.queue])
    real = turns._mono()
    check("the borrowed time is small", turns.monotonic() - real < 400)
    check("nothing went wrong in a thread", not turns.errors, turns.errors)


if __name__ == "__main__":
    raise SystemExit(main())

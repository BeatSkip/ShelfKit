#!/usr/bin/env python3
"""tag.server(): what an app and the Develop screen's AI see of the whole system.

    python ShelfKit-Server/tests/server_status_test.py

No pytest, no hardware. Exit code 0 = all passed.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shelfkit import server_status  # noqa: E402
from shelfkit.app import App  # noqa: E402
from shelfkit.inkservices import develop  # noqa: E402
from shelfkit.serial_link import PortSpec  # noqa: E402
from shelfkit.store import Store  # noqa: E402

FAILED: list[str] = []
APP = '''from shelfkit.inkservices import InkApp
app = InkApp("sys", title="System status")

@app.render
def draw(tag, canvas):
    now = tag.server()
    canvas.text((4, 4), f"{now['tags_total']} tags", size=14)
'''


def check(name: str, ok, detail=None) -> None:
    print(f"  {'PASS' if ok else 'FAIL'} {name}" + ("" if ok or detail is None else f"  <<< {detail}"))
    if not ok:
        FAILED.append(name)


def computer() -> None:
    print("the computer")
    machine = server_status.Machine()
    info = machine.info()
    check("name, system and disk", info["name"] and info["system"] and 0 <= info["disk_percent"] <= 100, info)
    if sys.platform in ("win32", "linux"):
        check("processor, memory and uptime", 0 <= info["cpu_percent"] <= 100 and 0 < info["memory_percent"] <= 100
              and 0 < info["memory_used_gb"] < info["memory_total_gb"] and info["computer_uptime_s"] > 0, info)
    with mock.patch.object(server_status, "_cpu_times", mock.Mock(side_effect=[(10, 100), (40, 200), (110, 300)])):
        machine = server_status.Machine()
        for _ in range(3):
            machine.sample()
        check("the processor figure is an average", machine._cpu_percent() == 50, machine._cpu_percent())
    files = {"/proc/stat": "cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 1 1", "/proc/meminfo":
             "MemTotal:  1000 kB\nMemFree: 1 kB\nMemAvailable:  250 kB\n", "/proc/uptime": "93784.5 1.0",
             "/proc/device-tree/model": "Raspberry Pi 3 Model B Rev 1.2\0"}
    with mock.patch.object(server_status, "_read", lambda path: files.get(path, "")), \
            mock.patch.object(server_status.os, "name", "posix"):
        check("a Raspberry Pi's figures", (server_status._cpu_times(), server_status._memory(), server_status._uptime(),
              server_status._system_name()) == ((150, 1000), (768000, 1024000), 93784, "Raspberry Pi 3 Model B Rev 1.2"))
        files.clear()
        check("a system without them", (server_status._cpu_times(), server_status._memory(), server_status._uptime())
              == (None, None, None))


def system(tmp: Path) -> None:
    print("ShelfKit")
    root = tmp / "inkapps"
    (root / "sys").mkdir(parents=True)
    (root / "sys" / "app.py").write_text(APP, encoding="utf-8")
    (root / "bad").mkdir()
    (root / "bad" / "app.py").write_text("def (", encoding="utf-8")
    app = App([PortSpec("A", ""), PortSpec("B", "")], store=Store(tmp / "s.db"))
    host = app.start_inkservices(root=root, image_dir=tmp / "img")
    now = time.time()
    try:
        for addr, seen, volts in ((0x0101, 20, 3.0), (0x0102, 20, 2.3), (0x0103, 90000, 3.0), (0x0104, 20, 3.0)):
            app.tags[addr] = 1
            app.tag_seen[addr] = now - seen
        volts = {0x0101: 3.0, 0x0102: 2.3, 0x0103: 3.0, 0x0104: 3.0}
        app.tag_meta[0x0101] = {"alias": "Kitchen"}
        app.queue.append({"id": 1, "kind": "firmware", "addr": 0x0104, "label": "x", "state": "failed",
                          "created": now, "error": "no answer", "params": {}})
        app.store.bind_app("0101", "sys") if hasattr(app.store, "bind_app") else host.bind("0101", "sys")
        with mock.patch.object(app, "_vdd_of", lambda addr, _now: {"volts": volts[addr], "percent": 50}):
            got = host.status()
            one = host._context(host.loaded["sys"].app, "0101").server()
            seen_by_ai = develop._context_text(host, app.store, "sys", {})
        check("it has the fields the SDK lists", set(got) == set(server_status.EMPTY), set(got) ^ set(server_status.EMPTY))
        by_id = {t["id"]: t for t in got["tags"]}
        check("every tag, by name", len(by_id) == 4 and by_id["0101"]["name"] == "Kitchen" and by_id["0102"]["name"] == "0102")
        check("and what is wrong with it", {i: t["problem"] for i, t in by_id.items()} == {
            "0101": None, "0102": "battery low", "0103": "no check-in", "0104": "firmware update failed"}, by_id)
        check("those need attention", {t["id"] for t in got["attention"]} == {"0102", "0103", "0104"})
        check("online", (got["tags_total"], got["tags_online"]) == (4, 3))
        check("the apps, the running ones first", [(a["id"], a["tags"], a["problem"]) for a in got["apps"]]
              == [("sys", 1, None), ("bad", 0, "does not load")], got["apps"])
        check("an app gets the same", one["tags_total"] == 4 and one["attention"] == got["attention"])
        check("it is plain data", json.loads(json.dumps(got)) == got)
        check("the AI gets the counts, not the names", "Tags on all hubs" in seen_by_ai and "3 need attention" in seen_by_ai
              and "Kitchen" not in seen_by_ai.split("right now (tag.server")[1].split("===")[1], seen_by_ai[-900:])
        pane = {"disabled": False, "open": True, "heartbeat": {"state": "fail"}, "label": "Attic", "title": "Juno",
                "name": "C", "radio_text": "ch 25", "tags": 2, "caps": {"banner": "*** ShelfKit hub board=a2 fw=1.3.0-96"}}
        check("a hub", server_status._hub(app, pane) == {"name": "Attic", "model": "Juno", "radio": "ch 25",
              "firmware": "1.3.0-96", "connected": True, "problem": "not answering", "tags": 2})
        check("a hub that is unplugged", server_status._hub(app, {**pane, "open": False})["problem"] == "not connected")
    finally:
        host.close()


if __name__ == "__main__":
    computer()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        system(Path(d))
    print("FAILED: " + ", ".join(FAILED) if FAILED else "ALL PASS")
    sys.exit(1 if FAILED else 0)

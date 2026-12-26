#!/usr/bin/env python3
"""The queue survives a restart, and a failed update says why.

    python ShelfKit-Server/tests/queue_restart_test.py

No pytest, no hardware. Exit code 0 = everything passed.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from shelfkit.app import App  # noqa: E402
from shelfkit.serial_link import PortSpec  # noqa: E402
from shelfkit.store import Store  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  PASS {name}")
        return
    FAILED.append(name)
    print(f"  FAIL {name}" + (f"  <<< {detail}" if detail is not None else ""))


def start(path: Path) -> App:
    return App([PortSpec("hub", ""), PortSpec("tag", "")], [], store=Store(path))


def stop(app: App) -> None:
    app.closing = True
    app.store.close()


def jobs(app: App, addr: int) -> list[dict]:
    return [j for j in app.queue if j["addr"] == addr and j["state"] == "pending"]


def result(app: App, job_id: int) -> dict:
    return dict(app.store._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def test_queue(tmp: Path) -> None:
    print("a restart with a full queue")
    db = tmp / "q.db"
    app = start(db)
    red, kept, gone = tmp / "red.png", tmp / "kept.png", tmp / "gone.png"
    Image.new("RGB", (152, 296), "white").save(kept)
    image = Image.new("RGB", (152, 296), "white")
    image.paste("black", (0, 0, 80, 100))
    image.save(red)
    image.save(gone)
    for hex_id in ("0101", "0102", "0103", "0104", "0105", "0106", "0107", "0108", "0109"):
        app.store.touch_tag(hex_id)
    for addr, path in ((0x101, kept), (0x102, red), (0x103, gone)):
        out = app.enqueue("image", addr, path.name, path=str(path), fit="stretch", dither="threshold",
                          source="app")
        assert out["ok"], out
    app.queue_poll_interval(0x104, 1800)
    app.enqueue("firmware", 0x105, "fw", path="x.hex")
    app.enqueue("wipe", 0x106, "factory reset")
    app.enqueue("wipe", 0x107, "factory reset")
    app.enqueue("read", 0x108, "read flash", start=0, length=16)
    app.enqueue("interval", 0x109, "old", seconds=60)
    frames = {a: jobs(app, a)[0]["params"]["staged"][0] for a in (0x101, 0x102, 0x103)}
    made = jobs(app, 0x101)[0]["created"]
    running = jobs(app, 0x107)[0]
    running["state"] = "running"
    app._job_started(running)
    sending = jobs(app, 0x105)[0]           # an update that was under way: it starts over
    sending["state"] = "running"
    app._job_started(sending)
    app.cancel_job(jobs(app, 0x109)[0]["id"])
    rows = {a: next(j["db"] for j in app.queue if j["addr"] == a) for a in range(0x101, 0x10A)}
    stop(app)
    app._job_log(sending, result="failed")      # the cut-off transfer reports after the stop
    Image.new("RGB", (152, 296), "red").save(red)       # the file shows something else by now
    gone.unlink()

    app = start(db)
    check("six commands are back", app.restore_queue() == 6, app.queue_jobs())
    check("a picture is byte for byte the same", jobs(app, 0x101)[0]["params"]["staged"][0] == frames[0x101])
    check("also when its file was changed", jobs(app, 0x102)[0]["params"]["staged"][0] == frames[0x102])
    check("... or deleted, under its own name", jobs(app, 0x103)[0]["params"]["staged"][0] == frames[0x103]
          and Path(jobs(app, 0x103)[0]["params"]["path"]).name == "gone.png")
    check("a setting keeps its value", jobs(app, 0x104)[0]["params"]["seconds"] == 1800)
    check("an update that was cut off is offered again", len(jobs(app, 0x105)) == 1)
    check("a waiting reset still waits", len(jobs(app, 0x106)) == 1)
    row = result(app, rows[0x107])
    check("one that was running is not repeated", not jobs(app, 0x107) and row["result"] == "failed"
          and "look at the tag" in row["error"], row)
    check("reading flash is not started again", not jobs(app, 0x108))
    check("a cancelled one stays cancelled", not jobs(app, 0x109))
    check("it goes on under its own row and time", jobs(app, 0x101)[0]["db"] == rows[0x101]
          and jobs(app, 0x101)[0]["created"] == made)
    app.enqueue("image", 0x101, "newer", path=str(red), source="app")
    check("a newer screen replaces the old one", [j["label"] for j in jobs(app, 0x101)] == ["newer"])
    app._rename_tag(0x104, 0x204)
    check("what waits follows a new id", len(jobs(app, 0x204)) == 1 and not jobs(app, 0x104))
    app.store.forget_tags(["0106"])
    stop(app)
    app = start(db)
    app.restore_queue()
    check("again: nothing twice, and nothing for a forgotten tag",
          [(j["addr"], j["label"]) for j in app.queue if j["state"] == "pending"
           and j["addr"] in (0x101, 0x106, 0x204)] == [(0x204, "check in every 1800 s"), (0x101, "newer")],
          app.queue_jobs())
    stop(app)


def test_old_database(tmp: Path) -> None:
    print("a database from 1.2.0")
    db = tmp / "old.db"
    store = Store(db)
    store.add_job("0101", "image", "from 1.2.0")
    store.close()
    raw = sqlite3.connect(db)
    raw.execute("ALTER TABLE jobs DROP COLUMN params")
    raw.execute("PRAGMA user_version=16")
    raw.commit()
    raw.close()
    app = start(db)
    check("commands from before are history, not work", app.restore_queue() == 0 and not app.queue)
    check("new ones are kept", app.enqueue("interval", 0x101, "x", seconds=60)["ok"]
          and len(app.store.unfinished_jobs()) == 1)
    stop(app)


def test_why(tmp: Path) -> None:
    print("why an update stopped")
    app = start(tmp / "why.db")
    now = time.time()
    app.tag_meta[0xEEEB] = {"rssi": -89}

    def why(before, after, passed=30.0):
        app._tap_up[0xEEEB] = (after, now + passed)
        return app._why_polled(0xEEEB, before and (before, now))

    text = why(6776, 6806)
    check("its uptime went on: the signal", "Weak signal (-89 dBm)" in text and "attery" not in text, text)
    check("it started from zero: the battery", "restarted. Check its battery" in why(6776, 2))
    check("its uptime wraps after 18 hours", "Weak signal" in why(65520, 14))
    check("not known: both", "battery" in why(None, 5) and "signal" in why(None, 5))
    stop(app)


if __name__ == "__main__":
    for test in (test_queue, test_old_database, test_why):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            test(Path(folder))
    print("\nall passed" if not FAILED else f"\n{len(FAILED)} FAILED: {FAILED}")
    sys.exit(1 if FAILED else 0)

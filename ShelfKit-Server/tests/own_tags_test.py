#!/usr/bin/env python3
"""Hubs that only answer our own tags (shelfkit/own_tags.py), with a neighbour next door.

    python ShelfKit-Server/tests/own_tags_test.py

No hardware: the hub is multihub_test's stand-in, with the O commands added. Exit code 0 =
everything passed.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import multihub_test as mh  # noqa: E402
from multihub_test import GALILEO, FakeHub, check, wait_for  # noqa: E402
from shelfkit import own_tags, webapp  # noqa: E402
from shelfkit.app import App  # noqa: E402
from shelfkit.serial_link import PortSpec  # noqa: E402
from shelfkit.store import Store  # noqa: E402

OWN = GALILEO.replace(" radio=", " own=1 radio=").replace("1.1.0-70", "1.2.0-91")
MINE, NEW, THEIRS = 0x0100, 0x3F2A, 0x0200


class OwnHub(FakeHub):
    """Galileo with the filter, as probes/galileo/src/main.c does it."""

    def __init__(self, banner=OWN) -> None:
        super().__init__(banner)
        self.own: set[int] = set()
        self.only = False
        self.refuse = False

    def write(self, data) -> int:
        line = bytes(data).decode("latin-1").strip()
        if line[:1] != "O" or "own=1" not in self.banner:
            return super().write(data)
        self.written.append(line)
        if self.refuse:
            self.say("ERR full")
        elif line in ("O0", "O1"):
            self.only = line == "O1"
            if not self.only:
                self.own.clear()
            self.say(f"OK own {line[1]}")
        else:
            self.own.add(int(line[1:], 16))
            self.say("OK own+")
        return len(data)

    def poll(self, addr, board, more="") -> bool:
        """-> whether it was answered"""
        if self.only and addr not in self.own:
            self.say(f"OTHER src={addr:04x} seq=01 rssi=-70 up=3600s att=1 hubrssi=0{more} board={board:02x}")
            return False
        super().poll(addr, board, more)
        return True


def start(store, hub):
    mh.PORTS.clear()
    mh.PORTS["COM_A"] = hub
    app = App([PortSpec("A", "COM_A")], auto_open=True, store=store)
    hub.say(hub.banner)
    wait_for(lambda: "a" in app.pane_caps)
    return app


def test_filter(tmp: Path) -> None:
    print("our tags and the neighbour's")
    store = Store(tmp / "own.db")
    store.touch_tag("0100")
    hub = OwnHub()
    app = start(store, hub)
    check("the hub gets the tags we had", wait_for(lambda: hub.only and hub.own == {MINE}, 8), hub.written)
    check("ours is answered", hub.poll(MINE, 0x11) and wait_for(lambda: app.tag_seen.get(MINE)))
    check("the neighbour's is not", not hub.poll(THEIRS, 0x11))
    check("and is only listed as nearby", wait_for(lambda: THEIRS in app.own.others) and THEIRS not in app.tags
          and "0200" not in {r["hex_id"] for r in store.tags()})
    hub.poll(NEW, 0x14, " fw=1.2.0-92 avg=20uA life=900d")
    wait_for(lambda: NEW in app.own.others)
    others = {o["id"]: o for o in app.state()["others"]}
    check("with what it is", others["3F2A"]["board_name"] == "Callisto" and others["3F2A"]["rssi"] == -70, others)
    check("an id nobody heard can't be added", not app.own.add(0x7777)["ok"] and not app.own.add(1)["ok"])
    check("ours, says the owner", app.own.add(NEW)["ok"] and NEW in hub.own
          and [o["id"] for o in app.state()["others"]] == ["0200"])
    check("then it is answered, with its board known", hub.poll(NEW, 0x14)
          and app.tag_meta[NEW]["board"] == 0x14 and "3F2A" in {r["hex_id"] for r in store.tags()})

    hub.own.clear()
    hub.only = False
    hub.say(OWN)
    check("a hub that restarted gets the list again", wait_for(lambda: hub.only and hub.own == {MINE, NEW}, 8), hub.own)
    app._rename_tag(NEW, 0x0101)
    check("a new id replaces the old one", wait_for(lambda: hub.only and hub.own == {MINE, 0x0101}, 8), hub.own)
    app.forget_tags(["0101"])
    check("a forgotten tag is no longer answered", wait_for(lambda: hub.only and hub.own == {MINE}, 8), hub.own)
    hub.own.discard(MINE)
    hub.poll(MINE, 0x11)
    check("a hub that lost one of ours is put right", wait_for(lambda: hub.only and hub.own == {MINE}, 8), hub.own)

    app.tagkeys.keys[MINE] = bytes(16)
    check("a locked tag can't be handed over", not app.own.release(MINE)["ok"] and MINE in hub.own)
    app.tagkeys.keys.clear()
    check("a tag handed over is no longer answered", app.own.release(MINE)["ok"]
          and wait_for(lambda: hub.only and hub.own == set(), 8) and not hub.poll(MINE, 0x11), hub.own)
    time.sleep(0.5)
    check("and is left alone, but not forgotten", hub.own == set() and MINE in app.tags
          and app.state()["released"] == ["0100"] and MINE not in app.own.others)
    check("also after a restart", own_tags.OwnTags(app).wanted() == set())
    app.own.release(MINE, False)
    check("taken back, it is answered again", wait_for(lambda: hub.only and hub.own == {MINE}, 8), hub.own)
    check("a tag that isn't ours can't be handed over", not app.own.release(THEIRS)["ok"])

    app.set_hub_enabled("a", False)
    check("a disabled hub is told to answer nobody", hub.only and hub.own == set(), hub.written[-3:])
    app.set_hub_enabled("a", True)
    hub.say(hub.banner)
    check("an enabled one gets the list again", wait_for(lambda: hub.only and hub.own == {MINE}, 12), hub.own)

    app.set_prefs({"own_only": False})
    check("switched off: everybody is answered", wait_for(lambda: not hub.only, 8))
    hub.poll(THEIRS, 0x11)
    check("and joins by itself, as before", wait_for(lambda: THEIRS in app.tags))
    app.set_prefs({"own_only": True})
    wait_for(lambda: hub.only, 8)
    for n in range(own_tags.OWN_SLOTS):
        app.tags[0x1000 + n] = 1
    app.own.sync()
    check("more tags than the hub can remember: everybody again", not hub.only)
    for n in range(own_tags.KEEP_MAX + 20):
        app.own.heard("a", f"OTHER src={0x2000 + n:04x} rssi=-80")
    check("made-up ids don't pile up", len(app.own.others) == own_tags.KEEP_MAX)
    mh.close(app)
    store.close()


def test_old_and_broken(tmp: Path) -> None:
    print("older and unwilling hubs")
    hub = OwnHub(GALILEO)
    store = Store(tmp / "old.db")
    app = start(store, hub)
    app.own.sync()
    check("a hub without the filter is not asked", not [w for w in hub.written if w[:1] == "O"], hub.written)
    hub.poll(THEIRS, 0x11)
    check("its tags join by themselves", wait_for(lambda: THEIRS in app.tags))
    mh.close(app)
    store.close()

    hub = OwnHub()
    hub.refuse = True
    store = Store(tmp / "bad.db")
    store.touch_tag("0100")
    app = start(store, hub)
    wait_for(lambda: "O0" in hub.written, 8)
    check("a list that isn't taken leaves the hub open", not hub.only and "a" not in app.own.told)
    mh.close(app)
    store.close()


def test_http(tmp: Path) -> None:
    print("over HTTP")
    store = Store(tmp / "http.db")
    app = App([PortSpec("A", "")], store=store)
    app.own.heard("a", "OTHER src=3f2a seq=01 rssi=-60 board=11")
    server = webapp.make_server(app, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def add(value) -> tuple[int, dict]:
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/api/tags/add",
                                         json.dumps({"id": value}).encode(), {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    check("add", add("3F2A")[0] == 200 and 0x3F2A in app.tags)
    check("nonsense is refused", add("zz")[0] == 400 and add("9999")[0] == 400 and add(None)[0] == 400)
    server.shutdown()
    store.close()


def main() -> int:
    from unittest import mock
    from shelfkit import app as app_mod, serial_link
    serial_link._make_serial = mh.make_port         # every port is a stand-in
    with mock.patch.object(serial_link, "port_id", lambda p: (p or "").casefold()), \
            mock.patch.object(serial_link, "usb_board", lambda p: None), \
            mock.patch.object(app_mod, "available_ports", lambda: []):
        for test in (test_filter, test_old_and_broken, test_http):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                test(Path(tmp))
    print("\nall passed" if not mh.FAILED else f"\n{len(mh.FAILED)} FAILED: {mh.FAILED}")
    return 1 if mh.FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

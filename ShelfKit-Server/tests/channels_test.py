#!/usr/bin/env python3
"""The meeting channel and the work channel (shelfkit/channels.py).

    python ShelfKit-Server/tests/channels_test.py

No hardware: two of multihub_test's hubs on two channels, and tags that say what they keep.
Exit code 0 = everything passed.
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import multihub_test as mh  # noqa: E402
from multihub_test import GALILEO_BAND, FakeHub, check, wait_for  # noqa: E402
from shelfkit import channels as ch  # noqa: E402
from shelfkit.app import App  # noqa: E402
from shelfkit.serial_link import PortSpec  # noqa: E402
from shelfkit.store import Store  # noqa: E402

BANNER = GALILEO_BAND.replace("1.2.0-85", "1.3.0-97")
TAG = 0x0100


def poll(app, hub, addr, keeps=0, lost=False, board=0x11):
    """One check-in of a tag that keeps this profile."""
    mh.later(app, addr)
    before = app.tags.get(addr, 0)
    hub.poll(addr, board, f" fw=1.3.0-97 avg=20uA life=900d radio={keeps} pf={'02' if lost else '00'}")
    wait_for(lambda: app.tags.get(addr, 0) > before)
    time.sleep(0.05)


def moves(app, addr):
    return [j["params"]["profile"] for j in list(app.queue)
            if j["addr"] == addr and j["kind"] == "radio" and j["state"] in ("pending", "running")]


def drop(app):
    with app.lock:
        app.queue = []


def start(store, second=True):
    mh.PORTS.clear()
    mh.PORTS.update({"COM_A": FakeHub(BANNER), "COM_B": FakeHub(BANNER)})
    app = App([PortSpec("A", "COM_A")] + ([PortSpec("B", "COM_B")] if second else []), auto_open=True, store=store)
    a, b = mh.PORTS["COM_A"], mh.PORTS["COM_B"]
    a.say(BANNER)
    if second:
        b.say(BANNER)
    wait_for(lambda: set(app.panes) <= set(app.pane_caps))
    return app, a, b


def mine(app, *addrs):
    for addr in addrs:
        app.tagkeys.state[addr] = "locked"


def test_rules(tmp: Path) -> None:
    print("who moves")
    store = Store(tmp / "rules.db")
    app, a, b = start(store)
    poll(app, a, TAG)
    mine(app, TAG)
    poll(app, a, TAG)
    check("switched off, nothing moves", moves(app, TAG) == [])
    app.set_prefs({"work_channel": 1})
    poll(app, a, TAG)
    check("nor without a hub on the work channel", moves(app, TAG) == [])
    app.set_hub_radio("b", {"profile": 1})
    check("the second hub goes there", wait_for(lambda: app._hub_radio("b") == 1))
    poll(app, a, 0x0200)
    check("a tag that isn't locked stays", moves(app, 0x0200) == [])
    poll(app, a, TAG)
    check("a locked one moves", moves(app, TAG) == [1], app.channels.view())
    app.tagkeys.open_at[TAG] = time.time()      # the stand-in has no key to seal with
    check("and gets it at a check-in", mh.deliver(app, a, TAG, 0x11) and app.tag_meta[TAG]["radio"] == 1)
    app.tagkeys.open_at.clear()

    for addr in (0x0301, 0x0302, 0x0303):
        poll(app, a, addr)
        mine(app, addr)
        poll(app, a, addr)
    check("three at a time", [len(moves(app, n)) for n in (0x0301, 0x0302, 0x0303)] == [1, 1, 0])
    for _ in range(ch.PROVEN):
        poll(app, b, TAG, keeps=1)
    poll(app, a, 0x0303)
    check("the next when one has proven itself", moves(app, 0x0303) == [1], app.channels.view())
    check("no command for one that is where it belongs", moves(app, TAG) == [])
    drop(app)

    poll(app, a, 0x0400)
    mine(app, 0x0400)
    app.channels.trial.clear()
    app._tag_levels[0x0400] = {"a": [-104.0, 0]}
    app.tag_meta[0x0400]["rssi"] = -104
    app.channels.checked_in(0x0400)
    check("a tag that is hardly heard stays", moves(app, 0x0400) == [])
    poll(app, a, 0x0500, board=0x13)
    mine(app, 0x0500)
    poll(app, a, 0x0500, board=0x13)
    check("a 2.4 GHz tag is left alone", moves(app, 0x0500) == [])
    poll(app, a, 0x0600, keeps=2)
    mine(app, 0x0600)
    poll(app, a, 0x0600, keeps=2)
    check("so is one on another channel", moves(app, 0x0600) == [])

    print("a tag that lost its hub")
    poll(app, a, TAG, keeps=1, lost=True)
    check("is taken off the channel first", moves(app, TAG) == [0])
    check("a hub that was just switched there is not held against it", TAG not in app.channels.falls
          and app.channels.falls == {})
    drop(app)
    poll(app, a, TAG)
    check("then moved again", moves(app, TAG) == [1])
    drop(app)
    poll(app, a, TAG)
    check("a command it did not take is not repeated at every check-in", moves(app, TAG) == [])
    drop(app)
    app.channels.since["b"] = time.time() - ch.SETTLED_S - 1
    poll(app, a, TAG, keeps=1, lost=True)
    check("the first time counts", len(app.channels.falls["0100"]) == 1 and not app.channels.stay)
    drop(app)
    poll(app, a, TAG, keeps=1, lost=True)
    drop(app)
    poll(app, a, TAG)
    check("after the second it stays", moves(app, TAG) == [] and "0100" in app.channels.stay)
    check("also after a restart", "0100" in ch.Channels(app).stay)
    check("the page is told why", "twice" in app.state()["channels"]["stay"]["0100"])
    app.channels.by_hand(TAG, 1)
    check("until the owner picks the channel again", "0100" not in app.channels.stay)
    app.channels.by_hand(TAG, 0)
    poll(app, a, TAG)
    check("picked by hand, it keeps that", moves(app, TAG) == [])

    app.close_pane("b")
    app.channels.by_hand(TAG, 1)
    poll(app, a, TAG, keeps=1, lost=True)
    check("no hub there now: it is served where it is", moves(app, TAG) == [])
    app.channels.unlocked(TAG)
    check("unlocked: back to where others can find it", moves(app, TAG) == [0])
    check("the repeats are counted per channel", app.state()["channels"]["sent"].get("0", [0])[0] >= 1,
          app.channels.view())
    mh.close(app)
    store.close()


def test_visit(tmp: Path) -> None:
    print("one hub, looking for new tags")
    store = Store(tmp / "visit.db")
    app, a, _b = start(store, second=False)
    app.set_prefs({"work_channel": 1})
    check("not needed on the channel of new tags", not app.channels.visit("a")["ok"])
    app.set_hub_radio("a", {"profile": 1})
    wait_for(lambda: app._hub_radio("a") == 1)
    check("it goes there", app.channels.visit("a", 60)["ok"] and wait_for(lambda: app._hub_radio("a") == 0))
    check("once", not app.channels.visit("a")["ok"] and "a" in app.state()["channels"]["visits"])
    poll(app, a, TAG)
    mine(app, TAG)
    poll(app, a, TAG)
    check("a tag locked meanwhile is sent to the hub's own channel", moves(app, TAG) == [1], app.channels.view())
    app.channels.visits["a"] = time.time()
    time.sleep(1.2)
    check("the hub waits for that", app._hub_radio("a") == 0)
    app.tagkeys.open_at[TAG] = time.time()      # the stand-in has no key to seal with
    check("it is delivered", mh.deliver(app, a, TAG, 0x11) and app.tag_meta[TAG]["radio"] == 1)
    check("and the hub goes back", wait_for(lambda: app._hub_radio("a") == 1 and not app.channels.visits, 8))
    app.channels.visit("a", 60)
    wait_for(lambda: app._hub_radio("a") == 0)
    app.channels.end_visit("a")
    check("or when told to", wait_for(lambda: app._hub_radio("a") == 1, 8))
    mh.close(app)
    store.close()


def main() -> int:
    from unittest import mock
    from shelfkit import app as app_mod, serial_link
    serial_link._make_serial = mh.make_port         # every port is a stand-in
    with mock.patch.object(serial_link, "port_id", lambda p: (p or "").casefold()), \
            mock.patch.object(serial_link, "usb_board", lambda p: None), \
            mock.patch.object(app_mod, "available_ports", lambda: []):
        for test in (test_rules, test_visit):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                test(Path(tmp))
    print("\nall passed" if not mh.FAILED else f"\n{len(mh.FAILED)} FAILED: {mh.FAILED}")
    return 1 if mh.FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

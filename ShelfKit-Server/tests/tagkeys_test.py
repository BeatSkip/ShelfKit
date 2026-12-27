#!/usr/bin/env python3
"""Locking tags and talking to them afterwards (shelfkit/tagkeys.py), old tags included.

    .venv\\Scripts\\python.exe ShelfKit-Server\\tests\\tagkeys_test.py

No hardware: the hub is a stand-in, and the tags behind it follow common/shelfkey/tagkey.c, whose
own rules tagkey_sim_test.py checks on a simulated 8051. "http", "lock", "attack" or "hubs" behind it
runs one part. Exit code 0 = everything passed.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import multihub_test as mh  # noqa: E402
from multihub_test import GALILEO, JUNO, check, jobs, wait_for  # noqa: E402
from own_tags_test import OWN, OwnHub  # noqa: E402
from shelfkit import app as app_mod, hubhost, serial_link, tagcrypto as tc, tagkeys, webapp  # noqa: E402
from shelfkit.app import App  # noqa: E402
from shelfkit.serial_link import PortSpec  # noqa: E402
from shelfkit.store import Store  # noqa: E402

NEW_FW, OLD_FW = " fw=1.2.0-92 avg=9uA life=900d", " fw=1.2.0-85 avg=9uA life=900d"
FREE, PUBLIC, WAIT, LOCKED = range(4)


class Tag:
    """keys=False: firmware from before the keys, which does what it is told."""

    def __init__(self, keys=True, board=0x11) -> None:
        self.keys, self.board = keys, board
        self.state, self.key, self.pkt, self.ns = FREE, None, bytes(32), bytes(16)
        self.nonce, self.counter = None, 0
        self.done: list[bytes] = []         # what it carried out
        self.seen: list[bytes] = []         # what arrived
        self.refused: list[bytes] = []
        self.img, self.file, self.fw, self.parts = b"", b"", b"", {}
        self.mitm = None

    def rx(self, m: bytes) -> list[bytes]:
        self.seen.append(m)
        if not self.keys:
            if m[0] in (23, 24) or (m[0] == 9 and m[3] & 0x40):
                raise AssertionError("an old tag was sent something about keys")
            return self.act(m, False)
        if m[0] == 9 and m[3] & 0x40:
            self.nonce, self.counter = os.urandom(8), 0
            proof = tc.tag_mac(self.key, 4, self.nonce + bytes([self.state])) if self.state in (WAIT, LOCKED) else bytes(8)
            info = bytes([1, self.state]) + self.nonce + proof + bytes(8) + self.pkt + self.ns
            info = info[:m[4]]
            return [bytes([at, 0, 0x40, len(info[at:at + 26])]) + info[at:at + 26] for at in range(0, len(info), 26)]
        if m[0] == 24:
            if self.state != LOCKED:
                self.bind(m)
            return []
        if m[0] == 23:
            counter, inner, mac = int.from_bytes(m[1:3], "little"), m[3:-8], m[-8:]
            good = self.nonce and counter > self.counter and mac == tc.tag_mac(
                self.key or bytes(16), 1, self.nonce + m[1:3] + bytes([len(inner)]) + inner)
            if not good:
                self.refused.append(m)
                return []
            self.counter = counter
            if inner[0] == 24:
                if inner[1] == 3 and self.state == WAIT:
                    self.state = LOCKED
                elif inner[1] == 4 and self.state == LOCKED:
                    self.state, self.key = FREE, None
                return []
            return self.act(inner, True) if self.state == LOCKED else []
        if self.state == LOCKED and m[0] in tagkeys.SEALED:
            self.refused.append(m)
            return []
        return self.act(m, False)

    def bind(self, m):
        if m[1] == 0:
            self.state, self.key = FREE, None
        elif m[1] == 1:
            self.commit, self.secret, self.parts = m[3:19], os.urandom(32), {}
            self.pkt, self.ns, self.state = tc.x25519(self.secret), bytes(16), PUBLIC
        elif m[1] == 2 and self.state == PUBLIC:
            self.parts[m[2]] = m[3:19]
            if len(self.parts) == 3:
                pks, ns = self.parts[0] + self.parts[1], self.parts[2]
                assert tc.digest(0x11, pks + ns) == self.commit
                if self.mitm:               # somebody in between has the tag talk to them instead
                    pks = tc.x25519(self.mitm)
                self.ns, self.state = ns, WAIT
                public = self.pkt + pks + ns
                self.key = tc.digest(0x12, tc.x25519(self.secret, pks) + public)
                self.code = "".join(str(b % 10) for b in tc.digest(0x13, public)[:4])

    def act(self, m, sealed):
        op, ok = m[0], True
        if op == 1:
            self.img = self.file = b""
        elif op == 2:
            self.img += bytes([len(m)]) + m
        elif op == 11:
            self.file += m[4:]
        elif op == 12:
            self.img += bytes([len(m)]) + m + self.file
            self.file = b""
        elif op in (4, 21):
            self.fw = b""
        elif op in (5, 22):
            self.fw += m[3 if op == 5 else 4:]
        elif op == 3 and self.state == LOCKED:
            ok = m[1:] == tc.tag_mac(self.key, 2, self.img)
        elif op == 6 and self.state == LOCKED:
            ok = m[1:] == tc.tag_mac(self.key, 3, len(self.fw).to_bytes(4, "little") + self.fw)
        elif op == 8 and ok:
            self.state, self.key = FREE, None
        if not ok:
            self.refused.append(m)
        else:
            self.done.append(m)
        return []


class KeyHub(OwnHub):
    limit = 200

    def __init__(self, tags, banner=OWN) -> None:
        super().__init__(banner)
        self.radio = tags
        self.windows: dict[int, set] = {}

    def write(self, data) -> int:
        line = bytes(data).decode("latin-1").strip()
        replies = []
        if line[:1] in "SBN" and len(line) > 6:
            raw = bytes.fromhex(line[1:])
            addr = int.from_bytes(raw[:2], "little")
            tag = self.radio.get(addr)
            if line[0] == "S":
                frames = [raw[2:-1]]
            else:
                at, frames = 3, []
                for _ in range(raw[2]):
                    frame = raw[at + 1:at + 1 + raw[at]]
                    at += 1 + raw[at]
                    if line[0] == "N":              # (index | flags, window id) in front
                        if (frame[1], frame[0] & 0x3F) in self.windows.setdefault(addr, set()):
                            continue
                        self.windows[addr].add((frame[1], frame[0] & 0x3F))
                        frame = frame[2:]
                    frames.append(frame)
            for frame in frames:
                assert len(frame) <= self.limit, f"{len(frame)} bytes is too long for this hub"
                if tag is not None:
                    replies += tag.rx(bytes(frame))
        out = super().write(data)
        for reply in replies:
            self.say(f"DATA src={addr:04x} seq=1a rssi=-30 flash={reply.hex()}")
        return out


def run(app, hub, addr, until, more=NEW_FW, timeout=12.0) -> bool:
    """The tag checks in again and again until it is so."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not app.sending:
            mh.later(app, addr)
            hub.poll(addr, hub.radio[addr].board, more)
        if wait_for(until, 0.4):
            return True
    return False


def start(store, hub, second=None):
    mh.PORTS.clear()
    mh.PORTS["COM_A"] = hub
    app = App([PortSpec("A", "COM_A")], auto_open=True, store=store)
    hub.say(hub.banner)
    wait_for(lambda: "a" in app.pane_caps)
    return app


def join(app, hub, *addrs, more=NEW_FW):
    for addr in addrs:
        hub.poll(addr, hub.radio[addr].board, more)
        wait_for(lambda: addr in app.tags or addr in app.own.others)
        if addr not in app.tags:
            app.own.add(addr)
            hub.poll(addr, hub.radio[addr].board, more)
            wait_for(lambda: app.tag_fw.get(addr))


def lock(app, hub, addr, more=NEW_FW):
    app.tagkeys.queue(addr)
    compare = run(app, hub, addr, lambda: app.tagkeys.view(addr)["code"], more)
    code = app.tagkeys.view(addr)["code"]
    same = code == getattr(hub.radio[addr], "code", None)
    app.tagkeys.confirm(addr, same)
    if same:
        run(app, hub, addr, lambda: app.tagkeys.view(addr)["state"] == "locked"
            and app.tagkeys.view(addr)["step"] is None, more)
    return compare, same, code


def picture(tmp: Path, name="p.png", noise=False) -> str:
    from PIL import Image, ImageDraw
    image = Image.effect_noise((152, 296), 90).convert("RGB") if noise else Image.new("RGB", (152, 296), "white")
    ImageDraw.Draw(image).rectangle((20, 20, 90, 200), fill="black")
    image.save(tmp / name)
    return str(tmp / name)


def test_lock(tmp: Path) -> None:
    print("locking a tag")
    A, OLD, B = 0x0100, 0x0200, 0x0300
    store = Store(tmp / "k.db")
    tags = {A: Tag(), OLD: Tag(keys=False), B: Tag()}
    hub = KeyHub(tags)
    app = start(store, hub)
    join(app, hub, A, B)
    join(app, hub, OLD, more=OLD_FW)
    view = app.tagkeys.view
    check("a new tag is open, an old one can't be locked", view(A)["state"] == "open" and view(OLD)["state"] == "old"
          and not app.tagkeys.queue(OLD)["ok"])
    compare, same, code = lock(app, hub, A)
    check("both show the same code", compare and same and len(code) == 4, code)
    check("the tag is locked", tags[A].state == LOCKED and view(A)["state"] == "locked", view(A))
    check("with the key the server has", app.tagkeys.keys[A] == tags[A].key)
    check("a second time is refused", not app.tagkeys.queue(A)["ok"])

    tag = tags[A]
    for what, queue, op in (
            ("check-in interval", lambda a: app.queue_poll_interval(a, 60), 13),
            ("power mode", lambda a: app.queue_rail_mode(a, "off"), 15),
            ("radio profile", lambda a: app.queue_tag_radio(a, 1), 16)):
        for addr, more in ((A, NEW_FW), (OLD, OLD_FW), (B, NEW_FW)):
            queue(addr)
            check(f"{what}: {'locked' if addr == A else 'old' if addr == OLD else 'open'} tag",
                  run(app, hub, addr, lambda: any(m[0] == op for m in tags[addr].done), more)
                  and wait_for(lambda: not jobs(app, addr, "running")))
    for kind, noise in (("a label", False), ("a raw photo", True)):
        path = picture(tmp, "noise.png" if noise else "p.png", noise)
        for addr, more in ((A, NEW_FW), (OLD, OLD_FW), (B, NEW_FW)):
            tags[addr].done.clear()
            app.enqueue("image", addr, kind, path=path)
            check(f"{kind}: {'locked' if addr == A else 'old' if addr == OLD else 'open'} tag",
                  run(app, hub, addr, lambda: any(m[0] == 3 for m in tags[addr].done), more, 40)
                  and wait_for(lambda: jobs(app, addr, "done")[-1]["label"] == kind, 5), tags[addr].refused)
    check("nothing we sent was refused", not tag.refused, tag.refused)
    check("the open and the old tag got everything unsealed", not any(m[0] == 23 for t in (OLD, B) for m in tags[t].seen))

    # firmware
    image = firmware_image(tmp)
    for addr, more in ((A, NEW_FW), (OLD, OLD_FW)):
        tags[addr].done.clear()
        app.enqueue("firmware", addr, "fw", path=str(image))
        check(f"firmware: {'locked' if addr == A else 'old'} tag",
              run(app, hub, addr, lambda: any(m[0] == 6 for m in tags[addr].done), more, 20)
              and wait_for(lambda: not app.sending, 10), tags[addr].refused)

    # somebody else's words
    before = len(tag.done)
    for m in ([8], [7, 1, 2], [3], [6], [13, 60, 0], [24, 0], [24, 1, 0] + [0] * 16):
        tag.rx(bytes(m))
    replay = next(m for m in tag.seen if m[0] == 23)
    tag.rx(replay)
    check("a neighbour's commands and a recording do nothing", len(tag.done) == before and tag.state == LOCKED)

    # the new id keeps the key; forgetting keeps it too
    app._rename_tag(A, 0x0101)
    tags[0x0101] = tags.pop(A)
    check("a new id keeps the lock", app.tagkeys.view(0x0101)["state"] == "locked"
          and "0101" in store.tag_keys() and "0100" not in store.tag_keys())
    app.forget_tags(["0101"])
    check("forgetting a tag keeps its key", "0101" in store.tag_keys())

    # a restart of the server
    mh.close(app)
    app = start(store, hub)
    join(app, hub, 0x0101)
    tag.done.clear()
    app.queue_poll_interval(0x0101, 300)
    check("after a restart it still listens", run(app, hub, 0x0101, lambda: any(m[0] == 13 for m in tag.done)))
    code = app.tagkeys.show_recovery()
    mh.close(app)
    store.close()

    # a lost database, and the recovery code
    store = Store(tmp / "k2.db")
    app = start(store, hub)
    join(app, hub, 0x0101)
    tag.done.clear()
    app.queue_poll_interval(0x0101, 60)
    check("with another database it does not", run(app, hub, 0x0101, lambda: app.tagkeys.view(0x0101)["state"] == "other")
          and not tag.done)
    app.cancel_queue()
    check("a typing mistake in the recovery code is noticed",
          not app.tagkeys.recover(code[:-1] + ("A" if code[-1] != "A" else "B"))["ok"])
    check("the recovery code", app.tagkeys.recover(code.lower().replace("-", " "))["ok"])
    app.queue_poll_interval(0x0101, 60)
    check("brings it back", run(app, hub, 0x0101, lambda: any(m[0] == 13 for m in tag.done))
          and app.tagkeys.view(0x0101)["state"] == "locked")
    wait_for(lambda: not jobs(app, 0x0101, "running") and not jobs(app, 0x0101, "pending"))

    app.enqueue("unlock", 0x0101, "unlock")
    check("unlocking", run(app, hub, 0x0101, lambda: tag.state == FREE and app.tagkeys.view(0x0101)["state"] == "open")
          and not store.tag_keys())
    tag.done.clear()
    app.queue_poll_interval(0x0101, 300)
    check("then it takes plain commands again", run(app, hub, 0x0101, lambda: [m for m in tag.done if m[0] == 13]))
    mh.close(app)
    store.close()


def firmware_image(tmp: Path) -> Path:
    """An Intel HEX the server takes for a Europa image."""
    data = bytearray((i * 31 + (i >> 8)) & 255 for i in range(3000))
    data[0:3] = b"\x02\x01\x00"
    data[100:106] = b"SKBD\x11\xee"
    lines = []
    for at in range(0, len(data), 16):
        row = bytes([16 if at + 16 <= len(data) else len(data) - at, at >> 8, at & 255, 0]) + data[at:at + 16]
        lines.append(":" + (row + bytes([-sum(row) & 255])).hex().upper())
    path = tmp / "shelfkit-europa-test.hex"
    path.write_text("\n".join(lines + [":00000001FF"]) + "\n")
    return path


def test_attack_and_refuse(tmp: Path) -> None:
    print("somebody in between, and somebody else's tag")
    A, B = 0x0100, 0x0300
    store = Store(tmp / "m.db")
    tags = {A: Tag(), B: Tag()}
    tags[A].mitm = os.urandom(32)
    hub = KeyHub(tags)
    app = start(store, hub)
    join(app, hub, A, B)
    app.tagkeys.queue(A)
    got_code = run(app, hub, A, lambda: app.tagkeys.view(A)["code"], timeout=5)
    check("a changed key exchange never gets as far as a code", not got_code and tags[A].state != LOCKED)
    app.cancel_queue()
    check("cancelled: it is open again", app.tagkeys.view(A) == {"state": "open", "step": None, "code": None}, app.tagkeys.view(A))

    app.tagkeys.queue(B)
    run(app, hub, B, lambda: app.tagkeys.view(B)["code"])
    app.tagkeys.confirm(B, False)
    check("different codes: the tag is told to stop, so it is not left checking in every 10 s",
          run(app, hub, B, lambda: tags[B].state == FREE) and app.tagkeys.view(B)["state"] == "open"
          and wait_for(lambda: not jobs(app, B, "pending")))

    app.tagkeys.queue(B)
    run(app, hub, B, lambda: app.tagkeys.view(B)["code"])
    app.tagkeys.talks[B]["since"] -= tagkeys.STEPS_S + 1
    check("nobody compared the code in time: the tag is told, too",
          run(app, hub, B, lambda: tags[B].state == FREE) and app.tagkeys.view(B)["step"] is None)

    app.tagkeys.queue(B)
    run(app, hub, B, lambda: app.tagkeys.view(B)["code"])
    app.cancel_queue()
    app.tagkeys.view(B)                         # what the page asks: it notices the command is gone
    wait_for(lambda: jobs(app, B, "pending"))
    app.tagkeys.queue(B)
    check("locking again right after a cancel is not stopped by it",
          run(app, hub, B, lambda: app.tagkeys.view(B)["code"]) and tags[B].state == WAIT)
    app.tagkeys.confirm(B, False)
    run(app, hub, B, lambda: tags[B].state == FREE)
    tags[B].state, tags[B].key = LOCKED, os.urandom(16)
    tags[B].pkt, tags[B].ns = tc.x25519(os.urandom(32)), os.urandom(16)
    app.tagkeys.open_at.clear()
    app.tagkeys.queue(B)
    check("a tag that is locked to a neighbour stays theirs",
          run(app, hub, B, lambda: app.tagkeys.view(B)["state"] == "other") and tags[B].state == LOCKED)
    mh.close(app)
    store.close()


def test_old_hub(tmp: Path) -> None:
    print("older hubs, and a hub with 32-byte frames")
    A, G = 0x0100, 0x0400
    for name, banner, tag, addr, limit in (("Galileo 1.1.0-70", GALILEO, Tag(), A, 200),
                                           ("Juno", JUNO, Tag(board=0x13), G, 31)):
        store = Store(tmp / f"{name[:4]}.db")
        hub = KeyHub({addr: tag}, banner)
        hub.limit = limit
        app = start(store, hub)
        join(app, hub, addr)
        _, same, _ = lock(app, hub, addr)
        check(f"{name}: locking works", same and tag.state == LOCKED)
        app.queue_poll_interval(addr, 60)
        check(f"{name}: and commands", run(app, hub, addr, lambda: any(m[0] == 13 for m in tag.done)))
        cancel = threading.Event()
        tag.done.clear()
        check(f"{name}: an NFC write is cut to fit", app._send_frame("a", addr, bytes([14, 16, 0]) + bytes(range(28)), cancel)
              and b"".join(m[3:] for m in tag.done) == bytes(range(28))
              and [m[1] for m in tag.done] in ([16], [16, 32]), tag.done)
        check(f"{name}: nothing was refused", not tag.refused)
        mh.close(app)
        store.close()


def test_http(tmp: Path) -> None:
    print("the page's calls")
    A = 0x0100
    store = Store(tmp / "h.db")
    hub = KeyHub({A: Tag()})
    app = start(store, hub)
    server = webapp.make_server(app, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path, body=None, headers=None):
        request = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(),
                                         {"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(request) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as err:
            return err.code, {}

    wait_for(lambda: hub.only)                  # it knows whom to answer: nobody yet
    hub.poll(A, 0x11, NEW_FW)
    wait_for(lambda: A in app.own.others)
    other = call("/api/state")[1]["others"][0]
    check("a new tag is offered, and can be locked", other["id"] == "0100" and other["lockable"] and not other["ignored"])
    call("/api/tags/ignore", {"id": "0100"})
    check("not mine", call("/api/state")[1]["others"][0]["ignored"])
    check("link", call("/api/tags/add", {"id": "0100", "lock": True})[1].get("queued"))
    run(app, hub, A, lambda: app.tagkeys.view(A)["code"])
    info = call("/api/state")[1]["tag_info"]["256"]["key"]
    check("the code is in the state", info["code"] == hub.radio[A].code and info["step"] == "compare", info)
    check("the same", call("/api/tags/0100/lock/code", {"match": True})[1]["result"]["ok"])
    check("locked", run(app, hub, A, lambda: app.tagkeys.view(A) == {"state": "locked", "step": None, "code": None}))
    check("nobody wrote the recovery code down yet", call("/api/state")[1]["keys"] == {"locked": 1, "saved": False})
    check("the state holds no key", app.tagkeys.keys[A].hex() not in json.dumps(call("/api/state")[1]).lower())
    for headers in ({"X-Forwarded-For": "10.0.0.9"}, {"Host": "evil.example"}):
        check(f"no recovery code with {list(headers)[0]}", call("/api/keys/recovery", None, headers)[0] == 403
              and call("/api/keys/recovery", {"code": "x"}, headers)[0] == 403)
    code = call("/api/keys/recovery")[1]["code"]
    check("the recovery code", tagkeys.read_recovery_code(code) == app.tagkeys.house()
          and call("/api/state")[1]["keys"]["saved"])
    check("a wrong one is refused", not call("/api/keys/recovery", {"code": "AAAA"})[1]["ok"])
    check("unlock", call("/api/tags/0100/unlock", {})[1]["result"]["ok"]
          and run(app, hub, A, lambda: app.tagkeys.view(A)["state"] == "open"))
    server.shutdown()
    mh.close(app)
    store.close()


PARTS = {"http": test_http, "lock": test_lock, "attack": test_attack_and_refuse, "hubs": test_old_hub}


def main() -> int:
    serial_link._make_serial = mh.make_port         # every port is a stand-in
    with mock.patch.object(serial_link, "port_id", lambda p: (p or "").casefold()), \
            mock.patch.object(serial_link, "usb_board", lambda p: None), \
            mock.patch.object(app_mod, "available_ports", lambda: []), \
            tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for test in [PARTS[a] for a in sys.argv[1:]] or PARTS.values():
            test(Path(tmp))
    print("all passed" if not mh.FAILED else f"{len(mh.FAILED)} failed: {', '.join(mh.FAILED)}")
    return 1 if mh.FAILED else 0


if __name__ == "__main__":
    # the settles of real hardware are only waiting here
    hubhost.PUSH_SETTLE_S = hubhost.BEGIN_SETTLE_S = 0.0
    hubhost.decode_settle = lambda *_: 0.0
    app_mod.FLASH_ERASE_SETTLE_S = 0.0
    sys.exit(main())

"""The tags' keys: locking a tag to this ShelfKit, and sealing what it is told from then on.

A tag from 1.2.0-92 on can be bound to one server with a key exchange over the air (shelfmsg.h
SM_OP_BIND, Documentation/wireless-security.md). After that it takes the commands in SEALED only
with this server's MAC on them. Older tags have no key: nothing here touches what they are sent.

All the tags' keys follow from one secret, the house key, and what each tag keeps next to its own
copy. So one recovery code, written down once, brings every tag back after a lost database.
"""

from __future__ import annotations

import base64
import os
import re
import secrets
import threading
import time
from pathlib import Path

from . import flashdump, hubhost, tagcrypto as tc

# shelfmsg.h
OP_SEAL, OP_BIND, OP_DUMP = 23, 24, flashdump.SM_OP_FLASH_DUMP
OP_IMG_BEGIN, OP_IMG_CHUNK, OP_IMG_END, OP_ZCHUNK, OP_ZEND = 1, 2, 3, 11, 12
OP_FW_END, OP_NFC_WRITE = 6, 14
#: SM_NEEDS_SEAL(): what a locked tag refuses unless it is sealed
SEALED = frozenset((OP_IMG_END, OP_FW_END, 7, 8, OP_DUMP, 13, OP_NFC_WRITE, 15, 16, 17))
REUSE = frozenset((OP_DUMP, OP_NFC_WRITE))  # several in a row, each checked by its answer
KEY_ADDR, NFC_FLAG = 0x400000, 0x80
INFO, INFO_ALL = 26, 74
FREE, PUBLIC, WAIT, LOCKED, DAMAGED, DEAD, ERROR = range(7)

BOARDS = {0x11, 0x14, 0x13}             # Europa, Callisto, Ganymede
MIN_FW = (1, 2, 0, 92)       # 91 has the key exchange, but no random numbers on the AX8052
OPEN_FOR_S = 3600.0                     # a tag found open is not asked again before each command
SESSION_S = 8.0
READ_S = 2.5
SMALL_INNER = 20                        # a 32-byte link: sealing adds 11, the link its own
STEPS_S = 900.0                         # the key exchange takes this long at most, and so may comparing
STARTS = 4
RECOVERY_SEEN = "keys.recovery_seen"


class Info:
    """The key state a tag reports."""

    def __init__(self, data: bytes) -> None:
        self.state, self.nonce, self.proof = data[1], data[2:10], data[10:18]
        self.pkt, self.ns = data[26:58], data[58:74]

    def proves(self, key: bytes) -> bool:
        return tc.same(self.proof, tc.tag_mac(key, tc.D_INFO, self.nonce + bytes([self.state])))


def seal(key: bytes, nonce: bytes, counter: int, inner: bytes) -> bytes:
    head = counter.to_bytes(2, "little")
    return (bytes([OP_SEAL]) + head + inner
            + tc.tag_mac(key, tc.D_SEAL, nonce + head + bytes([len(inner)]) + inner))


def agree(secret: bytes, pkt: bytes, ns: bytes) -> tuple[bytes, str] | None:
    """The key a tag with this public key has, and the code it shows. None for a bad point."""
    shared = tc.x25519(secret, pkt)
    if shared == bytes(32):
        return None
    public = pkt + tc.x25519(secret) + ns
    code = "".join(str(b % 10) for b in tc.digest(tc.H_CODE, public)[:4])
    return tc.digest(tc.H_KEY, shared + public), code


def recovery_code(secret: bytes) -> str:
    """32 bytes and a check, as 14 groups of 4 letters and digits."""
    text = base64.b32encode(secret + tc.digest(0, secret)[:3]).decode()
    return "-".join(text[i:i + 4] for i in range(0, len(text), 4))


def read_recovery_code(text: str) -> bytes | None:
    letters = re.sub(r"[^A-Z2-7]", "", str(text).upper().replace("0", "O").replace("1", "I"))
    try:
        raw = base64.b32decode(letters)
    except ValueError:
        return None
    return raw[:32] if len(raw) == 35 and raw[32:] == tc.digest(0, raw[:32])[:3] else None


class TagKeys:
    def __init__(self, app) -> None:
        self.app = app
        self.lock = threading.RLock()
        self.houses: list[bytes] = []           # the house key in use first, then older ones
        self.keys: dict[int, bytes] = {}
        self.state: dict[int, str] = {}         # locked | other | damaged, as last read
        self.open_at: dict[int, float] = {}
        self.talks: dict[int, dict] = {}        # bindings under way
        self.sessions: dict[int, dict] = {}     # nonces still good for a next command
        self.seen: str | None = None            # which house key's recovery code was shown
        self.sent: dict[int, dict] = {}         # the picture or firmware on its way to a tag
        if app.store is not None:
            self.houses = [bytes.fromhex(h) for h in app.store.house_keys()]
            for hex_id, key in app.store.tag_keys().items():
                self.keys[int(hex_id, 16)] = bytes.fromhex(key)
                self.state[int(hex_id, 16)] = "locked"

    # ── which tags ─────────────────────────────────────────────────────────
    def supported(self, addr: int) -> bool:
        have = self.app._fw_tuple(addr)
        return have is not None and have >= MIN_FW and self.app._board_of(addr) in BOARDS

    def concerns(self, addr: int, payload: bytes) -> bool:
        """Whether this command has to go through send(). Never for an older tag."""
        if not payload or payload[0] not in SEALED or addr >= 0xFF00:
            return False
        if addr in self.keys:
            return True
        return (self.supported(addr)
                and time.time() - self.open_at.get(addr, 0.0) > OPEN_FOR_S)

    def key_of(self, addr: int, info: Info, pane: str, cancel) -> bytes | None:
        """The key this locked tag proved to have, if it is one of ours."""
        with self.lock:
            mine = self.keys.get(addr)
            others = [k for a, k in self.keys.items() if a != addr]
        for key in ([mine] if mine else []) + others:
            if info.proves(key):
                self._keep(addr, key)
                return key
        if self.houses:                         # a lost database: work it out again
            whole = self.read(pane, addr, cancel, INFO_ALL)
            if whole is not None and whole.state == LOCKED:
                for house in self.houses:
                    got = agree(house, whole.pkt, whole.ns)
                    if got and whole.proves(got[0]):
                        info.nonce = whole.nonce        # the reading before is void now
                        self._keep(addr, got[0])
                        return got[0]
        return None

    def _keep(self, addr: int, key: bytes) -> None:
        with self.lock:
            new = self.keys.get(addr) != key
            self.keys[addr] = key
            self.state[addr] = "locked"
            self.open_at.pop(addr, None)
        if new and self.app.store is not None:
            self.app.store.put_tag_key(f"{addr:04X}", key.hex())

    def _drop(self, addr: int) -> None:
        with self.lock:
            self.keys.pop(addr, None)
            self.state.pop(addr, None)
            self.sessions.pop(addr, None)
        if self.app.store is not None:
            self.app.store.drop_tag_key(f"{addr:04X}")

    def renamed(self, old: int, new: int) -> None:
        with self.lock:
            key = self.keys.get(old)
        if key is not None:
            self._drop(old)
            self._keep(new, key)
        for table in (self.talks, self.open_at):
            if old in table:
                table[new] = table.pop(old)

    def wiped(self, addr: int) -> None:
        self._drop(addr)
        self.talks.pop(addr, None)

    # ── reading the key state ──────────────────────────────────────────────
    def read(self, pane_key: str, addr: int, cancel, length: int = INFO) -> Info | None:
        """Ask the tag; it must be listening. The answer comes the way a flash read-back does,
        so a hub of any version passes it on."""
        pane = self.app.panes[pane_key]
        self.sessions.pop(addr, None)           # each answer has a new nonce
        for _try in range(2):
            with self.app.lock:
                seq = pane.seq
            if not self.app._send_plain(pane_key, addr, flashdump.request_payload(KEY_ADDR, length), cancel):
                return None
            data: dict[int, bytes] = {}
            end = time.monotonic() + READ_S
            while time.monotonic() < end and not cancel.is_set():
                with self.app.lock:
                    fresh = [entry for entry in pane.log if entry[0] > seq]
                for entry in fresh:
                    seq = entry[0]
                    parsed = flashdump.parse_line(entry[3])
                    if parsed and int(parsed[0], 16) == addr and KEY_ADDR <= parsed[1] < KEY_ADDR + length:
                        data[parsed[1] - KEY_ADDR] = parsed[2]
                whole = b"".join(data[at] for at in sorted(data))
                if len(whole) >= length and 0 in data:
                    if whole[0] != 1:
                        return None
                    return Info(whole.ljust(INFO_ALL, b"\0"))
                time.sleep(0.02)
        self.app.last_answer = "the tag did not say whether it is locked"
        return None

    # ── sending ────────────────────────────────────────────────────────────
    def passed(self, addr: int, frames) -> None:
        """These frames reached the tag: what an END's MAC covers."""
        if addr not in self.keys:
            return
        for frame in frames:
            frame = bytes(frame)
            op = frame[0] if frame else 0
            if op == OP_IMG_BEGIN:          # a partial refresh is covered too (SM_IMG_PARTIAL)
                self.sent[addr] = {"image": bytearray(bytes([len(frame)]) + frame if len(frame) > 1 else b""),
                                   "file": bytearray()}
            tx = self.sent.get(addr)
            if tx is None or "image" not in tx:
                continue
            if op == OP_IMG_CHUNK:
                tx["image"] += bytes([len(frame)]) + frame
            elif op == OP_ZCHUNK:
                tx["file"] += frame[4:]
            elif op == OP_ZEND:
                tx["image"] += bytes([len(frame)]) + frame + tx["file"]
                tx["file"] = bytearray()

    def firmware(self, addr: int, image: bytes) -> None:
        self.sent[addr] = {"firmware": bytes(image)}

    def _whole(self, addr: int, key: bytes, payload: bytes) -> bytes | None:
        """An END with the MAC over what it ends."""
        tx = self.sent.get(addr) or {}
        if payload[0] == OP_IMG_END:
            return None if "image" not in tx else bytes([OP_IMG_END]) + tc.tag_mac(key, tc.D_IMAGE, bytes(tx["image"]))
        if payload[0] == OP_FW_END:
            image = tx.get("firmware")
            return None if image is None else bytes([OP_FW_END]) + tc.tag_mac(
                key, tc.D_FW, len(image).to_bytes(4, "little") + image)
        return payload

    def send(self, pane_key: str, addr: int, payload: bytes, cancel, window=None) -> bool:
        """One of the SEALED commands, sealed if the tag is locked."""
        app, payload = self.app, bytes(payload)
        if payload[0] == OP_NFC_WRITE and len(payload) > SMALL_INNER and not app._big(addr, pane_key):
            at, half = payload[1] | (payload[2] << 8), 16
            rest = payload[3 + half:]
            return (self.send(pane_key, addr, payload[:3 + half], cancel, window)
                    and self.send(pane_key, addr, bytes([OP_NFC_WRITE, (at + half) & 255, (at + half) >> 8])
                                  + rest, cancel, window))
        session = self.sessions.get(addr) if payload[0] in REUSE else None
        if session is None or time.monotonic() - session["at"] > SESSION_S:
            info = self.read(pane_key, addr, cancel)
            if info is None:
                return False
            if info.state == DAMAGED:
                self.state[addr] = "damaged"
                app.last_answer = "its key is damaged: it can only be flashed by cable"
                return False
            if info.state != LOCKED:
                if addr in self.keys:           # reset by cable, or somebody says so
                    app.note(pane_key, f"# {addr:04X} says it is not locked (state {info.state})")
                    self.state[addr] = "lost"
                self.open_at[addr] = time.time()
                return app._send_plain(pane_key, addr, payload, cancel, window)
            key = self.key_of(addr, info, pane_key, cancel)
            if key is None:
                self.state[addr] = "other"
                app.last_answer = "it is locked by another ShelfKit"
                app.note(pane_key, f"# {addr:04X} is locked by another ShelfKit")
                return False
            session = {"key": key, "nonce": info.nonce, "counter": 0}
        inner = self._whole(addr, session["key"], payload)
        if inner is None:
            app.last_answer = "it did not get everything the last frame covers"
            return False
        session["counter"] += 1
        session["at"] = time.monotonic()
        if payload[0] in REUSE:
            self.sessions[addr] = session
        else:
            self.sessions.pop(addr, None)
        return app._send_plain(pane_key, addr, seal(session["key"], session["nonce"], session["counter"], inner),
                               cancel, window)

    # ── locking and unlocking ──────────────────────────────────────────────
    def house(self) -> bytes:
        with self.lock:
            if not self.houses:
                self._new_house(os.urandom(32))
            return self.houses[0]

    def _new_house(self, secret: bytes) -> None:
        with self.lock:
            self.houses = [secret] + [h for h in self.houses if h != secret]
            if self.app.store is not None:
                self.app.store.put_house_key(secret.hex())

    def show_recovery(self) -> str:
        """The code to write down. The page reminds the owner until it has been shown once."""
        self.seen = tc.digest(0, self.house()).hex()
        self.app._save_setting(RECOVERY_SEEN, self.seen)
        return recovery_code(self.house())

    def summary(self) -> dict:
        if self.seen is None:
            self.seen = (self.app.store.setting(RECOVERY_SEEN) if self.app.store is not None else None) or ""
        return {"locked": len(self.keys),
                "saved": bool(self.houses) and self.seen == tc.digest(0, self.houses[0]).hex()}

    def recover(self, text: str) -> dict:
        secret = read_recovery_code(text)
        if secret is None:
            return {"ok": False, "error": "that is not a recovery code: check it for a typing mistake"}
        self._new_house(secret)
        return {"ok": True}

    def _talk(self, addr: int) -> dict | None:
        """The binding under way; gone when its queued command is."""
        talk = self.talks.get(addr)
        if talk is not None and talk["stage"] != "new" and not any(
                j["addr"] == addr and j["kind"] == "lock" and j["state"] in ("pending", "running")
                for j in list(self.app.queue)):
            self._stopped(addr)
            return None
        return talk

    def _stopped(self, addr: int) -> None:
        """A binding that came to nothing: tell the tag, which else checks in every 10 s until 90
        check-ins have passed, and take the code off its panel again."""
        talk = self.talks.pop(addr, None)
        if not talk or not talk.get("ns"):      # it was never asked to begin
            return

        def tell() -> None:
            self.app.enqueue("lockstop", addr, "stop locking")
            if talk["show"] and talk["code"]:
                self.app.show_again(addr)

        threading.Thread(target=tell, daemon=True).start()

    def stop(self, addr: int) -> dict:
        """The queued "lockstop": the tag drops the binding (a locked tag ignores this)."""
        if addr in self.talks:                  # locking began again meanwhile, from the start
            return {"ok": True}
        pane_key = self.app.hub_key_for(addr)
        if not self.app.panes[pane_key].worker.is_open:
            return {"ok": False, "error": "no open hub port"}
        ok = self.app._send_plain(pane_key, addr, bytes([OP_BIND, 0]), threading.Event())
        return {"ok": ok, "error": None if ok else self.app.last_answer or "the tag did not answer"}

    def queue(self, addr: int, show: bool = True) -> dict:
        if not self.supported(addr):
            return {"ok": False, "error": f"{addr:04X} needs firmware 1.2.0-92 or later to be locked"}
        if self.view(addr)["state"] == "locked":
            return {"ok": False, "error": f"{addr:04X} is locked already"}
        if self._talk(addr) is not None:
            return {"ok": False, "error": f"{addr:04X} is being locked already"}
        talk = self.talks[addr] = {"stage": "new", "show": bool(show), "since": time.time(), "starts": 0,
                                   "confirmed": False, "code": None}
        result = self.app.enqueue("lock", addr, "lock to this ShelfKit", show=bool(show))
        if talk["stage"] == "new":
            talk["stage"] = "wait"
        return result

    def confirm(self, addr: int, match: bool) -> dict:
        talk = self._talk(addr)
        if talk is None or talk["stage"] != "compare":
            return {"ok": False, "error": "there is no code to compare"}
        if match:
            talk["confirmed"] = True
            return {"ok": True}
        self._stopped(addr)
        with self.app.lock:
            job = next((j for j in self.app.queue if j["addr"] == addr and j["kind"] == "lock"
                        and j["state"] == "pending"), None)
        if job is not None:
            self.app.cancel_job(job["id"])
        self.app._event("fail", f"{addr:04X}", "the codes were different: not locked")
        return {"ok": True}

    def step(self, addr: int) -> dict:
        """What the queued "lock" does at one check-in. {"again": seconds} = go on at a next one:
        the tag needs ~10 s of arithmetic per step, and does not listen meanwhile."""
        app, cancel = self.app, threading.Event()
        talk = self.talks.get(addr)
        if talk is None:
            return {"ok": False, "error": "stopped"}

        def end(error: str | None) -> dict:
            if error:
                self._stopped(addr)
            self.talks.pop(addr, None)
            return {"ok": error is None, "error": error}

        if not talk.get("begun"):               # its first check-in: waiting for that does not count
            talk["begun"] = talk["since"] = time.time()
        if time.time() - talk["since"] > STEPS_S:
            return end("it took too long: is the tag in range?" if not talk["code"]
                       else "nobody compared the code in time")
        pane_key = app.hub_key_for(addr)
        pane = app.panes.get(pane_key)
        if pane is None or not pane.worker.is_open:
            return end("no open hub port")
        info = self.read(pane_key, addr, cancel, INFO_ALL)
        if info is None:
            return {"again": 1.0}
        if info.state == LOCKED:
            key = self.key_of(addr, info, pane_key, cancel)
            if key is None:
                self.state[addr] = "other"
                return end("it is locked by another ShelfKit")
            shown = talk["show"] and talk["code"]
            app._event("lock", f"{addr:04X}", "only this ShelfKit can change it now")
            result = end(None)
            if shown:
                app.show_again(addr)            # the code is still on its panel
            return result
        if info.state in (DAMAGED, DEAD):
            return end("its flash chip does not work, so it cannot keep a key")

        if info.state == WAIT and talk.get("key") and info.proves(talk["key"]):
            if talk["show"] and not talk["confirmed"]:
                if talk["stage"] != "compare":
                    talk["since"] = time.time()     # with several tags the owner needs a while
                talk["stage"] = "compare"
                return {"again": 5.0}
            talk["stage"] = "store"
            app._send_plain(pane_key, addr, seal(talk["key"], info.nonce, 1, bytes([OP_BIND, 3])), cancel)
            cancel.wait(0.5)                    # it erases and writes two sectors
            after = self.read(pane_key, addr, cancel)
            if after is not None and after.state == LOCKED and after.proves(talk["key"]):
                self._keep(addr, talk["key"])
                return self.step(addr) if addr in self.talks else {"ok": True}
            return {"again": 1.0}

        if info.state == PUBLIC and talk.get("ns"):
            got = agree(talk["secret"], info.pkt, talk["ns"])
            if got is not None:
                talk["key"], talk["code"] = got
                pks = tc.x25519(talk["secret"])
                parts = (pks[:16], pks[16:], talk["ns"])
                for n, part in enumerate(parts):
                    if not app._send_plain(pane_key, addr, bytes([OP_BIND, 2, n]) + part, cancel):
                        return {"again": 1.0}
                talk["stage"] = "agree"
                return {"again": 2.0}

        talk["starts"] += 1
        if talk["starts"] > STARTS:
            return end("the key exchange kept failing")
        talk.update(stage="start", secret=self.house(), ns=secrets.token_bytes(16), key=None, code=None,
                    confirmed=False)
        commit = tc.digest(tc.H_COMMIT, tc.x25519(talk["secret"]) + talk["ns"])
        app._send_plain(pane_key, addr, bytes([OP_BIND, 1, int(talk["show"])]) + commit, cancel)
        return {"again": 2.0}

    def unlock(self, addr: int) -> dict:
        """The queued "unlock": the tag forgets its key and is open to everybody again."""
        app, cancel = self.app, threading.Event()
        pane_key = app.hub_key_for(addr)
        if not app.panes[pane_key].worker.is_open:
            return {"ok": False, "error": "no open hub port"}
        for _try in range(2):
            info = self.read(pane_key, addr, cancel)
            if info is None:
                return {"ok": False, "error": app.last_answer or "the tag did not answer"}
            if info.state not in (LOCKED, DAMAGED):
                self._drop(addr)
                self.open_at[addr] = time.time()
                app._event("unlock", f"{addr:04X}", "any ShelfKit can change it now")
                return {"ok": True}
            key = self.key_of(addr, info, pane_key, cancel)
            if key is None:
                return {"ok": False, "error": "it is locked by another ShelfKit"}
            app._send_plain(pane_key, addr, seal(key, info.nonce, 1, bytes([OP_BIND, 4])), cancel)
            cancel.wait(0.5)
        return {"ok": False, "error": "the tag did not unlock"}

    # ── what the page shows ────────────────────────────────────────────────
    def view(self, addr: int) -> dict:
        """state: old (no key support), open, locked, other, damaged, lost; step while locking."""
        talk = self._talk(addr)
        state = self.state.get(addr) or ("open" if self.supported(addr) else "old")
        out = {"state": state, "step": None, "code": None}
        if talk is not None:
            out["step"] = talk["stage"]
            if talk["stage"] == "compare" and not talk["confirmed"]:
                out["code"] = talk["code"]
            elif talk["confirmed"]:
                out["step"] = "store"
        return out


def restore_picture(app, addr: int, folder: Path) -> bool:
    """Queue what a tag showed before the code: its app or template draws it again, else the
    stored picture goes out once more, pixel for pixel."""
    hex_id = f"{addr:04X}"
    if app.inkhost is not None and app.inkhost.app_of(hex_id):
        return bool(app.inkhost.refresh(hex_id, force=True))
    if app.templates is not None and app.store is not None and app.store.tag_template(hex_id):
        return bool(app.templates.redraw(hex_id, force=True))
    return resend_picture(app, addr, folder)


def resend_picture(app, addr: int, folder: Path, source: str | None = None) -> bool:
    """Queue the stored picture a tag was last sent, pixel for pixel. It keeps its file name: that is
    how a template knows its picture is still on the tag."""
    hex_id = f"{addr:04X}"
    push = app.tag_push.get(addr)
    png = app.bitmap_png(push[2], "device") if push and push[2] else None
    if png is None:
        return False
    path = folder / "again" / hex_id / Path(push[0]).name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    return bool(app.enqueue("image", addr, "its picture again", path=str(path), fit="stretch", dither="threshold",
                            **({"source": source} if source else {})).get("ok", True))

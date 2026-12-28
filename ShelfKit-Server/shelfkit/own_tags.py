"""Only our own tags: two ShelfKit systems in radio range of each other.

A hub from 1.2.0-91 on (own=1 in its banner) answers only the tags the server puts on its list
(the O commands, probes/*/src/main.c). A tag that is not on it gets no answer, so a neighbour's
tags are left to the neighbour's hub, and are not in the Fleet. They are kept here, in memory
only, so the owner can add a new tag of their own with one press.

The tags the server knows are its own. A hub that restarts answers everybody until it has the
list again; an older hub always does, and then every tag it hears is ours, as before.

A tag can also be handed over to another ShelfKit (release()): we keep what we know about it, but our
hubs stop answering it. Two hubs that answer one tag differently send it to sleep in the middle of
the other's transfer.
"""

from __future__ import annotations

import re
import threading
import time

from .firmware import board_name
from .tagkeys import BOARDS, MIN_FW

IGNORED = "own.ignored"
RELEASED = "own.released"
OWN_SLOTS = 128         # OWN_SLOTS in the hubs' main.c
KEEP_S = 3 * 3600.0     # a tag checks in every 2 h at most
KEEP_MAX = 200          # anybody can make up ids
ANSWER_S = 1.0

RE_OTHER = re.compile(r"^OTHER src=([0-9a-fA-F]{4})\b")
RE_ANSWER = re.compile(r"^(OK own|ERR \w+)")
RE_FIELD = re.compile(r" (rssi|board|fw|pf|avg|life)=(\S+)")
RE_FW = re.compile(r"^(\d+\.\d+\.\d+)-(\d+)$")


class OwnTags:
    def __init__(self, app) -> None:
        self.app = app
        self.others: dict[int, dict] = {}       # heard, and not ours
        self.told: dict[str, set[int] | None] = {}  # pane -> the list its hub has; None = everybody
        self.ignored: set[int] | None = None    # "not mine", says the owner: no popup about these
        self.released: set[int] | None = None   # ours, but another ShelfKit runs them now

    # ── what the hub says ──────────────────────────────────────────────────
    def heard(self, key: str, line: str) -> None:
        """An OTHER line: a tag the hub did not answer."""
        m = RE_OTHER.match(line)
        if m is None:
            return
        addr, fields = int(m.group(1), 16), dict(RE_FIELD.findall(line))
        if addr in self._released():
            return
        if addr in self.app.tags:
            self.told.pop(key, None)            # ours after all: the hub's list is old
            self.sync_soon(key)
            return
        with self.app.lock:
            seen = self.others.setdefault(addr, {"first": time.time(), "board": None, "fw": None})
            seen.update(at=time.time(), hub=key, rssi=int(fields["rssi"]) if "rssi" in fields else None)
            if "board" in fields:
                seen["board"] = int(fields["board"], 16)
            if "fw" in fields:
                seen["fw"] = fields["fw"]
                seen["power"] = [int(re.sub(r"\D", "", fields.get(k, "")) or 0) for k in ("avg", "life")]
            while len(self.others) > KEEP_MAX:
                del self.others[min(self.others, key=lambda a: self.others[a]["at"])]

    def restarted(self, key: str) -> None:
        self.told.pop(key, None)

    # ── what we tell the hub ───────────────────────────────────────────────
    def wanted(self) -> set[int] | None:
        """The list the hubs should have; None = answer everybody."""
        with self.app.lock:
            own = {addr for addr in self.app.tags if 1 < addr < 0xFF00} - self._released()
        if not self.app.prefs.get("own_only", True) or len(own) > OWN_SLOTS:
            return None
        return own

    def sync_soon(self, key: str | None = None) -> None:
        threading.Thread(target=self.sync, args=(key,), name="own-tags", daemon=True).start()

    def sync(self, key: str | None = None, locked: bool = False) -> None:
        """Give a hub (or all) its list, unless it has it. `locked`: the caller holds hb_lock."""
        for each in [key] if key else self.app.hub_keys():
            pane = self.app.panes.get(each)
            if pane is None or not pane.worker.is_open or not self.app.hub_capabilities(key=each).get("own"):
                continue
            if not locked and not pane.hb_lock.acquire(timeout=10):
                continue                        # the next heartbeat does it
            try:
                want = self.wanted()
                if each in self.told and self.told[each] == want or self.app._hub_busy(each):
                    continue
                self._send(each, pane, want)
            finally:
                if not locked:
                    pane.hb_lock.release()

    def _send(self, key: str, pane, want: set[int] | None) -> None:
        """The whole list. The hub answers everybody until the last line, so a tag that checks
        in meanwhile, or a list that does not arrive, costs nothing."""
        lines = ["O0"] + ([f"O{addr:04x}" for addr in sorted(want)] + ["O1"] if want is not None else [])
        for line in lines:
            with self.app.lock:
                start = pane.seq
            answer = pane.worker.write(f"{line}\n".encode("ascii")) and self.app._wait_line(
                key, RE_ANSWER, start, ANSWER_S)
            if not answer or answer.group(1) != "OK own":
                self.told.pop(key, None)        # tried again at the next heartbeat
                self.app.note(key, f"# own tags: the hub did not take {line}")
                if line != "O0":
                    pane.worker.write(b"O0\n")
                return
        self.told[key] = want
        self.app.note(key, "# own tags: the hub answers everybody" if want is None else
                      f"# own tags: the hub answers {len(want)} tag(s) of ours and nobody else")

    # ── the owner ──────────────────────────────────────────────────────────
    def expect(self, addr: int) -> None:
        """This id is ours from now on (just added, or about to be given to a tag)."""
        for key, told in list(self.told.items()):
            pane = self.app.panes.get(key)
            if told is None or addr in told or pane is None or not pane.worker.is_open:
                continue
            if len(told) >= OWN_SLOTS:
                self.sync_soon(key)             # too many for a list: answer everybody
            elif pane.worker.write(f"O{addr:04x}\n".encode("ascii")):
                told.add(addr)

    def add(self, addr: int) -> dict:
        """The owner says that a tag we heard is theirs."""
        if not 1 < addr < 0xFF00:
            return {"ok": False, "error": "this is not a tag's id"}
        with self.app.lock:
            seen = self.others.pop(addr, None)
            if addr in self.app.tags:
                return {"ok": True, "id": f"{addr:04X}"}
            if seen is None:
                return {"ok": False, "error": "this tag has not been heard"}
            hex_id = f"{addr:04X}"
            self.app.tags[addr] = self.app.store.touch_tag(hex_id, at=seen["at"]) if self.app.store else 1
            self.app.tag_seen[addr] = seen["at"]
            meta = self.app.tag_meta.setdefault(addr, {"alias": None, "notes": None, "row": None, "col": None})
            if seen["board"] is not None:
                meta["board"] = seen["board"]
            fw = RE_FW.match(seen["fw"] or "")
            if fw:                              # else not known until its next reset or tap
                info = self.app.tag_fw[addr] = {
                    "version": fw.group(1), "build": int(fw.group(2)), "avg_ua": seen["power"][0],
                    "life_days": seen["power"][1], "at": seen["at"]}
        if self.app.store is not None:
            if seen["board"] is not None:
                self.app.store.update_tag(hex_id, board=seen["board"])
            if fw:
                self.app.store.record_fw(hex_id, info["version"], info["build"], info["avg_ua"],
                                         info["life_days"], at=info["at"])
        self.expect(addr)
        self.app._event("added", hex_id, "a new tag")
        return {"ok": True, "id": hex_id}

    def _ignored(self) -> set[int]:
        if self.ignored is None:
            saved = self.app.store.setting(IGNORED) if self.app.store is not None else None
            self.ignored = {int(h, 16) for h in saved or []}
        return self.ignored

    def ignore(self, addr: int) -> None:
        with self.app.lock:
            keep = self._ignored()
            keep.add(addr)
            while len(keep) > KEEP_MAX:
                keep.pop()
            saved = sorted(f"{a:04X}" for a in keep)
        self.app._save_setting(IGNORED, saved)

    def _released(self) -> set[int]:
        if self.released is None:
            saved = self.app.store.setting(RELEASED) if self.app.store is not None else None
            self.released = {int(h, 16) for h in saved or []}
        return self.released

    def release(self, addr: int, released: bool = True) -> dict:
        """Hand a tag over to another ShelfKit, or take it back."""
        with self.app.lock:
            if addr not in self.app.tags:
                return {"ok": False, "error": f"{addr:04X} is not one of our tags"}
            if released and addr in self.app.tagkeys.keys:
                return {"ok": False, "error": f"{addr:04X} is locked to this ShelfKit: unlock it first"}
            if released and not self.app.prefs.get("own_only", True):
                return {"ok": False, "error": "the hubs answer every tag now: turn on "
                        "\"Answer only my own tags\" first"}
            keep = self._released()
            (keep.add if released else keep.discard)(addr)
            saved = sorted(f"{a:04X}" for a in keep)
        self.app._save_setting(RELEASED, saved)
        self.app._event("released" if released else "added", f"{addr:04X}",
                        "handed over to another ShelfKit" if released else "taken back")
        self.sync_soon()
        return {"ok": True, "id": f"{addr:04X}", "released": released}

    def forgotten(self, addrs) -> None:
        """Tags that were deleted here: if one is added again, it is answered again."""
        with self.app.lock:
            keep = self._released()
            if keep.isdisjoint(addrs):
                return
            keep.difference_update(addrs)
            saved = sorted(f"{a:04X}" for a in keep)
        self.app._save_setting(RELEASED, saved)

    def silence(self, key: str) -> None:
        """Before a hub's port is closed for good: an empty list. It keeps its power, and would
        go on telling our tags that there is nothing for them, against the hub that has something."""
        pane = self.app.panes[key]
        if not pane.worker.is_open or not self.app.hub_capabilities(key=key).get("own"):
            return
        if pane.hb_lock.acquire(timeout=5):
            try:
                self._send(key, pane, set())
            finally:
                self.told.pop(key, None)
                pane.hb_lock.release()

    def view(self) -> list[dict]:
        """The tags nearby that are not ours, the nearest first. Called under the app's lock."""
        now = time.time()
        for addr in [a for a, s in self.others.items() if now - s["at"] > KEEP_S or a in self.app.tags]:
            del self.others[addr]
        return [{"id": f"{addr:04X}", "rssi": s["rssi"], "board": s["board"],
                 "board_name": board_name(s["board"]), "hub": s["hub"], "fw": s["fw"],
                 "seen": round(now - s["at"], 1), "ignored": addr in self._ignored(),
                 "lockable": bool(RE_FW.match(s["fw"] or "")) and s["board"] in BOARDS and
                 tuple(int(x) for x in re.split(r"[.-]", s["fw"])) >= MIN_FW}
                for addr, s in sorted(self.others.items(), key=lambda x: -(x[1]["rssi"] or -999))]

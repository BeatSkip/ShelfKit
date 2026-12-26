"""A simulated tag: it takes the same messages as the firmware (shelfmsg.h) and shows what arrived."""

from __future__ import annotations

import os

from shelfkit import eco, hubhost, partial

SET_POLL, SET_RAIL, KEY_STATE = 13, 15, 9
FULL, QUICK = "full", "quick"


class Tag:
    def __init__(self, addr: int, name: str, volts: float = 3.0, board: int = 0x11,
                 size=(152, 296), fw: str = "1.3.0-93") -> None:
        self.addr, self.name, self.volts, self.board, self.size, self.fw = addr, name, volts, board, size, fw
        blank = b"\xff" * (size[0] * size[1] // 8)
        self.bw = self.red = blank          # the glass; 0 = ink, as in the transport planes
        self.known = False                  # after a reset it can't say what is on its glass
        self.drawn = 0                      # goes up with every refresh
        self.how = None                     # FULL or QUICK
        self.status = None                  # of the last refresh, SM_IMG_ST_*
        self.report = True                  # the next check-in is a long one
        self.poll_s, self.rail_off = 300, False
        self.up, self.seq = 1.0, 0
        self._planes, self._file, self._part = [b"", b""], b"", None

    # ── what the hub sends it ──────────────────────────────────────────────
    def take(self, m: bytes) -> list[bytes]:
        """One message; what it answers over the air."""
        op = m[0]
        if op == hubhost.OP_BEGIN:
            self._part = int.from_bytes(m[2:4], "little") if len(m) == 4 and m[1] == 1 else None
            self._planes, self._file = [b"", b""], b""
        elif op == hubhost.OP_CHUNK:
            self._planes[m[1]] += m[4:]
        elif op == hubhost.OP_ZCHUNK:
            self._file += m[4:]
        elif op == hubhost.OP_ZEND:
            self._planes[m[1]], self._file = eco.decode(self._file, size=self.size), b""
        elif op == hubhost.OP_END:
            self._draw()
        elif op == SET_POLL:
            self.poll_s = int.from_bytes(m[1:3], "little")
        elif op == SET_RAIL:
            self.rail_off = m[1] == 1
        elif op == KEY_STATE and m[3] & 0x40:       # "are you locked?": no, free
            info = (bytes([1, 0]) + os.urandom(8) + bytes(64))[:m[4]]
            return [bytes([at, 0, 0x40, len(info[at:at + 26])]) + info[at:at + 26]
                    for at in range(0, len(info), 26)]
        return []

    def _draw(self) -> None:
        first, second = self._planes
        if len(first) != len(self.bw) or len(second) != len(self.bw):
            self.status = 4
        elif self._part is None:
            self.bw, self.red, self.how, self.status = first, second, FULL, 1
        elif self.known and first == self.bw and self._part == partial.crc(self.red):
            self.bw, self.how, self.status = second, QUICK, 1
        else:
            self.status, self.report = 5, True
            return
        self.known = True
        self.drawn += 1

    # ── what it says at a check-in ─────────────────────────────────────────
    def poll_line(self, tapped: bool = False) -> str:
        self.seq = (self.seq + 1) & 0xFF
        line = (f"POLL src={self.addr:04x} seq={self.seq:02x} rssi=-61 up={int(self.up)}s att=1 "
                f"hubrssi=-63 vdd={round(self.volts * 256):04x}")
        if self.report or tapped:
            flags = (1 if self.rail_off else 0) | (4 if tapped else 0)
            shown = "" if self.status is None else f" img={self.status}/{17 if self.how == QUICK else 151}"
            line += (f" fw={self.fw} avg=9uA life=1600d{shown} radio=0 pf={flags:02x} "
                     f"sag=1a temp=21 esag=ff board={self.board:02x}")
            self.report = False
        return line

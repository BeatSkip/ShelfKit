"""A simulated tag: it takes the same messages as the firmware (shelfmsg.h) and shows what arrived."""

from __future__ import annotations

import base64
import random
import zlib

from shelfkit import app as app_mod, displays, eco, firmware, hubhost, nfclink, partial, tagkeys

from .lock import FW_BEGIN, FW_BEGIN24, FW_CHUNK, FW_CHUNK24, FW_END, WIPE, Lock

EUROPA, GANYMEDE, CALLISTO = 0x11, 0x13, 0x14
FULL, QUICK = "full", "quick"
NEWEST = "1.3.0-93"
CODE_SEGMENTS = (0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F)     # img_rx.c
TRY_HOME = 6                        # check-ins nobody answered, then it tries its band's profile 0


class Tag:
    def __init__(self, addr: int, name: str, volts: float = 3.0, board: int = EUROPA, fw: str = NEWEST) -> None:
        self.addr, self.name, self.volts, self.board, self.fw = addr, name, volts, board, fw
        panel = displays.preset_for_board(board)
        self.colours = 4 if panel.encoding == "bwry" else 3
        # as the panel scans it: what is sent is in this order
        self.size = (480, 800) if self.colours == 4 else (panel.width, panel.height)
        self.bw, self.red = self._white()   # the glass, as it is sent: two planes or two halves
        self.drawn = 0                      # goes up with every refresh
        self.how = None                     # FULL or QUICK
        self.poll_s, self.rail_off = 300, False
        self.radio = 0x10 if board == CALLISTO else 0       # profile and band, hubhost.radio_code()
        self.away = False                   # out of every hub's reach
        self.nfc = bytearray(nfclink.SM_NFC_HI)
        self.lock = Lock()
        self.seq = 0
        self._restart()

    def _white(self) -> tuple[bytes, bytes]:
        if self.colours == 4:
            return b"\x55" * hubhost.BWRY_HALF_BYTES, b"\x55" * hubhost.BWRY_HALF_BYTES
        plane = b"\xff" * (self.size[0] * self.size[1] // 8)
        return plane, plane

    def _restart(self) -> None:
        self.up = 1.0
        self.known = False                  # it can't say what is on its glass
        self.status = None                  # of the last refresh, SM_IMG_ST_*
        self.report = True                  # the next check-in is a long one
        self.unheard, self.fallback = 0, False
        self.hurry = 0.0                    # check in again this soon
        self._planes, self._file, self._part = [b"", b""], b"", None
        self._fw_head, self._fw = None, bytearray()

    # ── between visits ─────────────────────────────────────────────────────
    KEPT = ("addr", "name", "volts", "board", "fw", "drawn", "how", "known", "status", "poll_s", "rail_off",
            "radio", "away", "up")

    def save(self) -> dict:
        blobs = {k: base64.b64encode(zlib.compress(bytes(getattr(self, k)))).decode() for k in ("bw", "red", "nfc")}
        return {**{k: getattr(self, k) for k in self.KEPT}, **blobs, "lock": self.lock.save()}

    @classmethod
    def load(cls, saved: dict) -> "Tag":
        tag = cls(saved["addr"], saved["name"], saved["volts"], saved["board"], saved["fw"])
        for k in cls.KEPT:
            setattr(tag, k, saved[k])
        tag.bw, tag.red, tag.nfc = (zlib.decompress(base64.b64decode(saved[k])) for k in ("bw", "red", "nfc"))
        tag.nfc = bytearray(tag.nfc)
        tag.lock.load(saved["lock"])
        return tag

    # ── what the hub sends it ──────────────────────────────────────────────
    def take(self, m: bytes) -> list[bytes | str]:
        """One message. What it answers over the air: bytes, or a line of its log."""
        if m[0] == tagkeys.OP_DUMP and m[3] & 0x40 and self._has_keys():
            return self._read(m[1:4], self.lock.info(int.from_bytes(m[4:6], "little")))
        if self._has_keys():
            m = self.lock.open(m)
            if self.lock.busy:
                self.hurry = 3.0
            if self.lock.code and self.lock.state == tagkeys.WAIT:
                self._show_code()
        if m is None:
            return []
        op = m[0]
        if op == hubhost.OP_BEGIN:
            self._part = int.from_bytes(m[2:4], "little") if len(m) == 4 and m[1] == 1 else None
            self._planes, self._file = [b"", b""], b""
        elif op == hubhost.OP_CHUNK:
            self._planes[m[1]] += m[4:]
        elif op == hubhost.OP_ZCHUNK:
            self._file += m[4:]
        elif op == hubhost.OP_ZEND:
            self._unpack(m[1])
        elif op == hubhost.OP_END:
            self._draw()
        elif op in (FW_BEGIN, FW_BEGIN24):
            size = 2 if op == FW_BEGIN else 3
            self._fw_head = (int.from_bytes(m[1:1 + size], "little"), int.from_bytes(m[1 + size:], "little"), op)
            self._fw = bytearray()
        elif op in (FW_CHUNK, FW_CHUNK24):
            size = 2 if op == FW_CHUNK else 3
            if int.from_bytes(m[1:1 + size], "little") == len(self._fw):
                self._fw += m[1 + size:]
        elif op == FW_END:
            self._install()
        elif op == app_mod.SM_OP_SET_ID:
            self.addr = int.from_bytes(m[1:3], "little")
            return [f"id set {self.addr:04x}"]
        elif op == WIPE:
            self.addr = random.randrange(0x1000, 0xF000)
            self.poll_s, self.rail_off = 300, False
            self.radio = 0x10 if self.board == CALLISTO else 0
            self.lock.forget()
            self._restart()
            return ["factory reset"]
        elif op == app_mod.SM_OP_SET_POLL:
            self.poll_s = int.from_bytes(m[1:3], "little")
        elif op == app_mod.SM_OP_SET_RAIL:
            self.rail_off = m[1] == 1
        elif op == app_mod.SM_OP_SET_RADIO:
            self.radio = m[1]
            self._restart()
        elif op == nfclink.SM_OP_NFC_WRITE:
            at = int.from_bytes(m[1:3], "little")
            self.nfc[at:at + len(m) - 3] = m[3:]
        elif op == tagkeys.OP_DUMP:
            at, length = int.from_bytes(m[1:4], "little"), int.from_bytes(m[4:6], "little")
            data = (self.nfc[at & 0xFFFF:] if m[3] & 0x80 else b"")[:length]
            return self._read(m[1:4], bytes(data).ljust(length, b"\xff"))
        return []

    @staticmethod
    def _read(start: bytes, data: bytes) -> list[bytes]:
        first = int.from_bytes(start, "little")
        return [(first + at).to_bytes(3, "little") + bytes([len(data[at:at + 26])]) + data[at:at + 26]
                for at in range(0, len(data), 26)]

    def _version(self) -> tuple:
        return tuple(int(n) for n in self.fw.replace("-", ".").split("."))

    def _has_keys(self) -> bool:
        return self._version() >= tagkeys.MIN_FW

    def _unpack(self, plane: int) -> None:
        try:
            if self.colours == 4:
                frame = eco.decode_bwry(self._file, None)
                self._planes = [frame[:hubhost.BWRY_HALF_BYTES], frame[hubhost.BWRY_HALF_BYTES:]]
            else:
                self._planes[plane] = eco.decode(self._file, size=self.size)
        except ValueError:
            self._planes[plane] = b""       # END finds it missing
        self._file = b""

    def _draw(self) -> None:
        first, second = self._planes
        if len(first) != len(self.bw) or len(second) != len(self.bw):
            self.status, self.report = 4, True
        elif self._part is None:
            self.show(first, second)
        elif self.known and first == self.bw and self._part == partial.crc(self.red):
            self.show(second, self.red, QUICK)
        else:
            self.status, self.report = 5, True

    def show(self, bw: bytes, red: bytes, how: str = FULL) -> None:
        self.bw, self.red, self.how, self.status, self.known = bw, red, how, 1, True
        self.drawn += 1

    def _show_code(self) -> None:
        """The code to compare, in the firmware's four seven-segment digits. (Ganymede's are bigger.)"""
        code, self.lock.code = self.lock.code, None
        w, h = self.size
        row, tall, bar = w // 8, 64, 7
        cell, top, out = (row - 1) // 4, (h - tall) // 2, bytearray()
        for y in range(h):
            line, i = bytearray(b"\xff" * row), y - top
            if 0 <= i < tall:
                on = (0x01 if i < bar else 0x08 if i >= tall - bar
                      else 0x40 if (tall - bar) // 2 <= i < (tall + bar) // 2 else 0)
                upper = i < tall // 2
                for d, digit in enumerate(code):
                    bits, at = CODE_SEGMENTS[digit], 1 + d * cell
                    if bits & on:
                        line[at:at + cell - 1] = bytes(cell - 1)
                    if bits & (0x20 if upper else 0x10):
                        line[at] &= 0x0F
                    if bits & (0x02 if upper else 0x04):
                        line[at + cell - 2] &= 0xF0
            out += line
        if self.colours == 4:               # one bit becomes two: 0 -> 00 black, 1 -> 01 white
            wide = bytes(sum((n >> b & 1) << (2 * b) for b in range(4)) for n in range(16))
            out = b"".join(bytes([wide[b >> 4], wide[b & 15]]) for b in out)
            self.show(out[:hubhost.BWRY_HALF_BYTES], out[hubhost.BWRY_HALF_BYTES:])
        else:
            self.show(bytes(out), self._white()[1])
        self.known = False

    def _install(self) -> None:
        """The whole new firmware: checked as the real one does, then it restarts into it."""
        image, head = bytes(self._fw), self._fw_head
        self._fw_head, self._fw = None, bytearray()
        if head is None or len(image) != head[0]:
            return
        check = firmware.crc16(image) if head[2] == FW_BEGIN else firmware.crc32(image)
        stamp = firmware.build_info(image)
        if check != head[1] or stamp is None or firmware.board_info(image) != self.board:
            return
        self.fw = stamp["text"]
        self._restart()

    # ── what it says at a check-in ─────────────────────────────────────────
    def answered(self, yes: bool) -> None:
        """Whether a hub answered. After a while without, it tries profile 0 of its band."""
        if yes:
            self.unheard = 0
            return
        self.unheard += 1
        if self.unheard % TRY_HOME == 0:
            self.fallback = not self.fallback

    @property
    def on_air(self) -> int:
        """The radio profile it uses now."""
        return self.radio & 0x10 if self.fallback else self.radio

    def poll_line(self, tapped: bool = False, word: str = "POLL") -> str:
        self.seq = (self.seq + 1) & 0xFF
        rssi = -52 - self.addr % 23 + random.randint(-2, 2)
        volts = round(self.volts * 256) + random.randint(-1, 1)
        line = (f"{word} src={self.addr:04x} seq={self.seq:02x} rssi={rssi} up={int(self.up)}s att=1 "
                f"hubrssi={rssi - 2} vdd={volts:04x}")
        if self.report or tapped:
            left = app_mod.battery_percent(self.volts)
            power = f" fw={self.fw} avg={31 if self.board == GANYMEDE else 9}uA life={16 * left}d"
            shown = "" if self.status is None else f" img={self.status}/{17 if self.how == QUICK else 151}"
            if self.board == GANYMEDE:      # Juno leaves the rest out
                line += f"{power}{shown} board={self.board:02x}"
            else:
                flags = (1 if self.rail_off else 0) | (2 if self.fallback else 0) | (4 if tapped else 0)
                line += (f"{power}{shown} radio={self.radio} pf={flags:02x} "
                         f"sag={round(256 * (0.08 + 0.4 * (3.05 - self.volts))) & 0xFF:02x} temp=21 esag=ff "
                         f"board={self.board:02x}")
            if word == "POLL":
                self.report = False
        return line

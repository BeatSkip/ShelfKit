"""A simulated hub: the serial port the server opens, with a Galileo or Juno and its tags behind it."""

from __future__ import annotations

_START = "*** ShelfKit hub, node 0001 net 5a dump=1 batch=1 show=0 unarm=1 "
GALILEO = _START + "wait=1 bgshow=1 led=1 win=1 mc=0 own=1 radio={radio} band={band} panel=152x296 board=a1 fw=1.2.0-91"
JUNO = _START + "own=1 board=a2 led=1 radio=cc2531 ch=25 fw=1.2.0-91"


class Hub:
    def __init__(self, port: str, tags: list, banner: str = GALILEO, radio: int = 0) -> None:
        self.port, self._banner, self.radio = port, banner, radio
        self.tags = tags                # all that could hear it, in every hub the same list
        self.armed: set[int] = set()
        self.own: set[int] = set()      # O<addr>: ours
        self.own_only = False           # O1: answer nobody else
        self.hears = None               # the server's end: SerialWorker._emit
        self._said: list[str] = []
        self._line = ""
        self.is_open = self.dtr = self.rts = False
        self.baudrate, self.in_waiting = 115200, 0

    @property
    def band(self) -> str:
        return "us" if self.radio & 0x10 else "eu"

    @property
    def juno(self) -> bool:
        return self._banner is JUNO

    # ── what pyserial's Serial offers ──────────────────────────────────────
    def open(self) -> None:
        self.is_open = True

    def close(self) -> None:
        self.is_open = False

    def flush(self) -> None:
        pass

    def read(self, _n: int = 1) -> bytes:
        return b""                      # lines go through hand_over()

    def write(self, data: bytes) -> int:
        *lines, self._line = (self._line + bytes(data).decode("latin-1")).split("\n")
        for line in lines:
            if line.strip():
                self._command(line.strip())
        return len(data)

    # ── the hub ────────────────────────────────────────────────────────────
    def say(self, line: str) -> None:
        self._said.append(line)

    def hand_over(self) -> None:
        while self._said and self.hears is not None and self.is_open:
            self.hears(self._said.pop(0).encode("latin-1"))

    def reaches(self, tag) -> bool:
        if tag.away or not self.is_open or self.juno != (tag.board == 0x13):
            return False
        return self.juno or tag.on_air == self.radio

    def check_in(self, tag, tapped: bool = False) -> bool:
        """The tag polls: was it answered? The hub logs its answer first, as the real one does."""
        if self.own_only and tag.addr not in self.own:
            self.say(tag.poll_line(tapped, "OTHER"))
            return False
        self.say(f"RSP {tag.addr:04x} cmd={'01' if tag.addr in self.armed else '00'}")
        self.say(tag.poll_line(tapped))
        self.armed.discard(tag.addr)
        return True

    def _command(self, line: str) -> None:
        c, rest = line[0], line[1:]
        if line == "P":
            self.say("PONG")
        elif line == "V":
            self.say(self._banner.format(radio=self.radio & 15, band=self.band))
        elif c == "Q":
            self.armed.add(int(rest[:4], 16))
            self.say("OK data")
        elif c == "U":
            self.armed.discard(int(rest[:4], 16))
            self.say("OK unarm")
        elif c == "O" and rest in ("0", "1"):
            self.own_only = rest == "1"
            if not self.own_only:
                self.own.clear()
            self.say(f"OK own {rest}")
        elif c == "O":
            self.own.add(int(rest, 16))
            self.say("OK own+")
        elif c == "G":
            self.say(f"OK led {rest[:1]}")
        elif c == "F" and not self.juno:
            self.radio = int(rest, 16)
            self.say(f"OK radio {self.radio & 15} band={self.band}")
        elif c in "SBN" and not (c == "N" and self.juno):
            self._send(c, bytes.fromhex(rest)[:-1])
        else:
            self.say("ERR cmd")

    def _send(self, c: str, raw: bytes) -> None:
        addr = int.from_bytes(raw[:2], "little")
        tag = next((t for t in self.tags if t.addr == addr and self.reaches(t)), None)
        if tag is None:
            self.say(f"SENT {addr:04x} fail att=4")
            return
        frames, at = ([raw[2:]], 0) if c == "S" else ([], 3)
        while c != "S" and at < len(raw):
            size = raw[at]
            frames.append(raw[at + 1 + (2 if c == "N" else 0):at + 1 + size])  # N: 2 bytes of window header
            at += 1 + size
        answers = [a for frame in frames for a in tag.take(frame)]
        self.say(f"SENT {addr:04x} ok att=1" + (f" win={len(frames)}" if c == "N" else ""))
        for a in answers:
            self.say(a if isinstance(a, str) else
                     f"DATA src={addr:04x} seq=00 rssi=-61 flash={a.ljust(30, bytes(1)).hex()}")

"""A simulated hub: the serial port the server opens, with a Galileo and its tags behind it."""

from __future__ import annotations

GALILEO = ("*** ShelfKit hub, node 0001 net 5a dump=1 batch=1 show=0 unarm=1 wait=1 bgshow=1 led=1 "
           "win=1 mc=0 own=1 radio=0 band=eu panel=152x296 board=a1 fw=1.2.0-91")


class Hub:
    def __init__(self, port: str, tags: list, banner: str = GALILEO) -> None:
        self.port, self.banner = port, banner
        self.tags = {t.addr: t for t in tags}
        self.armed: set[int] = set()
        self.hears = None               # the server's end: SerialWorker._emit
        self._said: list[str] = []
        self._line = ""
        self.is_open = self.dtr = self.rts = False
        self.baudrate, self.in_waiting = 115200, 0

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

    def check_in(self, tag, tapped: bool = False) -> None:
        """The tag polls. The hub logs its answer first, as the real one does."""
        self.say(f"RSP {tag.addr:04x} cmd={'01' if tag.addr in self.armed else '00'}")
        self.say(tag.poll_line(tapped))
        self.armed.discard(tag.addr)

    def _command(self, line: str) -> None:
        c, rest = line[0], line[1:]
        if line == "P":
            self.say("PONG")
        elif line == "V":
            self.say(self.banner)
        elif c == "Q":
            self.armed.add(int(rest[:4], 16))
            self.say("OK data")
        elif c == "U":
            self.armed.discard(int(rest[:4], 16))
            self.say("OK unarm")
        elif c == "O":
            self.say("OK own+" if rest[:1] == "+" else f"OK own {rest[:1] or 1}")
        elif c == "G":
            self.say(f"OK led {rest[:1]}")
        elif c == "F":
            self.say(f"OK radio {int(rest, 16) & 15} band=eu")
        elif c in "SBN":
            self._send(c, bytes.fromhex(rest)[:-1])
        else:
            self.say("ERR cmd")

    def _send(self, c: str, raw: bytes) -> None:
        addr, tag = int.from_bytes(raw[:2], "little"), None
        tag = self.tags.get(addr)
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
            self.say(f"DATA src={addr:04x} seq=00 rssi=-61 flash={a.ljust(30, bytes(1)).hex()}")

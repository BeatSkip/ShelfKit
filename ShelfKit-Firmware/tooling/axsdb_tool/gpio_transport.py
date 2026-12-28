"""The AX8052 debug wire on a Raspberry Pi's own GPIO header, without the RP2350 adapter.

``GpioTransport`` is a ``client.Transport``: the same client, unlock and flash steps as through
the adapter, with the bits put on the header pins here. Two ways to do that:

* ``CWire``: gpio_wire.c, built on the Pi with ``axsdb.py build-gpio`` (needs only a C compiler).
* ``LineWire``: the same in Python through libgpiod, used when the helper isn't built. Many times
  slower: fine for ``info`` and reading a few bytes, not for flashing a whole chip.

Both use the kernel's GPIO character device, so no chip register is touched on any Pi.
Used on a Raspberry Pi 3B with a real target.
"""

from __future__ import annotations

import atexit
import ctypes
import errno
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import weakref
import zlib
from dataclasses import dataclass, fields
from pathlib import Path

from . import protocol as p
from .client import DebugError

SERVER = Path(__file__).resolve().parents[3] / "ShelfKit-Server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))
from shelfkit import gpio_lines  # noqa: E402 - after the path fix

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "gpio_wire.c"
# Named after its source: a program that has an older one loaded gets that one again for the same name
HELPER = HERE / "build" / f"axsdb_wire-{zlib.crc32(SOURCE.read_bytes().replace(bytes((13, 10)), bytes((10,)))):08x}.so"

AUTO = 0xFF                 # one reply byte, and a second one if it follows
TAIL_CLOCKS = 32
NO_PIN = 255

# BCM number -> pin on the 40-pin header
HEADER_PIN = {0: 27, 1: 28, 2: 3, 3: 5, 4: 7, 5: 29, 6: 31, 7: 26, 8: 24, 9: 21, 10: 19, 11: 23,
              12: 32, 13: 33, 14: 8, 15: 10, 16: 36, 17: 11, 18: 12, 19: 35, 20: 38, 21: 40,
              22: 15, 23: 16, 24: 18, 25: 22, 26: 37, 27: 13}
RESERVED = {0: "the HAT ID EEPROM", 1: "the HAT ID EEPROM",
            14: "the Pi's UART (TXD)", 15: "the Pi's UART (RXD)"}
NAMES = {"clk": "DBG_CLK", "data": "DBG_DATA", "dbg_en": "DBG_EN", "reset": "RESET_N",
         "pull": "data pull-up", "pb3": "PB3"}


@dataclass(frozen=True)
class GpioPins:
    """BCM numbers. The defaults are one block at the far end of the header (pins 29-37, ground
    on 39). RESET_N and PB3 sit on pins the Pi pulls up at power-on, DBG_EN and DBG_CLK on pins
    it pulls down, so an idle Pi leaves a wired target alone."""

    clk: int = 19
    data: int = 26
    dbg_en: int = 13
    reset: int | None = 5           # None: not wired
    pull: int = 16
    pb3: int = 6

    def items(self) -> list[tuple[str, int]]:
        return [(f.name, getattr(self, f.name)) for f in fields(self)
                if getattr(self, f.name) is not None]

    @classmethod
    def parse(cls, text: str = "", **given) -> "GpioPins":
        """'clk=19,data=26,reset=none' (or the same as keywords); the rest keeps its default."""
        values = {name: value for name, value in given.items() if value is not None}
        for part in filter(None, (text or "").replace(" ", "").split(",")):
            name, sep, value = part.partition("=")
            if not sep or name.replace("-", "_") not in NAMES:
                raise DebugError(f"bad GPIO pin {part!r}: use NAME=BCM with NAME one of "
                                 f"{', '.join(NAMES)}")
            values[name.replace("-", "_")] = value
        for name, value in list(values.items()):
            if str(value).lower() == "none":
                if name != "reset":
                    raise DebugError(f"{NAMES[name]} can't be left out: only RESET_N is optional")
                values[name] = None
                continue
            try:
                values[name] = int(str(value))
            except ValueError:
                raise DebugError(f"{NAMES[name]}: not a GPIO number: {value!r}") from None
        return cls(**values)

    def check(self, header: bool = True) -> "GpioPins":
        """Refuse pins that can't work. `header`: these are a Raspberry Pi's header pins."""
        seen: dict[int, str] = {}
        for name, gpio in self.items():
            if not 0 <= gpio < NO_PIN or (header and gpio > 27):
                raise DebugError(f"{NAMES[name]}: GPIO{gpio} is not on the header (0..27)")
            if header and gpio in RESERVED:
                raise DebugError(f"{NAMES[name]}: GPIO{gpio} belongs to {RESERVED[gpio]}")
            if gpio in seen:
                raise DebugError(f"GPIO{gpio} is used twice ({NAMES[seen[gpio]]} and {NAMES[name]})")
            seen[gpio] = name
        return self

    def describe(self) -> str:
        return ", ".join(f"{NAMES[name]} GPIO{gpio} (pin {HEADER_PIN.get(gpio, '?')})"
                         for name, gpio in self.items())


def resolve_chip(chip: str | None) -> str:
    """The gpiochip to use; refuses a machine whose header we can't tell."""
    if not sys.platform.startswith("linux"):
        raise DebugError("GPIO debugging needs Linux on the machine the target is wired to "
                         "(a Raspberry Pi); elsewhere use --port with the RP2350 adapter")
    try:
        if chip:
            return gpio_lines.find_chip(chip)
        if gpio_lines.pi_model() is None:
            raise DebugError("this is not a Raspberry Pi: name the chip with --gpio-chip if its "
                             "lines really are wired to the target")
        found = gpio_lines.header_chip()
    except gpio_lines.GpioError as exc:
        raise DebugError(str(exc)) from None
    if found is None:
        raise DebugError("the Raspberry Pi's header chip was not found. Fill in the GPIO chip under Settings > "
                         "Raspberry Pi GPIO (--gpio-chip on the command line): gpiochip0 on a Pi 4 or older")
    return found


# ── the C helper ──────────────────────────────────────────────────────────
def source_id() -> int:
    return zlib.crc32(SOURCE.read_bytes().replace(b"\r\n", b"\n"))


def find_compiler() -> str | None:
    return os.environ.get("CC") or next(
        filter(None, map(shutil.which, ("cc", "gcc", "clang"))), None)


def build_command(compiler: str, out: Path) -> list[str]:
    return [compiler, "-std=gnu11", "-O2", "-Wall", "-shared", "-fPIC",
            f"-DAXW_SOURCE_ID={source_id()}u", "-o", str(out), str(SOURCE)]


def build_helper(out: Path = HELPER) -> Path:
    """Compile gpio_wire.c. Needs a C compiler and the kernel's headers (both on Raspberry Pi OS)."""
    if not sys.platform.startswith("linux"):
        raise DebugError("the GPIO helper is built on the Raspberry Pi itself (Linux)")
    compiler = find_compiler()
    if not compiler:
        raise DebugError("no C compiler found: sudo apt install build-essential")
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_suffix(f".{os.getpid()}.tmp")
    try:
        done = subprocess.run(build_command(compiler, temporary), capture_output=True, text=True)
        if done.returncode:
            raise DebugError(f"building the GPIO helper failed:\n{done.stderr.strip()}")
        os.replace(temporary, out)
        for old in out.parent.glob("axsdb_wire*.so"):       # from older sources
            if old != out:
                old.unlink(missing_ok=True)
    finally:
        temporary.unlink(missing_ok=True)
    return out


def load_helper(path: Path | None = None) -> tuple[ctypes.CDLL | None, str | None]:
    """(library, None), or (None, why it can't be used)."""
    path = path or HELPER
    if not path.is_file():
        return None, "the GPIO helper is not built (python ShelfKit-Firmware/tooling/axsdb.py build-gpio)"
    try:
        lib = ctypes.CDLL(str(path))
        lib.axw_source_id.restype = ctypes.c_uint32
        built_from = lib.axw_source_id()
    except (OSError, AttributeError) as exc:
        return None, f"the GPIO helper does not load ({exc}): build it again"
    if built_from != source_id():
        return None, "the GPIO helper is from older sources: run axsdb.py build-gpio again"
    u8, handle, number = ctypes.POINTER(ctypes.c_uint8), ctypes.c_void_p, ctypes.c_int
    for name, args, result in (
            ("axw_open", [ctypes.c_char_p, u8, ctypes.c_uint32, ctypes.POINTER(number)], handle),
            ("axw_close", [handle], None),
            ("axw_safe", [handle], number),
            ("axw_pins", [handle, number], number),
            ("axw_send", [handle, u8, number], number),
            ("axw_read", [handle, number, u8], number),
            ("axw_idle", [handle, number, number], number),
            ("axw_exchange", [handle, u8, number, number, number, u8, ctypes.POINTER(number)], number),
            ("axw_sequence", [handle, u8, u8, u8, u8, number, number, u8, ctypes.POINTER(number)], number)):
        function = getattr(lib, name)
        function.argtypes, function.restype = args, result
    return lib, None


def _bytes(data: bytes):
    return (ctypes.c_uint8 * len(data)).from_buffer_copy(data)


class CWire:
    """gpio_wire.c through ctypes."""

    def __init__(self, lib, chip: str, pins: GpioPins, half_ns: int) -> None:
        self._lib = lib
        offsets = _bytes(bytes(NO_PIN if gpio is None else gpio for gpio in (
            pins.clk, pins.data, pins.dbg_en, pins.reset, pins.pull, pins.pb3)))
        error = ctypes.c_int()
        self._handle = lib.axw_open(chip.encode(), offsets, half_ns, ctypes.byref(error))
        if not self._handle:
            raise DebugError(_open_problem(-error.value, chip, pins))

    def _check(self, code: int) -> None:
        if code == 1:
            raise DebugError("target reply timeout")
        if code == 2:
            raise DebugError("target reply has a zero stop bit")
        if code:
            raise DebugError(f"GPIO: {os.strerror(-code) if code < 0 else 'invalid request'}")

    def safe(self) -> None:
        self._check(self._lib.axw_safe(self._handle))

    def pins(self, mask: int) -> None:
        self._check(self._lib.axw_pins(self._handle, mask))

    def send(self, data: bytes) -> None:
        self._check(self._lib.axw_send(self._handle, _bytes(data), len(data)))

    def read(self, clocks: int) -> list[int]:
        bits = (ctypes.c_uint8 * clocks)()
        self._check(self._lib.axw_read(self._handle, clocks, bits))
        return list(bits)

    def idle(self, clocks: int, drive_high: bool) -> None:
        self._check(self._lib.axw_idle(self._handle, clocks, int(drive_high)))

    def exchange(self, command: bytes, expected: int, timeout: int) -> bytes:
        reply, got = (ctypes.c_uint8 * 16)(), ctypes.c_int()
        self._check(self._lib.axw_exchange(self._handle, _bytes(command), len(command), expected,
                                           timeout, reply, ctypes.byref(got)))
        return bytes(reply[:got.value])

    def sequence(self, steps: list, timeout: int) -> bytes:
        commands, wants, polls = zip(*steps)
        reply, done = (ctypes.c_uint8 * sum(wants))(), ctypes.c_int()
        self._check(self._lib.axw_sequence(
            self._handle, _bytes(b"".join(commands)), _bytes(bytes(map(len, commands))), _bytes(bytes(wants)),
            _bytes(bytes(polls)), len(steps), timeout, reply, ctypes.byref(done)))
        return bytes(reply)

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle:
            self._lib.axw_close(handle)


def _open_problem(code: int, chip: str, pins: GpioPins) -> str:
    used = ", ".join(f"GPIO{gpio}" for _name, gpio in pins.items())
    if code in (errno.EACCES, errno.EPERM):
        return (f"no access to {chip}: add the user to the 'gpio' group "
                f"(sudo usermod -aG gpio $USER) and log in again")
    if code == errno.EBUSY:
        return (f"one of {used} is already in use (a hub's reset/BOOT pin, another program, or an "
                f"interface such as SPI or 1-Wire): free it or pick other pins")
    if code in (errno.ENOTTY, errno.EINVAL):
        return (f"{chip} refused the request ({os.strerror(code)}): it needs the GPIO character "
                f"device of Linux 5.10 or newer, and lines {used} must exist")
    return f"{chip}: {os.strerror(code)}"


# ── the same in Python ────────────────────────────────────────────────────
class LineWire:
    """The wire through libgpiod's Python binding (gpio_lines.IoLine), one call per edge."""

    def __init__(self, chip: str, pins: GpioPins, half_ns: int, line_factory=None) -> None:
        factory = line_factory or gpio_lines.IoLine
        self._half_ns = half_ns
        self._lines: dict = {}
        self._clk_out = self._data_out = False
        self._data = 1
        try:
            for name, gpio in pins.items():
                self._lines[name] = factory(chip, gpio, f"shelfkit axsdb {name}")
            self.safe()
        except gpio_lines.GpioError as exc:
            self.close()
            raise DebugError(str(exc)) from None
        except BaseException:
            self.close()
            raise

    def _pause(self) -> None:
        if self._half_ns:
            end = time.perf_counter_ns() + self._half_ns
            while time.perf_counter_ns() < end:
                pass

    def _wire(self, clk_out: bool, data_out: bool, data: int = 1) -> None:
        if clk_out:
            self._lines["clk"].output(0)
        else:
            self._lines["clk"].input("down")
        if data_out:
            self._lines["data"].output(data)
        else:
            self._lines["data"].input("off")
        self._clk_out, self._data_out, self._data = clk_out, data_out, data

    def _prepare(self, drive_data: bool) -> None:
        if not (self._clk_out and self._data_out == drive_data and (not drive_data or self._data)):
            self._wire(True, drive_data)

    def _clock(self, data: int | None = None) -> None:
        clock = self._lines["clk"]
        clock.set(1)
        if data is not None and data != self._data:     # with the rising edge, clock first
            self._lines["data"].set(data)
            self._data = data
        self._pause()
        clock.set(0)
        self._pause()

    def _clock_read(self) -> int:
        self._clock()
        return self._lines["data"].get()

    def _send_frames(self, data: bytes) -> None:
        self._prepare(True)
        for value in data:
            frame = p.encode_host_frame(value)
            for bit in range(16):
                self._clock((frame >> bit) & 1)

    def _reply(self, timeout: int) -> int | None:
        for _ in range(timeout):
            if not self._clock_read():
                break
        else:
            return None
        value = sum(self._clock_read() << bit for bit in range(9))
        if not value & 0x100:
            raise DebugError("target reply has a zero stop bit")
        return value & 0xFF

    def safe(self) -> None:
        self._wire(False, False)
        self._controls(dbg_en=0, reset=1, pull=None, pb3=None)

    def _controls(self, **levels) -> None:
        for name, level in levels.items():
            line = self._lines.get(name)
            if line is None:
                continue
            if level is None:
                line.input("off")
            else:
                line.output(level)

    def pins(self, mask: int) -> None:
        self._wire(False, False)
        self._controls(dbg_en=int(bool(mask & p.PIN_DBG_EN)), reset=int(bool(mask & p.PIN_RST_N)),
                       pull=1 if mask & p.PIN_DATA_PULL else None,
                       pb3=None if mask & p.PIN_PB3 else 0)

    def send(self, data: bytes) -> None:
        try:
            self._send_frames(data)
        finally:
            self._wire(True, False)

    def read(self, clocks: int) -> list[int]:
        try:
            self._prepare(False)
            return [self._clock_read() for _ in range(clocks)]
        finally:
            self._wire(True, False)

    def idle(self, clocks: int, drive_high: bool) -> None:
        try:
            self._prepare(drive_high)
            for _ in range(clocks):
                self._clock()
        finally:
            self._wire(True, False)

    def exchange(self, command: bytes, expected: int, timeout: int) -> bytes:
        try:
            self._send_frames(command)
            self._wire(True, False)     # released while the clock is low
            reply = bytearray()
            for _ in range(1 if expected == AUTO else expected):
                value = self._reply(timeout)
                if value is None:
                    raise DebugError("target reply timeout")
                reply.append(value)
            if expected == AUTO:
                value = self._reply(TAIL_CLOCKS)
                if value is not None:
                    reply.append(value)
            return bytes(reply)
        finally:
            self._wire(True, False)

    def sequence(self, steps: list, timeout: int) -> bytes:
        out = bytearray()
        for command, want, poll in steps:
            for _ in range(5000):
                reply = self.exchange(command, want, timeout)
                if not reply[0] & poll:
                    break
            out += reply
        return bytes(out)

    def close(self) -> None:
        lines, self._lines = self._lines, {}
        # Safe, then weak pulls so DBG_EN stays low and RESET_N high after the lines are given back.
        for name, line in lines.items():
            try:
                if name == "dbg_en":
                    line.output(0)
                    line.input("down")
                elif name == "reset":
                    line.output(1)
                    line.input("up")
                else:
                    line.input("down" if name == "clk" else "off")
            except Exception:  # noqa: BLE001 - the other lines must still be made safe
                pass
            line.close()


def open_wire(chip: str, pins: GpioPins, half_ns: int):
    """The fast wire when the helper is built, else the Python one. -> (wire, note or None)"""
    lib, why = load_helper()
    if lib is not None:
        return CWire(lib, chip, pins, half_ns), None
    return LineWire(chip, pins, half_ns), f"{why}. Using libgpiod from Python: much slower."


# ── the transport ─────────────────────────────────────────────────────────
_live: weakref.WeakSet = weakref.WeakSet()


class GpioTransport:
    """``client.Transport`` on GPIO pins. Always call close(); it leaves every pin safe.

    ``has_exchange`` tells the client to take replies as they come instead of reading a fixed
    window after every command. The flash and memory steps stay the client's own.
    """

    has_exchange = True

    def __init__(self, pins: GpioPins | None = None, *, chip: str | None = None, khz: float = 0,
                 wire=None) -> None:
        self.pins = (pins or GpioPins()).check(header=chip is None or bool(gpio_lines.pi_model()))
        self.note: str | None = None
        self._lock = threading.RLock()
        self._wire = wire
        if wire is None:
            if khz < 0:
                raise DebugError("the clock limit is a positive number of kHz")
            half_ns = int(500_000 / khz) if khz else 0
            self._wire, self.note = open_wire(resolve_chip(chip), self.pins, half_ns)
        _live.add(self)

    def _call(self, name: str, *args):
        with self._lock:
            if self._wire is None:
                raise DebugError("the GPIO lines are closed")
            try:
                return getattr(self._wire, name)(*args)
            except (OSError, gpio_lines.GpioError) as exc:
                raise DebugError(f"GPIO: {exc}") from None

    def send(self, data: bytes) -> None:
        if not data:
            raise ValueError("send requires at least one byte")
        self._call("send", bytes(data))

    def read(self, clocks: int) -> list[int]:
        if not isinstance(clocks, int) or clocks <= 0 or clocks % 32:
            raise ValueError("read clocks must be a positive multiple of 32")
        return self._call("read", clocks)

    def idle(self, clocks: int, *, drive_high: bool = False) -> None:
        if not isinstance(clocks, int) or clocks <= 0:
            raise ValueError("idle clocks must be positive")
        self._call("idle", clocks, drive_high)

    def set_pins(self, mask: int) -> None:
        if not isinstance(mask, int) or not 0 <= mask <= 0xFF:
            raise ValueError("pin mask must be an 8-bit integer")
        self._call("pins", mask)

    def disconnect(self) -> None:
        self._call("safe")

    def exchange(self, command: bytes, *, expected_replies: int = AUTO,
                 timeout_clocks: int = 128) -> bytes:
        if not 1 <= len(command) <= 32:
            raise ValueError("exchange command length must be 1..32 bytes")
        return self._call("exchange", bytes(command), expected_replies, timeout_clocks)

    def sequence(self, steps: list[tuple[bytes, int, int]], *, timeout_clocks: int = 128) -> bytes:
        """Many exchanges in one call of the helper: (command, reply bytes, poll mask) each. A step with
        a poll mask is repeated while its first reply byte has one of those bits. -> all the replies."""
        if not steps or any(not 1 <= len(c) <= 32 or not 1 <= want <= 16 for c, want, _poll in steps):
            raise ValueError("a sequence needs steps of 1..32 command bytes and 1..16 reply bytes")
        return self._call("sequence", steps, timeout_clocks)

    def close(self) -> None:
        with self._lock:
            wire, self._wire = self._wire, None
            if wire is not None:
                wire.close()

    def __enter__(self) -> "GpioTransport":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()


def close_all() -> None:
    """Leave the pins of every open transport safe (at exit and on a kill)."""
    for transport in list(_live):
        try:
            transport.close()
        except Exception as exc:  # noqa: BLE001 - the others still need closing
            print(f"error: could not release the GPIO lines: {exc}", file=sys.stderr)


atexit.register(close_all)


def install_exit_handlers() -> None:
    """For a long-running program: make the pins safe on SIGTERM and SIGHUP, which would
    otherwise end it without running anything. Handlers someone else set stay. Main thread only."""
    for name in ("SIGTERM", "SIGHUP"):
        number = getattr(signal, name, None)
        if number is None or signal.getsignal(number) != signal.SIG_DFL:
            continue

        def handler(signum, _frame):
            close_all()
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)

        signal.signal(number, handler)

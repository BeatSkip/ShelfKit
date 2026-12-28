"""A simulated AX8052 on simulated GPIO lines, for axsdb_gpio_test.py.

``Board`` is the wires: who drives each line, the pulls, and the 2k2 on the data line.
``Target`` sits on them and only sees edges: it shifts in the host's 16-clock frames, runs the
debug commands (and the few 8051 instructions the client injects) and shifts its replies out.
Anything the real wire would not forgive is recorded in ``Board.faults``.

Edges as telescopes/axsdb/src/axsdb.pio has them: the host's data changes with the rising edge
and the target takes it on the falling edge; the target's data changes on the rising edge and
the host takes it after the falling edge. ``sample="rise"`` is the other way the real chip could
work (it takes what was there just before the data changed); the RP2350's timing suits both.

Two ways onto the board: ``SimLine`` stands in for gpio_lines.IoLine (the Python path), and
``FakeKernel`` answers the GPIO character device's ioctls (the C helper).
"""

from __future__ import annotations

import ctypes
import types


class Board:
    def __init__(self, pins, target=None) -> None:
        self.pins = pins                        # GpioPins
        self.name = {gpio: name for name, gpio in pins.items()}
        self.host: dict[int, tuple] = {}        # gpio -> (output, level, bias)
        self.faults: list[str] = []
        self.sampled: list[int] = []            # DBG_DATA at each sampling edge the host drove
        self.clocks = 0
        self.calls = 0                          # line operations, for the speed estimate
        self.after = None                       # (calls, function): run it once, mid-operation
        self.target = target or Target()
        self.target.board = self

    # ── levels ────────────────────────────────────────────────────────────
    def _gpio(self, name: str):
        return getattr(self.pins, name)

    def setting(self, name: str) -> tuple:
        return self.host.get(self._gpio(name), (False, 0, "off"))

    def level(self, name: str) -> int:
        """What the wire reads."""
        output, value, bias = self.setting(name)
        if name == "data":
            target = self.target.driving
            if output:
                if target is not None and target != value:
                    self.faults.append("both ends drive DBG_DATA")
                return value
            if target is not None:
                return target
            pull_out, pull_value, _ = self.setting("pull")
            if pull_out and pull_value:
                return 1
            return 1 if bias == "up" else 0     # floating reads 0: no false idle
        if output:
            return value
        return 1 if bias == "up" or name in ("reset", "pb3") and bias != "down" else 0

    def safe(self) -> bool:
        """Wire released, debug off, reset inactive, PB3 and the pull-up let go."""
        return (not self.setting("clk")[0] and not self.setting("data")[0]
                and self.level("dbg_en") == 0
                and (self.pins.reset is None or self.level("reset") == 1)
                and not self.setting("pb3")[0] and not self.setting("pull")[0])

    # ── the host's side ───────────────────────────────────────────────────
    def _count(self) -> None:
        self.calls += 1
        if self.after and self.calls >= self.after[0]:
            function, self.after = self.after[1], None
            function()

    def configure(self, gpio: int, output: bool, value: int = 0, bias: str = "off") -> None:
        self._count()
        name = self.name[gpio]
        before = self.level("clk")
        was_output = self.host.get(gpio, (False,))[0]
        if name == "data" and was_output != output and before:
            self.faults.append("DBG_DATA turned around while DBG_CLK was high")
        self.host[gpio] = (output, int(value), bias)
        if name == "clk":
            self._edge(before)
        elif name == "dbg_en" and not self.level("dbg_en"):
            self.target.debug_off()
        elif name == "reset" and not self.level("reset"):
            self.target.restart()

    def set(self, gpio: int, value: int) -> None:
        self._count()
        output, _old, bias = self.host.get(gpio, (False, 0, "off"))
        name = self.name[gpio]
        if not output:
            self.faults.append(f"set on an input: {name}")
            return
        before = self.level("clk")
        if name == "data" and not before:
            self.faults.append("DBG_DATA changed while DBG_CLK was low")
        self.host[gpio] = (True, int(value), bias)
        if name == "clk":
            self._edge(before)
        elif name == "reset" and not value:
            self.target.restart()

    def get(self, gpio: int) -> int:
        self._count()
        if self.level("clk"):
            self.faults.append("read while DBG_CLK was high")
        return self.level(self.name[gpio])

    def _edge(self, before: int) -> None:
        now = self.level("clk")
        if now == before:
            return
        if now:
            self.clocks += 1
            self.target.rise()
        else:
            if self.setting("data")[0]:
                self.sampled.append(self.level("data"))
            self.target.fall()


class Target:
    """The AX8052's debug unit, its memories and its flash controller."""

    def __init__(self, key: bytes = b"\xFF" * 8, *, sample: str = "fall", latency: int = 2,
                 busy_polls: int = 1) -> None:
        self.board: Board | None = None
        self.key, self.sample, self.latency, self.busy_polls = bytes(key), sample, latency, busy_polls
        self.flash = bytearray(b"\xFF" * 0x10000)
        self.flash[0xFC00:] = bytes((i * 7) & 0xFF for i in range(0x400))       # calibration
        self.xram = bytearray((i * 3) & 0xFF for i in range(0x10000))
        self.iram = bytearray((i * 5) & 0xFF for i in range(0x100))
        self.sfr: dict[int, int] = {0x97: 0xC5, 0xE0: 0x11, 0x82: 0x22, 0x83: 0x33}
        self.pc, self.halted, self.unlocked = 0x1234, False, False
        self.nv_unlocked, self.nv_busy, self.nv_key = False, 0, 0
        self.commands: list[bytes] = []
        self.silent = False                     # a dead target
        self.new_key: bytes | None = None       # after a secure erase, until the chip restarts
        self.erase_clocks = 3000                # how long that erase takes
        self.bad_stop = False
        self.driving: int | None = None
        self._tx: list[int] = []
        self._wait = 0
        self._link_reset()

    def _link_reset(self) -> None:
        self._bits: list[int] | None = None     # a frame being shifted in
        self._ones = 0
        self._command = bytearray()
        self._tx, self._wait, self.driving = [], 0, None

    def debug_off(self) -> None:
        self.unlocked = False
        self._link_reset()

    def restart(self) -> None:
        """A power-up or a real reset: only then the chip reads its key."""
        if self.new_key is not None:
            self.key, self.new_key = self.new_key, None

    def _listening(self) -> bool:
        board = self.board
        return bool(board.level("dbg_en")) and (board.pins.reset is None or bool(board.level("reset")))

    # ── edges ─────────────────────────────────────────────────────────────
    def rise(self) -> None:
        if not self._listening():
            return
        if self._tx or self.driving is not None:
            if self._wait:
                self._wait -= 1
            else:
                self.driving = self._tx.pop(0) if self._tx else None
        if self.sample == "rise" and self.driving is None:
            self._shift_in(self.board.level("data"))    # the level before the host changes it

    def fall(self) -> None:
        if self._listening() and self.sample == "fall" and self.driving is None \
                and not self._tx and self.board.setting("data")[0]:
            self._shift_in(self.board.level("data"))

    # ── the host's frames ─────────────────────────────────────────────────
    def _shift_in(self, bit: int) -> None:
        if self._bits is None:
            if bit:
                self._ones += 1
            elif self._ones >= 6 or (self.sample == "rise" and self._ones >= 5):
                self._bits, self._ones = [], 0
            else:
                self.board.faults.append(f"start bit after only {self._ones} idle ones")
                self._ones = 0
            return
        self._bits.append(bit)
        if len(self._bits) == 9:
            if not self._bits[8]:
                self.board.faults.append("host frame with a zero stop bit")
            value = sum(b << i for i, b in enumerate(self._bits[:8]))
            self._bits = None
            self._byte(value)

    LENGTHS = {0x3A: 9, 0x5E: 2, 0x5F: 2, 0x60: 2, 0x61: 3, 0x62: 4}

    def _byte(self, value: int) -> None:
        self._command.append(value)
        if len(self._command) < self.LENGTHS.get(self._command[0], 1):
            return
        command, self._command = bytes(self._command), bytearray()
        if command[0] == 0xFF:
            return
        self.commands.append(command)
        reply = self._run(command)
        if reply and not self.silent:
            for byte in reply:
                self._tx += [0, *((byte >> i) & 1 for i in range(8)), 0 if self.bad_stop else 1]
            self._wait = self.erase_clocks if command[0] == 0x54 else self.latency

    def _status(self) -> int:
        return (0x20 if self.unlocked else 0) | (0x02 if self.halted else 0) | 0x40

    def _run(self, command: bytes) -> list[int]:
        op = command[0]
        if op == 0x35:
            return [self._status()]
        if op == 0x36:
            return [0x08]
        if op == 0x3A:
            self.unlocked = command[1:] == self.key
            return [0x01]                       # whatever the key: only the status tells
        if op == 0x54 and not self.unlocked:    # secure erase: no key needed
            self.flash[:] = b"\xFF" * len(self.flash)
            self.new_key = b"\xFF" * 8
            return [0x01]
        if op in (0x37, 0x38, 0x39):
            return [(0x8E, 0x02, 0x51)[op - 0x37]]
        if not self.unlocked:
            return [0x00]
        if op in (0x56, 0xF6):
            self.halted = True
        elif op == 0x57:
            self.halted = False
        elif op in (0x58, 0x59, 0x5A):
            pass
        elif op == 0x5C:
            return [self.pc & 0xFF]
        elif op == 0x5D:
            return [self.pc >> 8]
        elif op == 0x5E:
            self._pc_low = command[1]
        elif op == 0x5F:
            self.pc = command[1] << 8 | self._pc_low
        elif op in (0x60, 0x61, 0x62):
            return self._exec(command[1:])
        else:
            self.board.faults.append(f"unknown opcode {op:02x}")
        return [0x01]

    # ── the injected instructions ─────────────────────────────────────────
    def _exec(self, ins: bytes) -> list[int]:
        op, a = ins[0], self.sfr.get(0xE0, 0)
        dptr = self.sfr.get(0x83, 0) << 8 | self.sfr.get(0x82, 0)
        if op == 0x85:                          # MOV dir,dir
            value = self._load(ins[1])
            if ins[2] == 0x8F:                  # WBTEST: the value comes out on the wire
                return [value, 0x01]
            self._store(ins[2], value)
        elif op == 0x75:
            self._store(ins[1], ins[2])
        elif op == 0x90:
            self.sfr[0x83], self.sfr[0x82] = ins[1], ins[2]
        elif op == 0xE0:
            self.sfr[0xE0] = self.xram[dptr]
        elif op == 0xF0:
            self.xram[dptr] = a
        elif op == 0x74:
            self.sfr[0xE0] = ins[1]
        elif op == 0x83:
            self.sfr[0xE0] = self.flash[(self.pc + a) & 0xFFFF]
        elif op == 0xF5:
            if ins[1] == 0x8F:
                return [a, 0x01]
            self._store(ins[1], a)
        elif op == 0x78:
            self.iram[0] = ins[1]
        elif op == 0x86:
            value = self.iram[self.iram[0]]
            if ins[1] == 0x8F:
                return [value, 0x01]
            self._store(ins[1], value)
        elif op == 0x76:
            self.iram[self.iram[0]] = ins[1]
        else:
            self.board.faults.append(f"unknown instruction {ins.hex()}")
        return [0x01]

    def _load(self, address: int) -> int:
        if address == 0x91:                     # NVSTATUS
            busy = self.nv_busy > 0
            self.nv_busy -= busy
            return (0x02 if self.nv_unlocked else 0) | busy
        return self.iram[address] if address < 0x80 else self.sfr.get(address, 0)

    def _store(self, address: int, value: int) -> None:
        if address < 0x80:
            self.iram[address] = value
            return
        if address == 0x96:                     # NVKEY
            if value == 0x78 and self.nv_key == 0x41:
                self.nv_unlocked = True
            self.nv_key = value
        elif address == 0x91:
            self._flash(value)
            return
        self.sfr[address] = value

    def _flash(self, command: int) -> None:
        address = self.sfr.get(0x93, 0) << 8 | self.sfr.get(0x92, 0)
        if not self.nv_unlocked:
            self.board.faults.append("flash command without the NVKEY unlock")
            return
        if command == 0x20:
            page = address & 0xFC00
            self.flash[page:page + 0x400] = b"\xFF" * 0x400
        elif command == 0x30:
            if self.sfr.get(0x97) != 0xD0:
                self.board.faults.append("word write without CODECONFIG 0xD0")
            self.flash[address] &= self.sfr.get(0x94, 0)
            self.flash[address + 1] &= self.sfr.get(0x95, 0)
        self.nv_busy = self.busy_polls


# ── onto the board: the Python path ───────────────────────────────────────
class SimLine:
    """gpio_lines.IoLine on a Board."""

    def __init__(self, board: Board, gpio: int) -> None:
        self.board, self.gpio, self.closed = board, gpio, False
        board.host.setdefault(gpio, (False, 0, "off"))

    def output(self, level: int) -> None:
        self.board.configure(self.gpio, True, level)

    def input(self, bias: str = "off") -> None:
        self.board.configure(self.gpio, False, 0, bias)

    def set(self, level: int) -> None:
        self.board.set(self.gpio, level)

    def get(self) -> int:
        return self.board.get(self.gpio)

    def close(self) -> None:
        self.closed = True


def line_factory(board: Board, lines: list | None = None):
    def make(_chip: str, gpio: int, _consumer: str) -> SimLine:
        line = SimLine(board, gpio)
        if lines is not None:
            lines.append(line)
        return line
    return make


# ── onto the board: libgpiod's Python bindings, under the real gpio_lines.IoLine ──
def fake_gpiod_v2(board: Board) -> dict:
    """sys.modules entries for the v2 binding (pip's gpiod)."""
    class Settings:
        def __init__(self, direction=None, bias=None, output_value=None):
            self.direction, self.bias, self.output_value = direction, bias, output_value

    line = types.ModuleType("gpiod.line")
    line.Direction = types.SimpleNamespace(INPUT="in", OUTPUT="out")
    line.Value = types.SimpleNamespace(INACTIVE=0, ACTIVE=1)
    line.Bias = types.SimpleNamespace(DISABLED="off", PULL_UP="up", PULL_DOWN="down")

    class Request:
        def __init__(self, config):
            self.released = False
            self.reconfigure_lines(config)

        def reconfigure_lines(self, config):
            for pin, settings in config.items():
                board.configure(pin, settings.direction == "out", settings.output_value or 0,
                                settings.bias)

        def set_value(self, pin, value):
            board.set(pin, value)

        def get_value(self, pin):
            return board.get(pin)

        def release(self):
            self.released = True

    gpiod = types.ModuleType("gpiod")
    gpiod.requests = []

    def request_lines(chip, consumer=None, config=None):
        gpiod.requests.append(Request(config))
        return gpiod.requests[-1]

    gpiod.request_lines, gpiod.LineSettings, gpiod.line = request_lines, Settings, line
    return {"gpiod": gpiod, "gpiod.line": line}


def fake_gpiod_v1(board: Board) -> dict:
    """The same for the v1 binding (Debian's python3-libgpiod)."""
    gpiod = types.ModuleType("gpiod")
    gpiod.LINE_REQ_DIR_IN, gpiod.LINE_REQ_DIR_OUT = 1, 2
    gpiod.LINE_REQ_FLAG_BIAS_DISABLE = 4
    gpiod.LINE_REQ_FLAG_BIAS_PULL_UP = 8
    gpiod.LINE_REQ_FLAG_BIAS_PULL_DOWN = 16
    gpiod.requests = []

    class Line:
        def __init__(self, pin):
            self.pin, self.released = pin, True

        def request(self, consumer=None, type=None, flags=0, default_val=0):
            if not self.released:
                raise OSError("line is already requested")
            self.released = False
            bias = "up" if flags & 8 else "down" if flags & 16 else "off"
            board.configure(self.pin, type == gpiod.LINE_REQ_DIR_OUT, default_val, bias)

        def set_value(self, value):
            board.set(self.pin, value)

        def get_value(self):
            return board.get(self.pin)

        def release(self):
            self.released = True

    class Chip:
        def __init__(self, path):
            pass

        def get_line(self, pin):
            gpiod.requests.append(Line(pin))
            return gpiod.requests[-1]

    gpiod.Chip = Chip
    return {"gpiod": gpiod}


# ── onto the board: the kernel's character device, for the C helper ────────
class _Values(ctypes.Structure):
    _fields_ = [("bits", ctypes.c_uint64), ("mask", ctypes.c_uint64)]


class _Attribute(ctypes.Structure):
    _fields_ = [("id", ctypes.c_uint32), ("padding", ctypes.c_uint32), ("value", ctypes.c_uint64)]


class _ConfigAttribute(ctypes.Structure):
    _fields_ = [("attr", _Attribute), ("mask", ctypes.c_uint64)]


class _Config(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_uint64), ("num_attrs", ctypes.c_uint32),
                ("padding", ctypes.c_uint32 * 5), ("attrs", _ConfigAttribute * 10)]


class _Request(ctypes.Structure):
    _fields_ = [("offsets", ctypes.c_uint32 * 64), ("consumer", ctypes.c_char * 32),
                ("config", _Config), ("num_lines", ctypes.c_uint32),
                ("event_buffer_size", ctypes.c_uint32), ("padding", ctypes.c_uint32 * 5),
                ("fd", ctypes.c_int32)]


def _iowr(number: int, size: int) -> int:
    return (3 << 30) | (size << 16) | (0xB4 << 8) | number


GET_LINE = _iowr(0x07, ctypes.sizeof(_Request))
SET_CONFIG = _iowr(0x0D, ctypes.sizeof(_Config))
GET_VALUES = _iowr(0x0E, ctypes.sizeof(_Values))
SET_VALUES = _iowr(0x0F, ctypes.sizeof(_Values))
IOCTL_FN = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p)


class FakeKernel:
    """The four ioctls the helper uses. Lines of one call are applied in the request's order,
    as gpiolib does on a chip that sets them one at a time."""

    FIRST_FD = 100000                       # not a real descriptor: close() on it just fails

    def __init__(self, board: Board) -> None:
        self.board = board
        self.requests: dict[int, list[int]] = {}
        self.fail: int | None = None        # an errno for the next request of lines
        self.error: BaseException | None = None
        self.callback = IOCTL_FN(self._ioctl)

    def _configure(self, gpios: list[int], config: _Config) -> None:
        for index, gpio in enumerate(gpios):
            flags, level = config.flags, 0
            for attr in config.attrs[:config.num_attrs]:
                if not attr.mask >> index & 1:
                    continue
                if attr.attr.id == 1:
                    flags = attr.attr.value
                elif attr.attr.id == 2:
                    level = attr.attr.value >> index & 1
            bias = "up" if flags & 1 << 8 else "down" if flags & 1 << 9 else "off"
            self.board.configure(gpio, bool(flags & 1 << 3), level, bias)

    def _ioctl(self, fd: int, request: int, argument: int) -> int:
        try:
            if request == GET_LINE:
                if self.fail:
                    return -self.fail
                req = _Request.from_address(argument)
                gpios = list(req.offsets[:req.num_lines])
                req.fd = self.FIRST_FD + len(self.requests)
                self.requests[req.fd] = gpios
                self._configure(gpios, req.config)
            elif request == SET_CONFIG:
                self._configure(self.requests[fd], _Config.from_address(argument))
            elif request in (SET_VALUES, GET_VALUES):
                values = _Values.from_address(argument)
                for index, gpio in enumerate(self.requests[fd]):
                    if not values.mask >> index & 1:
                        continue
                    if request == SET_VALUES:
                        self.board.set(gpio, values.bits >> index & 1)
                    else:
                        values.bits |= self.board.get(gpio) << index
            else:
                self.board.faults.append(f"unexpected ioctl {request:#x}")
                return -25
            return 0
        except BaseException as exc:  # noqa: BLE001 - an exception can't cross into C
            self.error = exc
            return -5

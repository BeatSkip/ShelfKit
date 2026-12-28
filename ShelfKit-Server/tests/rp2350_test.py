"""RP2350 AXSDB server flashing tests; no hardware required."""

from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SERVER = Path(__file__).resolve().parents[1]
TOOLING = SERVER.parent / "ShelfKit-Firmware" / "tooling"
sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(TOOLING))

import axsdb_sim as sim  # noqa: E402
from axsdb_tool import client as client_mod  # noqa: E402
from axsdb_tool import gpio_transport as gt  # noqa: E402
from axsdb_tool import image as image_mod  # noqa: E402
from axsdb_tool import protocol as p  # noqa: E402
from axsdb_tool.serial_transport import SerialTransport  # noqa: E402
from shelfkit import flasher as flasher_mod  # noqa: E402
from shelfkit import rp2350 as rp2350_mod  # noqa: E402
from shelfkit import serial_link  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  PASS {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name}" + (f"  <<< {detail}" if detail is not None else ""))


def record(address: int, kind: int, data: bytes) -> str:
    body = bytes((len(data), address >> 8, address & 0xFF, kind)) + data
    return ":" + (body + bytes(((-sum(body)) & 0xFF,))).hex().upper()


def hex_file(*records: str) -> str:
    return "\n".join((*records, record(0, 1, b""))) + "\n"


class FakeTransport:
    instances: list["FakeTransport"] = []

    def __init__(self, port: str, *, timeout: float) -> None:
        self.port = port
        self.timeout = timeout
        self.closed = False
        self.__class__.instances.append(self)

    def close(self) -> None:
        self.closed = True


class FakeClient:
    instances: list["FakeClient"] = []
    fail_read = False
    fail_verify = False
    on_erase = None

    def __init__(self, transport, *, timeout: float) -> None:
        self.transport = transport
        self.timeout = timeout
        self.flash = bytearray(b"\xFF" * p.FLASH_SIZE)
        self.erased: list[int] = []
        self.programmed: list[tuple[int, bytes]] = []
        self.reset_pulses = 0
        self.running = False
        self.disconnected = False
        self.__class__.instances.append(self)

    def connect(self) -> bytes:
        return b"\x01\x00\x00"

    def status(self) -> tuple[int, int]:
        return (0x20, 0x0A) if self.running else (0x66, 0x08)

    def read_memory(self, space: str, address: int, length: int) -> bytes:
        assert space == "code"
        if self.fail_read and address == 0:
            raise RuntimeError("preflight read failed")
        return bytes(self.flash[address:address + length])

    def erase_page(self, address: int) -> None:
        self.erased.append(address)
        self.flash[address:address + p.FLASH_PAGE_SIZE] = b"\xFF" * p.FLASH_PAGE_SIZE
        if self.on_erase is not None:
            self.on_erase(self)

    def program_block(self, address: int, data: bytes) -> int:
        self.programmed.append((address, bytes(data)))
        self.flash[address:address + len(data)] = data
        return sum(data[offset:offset + 2] != b"\xFF\xFF"
                   for offset in range(0, len(data), 2))

    def verify_block(self, address: int, expected: bytes) -> None:
        if self.fail_verify:
            raise RuntimeError("verify mismatch")
        if self.flash[address:address + len(expected)] != expected:
            raise RuntimeError("verify mismatch")

    def reset_pulse(self) -> None:
        self.reset_pulses += 1

    def run(self) -> None:
        self.running = True

    def disconnect(self) -> None:
        self.disconnected = True


class FakeFlasher:
    def __init__(self) -> None:
        self._cancel = threading.Event()
        self.advances: list[str] = []
        self.steps: list[tuple[str, str, str | None]] = []
        self.logs: list[str] = []

    def _advance(self, key: str) -> None:
        self.advances.append(key)

    def _step(self, key: str, state: str, detail: str | None = None) -> None:
        self.steps.append((key, state, detail))

    def _say(self, text: str) -> None:
        self.logs.append(text)


def reset_fakes() -> None:
    FakeTransport.instances = []
    FakeClient.instances = []
    FakeClient.fail_read = False
    FakeClient.fail_verify = False
    FakeClient.on_erase = None


def loader():
    return SimpleNamespace(AxdbgClient=FakeClient), image_mod, p, FakeTransport


def run_flash(flasher: FakeFlasher, path: Path):
    return rp2350_mod.run_flash(flasher, "COM16", path, loader=loader)


def test_full_flow(tmp: Path) -> None:
    reset_fakes()
    path = tmp / "tag-full-test.hex"
    path.write_text(hex_file(record(0, 0, b"\x02\xD8\x38")), encoding="ascii")
    flasher = FakeFlasher()
    result, error = run_flash(flasher, path)
    client = FakeClient.instances[0]
    sparse = image_mod.parse_intel_hex(path.read_text(encoding="ascii"))
    expected = bytes(sparse.get(address, 0xFF) for address in range(p.CALIBRATION_PAGE))
    check("RP2350 full flow succeeds", result == "ok" and error is None, (result, error))
    check("RP2350 writes and verifies the dense application",
          bytes(client.flash[:p.CALIBRATION_PAGE]) == expected)
    check("RP2350 preserves calibration",
          client.flash[p.CALIBRATION_PAGE:] == b"\xFF" * p.FLASH_PAGE_SIZE)
    check("RP2350 follows connect/erase/program/run",
          flasher.advances == ["connect", "erase", "program", "run"], flasher.advances)
    check("RP2350 resets, runs and disconnects",
          client.reset_pulses == 1 and client.running and client.disconnected
          and FakeTransport.instances[0].closed)
    check("RP2350 reports verified pages",
          any("verified" in line for line in flasher.logs), flasher.logs[-3:])


def test_calibration_rejected_before_connect(tmp: Path) -> None:
    reset_fakes()
    path = tmp / "tag-full-test.hex"
    path.write_text(hex_file(record(p.CALIBRATION_PAGE, 0, b"\x01")), encoding="ascii")
    result, error = run_flash(FakeFlasher(), path)
    check("RP2350 rejects calibration input",
          result == "failed" and "calibration" in (error or "").lower(), (result, error))
    check("RP2350 calibration rejection happens before opening the port",
          not FakeTransport.instances and not FakeClient.instances)


def test_preflight_failure_before_erase(tmp: Path) -> None:
    reset_fakes()
    FakeClient.fail_read = True
    path = tmp / "tag-full-test.hex"
    path.write_text(hex_file(record(0, 0, b"\x02")), encoding="ascii")
    flasher = FakeFlasher()
    result, error = run_flash(flasher, path)
    client = FakeClient.instances[0]
    check("RP2350 reports a preflight read failure",
          result == "failed" and "preflight" in (error or ""), (result, error))
    check("RP2350 preflight failure erases nothing and disconnects",
          not client.erased and client.disconnected and flasher.advances == ["connect"])


def test_verify_failure_stops_before_run(tmp: Path) -> None:
    reset_fakes()
    FakeClient.fail_verify = True
    path = tmp / "tag-full-test.hex"
    path.write_text(hex_file(record(0, 0, b"\x02")), encoding="ascii")
    flasher = FakeFlasher()
    result, error = run_flash(flasher, path)
    client = FakeClient.instances[0]
    check("RP2350 reports a page verify failure",
          result == "failed" and "verify" in (error or ""), (result, error))
    check("RP2350 verify failure stops before final verify/run",
          flasher.advances == ["connect", "erase"] and not client.running
          and client.reset_pulses == 0 and client.disconnected)


def test_cancel_between_pages(tmp: Path) -> None:
    reset_fakes()
    path = tmp / "tag-full-test.hex"
    path.write_text(hex_file(record(0, 0, b"\x02")), encoding="ascii")
    flasher = FakeFlasher()
    FakeClient.on_erase = lambda *args: flasher._cancel.set()
    result, error = run_flash(flasher, path)
    client = FakeClient.instances[0]
    check("RP2350 cancellation is reported", result == "cancelled", (result, error))
    check("RP2350 cancellation stops before the next page and disconnects",
          len(client.erased) == 1 and not client.running and client.disconnected)


def test_file_board_cache(tmp: Path) -> None:
    from shelfkit import firmware
    path = tmp / "board.hex"
    def write(board: int, pad: bytes = b"") -> None:
        path.write_text(hex_file(record(0, 0, b"\x02SKBD" + bytes((board, board ^ 0xFF)) + pad)), encoding="ascii")
    write(0xA1)
    reads = []
    real = firmware._read_board
    firmware._read_board = lambda p: reads.append(p) or real(p)
    try:
        first, second = firmware.file_board(path), firmware.file_board(path)
        write(0x11, b"\x00")
        third = firmware.file_board(path)
    finally:
        firmware._read_board = real
    check("a firmware file is read once, and again when it changed",
          (first, second, third, len(reads)) == (0xA1, 0xA1, 0x11, 2), (first, second, third, len(reads)))


class SimAdapter:
    """The RP2350's USB port, with the simulated AX8052 of axsdb_sim.py on its wire. It speaks the adapter's
    own protocol (main.c): the text lines, and with ``fast`` the binary commands too."""

    def __init__(self, board: sim.Board, fast: bool = True, good_divider: int = 1, has_f: bool = True) -> None:
        self.wire = gt.GpioTransport(board.pins, chip="gpiochip0",
                                     wire=gt.LineWire("sim", board.pins, 0, sim.line_factory(board)))
        self.chip = client_mod.AxdbgClient(self.wire)       # does what transport.c does for the memory commands
        self.chip._connected = self.chip._halted = self.chip._exchanges = True
        self.version = 2 if fast else 1
        self.divider, self.good_divider, self.has_f = 1, good_divider, has_f    # the clock, and the contact
        self.out, self.ops, self.closed = bytearray(), [], False

    def write(self, data: bytes) -> None:
        if data[0] == p.BIN_MAGIC and self.version >= 2:
            op, payload = data[1], data[4:]
            assert len(payload) == data[2] | data[3] << 8
            self.ops.append(op)
            try:
                body, status = self._binary(op, payload), p.BIN_OK
            except client_mod.DebugError as exc:
                body, status = str(exc).encode(), p.BIN_ERR
            self.out += bytes((p.BIN_MAGIC, status, len(body) & 0xFF, len(body) >> 8)) + body
            return
        assert len(data) < 128, "longer than the adapter's line"
        name, _, rest = data.decode("ascii").strip().partition(" ")
        self.ops.append(name)
        try:
            self.out += ("OK " + self._line(name, rest)).strip().encode() + b"\n"
        except client_mod.DebugError as exc:
            self.out += f"ERR {exc}\n".encode()

    def _line(self, name: str, rest: str) -> str:
        if name == "V":
            return bytes((self.version, 1, 2, 0, 90, 0, 0xE2)).hex()
        if name == "S":
            assert len(bytes.fromhex(rest)) <= 32
            self.wire.send(bytes.fromhex(rest))
        elif name == "R":
            assert int(rest) <= 1024
            bits = self.wire.read(int(rest))
            return bytes(sum(bit << n for n, bit in enumerate(bits[i:i + 8])) for i in range(0, len(bits), 8)).hex()
        elif name in "IH":
            self.wire.idle(int(rest), drive_high=name == "H")
        elif name == "P":
            self.wire.set_pins(int(rest, 16))
        elif name == "D":
            self.wire.disconnect()
        elif name == "F" and self.has_f:
            self.divider = int(rest)
        elif name == "F":
            raise client_mod.DebugError("unknown command")
        else:
            raise AssertionError(name)
        return ""

    def _binary(self, op: int, data: bytes) -> bytes:
        at = data[0] | data[1] << 8 if len(data) > 1 else 0
        if self.divider < self.good_divider:
            raise client_mod.DebugError("target reply has a zero stop bit")
        if op == p.BIN_OP_EXCHANGE:
            return self.wire.exchange(data[3:], expected_replies=data[0], timeout_clocks=at >> 8 | data[2] << 8)
        if op == p.BIN_OP_BATCH:
            out = b""
            while data:
                length, control = data[0], data[1]
                reply = self.wire.exchange(data[2:2 + length], expected_replies=control & p.BATCH_COUNT_MASK)
                out += b"" if control & p.BATCH_OMIT_REPLY else reply
                data = data[2 + length:]
            return out
        if op == p.BIN_OP_READ_CODE:
            return self.chip.read_memory("code", at, data[2] | data[3] << 8)
        if op == p.BIN_OP_FLASH_ERASE_PAGE:
            self.chip.erase_page(at)
            return b""
        if op == p.BIN_OP_FLASH_PROGRAM:
            return self.chip.program_block(at, data[2:]).to_bytes(2, "little")
        raise AssertionError(hex(op))

    def readline(self) -> bytes:
        end = self.out.find(b"\n") + 1
        line, self.out = bytes(self.out[:end]), self.out[end:]
        return line

    def read(self, count: int) -> bytes:
        got, self.out = bytes(self.out[:count]), self.out[count:]
        return got

    def close(self) -> None:
        self.closed = True


def test_locked_chip_in_one_go(tmp: Path) -> None:
    """What the Raspberry Pi's pins do, through the adapter: the real client and serial transport."""
    path = tmp / "tag-full-test.hex"
    path.write_text(hex_file(record(0, 0, b"\x02\xD8\x38\x55")), encoding="ascii")
    # One application page instead of 63 keeps the simulation short.
    small = SimpleNamespace(CALIBRATION_PAGE=0x400, FLASH_PAGE_SIZE=p.FLASH_PAGE_SIZE,
                            STATUS_CPUHALT=p.STATUS_CPUHALT)

    def flash(board, file=path, fast=True, on_step=None):
        ports = []

        def open_port(port, *, timeout):
            ports.append(SimAdapter(board, fast))
            return SerialTransport(port, timeout=timeout, serial_factory=lambda **_: ports[-1])

        flasher = FakeFlasher()
        if on_step:
            step = flasher._step
            flasher._step = lambda key, state, detail=None: (step(key, state, detail), on_step(flasher, detail or ""))
        app = FakeApp()
        for name in ("_say", "_step", "_advance", "_cancel"):
            setattr(app.flash, name, getattr(flasher, name))
        app.flash.locked = False
        real = rp2350_mod.run_flash
        with patch.object(rp2350_mod, "run_flash", lambda *args, **more: real(
                *args, loader=lambda: (client_mod, image_mod, small, open_port), **more)):
            result = app.flash._run_rp2350(None, serial_link.PortSpec(name="x", port="COM16"), file)
        return app.flash, result, ports[0], flasher

    def board_with(key=b"\x12" * 8, **pins):
        return sim.Board(gt.GpioPins(**pins), sim.Target(key))

    erased = lambda board: sum(c[0] == p.OP_CFG_SET_BULK_ERASE for c in board.target.commands)  # noqa: E731
    for fast in (True, False):
        how = "" if fast else " (an adapter with the first firmware)"
        board = board_with()
        before = bytes(board.target.flash)
        flash_, result, port, _ = flash(board, None, fast)
        check(f"the check finds a locked chip and writes nothing{how}", result == ("ok", None) and flash_.locked
              and not erased(board) and bytes(board.target.flash) == before and board.safe() and port.closed, result)
        flash_, result, port, log = flash(board, fast=fast)
        check(f"a locked chip is erased, reset and written in one go{how}",
              result == ("ok", None) and erased(board) == 1 and not flash_.locked and not board.target.halted
              and bytes(board.target.flash[:4]) == b"\x02\xD8\x38\x55", (result, log.logs[-4:]))
        check(f"with the wire safe and no faults{how}", board.safe() and port.closed and not board.faults, board.faults[:3])
        flash_, result, port, _ = flash(board, fast=fast)
        check(f"a chip that is not locked is never erased that way{how}", result == ("ok", None) and erased(board) == 1, result)
        flash_, result, port, log = flash(board, None, fast)
        check(f"the check of an unlocked chip is fine too{how}", result == ("ok", None) and not flash_.locked
              and not board.target.halted, (result, log.logs))

    asked: list[str] = []
    board = board_with(reset=None)

    def owner(_flasher, detail):                # gives it a power-up as soon as the page asks
        if "power away" in detail:
            asked.append(detail)
            board.target.restart()

    _, result, _, log = flash(board, on_step=owner)
    check("without RESET it asks for the power, then goes on by itself",
          result == ("ok", None) and len(asked) == 1, (result, asked, log.logs[-3:]))
    board = board_with(reset=None)
    _, result, _, _ = flash(board, on_step=lambda f, detail: "power away" in detail and f._cancel.set())
    check("and Stop works while it waits", result == ("cancelled", None) and board.safe(), result)
    board = board_with()
    result = rp2350_mod.run_flash(FakeFlasher(), "COM16", path, loader=lambda: (
        client_mod, image_mod, small, lambda port, *, timeout: SerialTransport(
            port, timeout=timeout, serial_factory=lambda **_: SimAdapter(board))))
    check("run_flash itself erases a locked chip only when told to",
          result[0] == "failed" and "Nothing was written" in result[1] and not erased(board), result)


def test_clock_suits_the_contact(tmp: Path) -> None:
    """Pogo pins that read nothing right at 15 MHz: connect slowly, then take the fastest clock that works."""
    def connect(**how):
        adapter = SimAdapter(sim.Board(gt.GpioPins(), sim.Target()), **how)
        client = client_mod.AxdbgClient(SerialTransport("COM16", serial_factory=lambda **_: adapter))
        try:
            client.connect()
            return client.clock_khz, adapter.divider, bytes(client.read_memory("code", p.CALIBRATION_PAGE, 4))
        except client_mod.DebugError as exc:
            return str(exc)

    calibration = b"\x00\x07\x0e\x15"
    check("a good contact runs at 15 MHz", connect() == (15000, 1, calibration), connect())
    check("a poor one at what it can take", connect(good_divider=2) == (7500, 2, calibration), connect(good_divider=2))
    check("one that fails when connecting is refused", "zero stop bit" in connect(good_divider=8), None)
    check("an adapter that can't change its clock works as before", connect(has_f=False) == (None, 1, calibration))


class FakeWorker:
    is_open = False


class FakePane:
    def __init__(self) -> None:
        self.key = "debug"
        self.removed = False
        self.spec = serial_link.PortSpec(name="AXSDB", port="COM16")
        self.worker = FakeWorker()


class FakeApp:
    def __init__(self) -> None:
        self.prefs = {}
        self.panes = {"debug": FakePane()}
        self.lock = threading.Lock()
        self.status = ""
        self.events = []
        self.flash = flasher_mod.Flasher(self)

    def hub_keys(self) -> list[str]:
        return []

    def _transfer_running(self) -> bool:
        return False

    def _event(self, *args) -> None:
        self.events.append(args)


class FakeThread:
    instances: list["FakeThread"] = []

    def __init__(self, *, target, args, name, daemon) -> None:
        self.target = target
        self.args = args
        self.name = name
        self.daemon = daemon
        self.started = False
        self.__class__.instances.append(self)

    def start(self) -> None:
        self.started = True


def test_start_method(tmp: Path) -> None:
    FakeThread.instances = []
    app = FakeApp()
    path = tmp / "tag-full-test.hex"
    path.write_text(hex_file(record(0, 0, b"\x02")), encoding="ascii")
    with patch.object(serial_link, "usb_board", return_value="AXSDB (RP2350)"), \
            patch.object(flasher_mod.threading, "Thread", FakeThread):
        result = app.flash.start("rp2350", str(path), port="COM16")
    check("server accepts the RP2350 flash method", result.get("ok") is True, result)
    check("server keeps the RP2350 port and pane",
          app.flash.method == "rp2350" and app.flash.port == "COM16"
          and app.flash.pane == "debug")
    check("server starts the RP2350 runner",
          len(FakeThread.instances) == 1 and FakeThread.instances[0].started
          and FakeThread.instances[0].target == app.flash._guard
          and FakeThread.instances[0].args[0] == app.flash._run_rp2350)
    app.flash.active = False


def test_start_refusals(tmp: Path) -> None:
    FakeThread.instances = []
    app = FakeApp()
    full = tmp / "tag-full-test.hex"
    full.write_text(hex_file(record(0, 0, b"\x02")), encoding="ascii")
    app_hex = tmp / "tag-app.hex"
    app_hex.write_text(hex_file(record(0, 0, b"\x02")), encoding="ascii")
    with patch.object(serial_link, "usb_board", return_value=None):
        wrong = app.flash.start("rp2350", str(full), port="COM16")
    check("server refuses a port that is not an RP2350 AXSDB",
          wrong.get("ok") is False and "RP2350" in wrong.get("error", "")
          and not app.flash.active and not FakeThread.instances, wrong)
    with patch.object(serial_link, "usb_board", return_value="AXSDB (RP2350)"), \
            patch.object(flasher_mod.threading, "Thread", FakeThread):
        partial = app.flash.start("rp2350", str(app_hex), port="COM16")
    check("an application needs the bootloader next to it",
          partial.get("ok") is False and "bootloader" in partial["error"] and not FakeThread.instances, partial)
    (tmp / "shelfkit-ax8052-bootloader-latest.hex").write_text(
        hex_file(record(0, 0, b"\x02\xD8\x00"), record(0xD800, 0, b"\x75\x81")), encoding="ascii")
    app_hex.write_text(hex_file(record(0, 0, b"\x02\x12\x34"), record(0x1234, 0, b"\x80\xFE")), encoding="ascii")

    def begin(**options):
        FakeThread.instances = []
        app.flash.active = False
        with patch.object(serial_link, "usb_board", return_value="AXSDB (RP2350)"), \
                patch.object(flasher_mod.threading, "Thread", FakeThread):
            result = app.flash.start(port="COM16", **options)
        app.flash.active = False
        return result, FakeThread.instances[0].args[-1] if FakeThread.instances else "not started"

    result, file = begin(method="rp2350", path=str(app_hex))
    data = image_mod.parse_intel_hex(file.read_text(encoding="ascii")) if isinstance(file, Path) else {}
    check("and gets it by itself: one image for a new board",
          result == {"ok": True} and data.get(0xD800) == 0x75 and data.get(0x1234) == 0x80, (result, file))
    result, file = begin(method="rp2350", path=str(app_hex), allow_partial=True)
    check("unless the owner says to leave it out", result == {"ok": True} and file == app_hex, (result, file))
    result, file = begin(method="rp2350", path=str(tmp / "shelfkit-ax8052-bootloader-latest.hex"))
    check("a bootloader alone still needs confirmation", result.get("needs_confirm") is True, result)
    result, file = begin(method="rp2350", path="", check=True)
    check("the wiring can be checked without a file", result == {"ok": True} and file is None and app.flash.check, result)
    result, file = begin(method="serial", path="", check=True)
    check("a serial bootloader's can't", result.get("ok") is False and file == "not started", result)


def main() -> int:
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        for test in (test_clock_suits_the_contact, test_locked_chip_in_one_go, test_full_flow, test_calibration_rejected_before_connect,
                     test_file_board_cache, test_preflight_failure_before_erase, test_verify_failure_stops_before_run,
                     test_cancel_between_pages, test_start_method, test_start_refusals):
            print(test.__name__)
            test(tmp)
    print(f"{len(FAILED)} failures")
    return bool(FAILED)


if __name__ == "__main__":
    raise SystemExit(main())

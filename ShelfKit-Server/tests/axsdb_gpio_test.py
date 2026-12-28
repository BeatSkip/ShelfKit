"""AXSDB on Raspberry Pi GPIO pins (axsdb_tool/gpio_transport.py, shelfkit/axsdb_gpio.py),
against a simulated target on simulated lines (axsdb_sim.py). No hardware.

The Python path runs everywhere. The C helper is compiled and run against the same target on
Linux with a C compiler (on Windows: run this file in WSL), otherwise that part is skipped.

    python ShelfKit-Server/tests/axsdb_gpio_test.py [--estimate]
"""

from __future__ import annotations

import errno
import re
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SERVER = HERE.parent
TOOLING = SERVER.parent / "ShelfKit-Firmware" / "tooling"
for folder in (HERE, SERVER, TOOLING):
    sys.path.insert(0, str(folder))

import axsdb_sim as sim  # noqa: E402
from axsdb_tool import cli, client as client_mod, image as image_mod, protocol as p  # noqa: E402
from axsdb_tool import gpio_transport as gt  # noqa: E402

FAILED: list[str] = []
ON = p.PIN_RST_N | p.PIN_DBG_EN | p.PIN_DATA_PULL | p.PIN_PB3


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  PASS {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name}" + (f"  <<< {detail}" if detail is not None else ""))


def raised(function, kind=Exception) -> str | None:
    try:
        function()
    except kind as exc:
        return str(exc) or type(exc).__name__
    return None


# ── the two ways onto the simulated board ─────────────────────────────────
def python_transport(board: sim.Board, lines: list | None = None) -> gt.GpioTransport:
    wire = gt.LineWire("sim", board.pins, 0, sim.line_factory(board, lines))
    return gt.GpioTransport(board.pins, chip="gpiochip0", wire=wire)


def c_transport(lib):
    def make(board: sim.Board) -> gt.GpioTransport:
        kernel = sim.FakeKernel(board)
        lib.axw_set_ioctl(kernel.callback)
        wire = gt.CWire(lib, "/dev/null", board.pins, 0)
        wire.kernel = kernel                    # the callback must live as long as the helper
        return gt.GpioTransport(board.pins, chip="gpiochip0", wire=wire)
    return make


def new_board(pins: gt.GpioPins | None = None, **target) -> sim.Board:
    return sim.Board(pins or gt.GpioPins(), sim.Target(**target))


def frames(data: bytes) -> list[int]:
    return [(p.encode_host_frame(value) >> bit) & 1 for value in data for bit in range(16)]


# ── the wire ──────────────────────────────────────────────────────────────
def wire_tests(make) -> None:
    for sample in ("fall", "rise"):
        for latency in (0, 1, 2, 7, 60):
            board = new_board(sample=sample, latency=latency)
            transport = make(board)
            transport.set_pins(ON)
            transport.idle(16)
            board.sampled.clear()
            status = transport.exchange(bytes((p.OP_GET_STATUS,)))
            sent = list(board.sampled)
            unlock = transport.exchange(bytes((p.OP_UNLOCK,)) + b"\xFF" * 8, expected_replies=1)
            pair = transport.exchange(p.exec_instruction(bytes((0x85, 0xE0, p.WBTEST))))
            transport.send(bytes((p.OP_GET_STATUS,)))
            decoder = p.ReplyDecoder()
            window = decoder.feed(transport.read(96))
            ok = (status == b"\x40" and unlock == b"\x01" and pair == b"\x11\x01"
                  and window == [0x60] and not board.faults)
            if sample == "fall":
                ok = ok and sent == frames(bytes((p.OP_GET_STATUS,)))
            check(f"frames and replies, target samples on the {'falling' if sample == 'fall' else 'rising'} edge, reply after "
                  f"{latency} clocks", ok, (status, unlock, pair, window, board.faults[:3]))
            transport.close()

    board = new_board()
    transport = make(board)
    transport.set_pins(ON)
    board.sampled.clear()
    transport.send(b"\xA5\x00")
    check("a host frame is what protocol.py describes", board.sampled == frames(b"\xA5\x00"))
    check("after sending the data line is released and the clock low",
          not board.setting("data")[0] and board.level("clk") == 0 and board.setting("clk")[0])
    board.sampled.clear()
    transport.idle(40, drive_high=True)
    check("idle can drive the data line high", board.sampled == [1] * 40)
    before = board.clocks
    transport.idle(100)
    check("idle makes exactly its clocks with the line released",
          board.clocks - before == 100 and not board.setting("data")[0])
    before = board.clocks
    check("a read gives exactly its clocks", len(transport.read(64)) == 64
          and board.clocks - before == 64)
    board.target.silent = True
    message = raised(lambda: transport.exchange(b"\x35"), gt.DebugError)
    check("a silent target is a timeout, and the line is released",
          "timeout" in (message or "") and not board.setting("data")[0], message)
    board.target.silent, board.target.bad_stop = False, True
    message = raised(lambda: transport.exchange(b"\x35"), gt.DebugError)
    check("a zero stop bit is refused", "stop bit" in (message or ""), message)

    board.target.bad_stop = False
    transport.set_pins(p.PIN_DBG_EN)            # reset asserted, PB3 low, pull-up off
    check("the pin mask reaches the lines",
          board.level("dbg_en") == 1 and board.level("reset") == 0
          and board.setting("pb3")[:2] == (True, 0) and not board.setting("pull")[0])
    transport.set_pins(ON)
    check("PB3 and the pull-up are released or driven as the mask says",
          not board.setting("pb3")[0] and board.setting("pull")[:2] == (True, 1)
          and board.level("reset") == 1)
    transport.disconnect()
    check("disconnect leaves every pin safe", board.safe(), board.host)
    transport.set_pins(ON)
    transport.close()
    check("close leaves every pin safe", board.safe(), board.host)
    check("close leaves weak pulls behind",
          board.setting("dbg_en") == (False, 0, "down") and board.setting("reset") == (False, 0, "up")
          and board.setting("clk") == (False, 0, "down"), board.host)
    check("a closed transport refuses", "closed" in (raised(lambda: transport.idle(1)) or ""))


# ── the client on top of it ───────────────────────────────────────────────
def session_tests(make, pins: gt.GpioPins | None = None, label: str = "") -> sim.Board:
    board = new_board(pins)
    target = board.target
    transport = make(board)
    client = client_mod.AxdbgClient(transport, timeout=30.0)
    version = client.connect()
    check(f"connect, unlock and halt{label}",
          version == b"\x8E\x02\x51" and target.halted and target.unlocked, version)
    check("status and PC", client.status()[0] & p.STATUS_DBGUNLOCK and client.read_pc() == 0x1234)
    saved = dict(target.sfr)
    check("reads SFR, XRAM, IRAM",
          client.read_memory("sfr", 0x97, 1) == b"\xC5"
          and client.read_memory("xram", 0x200, 16) == bytes(target.xram[0x200:0x210])
          and client.read_memory("iram", 0x80, 8) == bytes(target.iram[0x80:0x88]))
    check("reads code, the calibration page included",
          client.read_memory("code", 0xFC00, 64) == bytes(target.flash[0xFC00:0xFC40]))
    check("a read puts PC and the registers back",
          target.pc == 0x1234 and all(target.sfr[k] == v for k, v in saved.items()),
          (hex(target.pc), target.sfr))
    client.write_memory("xram", 0x300, b"shelf")
    check("writes XRAM", bytes(target.xram[0x300:0x305]) == b"shelf")

    calibration = bytes(target.flash[0xFC00:])
    target.flash[0x0400:0x0800] = b"\x00" * 0x400
    image = {address: (address * 11) & 0xFF for address in range(0x0400, 0x0440)}
    clocks, calls = board.clocks, board.calls
    pages, words = image_mod.flash_image(client, image)
    check("erases, programs and verifies a page",
          (pages, bytes(target.flash[0x0400:0x0440])) == (1, bytes(image.values()))
          and words == 512 and target.flash[0x0440:0x0800] == b"\x00" * 0x3C0, (pages, words))
    image_mod.verify_image(client, image)
    check("the calibration page is untouched", bytes(target.flash[0xFC00:]) == calibration)
    check("the calibration page is protected",
          "calibration" in (raised(lambda: client.erase_page(0xFC00)) or "")
          and bytes(target.flash[0xFC00:]) == calibration)
    client.run()
    check("run leaves halt", not target.halted)
    client.disconnect()
    check("nothing the wire would not forgive", not board.faults, board.faults[:5])
    check("never a bulk erase", not any(c[0] == p.OP_CFG_SET_BULK_ERASE for c in target.commands))
    check("pins safe after the session", board.safe(), board.host)
    transport.close()
    return board


def failure_tests(make) -> None:
    board = new_board(key=b"\x01" * 8)
    transport = make(board)
    client = client_mod.AxdbgClient(transport)
    message = raised(client.connect, client_mod.LockedError)
    check("a locked target is reported and left safe", message and board.safe(), message)
    transport.close()

    board = new_board()
    board.target.silent = True
    transport = make(board)
    client = client_mod.AxdbgClient(transport)
    message = raised(client.connect, client_mod.DebugError)
    check("a dead target is reported and left safe", message and board.safe(), message)
    transport.close()


def binding_tests() -> None:
    """LineWire through the real gpio_lines.IoLine, with libgpiod's bindings faked."""
    for version, fake in (("v1", sim.fake_gpiod_v1), ("v2", sim.fake_gpiod_v2)):
        board = new_board()
        modules = fake(board)
        with patch.dict(sys.modules, modules):
            wire = gt.LineWire("sim", board.pins, 0)
            transport = gt.GpioTransport(board.pins, chip="gpiochip0", wire=wire)
            client = client_mod.AxdbgClient(transport, timeout=30.0)
            client.connect()
            data = client.read_memory("xram", 0x40, 32)
            client.disconnect()
            transport.close()
        check(f"libgpiod {version}: a session reads memory, without faults",
              data == bytes(board.target.xram[0x40:0x60]) and not board.faults, board.faults[:5])
        check(f"libgpiod {version}: every line safe and released",
              board.safe() and len(modules["gpiod"].requests) == 6
              and all(line.released for line in modules["gpiod"].requests), board.host)


# ── the command line ──────────────────────────────────────────────────────
def run_cli(board: sim.Board, argv: list[str], lines: list | None = None):
    out: list[str] = []
    code = cli.main(["--gpio", *argv], gpio_factory=lambda args: python_transport(board, lines),
                    stdout=out.append, stderr=out.append)
    return code, out


def cli_tests() -> None:
    board = new_board()
    code, out = run_cli(board, ["info"])
    check("axsdb --gpio info", code == 0 and out[-1].startswith("version=8e0251") and board.safe(),
          out)

    for name, action, expected in (
            ("Ctrl+C", lambda: (_ for _ in ()).throw(KeyboardInterrupt()), 130),
            ("SIGINT", lambda: signal.raise_signal(signal.SIGINT), 130),
            ("SIGTERM", lambda: signal.raise_signal(signal.SIGTERM), 130),
            ("a GPIO error", lambda: (_ for _ in ()).throw(OSError("line gone")), 1)):
        board, lines = new_board(), []
        board.after = (6000, action)        # in the middle of the session
        before = signal.getsignal(signal.SIGTERM)
        code, out = run_cli(board, ["read", "--space", "xram", "--addr", "0", "--len", "64"], lines)
        check(f"{name} mid-operation: reported, pins safe, lines given back",
              code == expected and board.after is None and board.safe()
              and all(line.closed for line in lines) and signal.getsignal(signal.SIGTERM) == before,
              (code, out, board.host))

    for argv in (["info"], ["--gpio", "--port", "COM1", "info"]):
        with patch("sys.stderr"):
            try:
                cli.main(argv)
                code = None
            except SystemExit as exc:
                code = exc.code
        check(f"exactly one of --port and --gpio: {' '.join(argv)}", code == 2, code)

    seen = []

    class Port:
        def __init__(self, port, *, timeout):
            seen.append((port, timeout))
            raise client_mod.DebugError("stop here")

    cli.main(["--port", "COM16", "info"], transport_factory=Port,
             gpio_factory=lambda args: 1 / 0, stderr=lambda text: None)
    check("--port still opens the serial adapter", seen == [("COM16", 5.0)], seen)

    args = cli.build_parser().parse_args(["--gpio", "--pin-clk", "20", "--pin-reset", "none", "info"])
    with patch.object(gt, "GpioTransport") as transport:
        cli.open_gpio(args)
    pins = transport.call_args.args[0]
    check("the pin options reach the transport",
          pins == gt.GpioPins(clk=20, reset=None), pins)


# ── pins, chips, the helper ───────────────────────────────────────────────
def pin_tests() -> None:
    defaults = gt.GpioPins().check()
    check("the default pins are distinct and free", len(defaults.items()) == 6)
    check("they are described with their header pins",
          "DBG_CLK GPIO19 (pin 35)" in defaults.describe(), defaults.describe())
    check("pins parse from text",
          gt.GpioPins.parse("clk=20, dbg-en=21,reset=none") == gt.GpioPins(20, 26, 21, None))
    for text, wanted in (("clk=26", "twice"), ("clk=14", "UART"), ("data=0", "EEPROM"),
                         ("pb3=40", "header"), ("clk=none", "only RESET_N"), ("led=3", "NAME=BCM"),
                         ("clk=x", "number")):
        message = raised(lambda: gt.GpioPins.parse(text).check(), gt.DebugError)
        check(f"refuses {text}", wanted in (message or ""), message)

    with patch.object(gt.sys, "platform", "win32"):
        message = raised(lambda: gt.resolve_chip(None), gt.DebugError)
    check("no GPIO off Linux", "Linux" in (message or ""), message)
    with patch.object(gt.sys, "platform", "linux"), \
            patch.object(gt.gpio_lines, "pi_model", lambda: None):
        message = raised(lambda: gt.resolve_chip(None), gt.DebugError)
        named = gt.resolve_chip("gpiochip3")
    check("off a Pi the chip must be named", "--gpio-chip" in (message or "")
          and named == "/dev/gpiochip3", (message, named))
    with patch.object(gt.sys, "platform", "linux"), \
            patch.object(gt.gpio_lines, "pi_model", lambda: "Raspberry Pi 5"), \
            patch.object(gt.gpio_lines, "header_chip", lambda: None):
        message = raised(lambda: gt.resolve_chip(None), gt.DebugError)
    check("a Pi whose header chip isn't recognised is refused", "gpiochip0" in (message or ""), message)

    board, lines = new_board(), []
    make = sim.line_factory(board, lines)

    def busy(chip, gpio, consumer):
        if len(lines) == 3:
            raise gt.gpio_lines.GpioError("GPIO5 on sim: busy")
        return make(chip, gpio, consumer)

    message = raised(lambda: gt.LineWire("sim", board.pins, 0, busy), gt.DebugError)
    check("a line that can't be had gives back the others",
          "busy" in (message or "") and len(lines) == 3 and all(line.closed for line in lines))

    lib, why = gt.load_helper(Path("nowhere.so"))
    check("no helper: says how to build it", lib is None and "build-gpio" in why, why)
    with patch.object(gt, "load_helper", lambda: (None, "not built")), \
            patch.object(gt, "LineWire", lambda *a: "python"):
        check("and Python takes over, saying so",
              gt.open_wire("c", gt.GpioPins(), 0) == ("python",
                                                      "not built. Using libgpiod from Python: much slower."))

    pio = (SERVER.parent / "ShelfKit-Firmware" / "telescopes" / "axsdb" / "src" / "axsdb.pio").read_text()
    fast = pio[pio.index(".program axsdb_fast"):]
    check("axsdb.pio still changes data on the rising edge and samples after the falling one",
          re.search(r"out pins, 1\s+side 1", fast) and re.search(r"in pins, 1\s+side 0", fast))


# ── the server ────────────────────────────────────────────────────────────
def server_tests(make) -> None:
    try:
        import serial  # noqa: F401 - shelfkit.flasher needs pyserial
    except ImportError:
        print("  SKIP the server flow: pyserial is not installed here")
        return
    from shelfkit import axsdb_gpio, gpio_config, gpio_lines, rp2350
    from shelfkit import flasher as flasher_mod

    class App:
        def __init__(self, model):
            self.prefs, self.panes, self.status = {}, {}, ""
            self.lock = threading.Lock()
            self.store = None
            with patch.object(gpio_lines, "pi_model", lambda: model):
                self.gpio = gpio_config.GpioConfig(self)
            self.flash = flasher_mod.Flasher(self)

        def hub_keys(self):
            return []

        def _transfer_running(self):
            return False

        def _event(self, *args):
            pass

    def record(address, data):
        body = bytes((len(data), address >> 8, address & 0xFF, 0)) + data
        return ":" + (body + bytes(((-sum(body)) & 0xFF,))).hex().upper()

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "tag-full-test.hex"
        path.write_text(record(0, b"\x02\xD8\x38\x55") + "\n:00000001FF\n", encoding="ascii")
        partial = Path(folder) / "tag-app.hex"
        partial.write_text(path.read_text())

        app = App(None)
        result = app.flash.start("gpio", str(path))
        check("off a Pi the server refuses GPIO flashing",
              not result["ok"] and "Raspberry Pi" in result["error"], result)
        check("and the page is not offered it", app.flash.info()["gpio"] is None)

        app = App("Raspberry Pi 5 Model B Rev 1.0")
        state = app.flash.info()["gpio"]
        check("on a Pi the page gets the wiring", "DBG_DATA GPIO26" in state["pins"]
              and state["problem"] is None, state)
        app.gpio.pins = {"hub": {"reset": "5:high", "boot": "27"}}
        result = app.flash.start("gpio", str(path))
        check("a pin Settings gives a hub is refused",
              not result["ok"] and "GPIO5 is the hub reset" in result["error"], result)
        app.axsdb_pins = "reset=23"
        check("--axsdb-pins moves the wire off it", app.flash.info()["gpio"]["problem"] is None)
        app.axsdb_pins, app.gpio.pins = "", {}
        line = SimpleNamespace(pin=13)
        app.panes = {"hub": SimpleNamespace(spec=SimpleNamespace(name="hub", port="/dev/x"),
                                            removed=False)}
        with patch.object(gpio_lines, "mapped",
                          lambda port: SimpleNamespace(lines={"dtr": line})):
            result = app.flash.start("gpio", str(path))
        check("so is a pin held from the command line",
              not result["ok"] and "hub boot" in result["error"], result)
        app.panes = {}
        result = app.flash.start("gpio", str(partial))
        check("an application gets the bootloader by itself, and it must be there",
              not result["ok"] and "bootloader" in result["error"] and "needs_confirm" not in result, result)

        started = []

        class Thread:
            def __init__(self, *, target, args, name, daemon):
                started.append(args)

            def start(self):
                pass

        with patch.object(flasher_mod.threading, "Thread", Thread):
            result = app.flash.start("gpio", str(path))
        check("the server starts the GPIO runner without a port",
              result == {"ok": True} and started[0][0] == app.flash._run_gpio
              and started[0][1:] == (path, None) and app.flash.port is None
              and not app.flash.blocks_hub, (result, started))
        app.flash.active = False

        # One application page instead of 63 keeps the simulation short.
        small = SimpleNamespace(CALIBRATION_PAGE=0x400, FLASH_PAGE_SIZE=p.FLASH_PAGE_SIZE,
                                STATUS_CPUHALT=p.STATUS_CPUHALT)

        def loader():
            return client_mod, image_mod, small, None

        def flash(board, setup=lambda flasher: None, file=path):
            app = App("Raspberry Pi 4 Model B")
            chips = []

            def transport(pins, chip=None):
                chips.append(chip)
                return make(board)

            setup(app.flash)
            app.flash.method = "gpio"
            result = axsdb_gpio.run(app.flash, file, loader=loader, transport=transport)
            return app.flash, result

        board = new_board()
        flasher, result = flash(board)
        check("the server flashes through the pins, verifies and runs",
              result == ("ok", None) and bytes(board.target.flash[:4]) == b"\x02\xD8\x38\x55"
              and not board.target.halted and flasher.info()["steps"][1]["label"].startswith("Erase"),
              (result, flasher.log[-4:]))
        check("with the pins safe afterwards and no faults", board.safe() and not board.faults,
              (board.host, board.faults[:3]))

        # a board with its original firmware: locked with the manufacturer's key
        board = new_board(key=b"\x12" * 8)
        before = bytes(board.target.flash)
        flasher, result = flash(board, file=None)
        check("the check of a locked board says the wiring is good, and that it is locked",
              result == ("ok", None) and flasher.info()["locked"] and board.safe(), (result, flasher.log))
        check("and erases nothing", bytes(board.target.flash) == before
              and not any(command[0] == 0x54 for command in board.target.commands))
        flasher, result = flash(board)
        check("writing erases it completely, resets it and flashes it in one go",
              result == ("ok", None) and bytes(board.target.flash[:4]) == b"\x02\xD8\x38\x55"
              and not flasher.info()["locked"] and board.safe() and not board.faults,
              (result, flasher.log[-4:], board.faults[:3]))
        erases = sum(command[0] == 0x54 for command in board.target.commands)
        flasher, result = flash(board)
        check("a board that is not locked is never erased that way", result == ("ok", None)
              and sum(command[0] == 0x54 for command in board.target.commands) == erases, result)
        board = new_board(gt.GpioPins(reset=None), key=b"\x12" * 8)
        asked = []

        def owner(flasher):                     # gives it a power-up as soon as the page asks
            step = flasher._step

            def watch(key, state, detail=None):
                step(key, state, detail)
                if "power away" in (detail or ""):
                    asked.append(detail)
                    board.target.restart()
            flasher._step = watch

        flasher, result = flash(board, owner)
        check("without RESET it asks for the power, then goes on by itself",
              result == ("ok", None) and len(asked) == 1, (result, asked, flasher.log[-4:]))
        board = new_board(gt.GpioPins(reset=None), key=b"\x12" * 8)

        def stop(flasher):
            step = flasher._step
            flasher._step = lambda key, state, detail=None: (
                step(key, state, detail), "power away" in (detail or "") and flasher._cancel.set())

        flasher, result = flash(board, stop)
        check("and Stop works while it waits", result == ("cancelled", None) and board.safe(), result)
        with patch.object(rp2350, "POWER_WAIT", 0):
            flasher, result = flash(new_board(gt.GpioPins(reset=None), key=b"\x12" * 8))
        check("it does not wait for ever", result[0] == "failed" and "did not restart" in result[1], result)

        board = new_board()

        def cancel(flasher):
            board.after = (3000, flasher._cancel.set)

        flasher, result = flash(board, cancel)
        check("cancel stops it and leaves the pins safe",
              result == ("cancelled", None) and board.safe()
              and bytes(board.target.flash[:4]) == b"\xFF" * 4, result)

        board = new_board()
        board.after = (3000, lambda: setattr(board.target, "silent", True))
        flasher, result = flash(board)
        check("a failure mid-flash is reported and the pins are safe",
              result[0] == "failed" and "timeout" in result[1] and board.safe(), result)


def exit_handler_test() -> None:
    if not hasattr(signal, "SIGHUP"):
        print("  SKIP SIGTERM releasing the pins of the server: POSIX only")
        return
    with tempfile.TemporaryDirectory() as folder:
        marker = Path(folder) / "closed"
        child = f"""
import os, signal, sys, time
sys.path.insert(0, {str(TOOLING)!r})
from pathlib import Path
from axsdb_tool import gpio_transport as gt
class Wire:
    def close(self): Path({str(marker)!r}).write_text("closed")
transport = gt.GpioTransport(chip="gpiochip0", wire=Wire())
gt.install_exit_handlers()
os.kill(os.getpid(), signal.SIGTERM)
time.sleep(5)
"""
        done = subprocess.run([sys.executable, "-c", child], timeout=30)
        check("SIGTERM releases the pins and still ends the process",
              marker.exists() and done.returncode == -signal.SIGTERM, done.returncode)


# ── the C helper ──────────────────────────────────────────────────────────
def c_tests() -> None:
    if not sys.platform.startswith("linux") or not gt.find_compiler():
        print("  SKIP the C helper: needs Linux and a C compiler (run this file in WSL)")
        return
    with tempfile.TemporaryDirectory() as folder:
        out = gt.build_helper(Path(folder) / "wire.so")
        lib, why = gt.load_helper(out)
        check("the helper builds without warnings and loads", lib is not None and why is None, why)
        lib.axw_set_ioctl.argtypes = [sim.IOCTL_FN]
        make = c_transport(lib)
        for test in (wire_tests, failure_tests):
            test(make)
        session_tests(make, label=" (C)")
        session_tests(make, gt.GpioPins(reset=None), " without RESET_N (C)")

        for code, wanted in ((errno.EBUSY, "already in use"), (errno.EACCES, "'gpio' group"),
                             (errno.ENOTTY, "5.10")):
            board = new_board()
            kernel = sim.FakeKernel(board)
            kernel.fail = code
            lib.axw_set_ioctl(kernel.callback)
            message = raised(lambda: gt.CWire(lib, "/dev/null", board.pins, 0), gt.DebugError)
            check(f"a refused request says why ({errno.errorcode[code]})", wanted in (message or ""),
                  message)
        message = raised(lambda: gt.CWire(lib, "/dev/no-such-chip", gt.GpioPins(), 0), gt.DebugError)
        check("a missing chip says so", "no-such-chip" in (message or ""), message)

        stale = Path(folder) / "stale.so"
        with patch.object(gt, "source_id", lambda: 1):
            gt.build_helper(stale)
        lib, why = gt.load_helper(stale)
        check("a helper from older sources is not used", lib is None and "older" in why, why)


def estimate() -> None:
    """Line operations per wire clock and per flashed page, for the speed figures in the docs."""
    board = session_tests(python_transport)
    print(f"  {board.calls / board.clocks:.2f} Python line calls per clock")
    board = new_board()
    client = client_mod.AxdbgClient(python_transport(board), timeout=60)
    client.connect()
    for name, action in (
            ("read 1 KiB of code", lambda: client.read_memory("code", 0, 1024)),
            ("program 1 KiB", lambda: client.program_block(0, bytes(range(256)) * 4))):
        before = board.clocks
        action()
        print(f"  {name}: {board.clocks - before} clocks")


def main() -> int:
    for name, test in (("wire (Python)", lambda: wire_tests(python_transport)),
                       ("client session (Python)", lambda: session_tests(python_transport)),
                       ("without RESET_N", lambda: session_tests(python_transport,
                                                                 gt.GpioPins(reset=None))),
                       ("failures (Python)", lambda: failure_tests(python_transport)),
                       ("libgpiod bindings", binding_tests), ("command line", cli_tests), ("pins, chips, helper", pin_tests),
                       ("server", lambda: server_tests(python_transport)),
                       ("server exit", exit_handler_test), ("C helper", c_tests)):
        print(name)
        test()
    if "--estimate" in sys.argv:
        estimate()
    print(f"{len(FAILED)} failures")
    return bool(FAILED)


if __name__ == "__main__":
    raise SystemExit(main())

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

from axsdb_tool import image as image_mod  # noqa: E402
from axsdb_tool import protocol as p  # noqa: E402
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
    check("server requires confirmation before an RP2350 partial flash",
          partial.get("needs_confirm") is True and not FakeThread.instances, partial)


def main() -> int:
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        for test in (test_full_flow, test_calibration_rejected_before_connect,
                     test_file_board_cache, test_preflight_failure_before_erase, test_verify_failure_stops_before_run,
                     test_cancel_between_pages, test_start_method, test_start_refusals):
            print(test.__name__)
            test(tmp)
    print(f"{len(FAILED)} failures")
    return bool(FAILED)


if __name__ == "__main__":
    raise SystemExit(main())

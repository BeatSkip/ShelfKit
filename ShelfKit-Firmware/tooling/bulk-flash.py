#!/usr/bin/env python3
"""Flash board after board with the RP2350 AXSDB adapter, without the server.

    python bulk-flash.py                 ask which firmware, find the adapter
    python bulk-flash.py europa          the newest Europa firmware in Release/
    python bulk-flash.py path/to/x-full-y.hex --port COM16

An application gets the newest bootloader with it. A locked board (its original firmware) is erased
completely first. The image (bootloader + application) goes into the adapter's RAM. From then on the adapter
works by itself: it looks for a board, flashes and checks it, and waits 5 s for the next one.
This script only shows what the adapter reports. Ctrl+C stops it; closing the window does too.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from axsdb_tool.client import DebugError  # noqa: E402
from axsdb_tool.image import ImageError, full_image, parse_intel_hex, with_newest_bootloader  # noqa: E402
from axsdb_tool.serial_transport import SerialTransport  # noqa: E402

RELEASE = HERE.parents[1] / "Release"
ADAPTER_USB = (0xCAFE, 0x4014)
# shelfboard.h: the boards with an AX8052
BOARDS = {"europa": 0x11, "callisto": 0x14, "galileo": 0xA1}
BOOTLOADER = 0xD800         # where it starts; an application ends before it


def find_adapter() -> str:
    from serial.tools import list_ports
    ports = [port.device for port in list_ports.comports()
             if (port.vid, port.pid) == ADAPTER_USB]
    if len(ports) == 1:
        return ports[0]
    if ports:
        raise DebugError(f"more than one adapter ({', '.join(ports)}): choose one with --port")
    raise DebugError("no RP2350 AXSDB adapter found: is it plugged in?")


def wait_for_adapter(port: str | None) -> str:
    """After a short loss of USB. The image was in its RAM, so it is loaded again."""
    from serial.tools import list_ports
    print("Waiting for the adapter ...", flush=True)
    while True:
        time.sleep(1)
        if port is None or port in [found.device for found in list_ports.comports()]:
            try:
                found = port or find_adapter()
            except DebugError:
                continue
            time.sleep(1)
            return found


def ask_firmware() -> str:
    names = list(BOARDS)
    print("Which firmware?")
    for number, name in enumerate(names, 1):
        print(f"  {number}  {name}")
    answer = input(f"Number [1 = {names[0]}]: ").strip() or "1"
    if answer.isdigit() and 1 <= int(answer) <= len(names):
        return names[int(answer) - 1]
    raise ImageError(f"there is no choice {answer!r}")


def load_image(firmware: str) -> tuple[Path, bytes, str]:
    """Read an image, add the bootloader if it has none, and check that it is for an AX8052 board."""
    name = firmware.lower()
    path = newest(name) if name in BOARDS else Path(firmware)
    if not path.is_file():
        raise ImageError(f"{path} not found")
    sparse = parse_intel_hex(path.read_text(encoding="ascii"))
    data = full_image(sparse if max(sparse, default=0) >= BOOTLOADER else with_newest_bootloader(path))

    at = data.find(b"SKBD")
    board = data[at + 4] if at >= 0 and data[at + 4] ^ data[at + 5] == 0xFF else None
    label = next((name for name, number in BOARDS.items() if number == board), None)
    if label is None:
        raise ImageError(f"{path.name} is not ShelfKit firmware for an AX8052 board")
    if name in BOARDS and label != name:
        raise ImageError(f"{path.name} is firmware for {label}, not {name}")
    version = build(data)
    if version:
        label += " {}.{}.{}-{}".format(*version)
    return path, data, label


def build(data: bytes) -> tuple[int, int, int, int] | None:
    """The version stamped in an image: (major, minor, patch, build)."""
    at = data.find(b"SKFW")
    if at < 0 or sum(data[at:at + 10]) & 0xFF:
        return None
    major, minor, patch, low, high = data[at + 4:at + 9]
    return major, minor, patch, low | high << 8


def newest(name: str) -> Path:
    """The board's full image in Release/, or its application when that is a newer build: not every
    build makes a full image."""
    def number(path: Path) -> int:
        if not path.is_file():
            return -1
        sparse = parse_intel_hex(path.read_text(encoding="ascii"))
        version = build(bytes(sparse.get(at, 0xFF) for at in range(0x10000)))
        return version[3] if version else 0

    full, app = (RELEASE / f"shelfkit-{name}{part}-latest.hex" for part in ("-full", ""))
    return app if number(app) > number(full) else full


debug_log = None            # --debug: the open file that gets every line


def show(line: str) -> None:
    if debug_log and line:
        debug_log.write(f"{time.time():.3f} {line}\n")
        debug_log.flush()
    if line and not line.startswith("BULK dbg "):
        print(f"{time.strftime('%H:%M:%S')}  {line.removeprefix('BULK ')}", flush=True)


def run(transport: SerialTransport) -> None:
    transport.bulk_start(show, debug=debug_log is not None)
    try:
        while True:
            show(transport.bulk_line())
    except KeyboardInterrupt:
        print("Stopping (a board in progress is finished first) ...", flush=True)
        transport.bulk_stop(show)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("firmware", nargs="?", help="europa, callisto, galileo, or a .hex file")
    parser.add_argument("--port", help="serial port of the adapter (default: find it)")
    parser.add_argument("--debug", metavar="FILE", help="write every attempt to connect to this file: why it "
                                                       "failed, and how each pin feels")
    args = parser.parse_args(argv)
    global debug_log
    if args.debug:
        debug_log = open(args.debug, "a", encoding="utf-8")
    try:
        path, data, label = load_image(args.firmware or ask_firmware())
        port, started = args.port or find_adapter(), False
        while True:
            try:
                # Longer than one board takes, so a stop waits for the board in progress.
                with SerialTransport(port, timeout=5.0) as transport:
                    transport.version()
                    crc = transport.bulk_load(data)
                    print(f"{label} ({path.name}, crc {crc:08x}) is in the adapter on {port}.\n"
                          "Connect a board to flash it. Ctrl+C stops.\n", flush=True)
                    started = True
                    run(transport)
                return 0
            except OSError as exc:      # its USB dropped out: load it again when it is back
                if not started:
                    raise
                show(f"BULK the adapter is gone from USB ({exc})")
                port = wait_for_adapter(args.port)
    except KeyboardInterrupt:
        return 0
    except ImportError:
        print("error: pyserial is missing: python -m pip install pyserial", file=sys.stderr)
    except (DebugError, ImageError, OSError, ValueError) as exc:
        message = str(exc)
        if "PermissionError" in message or "Access is denied" in message:
            message += "\nThe port is in use: close the server's pane on it, or stop the server."
        print(f"error: {message}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

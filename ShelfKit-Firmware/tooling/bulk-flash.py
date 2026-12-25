#!/usr/bin/env python3
"""Flash board after board with the RP2350 AXSDB adapter, without the server.

    python bulk-flash.py                 ask which firmware, find the adapter
    python bulk-flash.py europa          Release/shelfkit-europa-full-latest.hex
    python bulk-flash.py path/to/x-full-y.hex --port COM16

The image (bootloader + application) goes into the adapter's RAM. From then on the adapter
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
from axsdb_tool.image import ImageError, full_image, parse_intel_hex  # noqa: E402
from axsdb_tool.serial_transport import SerialTransport  # noqa: E402

RELEASE = HERE.parents[1] / "Release"
ADAPTER_USB = (0xCAFE, 0x4014)
# shelfboard.h: the tags that have an AX8052 and a full image
TAGS = {"europa": 0x11, "callisto": 0x14}
BOARDS = {**TAGS, "galileo": 0xA1}


def find_adapter() -> str:
    from serial.tools import list_ports
    ports = [port.device for port in list_ports.comports()
             if (port.vid, port.pid) == ADAPTER_USB]
    if len(ports) == 1:
        return ports[0]
    if ports:
        raise DebugError(f"more than one adapter ({', '.join(ports)}): choose one with --port")
    raise DebugError("no RP2350 AXSDB adapter found: is it plugged in?")


def ask_firmware() -> str:
    names = list(TAGS)
    print("Which firmware?")
    for number, name in enumerate(names, 1):
        print(f"  {number}  {name}")
    answer = input(f"Number [1 = {names[0]}]: ").strip() or "1"
    if answer.isdigit() and 1 <= int(answer) <= len(names):
        return names[int(answer) - 1]
    raise ImageError(f"there is no choice {answer!r}")


def load_image(firmware: str) -> tuple[Path, bytes, str]:
    """Read a full image and check that it is for an AX8052 board."""
    name = firmware.lower()
    path = RELEASE / f"shelfkit-{name}-full-latest.hex" if name in TAGS else Path(firmware)
    if not path.is_file():
        raise ImageError(f"{path} not found")
    data = full_image(parse_intel_hex(path.read_text(encoding="ascii")))

    at = data.find(b"SKBD")
    board = data[at + 4] if at >= 0 and data[at + 4] ^ data[at + 5] == 0xFF else None
    label = next((name for name, number in BOARDS.items() if number == board), None)
    if label is None:
        raise ImageError(f"{path.name} is not ShelfKit firmware for an AX8052 board")
    at = data.find(b"SKFW")
    if at >= 0 and sum(data[at:at + 10]) & 0xFF == 0:
        major, minor, patch, low, high = data[at + 4:at + 9]
        label += f" {major}.{minor}.{patch}-{low | high << 8}"
    return path, data, label


def show(line: str) -> None:
    if line:
        print(f"{time.strftime('%H:%M:%S')}  {line.removeprefix('BULK ')}", flush=True)


def run(transport: SerialTransport) -> None:
    transport.bulk_start(show)
    try:
        while True:
            show(transport.bulk_line())
    except KeyboardInterrupt:
        print("Stopping (a board in progress is finished first) ...", flush=True)
        transport.bulk_stop(show)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("firmware", nargs="?", help="europa, callisto, or a full .hex file")
    parser.add_argument("--port", help="serial port of the adapter (default: find it)")
    args = parser.parse_args(argv)
    try:
        path, data, label = load_image(args.firmware or ask_firmware())
        port = args.port or find_adapter()
        # Longer than one board takes, so a stop waits for the board in progress.
        with SerialTransport(port, timeout=5.0) as transport:
            transport.version()
            crc = transport.bulk_load(data)
            print(f"{label} ({path.name}, crc {crc:08x}) is in the adapter on {port}.\n"
                  "Connect a board to flash it. Ctrl+C stops.\n", flush=True)
            run(transport)
        return 0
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

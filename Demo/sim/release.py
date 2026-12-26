"""Firmware files to update simulated tags with: the stamps the server and a tag look at, and no program."""

from __future__ import annotations

import random
from pathlib import Path

from shelfkit import firmware

SIZES = {"europa": 30_000, "callisto": 30_000, "ganymede": 60_000}


def image(board: int, version: str, size: int) -> bytes:
    noise = random.Random(board)
    numbers = [int(n) for n in version.replace("-", ".").split(".")]
    stamp = firmware.FW_MAGIC + bytes(numbers[:3]) + numbers[3].to_bytes(2, "little")
    stamp += bytes([-sum(stamp) & 0xFF]) + firmware.BOARD_MAGIC + bytes([board, board ^ 0xFF])
    if board == firmware.BOARD_GANYMEDE:        # stack pointer and reset vector
        start = firmware.ARM_SRAM_END.to_bytes(4, "little") + (firmware.GANYMEDE_APP_BASE + 0x101).to_bytes(4, "little")
    else:
        start = b"\x02\x01\x00"                 # a jump to 0x0100
    return start + stamp + noise.randbytes(size - len(start) - len(stamp))


def hex_text(data: bytes, base: int) -> str:
    def record(kind: int, at: int, body: bytes) -> str:
        raw = bytes([len(body)]) + at.to_bytes(2, "big") + bytes([kind]) + body
        return ":" + (raw + bytes([-sum(raw) & 0xFF])).hex().upper()
    lines, high = [], 0
    for at in range(0, len(data), 32):
        address = base + at
        if address >> 16 != high:
            high = address >> 16
            lines.append(record(4, 0, high.to_bytes(2, "big")))
        lines.append(record(0, address & 0xFFFF, data[at:at + 32]))
    return "\n".join(lines + [record(1, 0, b"")]) + "\n"


def write(folder: Path, version: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for board, name in ((0x11, "europa"), (0x14, "callisto"), (0x13, "ganymede")):
        base = firmware.GANYMEDE_APP_BASE if board == firmware.BOARD_GANYMEDE else 0
        (folder / f"shelfkit-{name}-{version}.hex").write_text(
            hex_text(image(board, version, SIZES[name]), base), encoding="ascii")

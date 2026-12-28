"""Intel HEX input and page-aware AX8052 flash image operations."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from . import protocol as p
from .client import FlashError

FLASH_WRITE_CHUNK = 128
BOOT_VECTOR = 0xD7FE        # jump to the application, right below the bootloader


class ImageError(ValueError):
    """An input image is malformed or outside the supported address space."""


def parse_intel_hex(text: str) -> dict[int, int]:
    """Parse a checked Intel HEX file into a sparse byte-addressed image.

    Only data that fits in the AX8052's 64 KiB code space is accepted.  Start
    address records are validated but do not affect the image.
    """
    image: dict[int, int] = {}
    base = 0
    saw_eof = False

    for line_number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        if saw_eof:
            raise ImageError(f"line {line_number}: record after EOF")
        if not line.startswith(":"):
            raise ImageError(f"line {line_number}: expected ':'")
        try:
            raw = bytes.fromhex(line[1:])
        except ValueError as exc:
            raise ImageError(f"line {line_number}: invalid hex") from exc
        if len(raw) < 5:
            raise ImageError(f"line {line_number}: short record")
        count = raw[0]
        if len(raw) != count + 5:
            raise ImageError(f"line {line_number}: byte count mismatch")
        if sum(raw) & 0xFF:
            raise ImageError(f"line {line_number}: checksum mismatch")

        address = (raw[1] << 8) | raw[2]
        kind = raw[3]
        data = raw[4:4 + count]

        if kind == 0x00:
            for offset, value in enumerate(data):
                absolute = base + address + offset
                if not 0 <= absolute <= 0xFFFF:
                    raise ImageError(
                        f"line {line_number}: address 0x{absolute:x} outside 64 KiB"
                    )
                previous = image.get(absolute)
                if previous is not None and previous != value:
                    raise ImageError(
                        f"line {line_number}: conflicting data at 0x{absolute:04x}"
                    )
                image[absolute] = value
        elif kind == 0x01:
            if count != 0 or address != 0:
                raise ImageError(f"line {line_number}: malformed EOF record")
            saw_eof = True
        elif kind == 0x02:
            if count != 2 or address != 0:
                raise ImageError(f"line {line_number}: malformed segment record")
            base = int.from_bytes(data, "big") << 4
        elif kind == 0x04:
            if count != 2 or address != 0:
                raise ImageError(f"line {line_number}: malformed linear record")
            base = int.from_bytes(data, "big") << 16
        elif kind in (0x03, 0x05):
            if count != 4 or address != 0:
                raise ImageError(f"line {line_number}: malformed start address record")
        else:
            raise ImageError(f"line {line_number}: unsupported record type {kind:02x}")

    if not saw_eof:
        raise ImageError("missing EOF record")
    return image


def add_bootloader(boot: Mapping[int, int], app: Mapping[int, int]) -> dict[int, int]:
    """The bootloader and an application in one image, for a board that has neither.

    The reset vector at 0 stays the bootloader's, and the application's entry address goes into the
    bootloader's jump vector, as ota_program() does after an update: the board starts the
    application at once, and can still be updated.
    """
    if not boot or max(boot) >= 0x10000 or min(boot) != 0 \
            or not all(address < 3 or address >= BOOT_VECTOR + 2 for address in boot):
        raise ImageError("the bootloader image is not the vector at 0 and code from "
                         f"0x{BOOT_VECTOR + 2:04X}")
    if app.get(0) != 0x02 or 1 not in app or 2 not in app:
        raise ImageError("the application does not start with a reset jump")
    if max(app) >= BOOT_VECTOR:
        raise ImageError(f"the application runs into the bootloader at 0x{BOOT_VECTOR + 2:04X}")
    merged = {**boot, **{address: value for address, value in app.items() if address > 2}}
    merged[BOOT_VECTOR], merged[BOOT_VECTOR + 1] = app[2], app[1]       # low byte first
    return merged


def with_newest_bootloader(file: Path) -> dict[int, int]:
    """The application in `file` and the newest bootloader next to it, as one image for a new board."""
    boots = sorted(file.parent.glob("shelfkit-ax8052-bootloader*.hex"), key=lambda f: f.stat().st_mtime)
    if not boots:
        raise ImageError(f"No shelfkit-ax8052-bootloader-*.hex in {file.parent}: a new board needs it.")
    return add_bootloader(*(parse_intel_hex(f.read_text(encoding="ascii")) for f in (boots[-1], file)))


def write_intel_hex(image: Mapping[int, int]) -> str:
    """The reverse of parse_intel_hex(), 16 bytes a line."""
    _check_image(image)
    out = []
    for start, end in _runs(image):
        for at in range(start, end + 1, 16):
            data = bytes(image[a] for a in range(at, min(at + 16, end + 1)))
            row = bytes([len(data), at >> 8, at & 0xFF, 0]) + data
            out.append(":" + (row + bytes([-sum(row) & 0xFF])).hex().upper())
    return "\n".join([*out, ":00000001FF"]) + "\n"


def full_image(sparse: Mapping[int, int]) -> bytes:
    """Fill the gaps of a bootloader + application image, for a flash that replaces everything.

    An application-only image is refused: writing it over the whole chip would remove the
    bootloader and leave a board that does not start.
    """
    _check_image(sparse)
    if any(address >= p.CALIBRATION_PAGE for address in sparse):
        raise ImageError("the image touches the protected calibration page")
    data = bytes(sparse.get(address, 0xFF) for address in range(p.CALIBRATION_PAGE))
    if (data[0] == 0xFF or data[BOOT_VECTOR:BOOT_VECTOR + 2] == b"\xFF\xFF"
            or not any(address >= BOOT_VECTOR + 2 for address in sparse)):
        raise ImageError("not a full image: the bootloader or the application is missing "
                         "(use a *-full-*.hex)")
    return data


def _check_image(image: Mapping[int, int]) -> None:
    for address, value in image.items():
        if not isinstance(address, int) or not 0 <= address <= 0xFFFF:
            raise ImageError(f"invalid address {address!r}")
        if not isinstance(value, int) or not 0 <= value <= 0xFF:
            raise ImageError(f"invalid byte at 0x{address:x}: {value!r}")


def dirty_pages(image: Mapping[int, int], *, allow_calibration: bool = False) -> list[int]:
    """Return sorted 1024-byte pages touched by *image*.

    The factory calibration page is rejected during this preflight unless the
    caller explicitly opts in.  No target I/O has happened when this raises.
    """
    _check_image(image)
    pages = {address & ~(p.FLASH_PAGE_SIZE - 1) for address in image}
    if not allow_calibration and any(page >= p.CALIBRATION_PAGE for page in pages):
        raise ImageError(
            f"image touches protected calibration page 0x{p.CALIBRATION_PAGE:04x}; "
            "pass allow_calibration=True to override"
        )
    return sorted(pages)


def merge_page(
    image: Mapping[int, int], page: int, current: bytes
) -> bytes:
    """Merge sparse image bytes into one existing 1024-byte page."""
    if page < 0 or page > 0xFFFF or page % p.FLASH_PAGE_SIZE:
        raise ImageError(f"invalid page address 0x{page:x}")
    if len(current) != p.FLASH_PAGE_SIZE:
        raise ImageError(
            f"existing page must be {p.FLASH_PAGE_SIZE} bytes, got {len(current)}"
        )
    _check_image(image)
    merged = bytearray(current)
    for address, value in image.items():
        if page <= address < page + p.FLASH_PAGE_SIZE:
            merged[address - page] = value
    return bytes(merged)


def _calibration_kwargs(allow_calibration: bool) -> dict[str, bool]:
    # Keeping the default call shape small also makes simple client fakes useful.
    return {"allow_calibration": True} if allow_calibration else {}


def _runs(image: Mapping[int, int]) -> list[tuple[int, int]]:
    addresses = sorted(image)
    if not addresses:
        return []
    runs: list[tuple[int, int]] = []
    start = previous = addresses[0]
    for address in addresses[1:]:
        if address == previous + 1:
            previous = address
        else:
            runs.append((start, previous))
            start = previous = address
    runs.append((start, previous))
    return runs


def verify_image(
    client, image: Mapping[int, int], *, allow_calibration: bool = False
) -> None:
    """Read back every contiguous image run and report the first mismatch."""
    dirty_pages(image, allow_calibration=allow_calibration)
    for start, end in _runs(image):
        expected = bytes(image[address] for address in range(start, end + 1))
        actual = client.read_memory("code", start, len(expected))
        if actual != expected:
            mismatch = next(
                (offset for offset, pair in enumerate(zip(actual, expected)) if pair[0] != pair[1]),
                min(len(actual), len(expected)),
            )
            address = start + mismatch
            actual_byte = actual[mismatch] if mismatch < len(actual) else None
            expected_byte = expected[mismatch] if mismatch < len(expected) else None
            raise FlashError(
                f"verify mismatch at 0x{address:04x}: "
                f"expected {expected_byte!r}, got {actual_byte!r}"
            )


def flash_image(
    client, image: Mapping[int, int], *, allow_calibration: bool = False
) -> tuple[int, int]:
    """Merge, erase, program, and verify all dirty pages.

    All pages are prefetched and merged before the first erase, so a read or
    validation failure cannot leave a partially updated image.  Returns
    ``(page_count, programmed_word_count)``.
    """
    pages = dirty_pages(image, allow_calibration=allow_calibration)
    options = _calibration_kwargs(allow_calibration)
    plans: list[tuple[int, bytes]] = []
    for page in pages:
        current = client.read_memory("code", page, p.FLASH_PAGE_SIZE)
        merged = merge_page(image, page, current)
        if merged != current:
            plans.append((page, merged))

    words = 0
    for page, merged in plans:
        client.erase_page(page, **options)
        for offset in range(0, p.FLASH_PAGE_SIZE, FLASH_WRITE_CHUNK):
            chunk = merged[offset:offset + FLASH_WRITE_CHUNK]
            if chunk != b"\xFF" * len(chunk):
                words += client.program_block(page + offset, chunk, **options)
        page_image = {page + offset: value for offset, value in enumerate(merged)}
        verify_image(client, page_image, allow_calibration=allow_calibration)
    return len(plans), words

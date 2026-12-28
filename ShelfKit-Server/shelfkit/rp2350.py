"""Flash an AX8052 with the ShelfKit AXSDB client: through the RP2350 adapter, or from the
Raspberry Pi's own GPIO pins (axsdb_gpio.py).

The firmware-side client stays in ShelfKit-Firmware/tooling. This module adds the
server's progress, cancellation, and always-disconnect lifecycle around it.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[2] / "ShelfKit-Firmware" / "tooling"


POWER_WAIT = 180         # seconds to wait for a restart of an erased chip that needs one


def _load_tooling():
    if str(TOOLING) not in sys.path:
        sys.path.insert(0, str(TOOLING))
    from axsdb_tool import client as client_mod
    from axsdb_tool import image as image_mod
    from axsdb_tool import protocol as protocol_mod
    from axsdb_tool.serial_transport import SerialTransport
    return client_mod, image_mod, protocol_mod, SerialTransport


def with_bootloader(file: Path) -> Path:
    """`file` (an application) and the newest bootloader next to it, as one image for a new board."""
    import tempfile

    _client, image, _p, _serial = _load_tooling()
    out = Path(tempfile.gettempdir()) / f"{file.stem}-with-bootloader.hex"
    out.write_text(image.write_intel_hex(image.with_newest_bootloader(file)), encoding="ascii")
    return out


def _connect_erased(flasher, client, client_mod) -> bytes | None:
    """Connect to a chip that was just erased. It keeps its old lock until a real reset or a power-up:
    without a working RESET wire, wait for the owner to do that. None: stopped."""
    deadline = time.monotonic() + POWER_WAIT
    asked = False
    while True:
        try:
            return client.connect()
        except client_mod.DebugError as exc:            # still locked, or no power at the moment
            if time.monotonic() >= deadline:
                raise RuntimeError("The chip is erased, but it did not restart. Take its power away for a few "
                                   f"seconds, then write the firmware again. ({exc})") from exc
        if not asked:
            asked = True
            text = "Erased. Now take the board's power away for a few seconds and give it back"
            flasher._step("connect", "running", text)
            flasher._say(f"{text}: RESET did not restart it. This goes on by itself")
        if flasher._cancel.is_set():
            return None
        client.hold_reset(0.5)


def run_flash(flasher, port: str, file: Path | None, *, loader=_load_tooling, open_transport=None,
              adapter: str = "RP2350", erase_locked: bool = False) -> tuple[str, str | None]:
    """Run one normal-unlock, page-based flash and return ``(result, error)``.

    ``open_transport()`` makes the transport; without it that is the RP2350's serial port.
    ``port`` and ``adapter`` only name the way in, for the messages. Without a ``file`` it only
    connects, says what it found and lets the target run again: nothing is written.

    A chip with its original firmware is locked. That sets ``flasher.locked``, and only with
    ``erase_locked`` is it erased completely first; the check never erases."""
    transport = None
    client = None
    try:
        client_mod, image_mod, p, transport_class = loader()
        sparse = image_mod.parse_intel_hex(Path(file).read_text(encoding="ascii")) if file else {}
        if any(address >= p.CALIBRATION_PAGE for address in sparse):
            return "failed", f"The {adapter} server flasher never writes the calibration page"
        dense = {address: sparse.get(address, 0xFF) for address in range(p.CALIBRATION_PAGE)}
        expected = bytes(dense[address] for address in range(p.CALIBRATION_PAGE))
        pages = image_mod.dirty_pages(dense)

        transport = open_transport() if open_transport else transport_class(port, timeout=5.0)
        if getattr(transport, "note", None):
            flasher._say(transport.note)
        client = client_mod.AxdbgClient(transport, timeout=5.0)
        flasher._advance("connect")
        blank = False                   # erased a moment ago: nothing to read or erase first
        try:
            version = client.connect()
        except client_mod.LockedError as exc:
            flasher.locked = True
            if file is None:
                flasher._step("connect", "running", "The chip answers, and it is locked")
                flasher._say(f"Locked: {exc}")
                return "ok", None
            if not erase_locked:
                raise RuntimeError(f"Nothing was written: {exc}. It has to be erased completely first.") from exc
            flasher._step("connect", "running", "Locked: erasing the whole chip")
            flasher._say("The chip is locked: erasing it completely, the original firmware included")
            client.erase_locked()
            flasher.locked = False
            blank = True
            flasher._say("Erased, and the lock is gone")
            version = _connect_erased(flasher, client, client_mod)
            if version is None:
                return "cancelled", None
        status = client.status()
        flasher._step("connect", "running",
                      f"AX8052 {version.hex()} · status {status[0]:02x}/{status[1]:02x}")
        clock = getattr(client, "clock_khz", None)
        flasher._say(f"Connected to AX8052 through {port}; adapter response {version.hex()}"
                     + (f", clock {clock} kHz" if clock else ""))

        calibration = client.read_memory("code", p.CALIBRATION_PAGE, p.FLASH_PAGE_SIZE)
        if file is None:
            if client.read_memory("code", p.CALIBRATION_PAGE, p.FLASH_PAGE_SIZE) != calibration:
                raise RuntimeError("Two reads of the same page differ: check the wires, and keep them short")
            client.reset_pulse()
            client.run()
            flasher._step("connect", "running", f"AX8052 {version.hex()}, two reads of a page are equal")
            return "ok", None
        preflight: dict[int, bytes] = {}
        for index, page in enumerate(pages, 1):
            if flasher._cancel.is_set():
                return "cancelled", None
            preflight[page] = b"\xFF" * p.FLASH_PAGE_SIZE if blank else \
                client.read_memory("code", page, p.FLASH_PAGE_SIZE)
            flasher._step("connect", "running", f"Preflight {index}/{len(pages)} pages")

        changed_pages = [
            page for page in pages
            if preflight[page] != expected[page:page + p.FLASH_PAGE_SIZE]
        ]
        skipped = len(pages) - len(changed_pages)
        if skipped:
            flasher._say(
                f"Preflight complete · {len(changed_pages)} pages to write, {skipped} unchanged"
            )

        flasher._advance("erase")
        for index, page in enumerate(changed_pages, 1):
            if flasher._cancel.is_set():
                return "cancelled", None
            flasher._step("erase", "running", f"Page {index}/{len(changed_pages)} · 0x{page:04X}")
            if not blank:
                client.erase_page(page)
            if flasher._cancel.is_set():
                return "cancelled", None
            page_image = expected[page:page + p.FLASH_PAGE_SIZE]
            words = client.program_block(page, page_image)
            client.verify_block(page, page_image)
            flasher._say(f"Page 0x{page:04X} verified · {words} words")

        flasher._advance("program")
        actual = bytearray()
        for index, page in enumerate(pages, 1):
            if flasher._cancel.is_set():
                return "cancelled", None
            actual += client.read_memory("code", page, p.FLASH_PAGE_SIZE)
            flasher._step("program", "running", f"Readback {index}/{len(pages)} pages")
        if bytes(actual) != expected:
            offset = next((index for index, pair in enumerate(zip(actual, expected))
                           if pair[0] != pair[1]), 0)
            raise RuntimeError(f"Full verify mismatch at 0x{offset:04X}")
        if client.read_memory("code", p.CALIBRATION_PAGE, p.FLASH_PAGE_SIZE) != calibration:
            raise RuntimeError("The calibration page changed during flashing")
        flasher._step("program", "running", f"{len(expected)} bytes verified")
        flasher._say(f"Full readback verified · {len(expected)} bytes · calibration unchanged")

        flasher._advance("run")
        client.reset_pulse()
        client.run()
        status = client.status()
        if status[0] & p.STATUS_CPUHALT:
            raise RuntimeError("The target did not leave halt state")
        flasher._step("run", "running", "Target running")
        flasher._say("Target reset and running")
        return "ok", None
    except Exception as exc:  # noqa: BLE001 - the server reports every flash failure
        return "failed", str(exc) or type(exc).__name__
    finally:
        if client is not None:
            try:
                client.disconnect()
            except Exception as exc:  # noqa: BLE001 - close the transport either way
                flasher._say(f"Disconnect failed: {exc}")
        if transport is not None:
            try:
                transport.close()
            except Exception as exc:  # noqa: BLE001 - match the serial runner's cleanup
                flasher._say(f"Close failed: {exc}")

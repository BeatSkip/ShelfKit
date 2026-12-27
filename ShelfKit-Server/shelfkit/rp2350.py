"""Flash an AX8052 with the ShelfKit AXSDB client: through the RP2350 adapter, or from the
Raspberry Pi's own GPIO pins (axsdb_gpio.py).

The firmware-side client stays in ShelfKit-Firmware/tooling. This module adds the
server's progress, cancellation, and always-disconnect lifecycle around it.
"""

from __future__ import annotations

import sys
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[2] / "ShelfKit-Firmware" / "tooling"


def _load_tooling():
    if str(TOOLING) not in sys.path:
        sys.path.insert(0, str(TOOLING))
    from axsdb_tool import client as client_mod
    from axsdb_tool import image as image_mod
    from axsdb_tool import protocol as protocol_mod
    from axsdb_tool.serial_transport import SerialTransport
    return client_mod, image_mod, protocol_mod, SerialTransport


def run_flash(flasher, port: str, file: Path | None, *, loader=_load_tooling, open_transport=None,
              adapter: str = "RP2350") -> tuple[str, str | None]:
    """Run one normal-unlock, page-based flash and return ``(result, error)``.

    ``open_transport()`` makes the transport; without it that is the RP2350's serial port.
    ``port`` and ``adapter`` only name the way in, for the messages. Without a ``file`` it only
    connects, says what it found and lets the target run again: nothing is written."""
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
        version = client.connect()
        status = client.status()
        flasher._step("connect", "running",
                      f"AX8052 {version.hex()} · status {status[0]:02x}/{status[1]:02x}")
        flasher._say(f"Connected to AX8052 through {port}; adapter response {version.hex()}")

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
            preflight[page] = client.read_memory("code", page, p.FLASH_PAGE_SIZE)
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

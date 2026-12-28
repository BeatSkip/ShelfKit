"""The Flash screen's "Raspberry Pi GPIO" method: AXSDB without the RP2350 adapter.

The transport is in ShelfKit-Firmware/tooling/axsdb_tool/gpio_transport.py and the flash steps
are rp2350.run_flash. Here: offering it on a Raspberry Pi only, and keeping its pins away from
the ones Settings > Raspberry Pi GPIO gives to the hubs - except the hub that is wired to the debug
wire itself. Its RESET and BOOT are the same two wires as RESET_N and PB3, so for a flash that hub's
port and pins are let go, and taken back after it.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from . import gpio_lines

TOOLING = Path(__file__).resolve().parents[2] / "ShelfKit-Firmware" / "tooling"


def _load_tooling():
    from .rp2350 import _load_tooling as _load
    return _load()

# Cache find_compiler() for 60 s per (PATH, id(find_compiler)) so /api/poll on a Pi
# doesn't scan PATH for cc/gcc several times a second.
_COMPILER_CACHE: tuple[tuple[str, int], float, bool] | None = None
_COMPILER_TTL_S = 60.0


def _has_compiler(gt) -> bool:
    global _COMPILER_CACHE
    key = (os.environ.get("PATH", ""), id(gt.find_compiler))
    now = time.monotonic()
    if _COMPILER_CACHE is not None and _COMPILER_CACHE[0] == key and now - _COMPILER_CACHE[1] < _COMPILER_TTL_S:
        return _COMPILER_CACHE[2]
    found = gt.find_compiler() is not None
    _COMPILER_CACHE = (key, now, found)
    return found


def _transport():
    _load_tooling()                     # puts the tooling folder on sys.path
    from axsdb_tool import gpio_transport
    return gpio_transport


def check_pins(text: str) -> None:
    """Raise ValueError for a bad --axsdb-pins."""
    if text:
        gt = _transport()
        try:
            gt.GpioPins.parse(text).check()
        except gt.DebugError as exc:
            raise ValueError(str(exc)) from None


def _model(app) -> str | None:
    return getattr(getattr(app, "gpio", None), "model", None)


def _pins(app):
    return _transport().GpioPins.parse(getattr(app, "axsdb_pins", "") or "").check()


def wired_pane(app, pins=None):
    """The hub on the debug wire: the pane whose reset or boot pin is the wire's own, and whose
    other one isn't somewhere else."""
    if not _model(app):
        return None
    try:
        pins = pins or _pins(app)
    except _transport().DebugError:
        return None
    want = {"reset": pins.reset, "boot": pins.pb3}
    for pane in app.panes.values():
        have = {}
        for role, text in app.gpio.pins_of(pane).items():
            try:
                have[role] = gpio_lines.parse_pin(text)
            except gpio_lines.GpioError:
                have[role] = None
        have = {role: pin for role, pin in have.items() if pin is not None}
        # active high means there is something between the pin and the board: not the same wire
        if have and all(pin == (want[role], False) for role, pin in have.items()):
            return pane
    return None


def _clash(app, pins) -> str | None:
    used = app.gpio.claimed()
    wired = wired_pane(app, pins)
    if wired is not None:
        own = {f"{wired.spec.name} reset": pins.reset, f"{wired.spec.name} boot": pins.pb3}
        used = {gpio: who for gpio, who in used.items() if own.get(who, -1) != gpio}
    for name, gpio in pins.items():
        if gpio in used:
            return (f"GPIO{gpio} is the {used[gpio]} pin in Settings > Raspberry Pi GPIO, and also "
                    f"the debug wire's {name}. Change one of them (--axsdb-pins moves the wire).")
    return None


def info(app) -> dict | None:
    """What the page shows; None (the method is hidden) except on a Raspberry Pi."""
    if not _model(app) or not TOOLING.is_dir():
        return None
    gt = _transport()
    try:
        pins = _pins(app)
    except gt.DebugError as exc:
        return {"pins": "", "problem": str(exc), "helper": False, "pane": None}
    wired = wired_pane(app, pins)
    return {"pins": pins.describe(), "problem": _clash(app, pins),
            "helper": gt.HELPER.is_file() or _has_compiler(gt),
            "pane": wired.key if wired is not None else None}


def problem(app) -> str | None:
    """Why a GPIO flash can't start."""
    if not _model(app):
        return "Flashing from GPIO pins works on a Raspberry Pi only."
    state = info(app)
    if state is None:
        return "The AXSDB tooling folder is missing."
    return state["problem"]


def with_bootloader(file: Path) -> Path:
    """`file` (an application) and the newest bootloader next to it, as one image for a new board."""
    import tempfile

    _client, image, _p, _serial = _load_tooling()
    boots = sorted(file.parent.glob("shelfkit-ax8052-bootloader*.hex"), key=lambda f: f.stat().st_mtime)
    if not boots:
        raise ValueError(f"No shelfkit-ax8052-bootloader-*.hex in {file.parent}: a new board needs it.")
    read = lambda f: image.parse_intel_hex(f.read_text(encoding="ascii"))  # noqa: E731
    merged = image.add_bootloader(read(boots[-1]), read(file))
    out = Path(tempfile.gettempdir()) / f"{file.stem}-with-bootloader.hex"
    out.write_text(image.write_intel_hex(merged), encoding="ascii")
    return out


def _build_helper(flasher, gt) -> None:
    """The C helper makes a flash minutes instead of hours; after an update it can be too old."""
    if gt.load_helper()[0] is not None or gt.find_compiler() is None:
        return
    try:
        gt.build_helper()
        flasher._say("Built the GPIO helper")
    except (OSError, gt.DebugError) as exc:
        flasher._say(f"The GPIO helper did not build, so this will be very slow: {exc}")


def run(flasher, file: Path | None, pane=None, *, loader=_load_tooling,
        transport=None) -> tuple[str, str | None]:
    """Flash `file` (None: only check the wiring). `pane` is the hub on these wires.
    One go: a chip that still has its original firmware's lock is erased completely first."""
    app = flasher.app
    if transport is None:
        _build_helper(flasher, _transport())
    if pane is None:
        return _run(flasher, file, loader, transport)
    was_open = pane.worker.is_open
    if was_open:
        pane.worker.close()
        flasher._say(f"Closed {pane.spec.port} for the flash")
    held = gpio_lines.mapped(pane.spec.port)
    pins = app.gpio.pins_of(pane)
    gpio_lines.release(pane.spec.port)
    try:
        return _run(flasher, file, loader, transport)
    finally:
        if held is not None:
            try:
                gpio_lines.configure(pane.spec.port, pins["reset"], pins["boot"], held.chip)
            except gpio_lines.GpioError as exc:
                flasher._say(f"Could not take the hub's pins back: {exc}")
        if was_open and not pane.disabled and not pane.removed:
            if file is not None:
                app._new_device(pane.key)       # other firmware: read its banner afresh
            pane.worker.open()
            flasher._say(f"Opened {pane.spec.port} again" if pane.worker.is_open else
                         f"Could not open {pane.spec.port} again: {pane.worker.status}")
            pane.reconnect = True               # _heartbeat_loop checks that the hub answers


def _run(flasher, file, loader, transport) -> tuple[str, str | None]:
    from .rp2350 import run_flash

    app = flasher.app
    gt = _transport()

    def open_transport():
        pins = _pins(app)
        clash = _clash(app, pins)       # the settings may have changed since the start
        if clash:
            raise gt.DebugError(clash)
        return (transport or gt.GpioTransport)(pins, chip=app.gpio.chip or None)

    return run_flash(flasher, "the GPIO pins", file, loader=loader,
                     open_transport=open_transport, adapter="GPIO",
                     erase_locked=True)


def install_exit_handlers() -> None:
    """On a Pi, release the pins properly if the server is killed."""
    if gpio_lines.pi_model() and TOOLING.is_dir():
        _transport().install_exit_handlers()

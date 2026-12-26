"""The Flash screen's "Raspberry Pi GPIO" method: AXSDB without the RP2350 adapter.

The transport is in ShelfKit-Firmware/tooling/axsdb_tool/gpio_transport.py and the flash steps
are rp2350.run_flash. Here: offering it on a Raspberry Pi only, and keeping its pins away from
the ones Settings > Raspberry Pi GPIO gives to the hubs.
"""

from __future__ import annotations

from pathlib import Path

from . import gpio_lines
from .rp2350 import TOOLING, _load_tooling, run_flash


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


def _clash(app, pins) -> str | None:
    used = app.gpio.claimed()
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
        return {"pins": "", "problem": str(exc), "helper": False}
    return {"pins": pins.describe(), "problem": _clash(app, pins), "helper": gt.HELPER.is_file()}


def problem(app) -> str | None:
    """Why a GPIO flash can't start."""
    if not _model(app):
        return "Flashing from GPIO pins works on a Raspberry Pi only."
    state = info(app)
    if state is None:
        return "The AXSDB tooling folder is missing."
    return state["problem"]


def run(flasher, file: Path, *, loader=_load_tooling, transport=None) -> tuple[str, str | None]:
    app = flasher.app
    gt = _transport()

    def open_transport():
        pins = _pins(app)
        clash = _clash(app, pins)       # the settings may have changed since the start
        if clash:
            raise gt.DebugError(clash)
        return (transport or gt.GpioTransport)(pins, chip=app.gpio.chip or None)

    return run_flash(flasher, "the GPIO pins", file, loader=loader,
                     open_transport=open_transport, adapter="GPIO")


def install_exit_handlers() -> None:
    """On a Pi, release the pins properly if the server is killed."""
    if gpio_lines.pi_model() and TOOLING.is_dir():
        _transport().install_exit_handlers()

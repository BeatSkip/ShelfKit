"""Reset and BOOT on GPIO pins instead of the serial adapter's RTS and DTR (Linux).

On a Raspberry Pi the hub can hang off the Pi's own UART or off a USB adapter that has
only TX/RX wired. Its RESET and BOOT (PB3) lines then go to two GPIO pins, and every
place that would have driven RTS (reset) or DTR (boot) drives that pin instead:
`serial_link._set_line()` asks `pin_for()` first, so the server's panes, the reset
button, the boot-state learning and the server's serial flasher all follow.

A mapping belongs to one serial port:

    configure("/dev/ttyAMA0", reset="17", boot="27")      # BCM numbers
    configure("/dev/ttyUSB0", reset="17:high")            # active-high reset

The levels copy a USB-serial adapter, so a board wired either way behaves the same:
asserted = the pin is LOW, released = HIGH. Add ":high" to a pin for the opposite.
Pin numbers are the chip's line offsets, which on every Raspberry Pi are the BCM GPIO
numbers (GPIO17 = 17, header pin 11), Pi 5 included.

Needs libgpiod's Python binding: `sudo apt install python3-libgpiod` (API v1) or
`pip install gpiod` (API v2); both work. The user needs access to /dev/gpiochip*
(the `gpio` group on Raspberry Pi OS), not root.

When the process ends the kernel gives the lines back and they float; a released reset
must then be held high by the board or a 10k pull-up, or the hub sits in reset.
"""

from __future__ import annotations

import glob
import os
import threading

_RPI_LABELS = ("pinctrl-rp1", "pinctrl-bcm2712", "pinctrl-bcm2711", "pinctrl-bcm2835")


class GpioError(RuntimeError):
    pass


def pi_model() -> str | None:
    """'Raspberry Pi 4 Model B Rev 1.4' on a Raspberry Pi, else None."""
    for path in ("/proc/device-tree/model", "/sys/firmware/devicetree/base/model"):
        try:
            with open(path, "rb") as fh:
                model = fh.read().decode("ascii", "replace").strip("\x00 \n")
        except OSError:
            continue
        return model if "Raspberry Pi" in model else None
    return None


def parse_pin(text: str | int | None) -> tuple[int, bool] | None:
    """'17' -> (17, False); '17:high' -> (17, True) = active high. None/'' -> None."""
    if text is None or str(text).strip() == "":
        return None
    num, _, mode = str(text).strip().partition(":")
    try:
        pin = int(num)
    except ValueError:
        raise GpioError(f"not a GPIO number: {text!r}") from None
    if pin < 0 or mode.lower() not in ("", "low", "high"):
        raise GpioError(f"bad GPIO pin {text!r}: use N, N:low or N:high")
    return pin, mode.lower() == "high"


_CHIPINFO_IOCTL = 0x8044B401        # GPIO_GET_CHIPINFO_IOCTL: struct { char name[32], label[32]; u32 lines; }
_COMPATIBLE = {"raspberrypi,rp1-gpio": "pinctrl-rp1", "brcm,bcm2711-gpio": "pinctrl-bcm2711",
               "brcm,bcm2835-gpio": "pinctrl-bcm2835"}


def _ask_label(path: str) -> str:
    """The label the kernel gives a chip, as gpiodetect prints it."""
    import fcntl
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        reply = fcntl.ioctl(fd, _CHIPINFO_IOCTL, bytes(68))
    finally:
        os.close(fd)
    return reply[32:64].split(b"\0")[0].decode("ascii", "replace")


def _chip_label(path: str) -> str:
    """A chip's label. /sys has no file for it under the chip's own number, so the chip is asked;
    without the right to open it, the device tree says which chip it is."""
    try:
        label = _ask_label(path)
        if label:
            return label
    except (OSError, ImportError):
        pass
    for node in ("of_node", "device/of_node"):
        try:
            with open(f"/sys/bus/gpio/devices/{os.path.basename(path)}/{node}/compatible", "rb") as fh:
                names = fh.read().decode("ascii", "replace").split("\0")
        except OSError:
            continue
        return next((label for name, label in _COMPATIBLE.items() if name in names), "")
    return ""


def find_chip(name: str | None = None) -> str:
    """/dev/gpiochipN: the one named, else the Pi's header chip, else gpiochip0."""
    if name:
        return name if name.startswith("/") else f"/dev/{name}"
    chips = sorted(glob.glob("/dev/gpiochip*"), key=lambda p: int(p[13:] or 0))
    if not chips:
        raise GpioError("no /dev/gpiochip* here: GPIO lines need Linux with a GPIO chip")
    labels = {c: _chip_label(c) for c in chips}
    for want in _RPI_LABELS:
        for chip, label in labels.items():
            if label == want:
                return chip
    return chips[0]


def header_chip() -> str | None:
    """/dev/gpiochipN of the Raspberry Pi's header, or None when no chip has a Pi's label."""
    for chip in sorted(glob.glob("/dev/gpiochip*")):
        if _chip_label(chip) in _RPI_LABELS:
            return chip
    return None


def _binding():
    try:
        import gpiod
    except ImportError:
        raise GpioError("GPIO lines need libgpiod's Python binding: "
                        "sudo apt install python3-libgpiod  (or pip install gpiod)") from None
    return gpiod


class IoLine:
    """One line that can change direction, through gpiod v2 or v1 (the AX8052 debug wire,
    axsdb_tool/gpio_transport.py). It starts as an input without a pull."""

    def __init__(self, chip: str, pin: int, consumer: str) -> None:
        gpiod = self._gpiod = _binding()
        self.chip, self.pin, self._consumer = chip, pin, consumer
        self._v2 = hasattr(gpiod, "request_lines")
        self._req = self._line = None
        try:
            if self._v2:
                self._req = gpiod.request_lines(chip, consumer=consumer,
                                                config={pin: self._settings("off", None)})
            else:
                self._line = gpiod.Chip(chip).get_line(pin)
                self._request_v1(None, "off")
        except PermissionError:
            raise GpioError(f"no access to {chip}: add the user to the 'gpio' group "
                            f"(sudo usermod -aG gpio $USER) and log in again") from None
        except OSError as exc:
            raise GpioError(f"GPIO{pin} on {chip}: {exc}") from None

    def _settings(self, bias: str, level):
        from gpiod.line import Bias, Direction, Value
        bias = {"off": Bias.DISABLED, "up": Bias.PULL_UP, "down": Bias.PULL_DOWN}[bias]
        if level is None:
            return self._gpiod.LineSettings(direction=Direction.INPUT, bias=bias)
        return self._gpiod.LineSettings(direction=Direction.OUTPUT, bias=bias,
                                        output_value=Value.ACTIVE if level else Value.INACTIVE)

    def _request_v1(self, level, bias: str) -> None:
        gpiod = self._gpiod
        flag = {"off": "DISABLE", "up": "PULL_UP", "down": "PULL_DOWN"}[bias]
        kw = {"consumer": self._consumer, "flags": getattr(gpiod, f"LINE_REQ_FLAG_BIAS_{flag}", 0)}
        if level is None:
            self._line.request(type=gpiod.LINE_REQ_DIR_IN, **kw)
        else:
            self._line.request(type=gpiod.LINE_REQ_DIR_OUT, default_val=int(level), **kw)

    def _configure(self, level, bias: str) -> None:
        if self._v2:
            self._req.reconfigure_lines({self.pin: self._settings(bias, level)})
        else:
            self._line.release()
            self._request_v1(level, bias)

    def output(self, level: int) -> None:
        self._configure(int(level), "off")

    def input(self, bias: str = "off") -> None:
        self._configure(None, bias)

    def set(self, level: int) -> None:
        if self._v2:
            from gpiod.line import Value
            self._req.set_value(self.pin, Value.ACTIVE if level else Value.INACTIVE)
        else:
            self._line.set_value(int(level))

    def get(self) -> int:
        if self._v2:
            from gpiod.line import Value
            return int(self._req.get_value(self.pin) == Value.ACTIVE)
        return int(self._line.get_value())

    def close(self) -> None:
        try:
            (self._req if self._v2 else self._line).release()
        except (OSError, AttributeError, ValueError):
            pass


class _Line:
    """One output line held for the life of the process, through gpiod v2 or v1."""

    def __init__(self, chip: str, pin: int, active_high: bool, consumer: str) -> None:
        gpiod = _binding()
        self.chip, self.pin, self.active_high = chip, pin, active_high
        released = 0 if active_high else 1          # the level that does nothing
        try:
            if hasattr(gpiod, "request_lines"):     # libgpiod v2
                from gpiod.line import Direction, Value
                self._v = (Value.INACTIVE, Value.ACTIVE)
                self._req = gpiod.request_lines(
                    chip, consumer=consumer,
                    config={pin: gpiod.LineSettings(direction=Direction.OUTPUT,
                                                    output_value=self._v[released])})
                self._set = lambda level: self._req.set_value(pin, self._v[level])
                self._close = self._req.release
            else:                                   # libgpiod v1 (Debian's python3-libgpiod)
                line = gpiod.Chip(chip).get_line(pin)
                line.request(consumer=consumer, type=gpiod.LINE_REQ_DIR_OUT,
                             default_val=released)
                self._req = line
                self._set = line.set_value
                self._close = line.release
        except PermissionError:
            raise GpioError(f"no access to {chip}: add the user to the 'gpio' group "
                            f"(sudo usermod -aG gpio $USER) and log in again") from None
        except OSError as exc:
            raise GpioError(f"GPIO{pin} on {chip}: {exc}") from None

    def drive(self, asserted: bool) -> None:
        level = int(asserted) if self.active_high else int(not asserted)
        self._set(level)

    def close(self) -> None:
        """Give the line back to the kernel (it floats from then on)."""
        try:
            self._close()
        except (OSError, AttributeError, ValueError):
            pass


class PortPins:
    """The reset and boot lines that stand in for one port's RTS and DTR."""

    def __init__(self, port: str, reset=None, boot=None, chip: str | None = None) -> None:
        self.port = port
        self.chip = find_chip(chip)
        self.lines: dict[str, _Line] = {}
        consumer = f"shelfkit {os.path.basename(port)}"
        try:
            for serial_line, spec in (("rts", reset), ("dtr", boot)):
                parsed = parse_pin(spec)
                if parsed is not None:
                    self.lines[serial_line] = _Line(
                        self.chip, parsed[0], parsed[1],
                        f"{consumer} {'reset' if serial_line == 'rts' else 'boot'}")
        except GpioError:
            self.close()                # don't keep half a mapping
            raise

    def close(self) -> None:
        for line in self.lines.values():
            line.close()
        self.lines = {}

    def describe(self) -> str:
        parts = [f"{'reset' if k == 'rts' else 'boot'}=GPIO{v.pin}{':high' if v.active_high else ''}"
                 for k, v in self.lines.items()]
        return f"{', '.join(parts)} on {self.chip}"


_lock = threading.Lock()
_ports: dict[str, PortPins] = {}


def _key(port: str) -> str:
    return os.path.realpath(port) if port and port.startswith("/") else (port or "")


def configure(port: str, reset=None, boot=None, chip: str | None = None) -> PortPins:
    """Claim the pins for `port` now, so a wiring or permission problem shows at start."""
    release(port)                       # a port's old pins are free before new ones are claimed
    pins = PortPins(port, reset, boot, chip)
    with _lock:
        _ports[_key(port)] = pins
    return pins


def release(port: str | None) -> None:
    """Forget `port`'s pins and give them back to the kernel."""
    with _lock:
        pins = _ports.pop(_key(port), None) if port else None
    if pins is not None:
        pins.close()


def pin_for(port: str | None, serial_line: str):
    """The GPIO line standing in for `serial_line` ('dtr'/'rts') on `port`, or None."""
    if not _ports or not port:
        return None
    pins = _ports.get(_key(port))
    return pins.lines.get(serial_line) if pins else None


def mapped(port: str | None) -> PortPins | None:
    return _ports.get(_key(port)) if port and _ports else None


# ── command line ──────────────────────────────────────────────────────────
def add_arguments(ap, panes: bool = False) -> None:
    """--gpio-reset, --gpio-boot and --gpio-chip on an argparse parser."""
    where = "[PANE:]PIN[:high]" if panes else "PIN[:high]"
    extra = (" Repeatable; PANE is the pane's name (default: the hub pane)." if panes else "")
    group = ap.add_argument_group(
        "GPIO reset/boot (Linux, e.g. Raspberry Pi)",
        "Drive the board's RESET and BOOT from GPIO pins instead of the serial adapter's "
        "RTS and DTR. PIN is the BCM GPIO number; asserted = low, add :high for the "
        "opposite. Needs python3-libgpiod and the 'gpio' group.")
    kw = {"action": "append"} if panes else {}
    group.add_argument("--gpio-reset", metavar=where, help="GPIO for RESET (instead of RTS)." + extra, **kw)
    group.add_argument("--gpio-boot", metavar=where, help="GPIO for BOOT (instead of DTR)." + extra, **kw)
    group.add_argument("--gpio-chip", metavar="CHIP",
                       help="gpiochip to use (default: the Raspberry Pi header chip, else gpiochip0)")


def _split(value: str) -> tuple[str | None, str]:
    head, sep, rest = value.partition(":")
    if sep and head and not head.strip().isdigit():
        return head.strip(), rest
    return None, value


def apply_arguments(args, ports: dict[str, str | None] | str | None) -> list[PortPins]:
    """Claim the pins the options name. `ports` is {pane name: port} (the first entry is
    the default pane) or one port. Raises GpioError with a message for the user."""
    single = not isinstance(ports, dict)
    wanted: dict[str | None, dict] = {}
    for role in ("reset", "boot"):
        values = getattr(args, f"gpio_{role}", None) or []
        for value in ([values] if isinstance(values, str) else values):
            name, pin = (None, value) if single else _split(value)
            parse_pin(pin)                            # complain early about a typo
            wanted.setdefault(name, {})[role] = pin
    if not wanted:
        return []
    claimed = []
    for name, roles in wanted.items():
        if single:
            port = ports
        else:
            if name is None:
                name = "hub" if "hub" in ports else next(iter(ports), None)
            if name not in ports:
                raise GpioError(f"no pane named {name!r} for the GPIO pins "
                                f"(panes: {', '.join(ports) or 'none'})")
            port = ports[name]
        if not port:
            raise GpioError(f"GPIO pins need the port on the command line"
                            + (f", e.g. {name}=/dev/ttyUSB0" if name else ""))
        claimed.append(configure(port, roles.get("reset"), roles.get("boot"),
                                 getattr(args, "gpio_chip", None)))
    return claimed

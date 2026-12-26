"""Command-line interface for the ShelfKit AX8052 debug adapter."""

from __future__ import annotations

import argparse
import signal
from pathlib import Path

from . import protocol as p
from .client import AxdbgClient, DebugError
from .image import ImageError, flash_image, parse_intel_hex, verify_image
from .serial_transport import SerialTransport


def int_auto(value: str) -> int:
    return int(value, 0)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="axsdb")
    parser.add_argument("--port", help="RP2350 adapter's USB-CDC serial port")
    gpio = parser.add_argument_group(
        "Raspberry Pi GPIO (instead of --port)",
        "Drive the target from the Pi's own header. PINs are BCM numbers.")
    gpio.add_argument("--gpio", action="store_true", help="use the header pins, without an adapter")
    defaults = {"clk": 19, "data": 26, "dbg-en": 13, "reset": 5, "pull": 16, "pb3": 6}
    for name, default in defaults.items():
        extra = ", or 'none' when not wired" if name == "reset" else ""
        gpio.add_argument(f"--pin-{name}", metavar="PIN", help=f"default {default}{extra}")
    gpio.add_argument("--gpio-chip", metavar="CHIP",
                      help="gpiochip to use (default: the Raspberry Pi header chip)")
    gpio.add_argument("--gpio-khz", type=float, default=0, metavar="KHZ",
                      help="upper limit for DBG_CLK (default: as fast as the kernel goes)")
    parser.add_argument("--key", default="ff" * 8, help="16 hex digits for the 64-bit unlock key")
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--allow-calibration", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    for name in ("info", "halt", "run", "step", "reset"):
        commands.add_parser(name)
    commands.add_parser("build-gpio", help="compile the fast GPIO helper (on the Pi)")

    pc = commands.add_parser("pc")
    pc.add_argument("address", nargs="?", type=int_auto)

    for name in ("read", "dump"):
        command = commands.add_parser(name)
        command.add_argument("--space", choices=("sfr", "xram", "iram", "code"), required=True)
        command.add_argument("--addr", type=int_auto, required=True)
        command.add_argument("--len", type=int_auto, required=True)
        if name == "dump":
            command.add_argument("--out", type=Path, required=True)

    write = commands.add_parser("write")
    write.add_argument("--space", choices=("sfr", "xram", "iram", "code"), required=True)
    write.add_argument("--addr", type=int_auto, required=True)
    write.add_argument("--data", required=True, help="hex bytes")

    erase = commands.add_parser("erase-page")
    erase.add_argument("--addr", type=int_auto, required=True)

    for name in ("flash", "verify"):
        command = commands.add_parser(name)
        command.add_argument("--full", action="store_true",
                             help="fill every application gap through 0xFBFF with 0xFF")
        command.add_argument("image", type=Path)

    return parser


def open_gpio(args: argparse.Namespace):
    """The GPIO transport for --gpio, saying on stderr when it has to use the slow path."""
    from .gpio_transport import GpioPins, GpioTransport

    pins = GpioPins.parse(clk=args.pin_clk, data=args.pin_data, dbg_en=args.pin_dbg_en,
                          reset=args.pin_reset, pull=args.pin_pull, pb3=args.pin_pb3)
    return GpioTransport(pins, chip=args.gpio_chip, khz=args.gpio_khz)


def _raise_interrupt(_signum, _frame):
    raise KeyboardInterrupt


def _catch_signals(handler) -> dict:
    """SIGINT, SIGTERM and SIGHUP (a dropped SSH session) go to *handler*. -> what was there."""
    before = {}
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        number = getattr(signal, name, None)
        if number is None:
            continue
        try:
            before[number] = signal.signal(number, handler)
        except ValueError:          # not the main thread
            break
    return before


def _read(client: AxdbgClient, args: argparse.Namespace) -> bytes:
    return client.read_memory(args.space, args.addr, args.len)


def main(
    argv: list[str] | None = None,
    *,
    transport_factory=SerialTransport,
    gpio_factory=open_gpio,
    client_factory=AxdbgClient,
    stdout=print,
    stderr=print,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "build-gpio":
        try:
            from .gpio_transport import build_helper

            stdout(f"built {build_helper()}")
        except (DebugError, OSError) as exc:
            stderr(f"error: {exc}")
            return 1
        return 0
    if args.gpio == bool(args.port):
        parser.error("give one of --port (the RP2350 adapter) or --gpio (the Pi's header)")
    try:
        key = bytes.fromhex(args.key)
        if len(key) != 8:
            raise ValueError
    except ValueError:
        stderr("error: key must be exactly 8 bytes (16 hex digits)")
        return 1

    transport = None
    client = None
    result = 0
    signals = _catch_signals(_raise_interrupt) if args.gpio else {}
    try:
        if args.gpio:
            transport = gpio_factory(args)
            if getattr(transport, "note", None):
                stderr(f"note: {transport.note}")
        else:
            transport = transport_factory(args.port, timeout=args.timeout)
        client = client_factory(transport, timeout=args.timeout)
        version = client.connect(key)

        if args.command == "info":
            status = client.status()
            pc = client.read_pc()
            stdout(f"version={version.hex()} status={status[0]:02x}/{status[1]:02x} pc={pc:04x}")
        elif args.command in ("halt", "run", "step"):
            getattr(client, args.command)()
            stdout("ok")
        elif args.command == "reset":
            client.reset_pulse()
            stdout("ok")
        elif args.command == "pc":
            if args.address is None:
                stdout(f"pc={client.read_pc():04x}")
            else:
                client.write_pc(args.address)
                stdout(f"pc={args.address:04x}")
        elif args.command == "read":
            data = _read(client, args)
            for offset in range(0, len(data), 16):
                chunk = data[offset:offset + 16]
                stdout(f"{args.addr + offset:04x}: {chunk.hex()}")
            stdout(f"{len(data)} bytes read")
        elif args.command == "write":
            try:
                data = bytes.fromhex(args.data)
            except ValueError as exc:
                raise DebugError("write data must be hex bytes") from exc
            client.write_memory(args.space, args.addr, data)
            stdout(f"{len(data)} bytes written")
        elif args.command == "dump":
            data = _read(client, args)
            args.out.write_bytes(data)
            stdout(f"{len(data)} bytes written to {args.out}")
        elif args.command == "erase-page":
            options = {"allow_calibration": True} if args.allow_calibration else {}
            client.erase_page(args.addr, **options)
            stdout("page erased")
        elif args.command in ("flash", "verify"):
            image = parse_intel_hex(args.image.read_text(encoding="ascii"))
            if args.full:
                if any(address >= p.CALIBRATION_PAGE for address in image):
                    raise ImageError("--full accepts application data below 0xFC00 only; "
                                     "the calibration page is protected")
                image = {address: image.get(address, 0xFF)
                         for address in range(p.CALIBRATION_PAGE)}
            if args.command == "flash":
                pages, words = flash_image(
                    client, image, allow_calibration=args.allow_calibration
                )
                stdout(f"flashed {pages} pages, {words} words")
            else:
                verify_image(client, image, allow_calibration=args.allow_calibration)
                stdout("verify ok")
    except (DebugError, ImageError, OSError, ValueError) as exc:
        stderr(f"error: {exc}")
        result = 1
    except KeyboardInterrupt:
        if not args.gpio:
            raise
        stderr("interrupted: the target may be half-programmed")
        result = 130
    finally:
        if signals:                 # a second Ctrl+C must not stop the pins being released
            _catch_signals(signal.SIG_IGN)
        if client is not None:
            try:
                client.disconnect()
            except Exception as exc:
                stderr(f"error: disconnect failed: {exc}")
                result = 1
        if transport is not None:
            try:
                transport.close()
            except Exception as exc:
                stderr(f"error: close failed: {exc}")
                result = 1
        for number, handler in signals.items():
            signal.signal(number, handler)
    return result

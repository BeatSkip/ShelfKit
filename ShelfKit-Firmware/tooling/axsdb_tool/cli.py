"""Command-line interface for the ShelfKit AX8052 debug adapter."""

from __future__ import annotations

import argparse
from pathlib import Path

from . import protocol as p
from .client import AxdbgClient, DebugError
from .image import ImageError, flash_image, parse_intel_hex, verify_image
from .serial_transport import SerialTransport


def int_auto(value: str) -> int:
    return int(value, 0)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="axsdb")
    parser.add_argument("--port", required=True, help="adapter USB-CDC serial port")
    parser.add_argument("--key", default="ff" * 8, help="16 hex digits for the 64-bit unlock key")
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--allow-calibration", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    for name in ("info", "halt", "run", "step", "reset"):
        commands.add_parser(name)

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


def _read(client: AxdbgClient, args: argparse.Namespace) -> bytes:
    return client.read_memory(args.space, args.addr, args.len)


def main(
    argv: list[str] | None = None,
    *,
    transport_factory=SerialTransport,
    client_factory=AxdbgClient,
    stdout=print,
    stderr=print,
) -> int:
    args = build_parser().parse_args(argv)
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
    try:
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
    finally:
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
    return result

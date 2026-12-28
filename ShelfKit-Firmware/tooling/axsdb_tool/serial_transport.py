"""USB-CDC line and binary v2 transport for the RP2350 AX8052 debug adapter."""

from __future__ import annotations

import zlib
from collections.abc import Callable, Iterable

from . import protocol as p
from .client import DebugError
from .protocol import unpack_lsb_bits


class SerialTransport:
    """Translate target operations into the adapter's USB-CDC protocol.

    Protocol v1 uses ASCII lines: ``S <hex>``, ``R <clocks>``, ``I <clocks>``,
    ``H <clocks>``, ``P <mask>``, ``D``, and ``V``, with ``OK [hex]`` or
    ``ERR <text>`` replies.

    Protocol v2 (``version()[0] >= 2``) adds binary-framed high-speed commands
    (``[0x02][op][len_lo][len_hi][payload]``) that run batched debug exchanges,
    bulk memory reads/writes, and local NVBUSY-polled flash operations directly
    on the RP2350's unified PIO transceiver.
    """

    def __init__(
        self,
        port: str,
        *,
        baudrate: int = 115200,
        timeout: float = 5.0,
        serial_factory=None,
    ) -> None:
        if serial_factory is None:
            try:
                import serial
            except ImportError as exc:
                raise DebugError(
                    "pyserial is required; install it with 'python -m pip install pyserial'"
                ) from exc
            serial_factory = serial.Serial
        self._serial = serial_factory(port=port, baudrate=baudrate, timeout=timeout)
        self._protocol_version: int | None = None

    def _command(self, command: str) -> str:
        if self._serial is None:
            raise DebugError("serial port is closed")
        self._serial.write(command.encode("ascii") + b"\n")
        raw = self._serial.readline()
        if not raw:
            raise DebugError(f"serial timeout waiting for response to {command!r}")
        try:
            response = raw.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise DebugError("non-ASCII response from adapter") from exc
        if response == "OK":
            return ""
        if response.startswith("OK "):
            return response[3:].strip()
        if response == "ERR":
            raise DebugError("adapter error")
        if response.startswith("ERR "):
            raise DebugError(response[4:].strip() or "adapter error")
        raise DebugError(f"invalid adapter response: {response!r}")

    def _read_exact(self, length: int) -> bytes:
        if self._serial is None:
            raise DebugError("serial port is closed")
        if not length:
            return b""
        buf = bytearray()
        while len(buf) < length:
            chunk = self._serial.read(length - len(buf))
            if not chunk:
                raise DebugError(
                    f"serial timeout reading binary response ({len(buf)}/{length} bytes)"
                )
            buf.extend(chunk)
        return bytes(buf)

    def _bin_command(self, op: int, payload: bytes = b"") -> bytes:
        if self._serial is None:
            raise DebugError("serial port is closed")
        payload = bytes(payload)
        if len(payload) > p.BIN_MAX_PAYLOAD:
            raise ValueError(f"binary payload {len(payload)} exceeds {p.BIN_MAX_PAYLOAD}")
        packet = bytes((p.BIN_MAGIC, op, len(payload) & 0xFF, len(payload) >> 8)) + payload
        self._serial.write(packet)
        header = self._read_exact(4)
        if header[0] != p.BIN_MAGIC:
            raise DebugError(f"invalid binary response magic: 0x{header[0]:02x}")
        status = header[1]
        resp_len = header[2] | (header[3] << 8)
        body = self._read_exact(resp_len)
        if status == p.BIN_OK:
            return body
        if status == p.BIN_ERR:
            message = body.decode("utf-8", "replace").strip() or "adapter error"
            raise DebugError(message)
        raise DebugError(f"invalid binary response status: 0x{status:02x}")

    @staticmethod
    def _payload_bytes(payload: str) -> bytes:
        try:
            return bytes.fromhex(payload)
        except ValueError as exc:
            raise DebugError(f"invalid hex payload from adapter: {payload!r}") from exc

    def probe_fast(self) -> bool:
        """Return True if the attached adapter supports protocol v2 binary ops."""
        if self._protocol_version is None:
            ver = self.version()
            self._protocol_version = ver[0] if ver else 0
        return self._protocol_version >= 2

    def set_divider(self, divider: int) -> bool:
        """Clock of the binary commands: 15 MHz / divider. False: this adapter can't change it."""
        try:
            self._command(f"F {divider}")
        except DebugError:              # firmware before 1.2.0-90
            return False
        return True

    # ── Protocol v1 wire primitives ───────────────────────────────────────

    def send(self, data: bytes) -> None:
        data = bytes(data)
        if not data:
            raise ValueError("send requires at least one byte")
        self._command(f"S {data.hex()}")

    def read(self, clocks: int) -> list[int]:
        if not isinstance(clocks, int) or clocks <= 0 or clocks % 32:
            raise ValueError("read clocks must be a positive multiple of 32")
        payload = self._command(f"R {clocks}")
        packed = self._payload_bytes(payload)
        expected_bytes = clocks // 8
        if len(packed) != expected_bytes:
            raise DebugError(
                f"read returned {len(packed)} bytes, expected {expected_bytes}"
            )
        return unpack_lsb_bits(packed, clocks)

    def idle(self, clocks: int, *, drive_high: bool = False) -> None:
        if not isinstance(clocks, int) or clocks <= 0:
            raise ValueError("idle clocks must be positive")
        self._command(f"{'H' if drive_high else 'I'} {clocks}")

    def set_pins(self, mask: int) -> None:
        if not isinstance(mask, int) or not 0 <= mask <= 0xFF:
            raise ValueError("pin mask must be an 8-bit integer")
        self._command(f"P {mask:02x}")

    def disconnect(self) -> None:
        self._command("D")

    def version(self) -> bytes:
        ver = self._payload_bytes(self._command("V"))
        if ver:
            self._protocol_version = ver[0]
        return ver

    # ── Protocol v2 high-speed binary operations ──────────────────────────

    def exchange(
        self, command: bytes, *, expected_replies: int = 0xFF, timeout_clocks: int = 128
    ) -> bytes:
        command = bytes(command)
        if not 1 <= len(command) <= 32:
            raise ValueError("exchange command length must be 1..32 bytes")
        if expected_replies != 0xFF and not 0 <= expected_replies <= 16:
            raise ValueError("expected_replies must be 0..16 or 0xFF")
        header = bytes((expected_replies, timeout_clocks & 0xFF, (timeout_clocks >> 8) & 0xFF))
        return self._bin_command(p.BIN_OP_EXCHANGE, header + command)

    def batch(self, ops: Iterable[tuple[bytes, int, bool, bool]]) -> bytes:
        encoded = p.encode_batch(ops)
        return self._bin_command(p.BIN_OP_BATCH, encoded)

    def read_code(self, address: int, length: int) -> bytes:
        out = bytearray()
        offset = 0
        while offset < length:
            chunk = min(p.BIN_MAX_PAYLOAD, length - offset)
            cur = address + offset
            payload = bytes((cur & 0xFF, cur >> 8, chunk & 0xFF, chunk >> 8))
            data = self._bin_command(p.BIN_OP_READ_CODE, payload)
            if len(data) != chunk:
                raise DebugError(f"read_code returned {len(data)} bytes, expected {chunk}")
            out.extend(data)
            offset += chunk
        return bytes(out)

    def read_xram(self, address: int, length: int) -> bytes:
        out = bytearray()
        offset = 0
        while offset < length:
            chunk = min(p.BIN_MAX_PAYLOAD, length - offset)
            cur = address + offset
            payload = bytes((cur & 0xFF, cur >> 8, chunk & 0xFF, chunk >> 8))
            data = self._bin_command(p.BIN_OP_READ_XRAM, payload)
            if len(data) != chunk:
                raise DebugError(f"read_xram returned {len(data)} bytes, expected {chunk}")
            out.extend(data)
            offset += chunk
        return bytes(out)

    def write_xram(self, address: int, data: bytes) -> None:
        data = bytes(data)
        max_chunk = p.BIN_MAX_PAYLOAD - 2
        offset = 0
        while offset < len(data):
            chunk = data[offset:offset + max_chunk]
            cur = address + offset
            self._bin_command(p.BIN_OP_WRITE_XRAM, bytes((cur & 0xFF, cur >> 8)) + chunk)
            offset += len(chunk)

    def read_iram(self, address: int, length: int) -> bytes:
        payload = bytes((address & 0xFF, length & 0xFF, length >> 8))
        data = self._bin_command(p.BIN_OP_READ_IRAM, payload)
        if len(data) != length:
            raise DebugError(f"read_iram returned {len(data)} bytes, expected {length}")
        return data

    def write_iram(self, address: int, data: bytes) -> None:
        self._bin_command(p.BIN_OP_WRITE_IRAM, bytes((address & 0xFF,)) + bytes(data))

    def read_sfr_block(self, address: int, length: int) -> bytes:
        data = self._bin_command(p.BIN_OP_READ_SFR, bytes((address & 0xFF, length & 0xFF)))
        if len(data) != length:
            raise DebugError(f"read_sfr returned {len(data)} bytes, expected {length}")
        return data

    def write_sfr_block(self, address: int, data: bytes) -> None:
        self._bin_command(p.BIN_OP_WRITE_SFR, bytes((address & 0xFF,)) + bytes(data))

    def flash_erase_page(self, address: int) -> None:
        self._bin_command(p.BIN_OP_FLASH_ERASE_PAGE, bytes((address & 0xFF, address >> 8)))

    def flash_program(self, address: int, data: bytes) -> int:
        data = bytes(data)
        max_chunk = (p.BIN_MAX_PAYLOAD - 2) & ~1
        written = 0
        offset = 0
        while offset < len(data):
            chunk = data[offset:offset + max_chunk]
            if chunk != b"\xFF" * len(chunk):
                cur = address + offset
                reply = self._bin_command(
                    p.BIN_OP_FLASH_PROGRAM, bytes((cur & 0xFF, cur >> 8)) + chunk
                )
                if len(reply) != 2:
                    raise DebugError(f"flash_program returned {len(reply)} bytes, expected 2")
                written += reply[0] | (reply[1] << 8)
            offset += len(chunk)
        return written

    # ── Bulk mode: the adapter flashes board after board by itself ────────

    def bulk_load(self, image: bytes) -> int:
        """Put a complete image in the adapter's RAM and return its CRC-32."""
        crc = zlib.crc32(image)
        try:
            for offset in range(0, len(image), p.FLASH_PAGE_SIZE):
                self._bin_command(p.BIN_OP_BULK_DATA, offset.to_bytes(2, "little")
                                  + image[offset:offset + p.FLASH_PAGE_SIZE])
            self._bin_command(p.BIN_OP_BULK_COMMIT, crc.to_bytes(4, "little"))
        except DebugError as exc:
            if "unknown binary command" in str(exc):
                raise DebugError("this adapter has no bulk mode yet: update the adapter "
                                 "firmware (telescopes/axsdb)") from exc
            raise
        return crc

    def bulk_start(self, on_line: Callable[[str], None] = lambda line: None, debug: bool = False) -> None:
        """debug: also a "BULK dbg" line for every attempt to connect (firmware 1.3.0-100 and newer)."""
        self._bulk_command(b"B 2\n" if debug else b"B 1\n", on_line)

    def bulk_line(self) -> str:
        """The next status line, or '' when the adapter was quiet for the read timeout."""
        if self._serial is None:
            raise DebugError("serial port is closed")
        return self._serial.readline().decode("ascii", "replace").strip()

    def bulk_stop(self, on_line: Callable[[str], None] = lambda line: None) -> None:
        """Stop after the board in progress."""
        self._bulk_command(b"B 0\n", on_line)

    def _bulk_command(self, command: bytes, on_line: Callable[[str], None]) -> None:
        """Status lines can arrive before the OK; they go to *on_line*."""
        if self._serial is None:
            raise DebugError("serial port is closed")
        self._serial.write(command)
        while True:
            line = self.bulk_line()
            if line == "OK":
                return
            if not line.startswith("BULK "):
                raise DebugError(line.removeprefix("ERR ")
                                 or f"the adapter did not confirm {command.decode().strip()!r}")
            on_line(line)

    def close(self) -> None:
        serial, self._serial = self._serial, None
        if serial is not None:
            serial.close()

    def __enter__(self) -> "SerialTransport":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

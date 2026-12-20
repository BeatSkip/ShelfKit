"""USB-CDC line transport for the RP2350 AX8052 debug adapter."""

from __future__ import annotations

from .client import DebugError
from .protocol import unpack_lsb_bits


class SerialTransport:
    """Translate target operations into the adapter's line protocol.

    Commands are ASCII lines: ``S <hex>``, ``R <clocks>``, ``I <clocks>``,
    ``H <clocks>``, ``P <mask>``, ``D``, and ``V``.  Replies are ``OK [hex]``
    or ``ERR <text>``.  The Python client owns all target opcodes and flash
    algorithms; the firmware only moves bits and controls pins.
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

    def _command(self, command: str) -> str:
        if self._serial is None:
            raise DebugError("serial port is closed")
        self._serial.write(command.encode("ascii") + b"\n")
        self._serial.flush()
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

    @staticmethod
    def _payload_bytes(payload: str) -> bytes:
        try:
            return bytes.fromhex(payload)
        except ValueError as exc:
            raise DebugError(f"invalid hex payload from adapter: {payload!r}") from exc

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
        return self._payload_bytes(self._command("V"))

    def close(self) -> None:
        serial, self._serial = self._serial, None
        if serial is not None:
            serial.close()

    def __enter__(self) -> "SerialTransport":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

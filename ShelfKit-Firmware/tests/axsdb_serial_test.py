#!/usr/bin/env python3
"""Tests for the RP2350 USB-CDC line transport."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[1] / "tooling"
sys.path.insert(0, str(TOOLING))

from axsdb_tool.client import DebugError  # noqa: E402
from axsdb_tool.serial_transport import SerialTransport  # noqa: E402


class FakeSerial:
    def __init__(self, responses: list[bytes]) -> None:
        self.responses = list(responses)
        self.written: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    def flush(self) -> None:
        pass

    def readline(self) -> bytes:
        return self.responses.pop(0) if self.responses else b""

    def close(self) -> None:
        self.closed = True


class SerialTransportTests(unittest.TestCase):
    def test_command_formats_and_reply_bit_unpacking(self) -> None:
        # One reply frame for 0xA5 at offset one, packed LSB-first into 32 bits.
        bits = [1] * 32
        bits[1] = 0
        for bit in range(8):
            bits[2 + bit] = (0xA5 >> bit) & 1
        bits[10] = 1
        word = sum(bit << index for index, bit in enumerate(bits))
        serial = FakeSerial([
            b"OK\n",
            b"OK " + word.to_bytes(4, "little").hex().encode() + b"\n",
            b"OK\n",
            b"OK\n",
            b"OK\n",
            b"OK\n",
        ])
        transport = SerialTransport("FAKE", serial_factory=lambda **kwargs: serial)
        transport.send(b"\x35")
        self.assertEqual(transport.read(32)[1:11], bits[1:11])
        transport.idle(15000)
        transport.idle(128, drive_high=True)
        transport.set_pins(0x0F)
        transport.disconnect()
        self.assertEqual(serial.written, [
            b"S 35\n",
            b"R 32\n",
            b"I 15000\n",
            b"H 128\n",
            b"P 0f\n",
            b"D\n",
        ])
        transport.close()
        self.assertTrue(serial.closed)

    def test_error_and_timeout_responses_raise_debug_error(self) -> None:
        serial = FakeSerial([b"ERR target timeout\n"])
        transport = SerialTransport("FAKE", serial_factory=lambda **kwargs: serial)
        with self.assertRaisesRegex(DebugError, "target timeout"):
            transport.send(b"\x35")
        serial.responses.append(b"")
        with self.assertRaisesRegex(DebugError, "timeout"):
            transport.send(b"\x35")

    def test_read_rejects_bad_clock_counts_and_payload_lengths(self) -> None:
        serial = FakeSerial([b"OK 00\n"])
        transport = SerialTransport("FAKE", serial_factory=lambda **kwargs: serial)
        with self.assertRaises(ValueError):
            transport.read(7)
        with self.assertRaises(DebugError):
            transport.read(32)


if __name__ == "__main__":
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""Tests for the RP2350 USB-CDC line transport."""

from __future__ import annotations

import sys
import unittest
import zlib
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
        self._rx_buf = bytearray()

    def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    def flush(self) -> None:
        pass

    def readline(self) -> bytes:
        return self.responses.pop(0) if self.responses else b""

    def read(self, size: int = 1) -> bytes:
        if not self._rx_buf and self.responses:
            self._rx_buf.extend(self.responses.pop(0))
        if not self._rx_buf:
            return b""
        chunk = bytes(self._rx_buf[:size])
        del self._rx_buf[:size]
        return chunk

    def close(self) -> None:
        self.closed = True


def bin_reply(status: int, payload: bytes = b"") -> bytes:
    return bytes((0x02, status, len(payload) & 0xFF, len(payload) >> 8)) + payload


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

    def test_probe_fast_detects_v1_and_v2(self) -> None:
        s1 = FakeSerial([b"OK 010101014d00e2\n"])
        t1 = SerialTransport("FAKE", serial_factory=lambda **kwargs: s1)
        self.assertFalse(t1.probe_fast())
        self.assertEqual(s1.written, [b"V\n"])

        s2 = FakeSerial([b"OK 020101014e00e2\n"])
        t2 = SerialTransport("FAKE", serial_factory=lambda **kwargs: s2)
        self.assertTrue(t2.probe_fast())
        self.assertTrue(t2.probe_fast())  # cached, no second V command
        self.assertEqual(s2.written, [b"V\n"])

    def test_binary_v2_exchange_batch_and_bulk_ops(self) -> None:
        serial = FakeSerial([
            bin_reply(0x00, b"\x55\x01"),         # exchange
            bin_reply(0x00, b"\x22\x08"),         # batch
            bin_reply(0x00, b"\xAA" * 4096),      # read_code chunk 1
            bin_reply(0x00, b"\xBB" * 4),         # read_code chunk 2
            bin_reply(0x00, b""),                 # flash_erase_page
            bin_reply(0x00, b"\x02\x00"),         # flash_program (2 words)
        ])
        transport = SerialTransport("FAKE", serial_factory=lambda **kwargs: serial)
        self.assertEqual(
            transport.exchange(b"\x62\x85\x91\x8F", expected_replies=2, timeout_clocks=128),
            b"\x55\x01",
        )
        self.assertEqual(
            transport.batch([(b"\x35", 1, False, False), (b"\x36", 1, False, False)]),
            b"\x22\x08",
        )
        self.assertEqual(transport.read_code(0x0000, 4100), b"\xAA" * 4096 + b"\xBB" * 4)
        transport.flash_erase_page(0x0400)
        self.assertEqual(transport.flash_program(0x0400, b"\xFF\xFF\xFF\xFF"), 0)
        self.assertEqual(transport.flash_program(0x0400, b"\x11\x22\x33\x44"), 2)
        self.assertEqual(len(serial.written), 6)
        self.assertEqual(serial.written[0][:2], b"\x02\x01")
        self.assertEqual(serial.written[1][:2], b"\x02\x02")
        self.assertEqual(serial.written[2], b"\x02\x10\x04\x00\x00\x00\x00\x10")
        self.assertEqual(serial.written[3], b"\x02\x10\x04\x00\x00\x10\x04\x00")
        self.assertEqual(serial.written[4], b"\x02\x20\x02\x00\x00\x04")
        self.assertEqual(serial.written[5], b"\x02\x21\x06\x00\x00\x04\x11\x22\x33\x44")

    def test_binary_v2_errors_and_timeouts_raise_debug_error(self) -> None:
        serial = FakeSerial([
            bin_reply(0x01, b"target reply timeout"),
            b"\x99\x00\x00\x00",
            b"",
        ])
        transport = SerialTransport("FAKE", serial_factory=lambda **kwargs: serial)
        with self.assertRaisesRegex(DebugError, "target reply timeout"):
            transport.flash_erase_page(0x0400)
        with self.assertRaisesRegex(DebugError, "magic"):
            transport.flash_erase_page(0x0400)
        with self.assertRaisesRegex(DebugError, "timeout"):
            transport.flash_erase_page(0x0400)

    def test_bulk_load_sends_every_page_then_the_crc(self) -> None:
        serial = FakeSerial([bin_reply(0)] * 64)
        transport = SerialTransport("FAKE", serial_factory=lambda **kwargs: serial)
        image = bytes(index * 7 & 0xFF for index in range(0xFC00))
        self.assertEqual(transport.bulk_load(image), zlib.crc32(image))
        pages, commit = serial.written[:-1], serial.written[-1]
        self.assertEqual([int.from_bytes(page[4:6], "little") for page in pages],
                         list(range(0, 0xFC00, 0x400)))
        self.assertEqual(b"".join(page[6:] for page in pages), image)
        self.assertEqual(commit, b"\x02\x31\x04\x00" + zlib.crc32(image).to_bytes(4, "little"))

    def test_bulk_load_on_an_old_adapter_asks_for_an_update(self) -> None:
        serial = FakeSerial([bin_reply(1, b"unknown binary command")])
        transport = SerialTransport("FAKE", serial_factory=lambda **kwargs: serial)
        with self.assertRaisesRegex(DebugError, "update the adapter"):
            transport.bulk_load(b"\0" * 0xFC00)
        self.assertEqual(len(serial.written), 1)

    def test_bulk_start_accepts_a_status_line_before_the_ok(self) -> None:
        serial = FakeSerial([b"BULK looking for a board\n", b"OK\n",
                             b"ERR no bulk image loaded\n"])
        transport = SerialTransport("FAKE", serial_factory=lambda **kwargs: serial)
        lines: list[str] = []
        transport.bulk_start(lines.append)
        self.assertEqual(lines, ["BULK looking for a board"])
        with self.assertRaisesRegex(DebugError, "^no bulk image loaded$"):
            transport.bulk_start()

    def test_bulk_stop_passes_on_the_last_status_lines(self) -> None:
        serial = FakeSerial([b"BULK #1 PASS\n", b"BULK stopped\n", b"OK\n"])
        transport = SerialTransport("FAKE", serial_factory=lambda **kwargs: serial)
        lines: list[str] = []
        transport.bulk_stop(lines.append)
        self.assertEqual(lines, ["BULK #1 PASS", "BULK stopped"])
        with self.assertRaisesRegex(DebugError, "did not confirm"):
            transport.bulk_stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)

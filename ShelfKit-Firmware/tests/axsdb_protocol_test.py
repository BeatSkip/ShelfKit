#!/usr/bin/env python3
"""Host-side tests for the AX8052 debug wire protocol (no hardware)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[1] / "tooling"
sys.path.insert(0, str(TOOLING))

from axsdb_tool import protocol  # noqa: E402


def reply_bits(values: list[int], offset: int = 1, gap: int = 0, total: int | None = None) -> list[int]:
    bits = [1] * (total if total is not None else offset + len(values) * (10 + gap) + 8)
    pos = offset
    for value in values:
        bits[pos] = 0
        for bit in range(8):
            bits[pos + 1 + bit] = (value >> bit) & 1
        bits[pos + 9] = 1
        pos += 10 + gap
    return bits


class HostFrameTests(unittest.TestCase):
    def test_captured_frame_vectors(self) -> None:
        self.assertEqual(protocol.encode_host_frame(0xFF), 0xFFBF)
        self.assertEqual(protocol.encode_host_frame(0x35), 0x9ABF)
        self.assertEqual(protocol.encode_host_frame(0x00), 0x803F)

    def test_frame_bits_are_idle_start_lsb_data_stop(self) -> None:
        word = protocol.encode_host_frame(0xA5)
        bits = [(word >> bit) & 1 for bit in range(16)]
        self.assertEqual(bits[:6], [1] * 6)
        self.assertEqual(bits[6], 0)
        self.assertEqual(bits[7:15], [1, 0, 1, 0, 0, 1, 0, 1])
        self.assertEqual(bits[15], 1)

    def test_frame_rejects_non_bytes(self) -> None:
        for value in (-1, 0x100):
            with self.subTest(value=value), self.assertRaises(ValueError):
                protocol.encode_host_frame(value)


class ReplyDecoderTests(unittest.TestCase):
    def test_decodes_replies_split_across_reads(self) -> None:
        bits = reply_bits([0x22, 0x01], total=64)
        decoder = protocol.ReplyDecoder()
        self.assertEqual(decoder.feed(bits[:7]), [])
        self.assertEqual(decoder.feed(bits[7:15]), [0x22])
        self.assertEqual(decoder.feed(bits[15:]), [0x01])
        decoder.finish()

    def test_decoder_accepts_gap_between_frames(self) -> None:
        decoder = protocol.ReplyDecoder()
        self.assertEqual(decoder.feed(reply_bits([0xA5, 0x01], gap=3)), [0xA5, 0x01])
        decoder.finish()

    def test_idle_line_is_a_timeout_not_a_zero_byte(self) -> None:
        decoder = protocol.ReplyDecoder()
        self.assertEqual(decoder.feed([1] * 64), [])
        decoder.finish()

    def test_bad_stop_bit_is_rejected(self) -> None:
        bits = reply_bits([0x42])
        bits[10] = 0
        with self.assertRaises(protocol.ReplyError):
            protocol.ReplyDecoder().feed(bits)

    def test_truncated_frame_is_rejected_at_finish(self) -> None:
        decoder = protocol.ReplyDecoder()
        decoder.feed(reply_bits([0x42])[:8])
        with self.assertRaises(protocol.ReplyError):
            decoder.finish()

    def test_lsb_packed_words_preserve_chronological_bits(self) -> None:
        bits = reply_bits([0x96, 0x01], total=64)
        words = [sum(bits[base + bit] << bit for bit in range(32)) for base in (0, 32)]
        packed = b"".join(word.to_bytes(4, "little") for word in words)
        self.assertEqual(protocol.unpack_lsb_bits(packed, 64), bits)


class InstructionTests(unittest.TestCase):
    def test_exec_opcode_covers_one_to_three_bytes(self) -> None:
        self.assertEqual(protocol.exec_instruction(b"\xE0"), b"\x60\xE0")
        self.assertEqual(protocol.exec_instruction(b"\xF5\x8F"), b"\x61\xF5\x8F")
        self.assertEqual(protocol.exec_instruction(b"\x85\x91\x8F"), b"\x62\x85\x91\x8F")

    def test_exec_rejects_empty_and_long_instructions(self) -> None:
        for instruction in (b"", b"\x00\x01\x02\x03"):
            with self.subTest(instruction=instruction), self.assertRaises(ValueError):
                protocol.exec_instruction(instruction)

    def test_status_and_flash_register_constants(self) -> None:
        self.assertEqual(protocol.STATUS_DBGUNLOCK, 0x20)
        self.assertEqual(protocol.STATUS_CPUHALT, 0x02)
        self.assertEqual(protocol.NVSTATUS, 0x91)
        self.assertEqual(protocol.NVADDR0, 0x92)
        self.assertEqual(protocol.NVADDR1, 0x93)
        self.assertEqual(protocol.NVDATA0, 0x94)
        self.assertEqual(protocol.NVDATA1, 0x95)
        self.assertEqual(protocol.NV_BUSY, 0x01)
        self.assertEqual(protocol.NV_UNLOCK, 0x02)


if __name__ == "__main__":
    unittest.main(verbosity=2)

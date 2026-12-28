#!/usr/bin/env python3
"""Tests for Intel HEX input and page-aware flash planning."""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[1] / "tooling"
sys.path.insert(0, str(TOOLING))

from axsdb_tool import protocol as p  # noqa: E402
from axsdb_tool.client import FlashError  # noqa: E402
from axsdb_tool.image import (  # noqa: E402
    ImageError,
    dirty_pages,
    flash_image,
    full_image,
    merge_page,
    parse_intel_hex,
    verify_image,
)


def record(address: int, kind: int, data: bytes) -> str:
    body = bytes((len(data), address >> 8, address & 0xFF, kind)) + data
    checksum = (-sum(body)) & 0xFF
    return ":" + (body + bytes((checksum,))).hex().upper()


def hex_file(*records: str) -> str:
    return "\n".join((*records, record(0, 1, b""))) + "\n"


class MemoryClient:
    def __init__(self) -> None:
        self.flash = bytearray((index * 9) & 0xFF for index in range(p.FLASH_SIZE))
        self.erased: list[int] = []
        self.programmed: list[tuple[int, bytes]] = []

    def read_memory(self, space: str, address: int, length: int) -> bytes:
        assert space == "code"
        return bytes(self.flash[address:address + length])

    def erase_page(self, address: int, *, allow_calibration: bool = False) -> None:
        self.erased.append(address)
        self.flash[address:address + p.FLASH_PAGE_SIZE] = b"\xFF" * p.FLASH_PAGE_SIZE

    def program_block(self, address: int, data: bytes, *, allow_calibration: bool = False) -> int:
        self.programmed.append((address, bytes(data)))
        self.flash[address:address + len(data)] = data
        return sum(data[offset] != 0xFF or data[offset + 1] != 0xFF
                   for offset in range(0, len(data), 2))

    def verify_block(self, address: int, expected: bytes) -> None:
        actual = self.read_memory("code", address, len(expected))
        if actual != expected:
            raise FlashError("verify mismatch")


class IntelHexTests(unittest.TestCase):
    def test_parses_data_and_extended_segment_address(self) -> None:
        text = hex_file(
            record(0, 4, b"\x00\x00"),
            record(0x0010, 0, b"\xAA\xBB"),
            record(0, 2, b"\x00\x01"),
            record(0x0020, 0, b"\xCC"),
        )
        image = parse_intel_hex(text)
        self.assertEqual(image[0x10], 0xAA)
        self.assertEqual(image[0x11], 0xBB)
        self.assertEqual(image[0x30], 0xCC)

    def test_rejects_bad_checksum_missing_eof_and_conflicts(self) -> None:
        good = record(0, 0, b"\x01")
        with self.assertRaises(ImageError):
            parse_intel_hex(good[:-2] + "00\n" + record(0, 1, b"") + "\n")
        with self.assertRaises(ImageError):
            parse_intel_hex(good + "\n")
        with self.assertRaises(ImageError):
            parse_intel_hex(hex_file(record(0, 0, b"\x01"), record(0, 0, b"\x02")))

    def test_rejects_data_beyond_64_kib(self) -> None:
        text = hex_file(record(0, 4, b"\x00\x01"), record(0, 0, b"\x00"))
        with self.assertRaises(ImageError):
            parse_intel_hex(text)

    def test_dirty_pages_are_sorted_and_calibration_is_protected(self) -> None:
        image = {0x0801: 1, 0x0400: 2, 0x0400 + 0x400: 3}
        self.assertEqual(dirty_pages(image), [0x0400, 0x0800])
        with self.assertRaises(ImageError):
            dirty_pages({p.CALIBRATION_PAGE: 0})
        self.assertEqual(dirty_pages({p.CALIBRATION_PAGE: 0}, allow_calibration=True), [p.CALIBRATION_PAGE])

    def test_merge_page_preserves_bytes_not_in_the_image(self) -> None:
        current = bytes(range(256)) * 4
        merged = merge_page({0x0402: 0xAA, 0x0401: 0xBB}, 0x0400, current)
        self.assertEqual(merged[0], current[0])
        self.assertEqual(merged[1], 0xBB)
        self.assertEqual(merged[2], 0xAA)
        self.assertEqual(merged[3], current[3])


class FlashPlanTests(unittest.TestCase):
    def test_flash_merges_erases_programs_and_verifies_only_dirty_pages(self) -> None:
        client = MemoryClient()
        original_first_page = bytes(client.flash[0:0x0400])
        original_second_page = bytes(client.flash[0x0400:0x0800])
        image = {0x0001: 0xAA, 0x0002: 0xBB, 0x0402: 0xCC}
        pages, words = flash_image(client, image)
        self.assertEqual(pages, 2)
        self.assertEqual(client.erased, [0x0000, 0x0400])
        self.assertEqual(client.flash[0], original_first_page[0])
        self.assertEqual(client.flash[1], 0xAA)
        self.assertEqual(client.flash[2], 0xBB)
        self.assertEqual(client.flash[3], original_first_page[3])
        self.assertEqual(client.flash[0x0402], 0xCC)
        self.assertEqual(client.flash[0x0401], original_second_page[1])
        self.assertGreater(words, 0)
        self.assertTrue(all(len(data) == 128 for _, data in client.programmed))

    def test_calibration_preflight_happens_before_any_erase(self) -> None:
        client = MemoryClient()
        with self.assertRaises(ImageError):
            flash_image(client, {0: 1, p.CALIBRATION_PAGE: 2})
        self.assertEqual(client.erased, [])

    def test_verify_calibration_override_does_not_forward_write_flag(self) -> None:
        client = MemoryClient()
        client.flash[p.CALIBRATION_PAGE] = 0xAA
        verify_image(client, {p.CALIBRATION_PAGE: 0xAA}, allow_calibration=True)

    def test_flash_calibration_override_completes_with_explicit_opt_in(self) -> None:
        client = MemoryClient()
        preserved = client.flash[p.CALIBRATION_PAGE + 2]
        image = {p.CALIBRATION_PAGE: 0xAA, p.CALIBRATION_PAGE + 1: 0xBB}
        pages, words = flash_image(client, image, allow_calibration=True)
        self.assertEqual(pages, 1)
        self.assertGreater(words, 0)
        self.assertEqual(client.erased, [p.CALIBRATION_PAGE])
        self.assertEqual(client.flash[p.CALIBRATION_PAGE:p.CALIBRATION_PAGE + 2], b"\xAA\xBB")
        self.assertEqual(client.flash[p.CALIBRATION_PAGE + 2], preserved)

    def test_verify_image_reports_a_mismatch(self) -> None:
        client = MemoryClient()
        with self.assertRaises(FlashError):
            verify_image(client, {0: client.flash[0] ^ 0xFF})
        verify_image(client, {0: client.flash[0], 1: client.flash[1]})

    def test_flash_skips_pages_that_already_match(self) -> None:
        client = MemoryClient()
        image = {offset: client.flash[offset] for offset in range(p.FLASH_PAGE_SIZE)}
        pages, words = flash_image(client, image)
        self.assertEqual((pages, words), (0, 0))
        self.assertEqual(client.erased, [])
        self.assertEqual(client.programmed, [])

    def test_full_image_fills_gaps_and_refuses_anything_partial(self) -> None:
        good = {0: 0x02, 0xD7FE: 0xE4, 0xD7FF: 0x01, 0xD800: 0x12}
        data = full_image(good)
        self.assertEqual(len(data), 0xFC00)
        self.assertEqual((data[0], data[1], data[0xD7FE:0xD800]), (0x02, 0xFF, b"\xE4\x01"))
        for bad in ({k: v for k, v in good.items() if k != 0},          # no application
                    {k: v for k, v in good.items() if k != 0xD800},     # no bootloader
                    {0: 0x02, 0xD800: 0x12},                            # no jump between them
                    {**good, 0xFC00: 0x00}):                            # calibration page
            with self.assertRaises(ImageError):
                full_image(bad)

class BulkFlashFileTest(unittest.TestCase):
    """Which image bulk-flash.py puts in the adapter."""

    def setUp(self) -> None:
        spec = importlib.util.spec_from_file_location("bulk_flash", TOOLING / "bulk-flash.py")
        self.bulk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.bulk)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.release = self.bulk.RELEASE = Path(folder.name)
        self.write("shelfkit-ax8052-bootloader-latest.hex", (0, b"\x02\xD8\x00"), (0xD800, b"\x75\x81"))

    def write(self, name: str, *parts: tuple[int, bytes]) -> Path:
        path = self.release / name
        path.write_text("\n".join([*(record(at, 0, data) for at, data in parts), record(0, 1, b"")]), encoding="ascii")
        return path

    def firmware(self, name: str, build: int, board: int = 0x11, full: bool = False) -> Path:
        stamp = b"SKFW" + bytes((1, 3, 0, build, 0))
        parts = [(0, b"\x02\x12\x34"), (0x100, stamp + bytes((-sum(stamp) & 0xFF,))),
                 (0x200, b"SKBD" + bytes((board, board ^ 0xFF)))]
        return self.write(name, *parts, *([(0xD7FE, b"\x34\x12"), (0xD800, b"\x75\x81")] if full else []))

    def test_newest_build_is_used(self) -> None:
        full = self.firmware("shelfkit-europa-full-latest.hex", 93, full=True)
        app = self.firmware("shelfkit-europa-latest.hex", 93)
        path, whole, label = self.bulk.load_image("europa")
        self.assertEqual((path, label), (full, "europa 1.3.0-93"))
        self.firmware("shelfkit-europa-latest.hex", 94)
        path, data, label = self.bulk.load_image("Europa")
        self.assertEqual((path, label), (app, "europa 1.3.0-94"))
        self.assertEqual((data[:3], data[0xD7FE:0xD802]), (b"\x02\xD8\x00", b"\x34\x12\x75\x81"))

    def test_application_gets_the_bootloader(self) -> None:
        path = self.firmware("galileo.hex", 97, board=0xA1)
        self.assertEqual(self.bulk.load_image(str(path))[1][0xD800], 0x75)
        (self.release / "shelfkit-ax8052-bootloader-latest.hex").unlink()
        with self.assertRaisesRegex(ImageError, "bootloader"):
            self.bulk.load_image(str(path))

    def test_wrong_firmware_is_refused(self) -> None:
        self.firmware("shelfkit-callisto-latest.hex", 94, board=0x11)
        with self.assertRaisesRegex(ImageError, "not callisto"):
            self.bulk.load_image("callisto")
        with self.assertRaises(ImageError):
            self.bulk.load_image(str(self.firmware("ganymede.hex", 98, board=0x13)))
        with self.assertRaisesRegex(ImageError, "not found"):
            self.bulk.load_image("galileo")


if __name__ == "__main__":
    unittest.main(verbosity=2)

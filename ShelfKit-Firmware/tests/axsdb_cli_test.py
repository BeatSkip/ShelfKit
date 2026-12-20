#!/usr/bin/env python3
"""CLI behavior tests with injected transport and client fakes."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLING = Path(__file__).resolve().parents[1] / "tooling"
sys.path.insert(0, str(TOOLING))

from axsdb_tool.cli import main  # noqa: E402
from axsdb_tool.client import DebugError, LockedError  # noqa: E402


class FakeTransport:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeClient:
    instances: list["FakeClient"] = []
    fail_connect = False
    fail_read = False

    def __init__(self, transport, *, timeout: float) -> None:
        self.transport = transport
        self.timeout = timeout
        self.disconnected = False
        self.key = None
        self.reset_pulses = 0
        self.__class__.instances.append(self)

    def connect(self, key: bytes) -> bytes:
        self.key = key
        if self.fail_connect:
            raise LockedError("debug locked")
        return b"\x01\x02\x03"

    def disconnect(self) -> None:
        self.disconnected = True

    def status(self) -> tuple[int, int]:
        return 0x22, 0x08

    def read_pc(self) -> int:
        return 0x1234

    def reset(self, on: bool) -> None:
        self.reset_value = on

    def reset_pulse(self) -> None:
        self.reset_pulses += 1

    def read_memory(self, space: str, address: int, length: int) -> bytes:
        if self.fail_read:
            raise DebugError("read failed")
        return bytes((address + offset) & 0xFF for offset in range(length))


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        FakeClient.instances = []
        FakeClient.fail_connect = False
        FakeClient.fail_read = False
        self.transports: list[FakeTransport] = []

    def factory(self, port: str, *, timeout: float) -> FakeTransport:
        transport = FakeTransport()
        self.transports.append(transport)
        return transport

    def run_cli(self, argv: list[str]) -> tuple[int, list[str], list[str]]:
        out: list[str] = []
        err: list[str] = []
        result = main(argv, transport_factory=self.factory, client_factory=FakeClient,
                      stdout=out.append, stderr=err.append)
        return result, out, err

    def test_info_prints_version_status_and_pc_then_disconnects(self) -> None:
        result, out, err = self.run_cli(["--port", "FAKE", "info"])
        self.assertEqual(result, 0, err)
        self.assertIn("version=010203 status=22/08 pc=1234", out)
        self.assertTrue(FakeClient.instances[0].disconnected)
        self.assertTrue(self.transports[0].closed)

    def test_reset_uses_a_reset_pulse(self) -> None:
        result, out, err = self.run_cli(["--port", "FAKE", "reset"])
        self.assertEqual(result, 0, err)
        self.assertEqual(FakeClient.instances[0].reset_pulses, 1)
        self.assertIn("ok", out)

    def test_dump_writes_bytes_only_after_a_successful_read(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "dump.bin"
            result, out, err = self.run_cli([
                "--port", "FAKE", "dump", "--space", "code", "--addr", "0",
                "--len", "4", "--out", str(target),
            ])
            self.assertEqual(result, 0, err)
            self.assertEqual(target.read_bytes(), b"\x00\x01\x02\x03")
            self.assertIn("4 bytes", out[-1])

    def test_failed_dump_returns_an_error_and_leaves_no_file(self) -> None:
        FakeClient.fail_read = True
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "dump.bin"
            result, out, err = self.run_cli([
                "--port", "FAKE", "dump", "--space", "code", "--addr", "0",
                "--len", "4", "--out", str(target),
            ])
            self.assertEqual(result, 1)
            self.assertFalse(target.exists())
            self.assertIn("read failed", err[-1])
            self.assertTrue(FakeClient.instances[0].disconnected)
            self.assertTrue(self.transports[0].closed)

    def test_locked_connect_is_a_clean_error(self) -> None:
        FakeClient.fail_connect = True
        result, out, err = self.run_cli(["--port", "FAKE", "info"])
        self.assertEqual(result, 1)
        self.assertIn("debug locked", err[-1])
        self.assertTrue(self.transports[0].closed)

    def test_flash_full_expands_every_application_gap(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "image.hex"
            image.write_text(":0100000002FD\n:00000001FF\n", encoding="ascii")
            with patch("axsdb_tool.cli.flash_image", return_value=(63, 1)) as flash:
                result, out, err = self.run_cli([
                    "--port", "FAKE", "flash", "--full", str(image),
                ])
        self.assertEqual(result, 0, err)
        expanded = flash.call_args.args[1]
        self.assertEqual(len(expanded), 0xFC00)
        self.assertEqual(expanded[0], 0x02)
        self.assertEqual(expanded[1], 0xFF)
        self.assertEqual(expanded[0xFBFF], 0xFF)
        self.assertNotIn(0xFC00, expanded)

    def test_flash_full_rejects_calibration_data_before_flashing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "image.hex"
            image.write_text(":01FC00000102\n:00000001FF\n", encoding="ascii")
            with patch("axsdb_tool.cli.flash_image") as flash:
                result, out, err = self.run_cli([
                    "--port", "FAKE", "flash", "--full", str(image),
                ])
        self.assertEqual(result, 1)
        flash.assert_not_called()
        self.assertIn("calibration", err[-1])

    def test_verify_full_uses_the_dense_application_image(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "image.hex"
            image.write_text(":0100000002FD\n:00000001FF\n", encoding="ascii")
            with patch("axsdb_tool.cli.verify_image") as verify:
                result, out, err = self.run_cli([
                    "--port", "FAKE", "verify", "--full", str(image),
                ])
        self.assertEqual(result, 0, err)
        expanded = verify.call_args.args[1]
        self.assertEqual(len(expanded), 0xFC00)
        self.assertEqual(expanded[0], 0x02)
        self.assertEqual(expanded[1], 0xFF)

    def test_key_must_be_exactly_eight_bytes(self) -> None:
        result, out, err = self.run_cli(["--port", "FAKE", "--key", "00", "info"])
        self.assertEqual(result, 1)
        self.assertIn("8 bytes", err[-1])
        self.assertEqual(self.transports, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

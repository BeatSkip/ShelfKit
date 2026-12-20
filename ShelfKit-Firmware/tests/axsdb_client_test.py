#!/usr/bin/env python3
"""End-to-end host client tests against a fake AX8052 debug target."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[1] / "tooling"
sys.path.insert(0, str(TOOLING))

from axsdb_tool import protocol as p  # noqa: E402
from axsdb_tool.client import (  # noqa: E402
    AxdbgClient,
    DebugError,
    FlashError,
    LockedError,
    NotConnectedError,
)


def encode_reply(values: list[int], offset: int = 1) -> list[int]:
    bits = [1] * (offset + len(values) * 10 + 16)
    pos = offset
    for value in values:
        bits[pos] = 0
        for bit in range(8):
            bits[pos + 1 + bit] = (value >> bit) & 1
        bits[pos + 9] = 1
        pos += 10
    return bits


class FakeTarget:
    """Instruction-level fake implementing the transport used by AxdbgClient."""

    def __init__(self) -> None:
        self.key = b"\xFF" * 8
        self.unlocked = False
        self.halted = False
        self.reset = False
        self.pc = 0x1234
        self.pin_mask = 0
        self.pin_writes: list[int] = []
        self.idles: list[tuple[int, bool]] = []
        self.commands: list[bytes] = []
        self.disconnects = 0
        self.drop_replies = False
        self._reply_bits: list[int] = []
        self.sfr = {
            p.DPL: 0x34,
            p.DPH: 0x12,
            p.DPL1: 0x78,
            p.DPH1: 0x56,
            p.DPS: 0,
            p.ACC: 0x9A,
            p.PSW: 0x08,
            p.CODECONFIG: 0xD0,
            p.NVSTATUS: p.NV_UNLOCK,
        }
        self.iram = bytearray((index * 3) & 0xFF for index in range(256))
        self.iram[0x08] = 0x66  # R0 in register bank 1
        self.xram = bytearray((index * 5) & 0xFF for index in range(0x10000))
        self.flash = bytearray((index * 7) & 0xFF for index in range(0x10000))
        self.nv_pending: int | None = None
        self.nv_busy_reads = 0
        self.busy_polls = 0
        self.nvkey_previous = 0
        self.reject_flash_unlock = False

    def _queue(self, values: list[int]) -> None:
        if not self.drop_replies:
            self._reply_bits.extend(encode_reply(values))

    def _status(self) -> int:
        return ((p.STATUS_DBGUNLOCK if self.unlocked else 0)
                | (p.STATUS_CPUHALT if self.halted else 0)
                | (p.STATUS_CPURESET if self.reset else 0))

    def _dptr(self) -> int:
        if self.sfr[p.DPS] & 1:
            return self.sfr[p.DPL1] | (self.sfr[p.DPH1] << 8)
        return self.sfr[p.DPL] | (self.sfr[p.DPH] << 8)

    def _set_dptr(self, value: int) -> None:
        if self.sfr[p.DPS] & 1:
            self.sfr[p.DPL1], self.sfr[p.DPH1] = value & 0xFF, value >> 8
        else:
            self.sfr[p.DPL], self.sfr[p.DPH] = value & 0xFF, value >> 8

    def _r0(self) -> int:
        return self.iram[self.sfr[p.PSW] & 0x18]

    def _set_r0(self, value: int) -> None:
        self.iram[self.sfr[p.PSW] & 0x18] = value

    def _direct_read(self, address: int) -> int:
        if address == p.NVSTATUS and self.nv_pending is not None:
            self.busy_polls += 1
            if self.nv_busy_reads:
                self.nv_busy_reads -= 1
            if self.nv_busy_reads:
                self.sfr[p.NVSTATUS] = p.NV_UNLOCK | p.NV_BUSY
            else:
                self.sfr[p.NVSTATUS] = p.NV_UNLOCK
                self.nv_pending = None
        if address < 0x80:
            return self.iram[address]
        return self.sfr.get(address, 0)

    def _direct_write(self, address: int, value: int) -> None:
        if address < 0x80:
            self.iram[address] = value
            return
        if address == p.NVKEY:
            if value == 0x41:
                self.nvkey_previous = value
            elif self.nvkey_previous == 0x41 and value == 0x78 and not self.reject_flash_unlock:
                self.sfr[p.NVSTATUS] = self.sfr.get(p.NVSTATUS, 0) | p.NV_UNLOCK
                self.nvkey_previous = value
            else:
                self.sfr[p.NVSTATUS] = self.sfr.get(p.NVSTATUS, 0) & ~p.NV_UNLOCK
                self.nvkey_previous = value
            return
        if address == p.NVSTATUS and value in (p.NV_CMD_PAGE_ERASE, p.NV_CMD_WORD_WRITE):
            if not self.sfr.get(p.NVSTATUS, 0) & p.NV_UNLOCK:
                self.sfr[p.NVSTATUS] = 0
                return
            address16 = self.sfr.get(p.NVADDR0, 0) | (self.sfr.get(p.NVADDR1, 0) << 8)
            if value == p.NV_CMD_PAGE_ERASE:
                base = address16 & ~(p.FLASH_PAGE_SIZE - 1)
                self.flash[base:base + p.FLASH_PAGE_SIZE] = b"\xFF" * p.FLASH_PAGE_SIZE
            else:
                data = self.sfr.get(p.NVDATA0, 0) | (self.sfr.get(p.NVDATA1, 0) << 8)
                self.flash[address16] &= data & 0xFF
                self.flash[address16 + 1] &= data >> 8
            self.nv_pending = value
            self.nv_busy_reads = 2
            self.sfr[p.NVSTATUS] = p.NV_UNLOCK | p.NV_BUSY
            return
        self.sfr[address] = value

    def _execute(self, ins: bytes) -> int | None:
        op = ins[0]
        if op == 0x85 and len(ins) == 3:
            value = self._direct_read(ins[1])
            self._direct_write(ins[2], value)
            return value if ins[2] == p.WBTEST else None
        if op == 0x75 and len(ins) == 3:
            self._direct_write(ins[1], ins[2])
            return ins[2] if ins[1] == p.WBTEST else None
        if op == 0x90 and len(ins) == 3:
            self._set_dptr((ins[1] << 8) | ins[2])
            return None
        if op == 0x74 and len(ins) == 2:
            self.sfr[p.ACC] = ins[1]
            return None
        if op == 0xE0 and len(ins) == 1:
            self.sfr[p.ACC] = self.xram[self._dptr()]
            return None
        if op == 0xF0 and len(ins) == 1:
            self.xram[self._dptr()] = self.sfr[p.ACC]
            return None
        if op == 0xF5 and ins == b"\xF5\x8F":
            return self.sfr[p.ACC]
        if op == 0x78 and len(ins) == 2:
            self._set_r0(ins[1])
            return None
        if op == 0x86 and ins == b"\x86\x8F":
            return self.iram[self._r0()]
        if op == 0x76 and len(ins) == 2:
            self.iram[self._r0()] = ins[1]
            return None
        if op == 0xE4 and len(ins) == 1:
            self.sfr[p.ACC] = 0
            return None
        if op == 0x83 and len(ins) == 1:
            self.sfr[p.ACC] = self.flash[(self.pc + self.sfr[p.ACC]) & 0xFFFF]
            return None
        if op == 0x93 and len(ins) == 1:
            self.sfr[p.ACC] = self.flash[(self._dptr() + self.sfr[p.ACC]) & 0xFFFF]
            return None
        raise AssertionError(f"unexpected injected instruction: {ins.hex()}")

    def send(self, data: bytes) -> None:
        data = bytes(data)
        self.commands.append(data)
        if data == b"\xFF" * 16:
            return
        op = data[0]
        if op == p.OP_GET_STATUS:
            self._queue([self._status()])
        elif op == p.OP_GET_STATUS2:
            self._queue([0x08])
        elif op in (p.OP_GET_VERSION_A, p.OP_GET_VERSION_B, p.OP_GET_VERSION_C):
            self._queue([op - p.OP_GET_VERSION_A + 1])
        elif op == p.OP_UNLOCK:
            if data[1:] == self.key:
                self.unlocked = True
                self._queue([1])
            else:
                self._queue([0])
        elif op == p.OP_READ_PC_H:
            self._queue([self.pc >> 8])
        elif op == p.OP_READ_PC_L:
            self._queue([self.pc & 0xFF])
        elif op == p.OP_WRITE_PC_H:
            self.pc = (self.pc & 0x00FF) | (data[1] << 8)
            self._queue([1])
        elif op == p.OP_WRITE_PC_L:
            self.pc = (self.pc & 0xFF00) | data[1]
            self._queue([1])
        elif op == p.OP_CFG_SET_HALT or op == p.OP_CFG_SET_FORCE_HALT:
            self.halted = True
            self._queue([1])
        elif op == p.OP_CFG_CLR_HALT:
            self.halted = False
            self._queue([1])
        elif op == p.OP_CFG_EXEC_STEP:
            self._queue([1])
        elif op == p.OP_CFG_SET_CPU_RESET:
            self.reset = True
            self._queue([1])
        elif op == p.OP_CFG_CLR_CPU_RESET:
            self.reset = False
            self._queue([1])
        elif p.OP_EXEC_INSTR1 <= op <= p.OP_EXEC_INSTR3:
            length = op - p.OP_EXEC_INSTR1 + 1
            ins = data[1:]
            assert len(ins) == length
            value = self._execute(ins)
            self._queue([1] if value is None else [value, 1])
        else:
            raise AssertionError(f"unexpected target command: {data.hex()}")

    def read(self, clocks: int) -> list[int]:
        bits = self._reply_bits[:clocks]
        del self._reply_bits[:clocks]
        return bits + [1] * (clocks - len(bits))

    def idle(self, clocks: int, drive_high: bool = False) -> None:
        self.idles.append((clocks, drive_high))

    def set_pins(self, mask: int) -> None:
        self.pin_mask = mask
        self.pin_writes.append(mask)

    def disconnect(self) -> None:
        self.disconnects += 1
        self.unlocked = False
        self.halted = False
        self.pin_mask = p.PIN_RST_N | p.PIN_PB3


class ClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.target = FakeTarget()
        self.client = AxdbgClient(self.target, poll_interval=0)

    def connect(self) -> None:
        self.client.connect()

    def test_connect_uses_normal_unlock_and_halts(self) -> None:
        self.connect()
        self.assertTrue(self.target.unlocked)
        self.assertTrue(self.target.halted)
        self.assertIn((15000, False), self.target.idles)
        self.assertIn((128, True), self.target.idles)
        self.assertIn(b"\xFF" * 16, self.target.commands)
        self.assertIn(bytes((p.OP_UNLOCK,)) + self.target.key, self.target.commands)
        self.assertTrue(any(mask & p.PIN_DBG_EN for mask in self.target.pin_writes))
        self.client.disconnect()
        self.assertFalse(self.target.pin_mask & (p.PIN_DBG_EN | p.PIN_DATA_PULL))

    def test_wrong_key_never_reaches_memory_instructions(self) -> None:
        self.target.key = b"\x01" * 8
        with self.assertRaises(LockedError):
            self.connect()
        with self.assertRaises(NotConnectedError):
            self.client.read_sfr(0xB1)
        self.assertFalse(any(p.OP_EXEC_INSTR1 <= cmd[0] <= p.OP_EXEC_INSTR3
                             for cmd in self.target.commands))

    def test_sfr_read_and_write(self) -> None:
        self.connect()
        self.target.sfr[0xB1] = 0x55
        self.assertEqual(self.client.read_sfr(0xB1), 0x55)
        self.client.write_sfr(0xB1, 0xAA)
        self.assertEqual(self.target.sfr[0xB1], 0xAA)
        self.assertIn(b"\x62\x85\xB1\x8F", self.target.commands)
        self.assertIn(b"\x62\x75\xB1\xAA", self.target.commands)

    def test_xram_read_and_write_restore_dptr_and_acc(self) -> None:
        self.connect()
        self.target.xram[0x1234] = 0x66
        self.assertEqual(self.client.read_memory("xram", 0x1234, 1), b"\x66")
        self.assertEqual((self.target.sfr[p.DPL], self.target.sfr[p.DPH]), (0x34, 0x12))
        self.assertEqual(self.target.sfr[p.ACC], 0x9A)
        self.client.write_memory("xram", 0x1234, b"\x77")
        self.assertEqual(self.target.xram[0x1234], 0x77)
        self.assertEqual((self.target.sfr[p.DPL], self.target.sfr[p.DPH]), (0x34, 0x12))
        self.assertEqual(self.target.sfr[p.ACC], 0x9A)

    def test_iram_uses_current_bank_and_restores_r0(self) -> None:
        self.connect()
        self.target.iram[0x80] = 0x99
        self.assertEqual(self.client.read_memory("iram", 0x80, 1), b"\x99")
        self.assertEqual(self.target.iram[0x08], 0x66)
        self.client.write_memory("iram", 0x81, b"\x42")
        self.assertEqual(self.target.iram[0x81], 0x42)
        self.assertEqual(self.target.iram[0x08], 0x66)

    def test_code_read_uses_pc_relative_movc_and_restores_registers(self) -> None:
        self.connect()
        self.target.flash[0x1234] = 0xAB
        self.target.flash[0x1235] = 0xCD
        self.target.sfr[p.CODECONFIG] = 0xD3
        self.assertEqual(self.client.read_memory("code", 0x1234, 2), b"\xAB\xCD")
        self.assertIn(b"\x60\x83", self.target.commands)
        self.assertNotIn(b"\x60\x93", self.target.commands)
        self.assertIn(b"\x61\xF5\x8F", self.target.commands)
        self.assertIn(b"\x62\x75\x97\xD0", self.target.commands)
        self.assertEqual(self.target.pc, 0x1234)
        self.assertEqual((self.target.sfr[p.DPL], self.target.sfr[p.DPH]), (0x34, 0x12))
        self.assertEqual(self.target.sfr[p.ACC], 0x9A)
        self.assertEqual(self.target.sfr[p.CODECONFIG], 0xD3)

    def test_flash_erase_and_program_poll_busy_and_restore_codeconfig(self) -> None:
        self.connect()
        self.client.erase_page(0x0400)
        self.assertEqual(self.target.flash[0x0400:0x0800], b"\xFF" * 0x400)
        self.assertIn(b"\x62\x75\x93\x04", self.target.commands)
        self.assertIn(b"\x62\x75\x92\x00", self.target.commands)
        self.assertIn(b"\x62\x75\x91\x20", self.target.commands)
        self.assertGreaterEqual(self.target.busy_polls, 2)
        self.assertEqual(self.target.sfr[p.CODECONFIG], 0xD0)

        self.client.program_block(0x0400, b"\x11\x22\x33\x44")
        self.assertEqual(self.target.flash[0x0400:0x0404], b"\x11\x22\x33\x44")
        for command in (b"\x62\x75\x93\x04", b"\x62\x75\x92\x00",
                        b"\x62\x75\x95\x22", b"\x62\x75\x94\x11",
                        b"\x62\x75\x91\x30"):
            self.assertIn(command, self.target.commands)
        self.assertEqual(self.target.sfr[p.CODECONFIG], 0xD0)
        self.assertEqual(self.client.read_memory("code", 0x0400, 4), b"\x11\x22\x33\x44")

    def test_erase_leaves_codeconfig_unchanged(self) -> None:
        self.connect()
        self.target.sfr[p.CODECONFIG] = 0xC0
        self.client.erase_page(0x0400)
        self.assertFalse(any(cmd.startswith(b"\x62\x75\x97") for cmd in self.target.commands))
        self.assertEqual(self.target.sfr[p.CODECONFIG], 0xC0)

    def test_program_uses_vendor_codeconfig_and_restores_it(self) -> None:
        self.connect()
        self.target.sfr[p.CODECONFIG] = 0xC0
        self.client.program_block(0x0400, b"\x11\x22")
        self.assertIn(b"\x62\x75\x97\xD0", self.target.commands)
        self.assertNotIn(b"\x62\x75\x97\x00", self.target.commands)
        self.assertEqual(self.target.sfr[p.CODECONFIG], 0xC0)

    def test_program_skips_ffff_and_rejects_odd_addresses(self) -> None:
        self.connect()
        before = len(self.target.commands)
        self.client.program_block(0x0400, b"\xFF\xFF")
        self.assertFalse(any(b"\x91\x30" in cmd for cmd in self.target.commands[before:]))
        with self.assertRaises(ValueError):
            self.client.program_block(0x0401, b"\x00\x00")
        with self.assertRaises(ValueError):
            self.client.program_block(0x0400, b"\x00")

    def test_flash_uses_normal_unlock_sequence_before_erase(self) -> None:
        self.connect()
        self.target.sfr[p.NVSTATUS] = 0
        self.client.erase_page(0x0400)
        unlock = b"\x62\x75\x96\x41"
        finish_unlock = b"\x62\x75\x96\x78"
        erase = b"\x62\x75\x91\x20"
        commands = self.target.commands
        self.assertLess(commands.index(unlock), commands.index(finish_unlock))
        self.assertLess(commands.index(finish_unlock), commands.index(erase))
        self.assertEqual(self.target.flash[0x0400:0x0800], b"\xFF" * 0x400)

    def test_flash_stops_when_normal_unlock_fails(self) -> None:
        self.connect()
        self.target.sfr[p.NVSTATUS] = 0
        self.target.reject_flash_unlock = True
        original = bytes(self.target.flash[0x0400:0x0800])
        with self.assertRaises(FlashError):
            self.client.erase_page(0x0400)
        self.assertIn(b"\x62\x75\x96\x41", self.target.commands)
        self.assertIn(b"\x62\x75\x96\x78", self.target.commands)
        self.assertNotIn(b"\x62\x75\x91\x20", self.target.commands)
        self.assertEqual(self.target.flash[0x0400:0x0800], original)

    def test_run_step_reset_and_pc(self) -> None:
        self.connect()
        self.assertEqual(self.client.read_pc(), 0x1234)
        self.client.write_pc(0xABCD)
        self.assertEqual(self.client.read_pc(), 0xABCD)
        self.client.step()
        self.client.reset_pulse()
        self.assertFalse(self.target.reset)
        self.client.run()
        self.assertFalse(self.target.halted)
        with self.assertRaises(DebugError):
            self.client.read_sfr(0xB1)
        self.client.halt()
        self.assertTrue(self.target.halted)

    def test_missing_reply_is_an_error(self) -> None:
        self.connect()
        self.target.drop_replies = True
        with self.assertRaises(DebugError):
            self.client.read_sfr(0xB1)


class FastFakeTarget(FakeTarget):
    """FakeTarget extended with protocol v2 fast-path methods."""

    def __init__(self) -> None:
        super().__init__()
        self.fast_calls: list[str] = []
        self.fail_flash = False

    def probe_fast(self) -> bool:
        return True

    def exchange(
        self, command: bytes, *, expected_replies: int = 0xFF, timeout_clocks: int = 128
    ) -> bytes:
        self.fast_calls.append("exchange")
        self.send(command)
        decoder = p.ReplyDecoder()
        values = decoder.feed(self.read(max(timeout_clocks, 64)))
        decoder.finish()
        if not values:
            raise DebugError("target reply timeout")
        return bytes(values)

    def batch(self, ops) -> bytes:
        self.fast_calls.append("batch")
        out = bytearray()
        for tx, exp_rx, check_ack, omit in ops:
            rx = self.exchange(tx, expected_replies=exp_rx)
            if check_ack:
                if rx[-1] != 0x01:
                    raise DebugError("unexpected batch ack")
                if not omit:
                    out.extend(rx[:-1])
            elif not omit:
                out.extend(rx)
        return bytes(out)

    def read_code(self, address: int, length: int) -> bytes:
        self.fast_calls.append("read_code")
        return bytes(self.flash[address:address + length])

    def read_xram(self, address: int, length: int) -> bytes:
        self.fast_calls.append("read_xram")
        return bytes(self.xram[address:address + length])

    def write_xram(self, address: int, data: bytes) -> None:
        self.fast_calls.append("write_xram")
        self.xram[address:address + len(data)] = data

    def read_iram(self, address: int, length: int) -> bytes:
        self.fast_calls.append("read_iram")
        return bytes(self.iram[address:address + length])

    def write_iram(self, address: int, data: bytes) -> None:
        self.fast_calls.append("write_iram")
        self.iram[address:address + len(data)] = data

    def read_sfr_block(self, address: int, length: int) -> bytes:
        self.fast_calls.append("read_sfr_block")
        return bytes(self.sfr.get(address + i, 0) for i in range(length))

    def write_sfr_block(self, address: int, data: bytes) -> None:
        self.fast_calls.append("write_sfr_block")
        for i, value in enumerate(data):
            self.sfr[address + i] = value

    def flash_erase_page(self, address: int) -> None:
        self.fast_calls.append("flash_erase_page")
        if self.fail_flash:
            raise DebugError("the flash controller is locked")
        self.flash[address:address + p.FLASH_PAGE_SIZE] = b"\xFF" * p.FLASH_PAGE_SIZE

    def flash_program(self, address: int, data: bytes) -> int:
        self.fast_calls.append("flash_program")
        if self.fail_flash:
            raise DebugError("timed out waiting for NVBUSY to clear")
        written = 0
        for offset in range(0, len(data), 2):
            if data[offset] == 0xFF and data[offset + 1] == 0xFF:
                continue
            self.flash[address + offset] &= data[offset]
            self.flash[address + offset + 1] &= data[offset + 1]
            written += 1
        return written


class FastClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.target = FastFakeTarget()
        self.client = AxdbgClient(self.target, poll_interval=0)

    def test_fast_path_debug_and_memory_ops(self) -> None:
        version = self.client.connect()
        self.assertEqual(version, b"\x01\x02\x03")
        self.assertEqual(self.client.status()[0] & p.STATUS_DBGUNLOCK, p.STATUS_DBGUNLOCK)
        self.client.write_pc(0x2345)
        self.assertEqual(self.client.read_pc(), 0x2345)
        self.client.write_memory("sfr", 0xB1, b"\x12\x34")
        self.assertEqual(self.client.read_memory("sfr", 0xB1, 2), b"\x12\x34")
        self.client.write_memory("iram", 0x7E, b"\xAA\xBB\xCC\xDD")
        self.assertEqual(self.client.read_memory("iram", 0x7E, 4), b"\xAA\xBB\xCC\xDD")
        self.client.write_memory("xram", 0x0100, b"\xDE\xAD\xBE\xEF")
        self.assertEqual(self.client.read_memory("xram", 0x0100, 4), b"\xDE\xAD\xBE\xEF")
        for expected_call in (
            "batch", "read_sfr_block", "write_sfr_block",
            "read_iram", "write_iram", "read_xram", "write_xram",
        ):
            self.assertIn(expected_call, self.target.fast_calls)

    def test_fast_path_flash_erase_program_verify_and_errors(self) -> None:
        self.client.connect()
        self.client.erase_page(0x0400)
        self.assertEqual(self.client.program_block(0x0400, b"\xFF" * 16), 0)
        self.assertNotIn("flash_program", self.target.fast_calls)
        written = self.client.program_block(0x0400, b"\x11\x22\xFF\xFF\x33\x44")
        self.assertEqual(written, 2)
        self.client.verify_block(0x0400, b"\x11\x22\xFF\xFF\x33\x44")
        with self.assertRaises(FlashError):
            self.client.erase_page(p.CALIBRATION_PAGE)
        self.target.fail_flash = True
        with self.assertRaises(FlashError):
            self.client.erase_page(0x0400)
        with self.assertRaises(FlashError):
            self.client.program_block(0x0400, b"\x00\x00")


if __name__ == "__main__":
    unittest.main(verbosity=2)

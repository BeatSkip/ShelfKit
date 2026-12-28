"""High-level AX8052 debugger client, independent of the USB transport."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol as TypingProtocol

from . import protocol as p


class DebugError(RuntimeError):
    """The adapter or target rejected an operation."""


class NotConnectedError(DebugError):
    """An operation needs a successful connect/unlock first."""


class LockedError(DebugError):
    """The target did not accept the supplied 64-bit debug key."""


LOCKED = ("the chip answers, so the wires are right, but it is locked with another debug key: "
          "it still has its original firmware")


SAFE_DIVIDER = 4        # connect and unlock at 3.75 MHz: right on contacts that fail at 15 MHz


class FlashError(DebugError):
    """A flash controller operation failed or timed out."""


class Transport(TypingProtocol):
    """The small interface implemented by the RP2350 serial transport, the GPIO transport and
    fakes. A transport with ``has_exchange`` (GPIO) also has ``exchange()``, which the client
    then uses to send a command and take its reply in one call."""

    def send(self, data: bytes) -> None:
        """Send one complete target command as 16-clock host frames."""

    def read(self, clocks: int) -> list[int]:
        """Release DBG_DATA, generate clocks, and return chronological sampled bits."""

    def idle(self, clocks: int, drive_high: bool = False) -> None:
        """Generate idle-high clocks, optionally driving DBG_DATA high."""

    def set_pins(self, mask: int) -> None:
        """Set the host-to-firmware PIN_* output mask."""

    def disconnect(self) -> None:
        """Return every target pin to its safe disconnected state."""


class AxdbgClient:
    """Normal AX8052 debug operations over a Transport.

    There is no key bypass. ``erase_locked`` is the chip's own secure erase, for a chip that is
    locked; nothing calls it by itself. Memory and flash operations require a successful normal
    unlock and a halted CPU.
    """

    def __init__(
        self,
        transport: Transport,
        *,
        timeout: float = 2.0,
        poll_interval: float = 0.001,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.transport = transport
        self.timeout = timeout
        self.poll_interval = poll_interval
        self._sleep = sleep
        self._monotonic = monotonic
        self._connected = False
        self._halted = False
        self._fast = False
        self._exchanges = False
        self.version = b""
        self.clock_khz: int | None = None       # the adapter's clock, when it could be chosen

    def _require_connected(self) -> None:
        if not self._connected:
            raise NotConnectedError("connect and unlock the target first")

    def _require_halted(self) -> None:
        self._require_connected()
        if not self._halted:
            raise DebugError("the CPU is running; halt it before memory or flash access")

    def _exchange(self, command: bytes, clocks: int) -> list[int]:
        if self._exchanges:
            return list(
                self.transport.exchange(
                    bytes(command), expected_replies=0xFF, timeout_clocks=max(clocks, 128)
                )
            )
        self.transport.send(bytes(command))
        decoder = p.ReplyDecoder()
        try:
            values = decoder.feed(self.transport.read(clocks))
            decoder.finish()
        except p.ReplyError as exc:
            raise DebugError(str(exc)) from exc
        return values

    def _command(self, command: bytes, *, replies: int = 1, clocks: int = 32) -> list[int]:
        if self._exchanges:
            values = list(
                self.transport.exchange(
                    bytes(command), expected_replies=replies, timeout_clocks=max(clocks, 128)
                )
            )
        else:
            values = self._exchange(command, clocks)
        if len(values) != replies:
            raise DebugError(
                f"target returned {len(values)} reply bytes for {command.hex()}, expected {replies}"
            )
        return values

    def _read_resync(self, clocks: int = 32) -> None:
        decoder = p.ReplyDecoder()
        try:
            values = decoder.feed(self.transport.read(clocks))
            decoder.finish()
        except p.ReplyError as exc:
            raise DebugError(str(exc)) from exc
        if values:
            raise DebugError("unexpected target reply during the connect resync window")

    def _exec(self, instruction: bytes) -> int | None:
        values = self._exchange(p.exec_instruction(instruction), 64)
        if not values:
            raise DebugError(f"target reply timeout for instruction {instruction.hex()}")
        if len(values) == 1 and values[0] == 0x01:
            return None
        if len(values) == 2 and values[1] == 0x01:
            return values[0]
        raise DebugError(f"unexpected instruction reply {bytes(values).hex()} for {instruction.hex()}")

    def _sequence(self, steps: list[tuple[bytes, bool, int]]) -> list[int]:
        """Many commands in one call of the transport: (command, has a value, poll mask) each. Every
        one must be acknowledged with 01. -> the values, in order."""
        sent = [(command, 2 if value else 1, poll) for command, value, poll in steps]
        reply = self.transport.sequence(sent, timeout_clocks=128)
        values, at = [], 0
        for command, want, _poll in sent:
            if reply[at + want - 1] != 0x01:
                raise DebugError(f"unexpected reply {reply[at:at + want].hex()} for {command.hex()}")
            if want == 2:
                values.append(reply[at])
            at += want
        return values

    def connect(self, key: bytes = b"\xFF" * 8) -> bytes:
        """Connect, resync, unlock with the normal 64-bit key, and halt the CPU."""
        key = bytes(key)
        if len(key) != 8:
            raise ValueError("the AX8052 debug key is exactly 8 bytes")
        self.disconnect()
        probe_fast = getattr(self.transport, "probe_fast", None)
        self._fast = bool(probe_fast()) if callable(probe_fast) else False
        self._exchanges = self._fast or getattr(self.transport, "has_exchange", False) is True
        set_divider = getattr(self.transport, "set_divider", None) if self._fast else None
        adjustable = bool(set_divider(SAFE_DIVIDER)) if callable(set_divider) else False
        try:
            self._open_link()
            if self._fast:
                self.transport.batch([
                    (bytes((p.OP_GET_STATUS,)), 1, False, False),
                    (bytes((p.OP_GET_STATUS2,)), 1, False, False),
                ])
            else:
                self._command(bytes((p.OP_GET_STATUS,)))
                self._command(bytes((p.OP_GET_STATUS2,)))
            unlock = self._command(bytes((p.OP_UNLOCK,)) + key, clocks=256 if self._fast else 64)
            if unlock != [0x01]:
                raise LockedError("the target rejected the 64-bit debug key")
            if self._fast:
                reply = self.transport.batch([
                    (bytes((p.OP_GET_STATUS,)), 1, False, False),
                    (bytes((p.OP_GET_VERSION_A,)), 1, False, False),
                    (bytes((p.OP_GET_VERSION_B,)), 1, False, False),
                    (bytes((p.OP_GET_VERSION_C,)), 1, False, False),
                ])
                status = reply[0]
                if not status & p.STATUS_DBGUNLOCK:
                    raise LockedError(LOCKED)
                self.version = bytes(reply[1:4])
            else:
                status = self._command(bytes((p.OP_GET_STATUS,)))[0]
                if not status & p.STATUS_DBGUNLOCK:
                    raise LockedError(LOCKED)
                self.version = bytes(
                    self._command(bytes((opcode,)))[0]
                    for opcode in (p.OP_GET_VERSION_A, p.OP_GET_VERSION_B, p.OP_GET_VERSION_C)
                )
            self._halt()
        except Exception:
            self.disconnect()
            raise
        self._connected = True
        self._halted = True
        if adjustable:
            try:
                self.clock_khz = self._find_speed(set_divider)
            except Exception:
                self.disconnect()
                raise
        return self.version

    def _find_speed(self, set_divider: Callable[[int], bool]) -> int:
        """The fastest clock at which this contact is read without an error, as the adapter's bulk mode
        finds it (bulk.c). Reads only. -> kHz"""
        status = (bytes((p.OP_GET_STATUS,)), 1, False, False)
        for divider in (1, 2, 4, 8, 16, 32):
            set_divider(divider)
            try:
                if len(set(self.transport.batch([status] * 64))) != 1:
                    continue
                pages = {self.transport.read_code(p.CALIBRATION_PAGE, 256) for _ in range(5)}
            except DebugError:
                continue
            if len(pages) == 1:
                return 15000 // divider
        raise DebugError("the connection is too poor to read back: check the wires, and keep them short")

    def _open_link(self) -> None:
        base = p.PIN_RST_N | p.PIN_DBG_EN | p.PIN_DATA_PULL
        self.transport.set_pins(base)  # PB3 low: wake a deep-sleeping target.
        self._sleep(0.001)
        self.transport.set_pins(base | p.PIN_PB3)
        self.transport.idle(15000, drive_high=False)
        self.transport.send(b"\xFF" * 16)
        self.transport.idle(128, drive_high=True)
        self._read_resync()

    def erase_locked(self, timeout: float = 15.0) -> None:
        """Erase a locked chip completely: firmware, debug key and factory calibration page, for
        good. The chip needs no key for it. Refuses a chip that accepts the normal key, or that
        doesn't say it is locked every time. Afterwards the chip is reset, because it only reads
        its new, empty key then; without RESET_N it needs its power off for a moment. Then
        ``connect()`` works. The same steps as the RP2350's bulk mode (bulk.c)."""
        self.disconnect()
        self._fast = False
        self._exchanges = getattr(self.transport, "has_exchange", False) is True
        try:
            self._open_link()
            get_status = bytes((p.OP_GET_STATUS,))
            states = [self._command(get_status)[0] for _ in range(2)]
            if self._command(bytes((p.OP_UNLOCK,)) + b"\xFF" * 8, clocks=64) != [0x01]:
                raise DebugError("contact lost before the erase; nothing was erased")
            states += [self._command(get_status)[0] for _ in range(2)]
            if any(state & p.STATUS_DBGUNLOCK for state in states):
                raise DebugError("the chip is not locked; nothing was erased")
            if len(set(states)) != 1:
                raise DebugError("the chip's answers differ: check the wires; nothing was erased")
            # It answers when it is done, as long as the clock keeps running.
            self.transport.send(bytes((p.OP_CFG_SET_BULK_ERASE,)))
            decoder, deadline, reply = p.ReplyDecoder(), self._monotonic() + timeout, []
            while not reply:
                if self._monotonic() >= deadline:
                    raise DebugError("the chip did not say that the erase is done")
                try:
                    reply = decoder.feed(self.transport.read(1024))
                except p.ReplyError as exc:
                    raise DebugError(str(exc)) from exc
            if reply != [0x01]:
                raise DebugError(f"unexpected answer to the erase: {bytes(reply).hex()}")
            self.hold_reset(0.01)
        finally:
            self.disconnect()

    def hold_reset(self, seconds: float) -> None:
        """RESET_N and DBG_EN low, nothing else driven: a real reset, and no power into the chip."""
        self.transport.set_pins(p.PIN_PB3)
        self._sleep(seconds)

    def disconnect(self) -> None:
        self._connected = False
        self._halted = False
        self.transport.disconnect()

    def _status_unlocked(self) -> int:
        return self._command(bytes((p.OP_GET_STATUS,)))[0]

    def status(self) -> tuple[int, int]:
        self._require_connected()
        if self._fast:
            reply = self.transport.batch([
                (bytes((p.OP_GET_STATUS,)), 1, False, False),
                (bytes((p.OP_GET_STATUS2,)), 1, False, False),
            ])
            return reply[0], reply[1]
        status = self._command(bytes((p.OP_GET_STATUS,)))[0]
        status2 = self._command(bytes((p.OP_GET_STATUS2,)))[0]
        return status, status2

    def _halt(self) -> None:
        self._command(bytes((p.OP_CFG_SET_HALT,)))
        deadline = self._monotonic() + self.timeout
        while True:
            if self._status_unlocked() & p.STATUS_CPUHALT:
                return
            if self._monotonic() >= deadline:
                break
            self._sleep(self.poll_interval)
        self._command(bytes((p.OP_CFG_SET_FORCE_HALT,)))
        deadline = self._monotonic() + self.timeout
        while True:
            if self._status_unlocked() & p.STATUS_CPUHALT:
                return
            if self._monotonic() >= deadline:
                raise DebugError("the target did not enter halt state")
            self._sleep(self.poll_interval)

    def halt(self) -> None:
        self._require_connected()
        self._halt()
        self._halted = True

    def run(self) -> None:
        self._require_connected()
        self._command(bytes((p.OP_CFG_CLR_HALT,)))
        self._halted = False

    def step(self) -> None:
        self._require_halted()
        self._command(bytes((p.OP_CFG_EXEC_STEP,)))
        self._halted = True

    def reset(self, on: bool) -> None:
        self._require_connected()
        opcode = p.OP_CFG_SET_CPU_RESET if on else p.OP_CFG_CLR_CPU_RESET
        self._command(bytes((opcode,)))

    def reset_pulse(self) -> None:
        self.reset(True)
        try:
            self._sleep(0.01)
        finally:
            self.reset(False)

    def read_pc(self) -> int:
        self._require_connected()
        if self._fast:
            reply = self.transport.batch([
                (bytes((p.OP_READ_PC_H,)), 1, False, False),
                (bytes((p.OP_READ_PC_L,)), 1, False, False),
            ])
            return (reply[0] << 8) | reply[1]
        high = self._command(bytes((p.OP_READ_PC_H,)))[0]
        low = self._command(bytes((p.OP_READ_PC_L,)))[0]
        return (high << 8) | low

    def write_pc(self, address: int) -> None:
        self._require_halted()
        if not 0 <= address <= 0xFFFF:
            raise ValueError("PC is a 16-bit address")
        if self._fast:
            self.transport.batch([
                (bytes((p.OP_WRITE_PC_L, address & 0xFF)), 1, True, True),
                (bytes((p.OP_WRITE_PC_H, address >> 8)), 1, True, True),
            ])
            return
        self._command(bytes((p.OP_WRITE_PC_L, address & 0xFF)))
        self._command(bytes((p.OP_WRITE_PC_H, address >> 8)))

    def read_sfr(self, address: int) -> int:
        self._require_halted()
        if not 0x80 <= address <= 0xFF:
            raise ValueError("an SFR address is 0x80..0xFF")
        if self._fast:
            reply = self.transport.exchange(
                p.exec_instruction(bytes((0x85, address, p.WBTEST))), expected_replies=2
            )
            if len(reply) != 2 or reply[1] != 0x01:
                raise DebugError(f"SFR 0x{address:02X} read returned unexpected reply {reply.hex()}")
            return reply[0]
        value = self._exec(bytes((0x85, address, p.WBTEST)))
        if value is None:
            raise DebugError(f"SFR 0x{address:02X} read returned no WBTEST value")
        return value

    def write_sfr(self, address: int, value: int) -> None:
        self._require_halted()
        if not 0x80 <= address <= 0xFF or not 0 <= value <= 0xFF:
            raise ValueError("SFR writes need an SFR address and a byte value")
        if self._fast:
            reply = self.transport.exchange(
                p.exec_instruction(bytes((0x75, address, value))), expected_replies=1
            )
            if reply != b"\x01":
                raise DebugError(f"SFR 0x{address:02X} write returned unexpected reply {reply.hex()}")
            return
        self._exec(bytes((0x75, address, value)))

    def _save_dptr_acc(self) -> tuple[int, int, int, int, int]:
        dps = self.read_sfr(p.DPS)
        low_reg, high_reg = (p.DPL1, p.DPH1) if dps & 1 else (p.DPL, p.DPH)
        low = self.read_sfr(low_reg)
        high = self.read_sfr(high_reg)
        acc = self.read_sfr(p.ACC)
        return low_reg, high_reg, low, high, acc

    def _restore_dptr_acc(self, saved: tuple[int, int, int, int, int]) -> None:
        low_reg, high_reg, low, high, acc = saved
        self.write_sfr(low_reg, low)
        self.write_sfr(high_reg, high)
        self.write_sfr(p.ACC, acc)

    def _save_r0(self) -> tuple[int, int]:
        address = self.read_sfr(p.PSW) & 0x18
        value = self._exec(bytes((0x85, address, p.WBTEST)))
        if value is None:
            raise DebugError("could not save R0")
        return address, value

    def _restore_r0(self, saved: tuple[int, int]) -> None:
        address, value = saved
        self._exec(bytes((0x75, address, value)))

    @staticmethod
    def _range(address: int, length: int, limit: int, space: str) -> None:
        if not isinstance(address, int) or not isinstance(length, int):
            raise ValueError("address and length must be integers")
        if address < 0 or length < 0 or address + length > limit:
            raise ValueError(f"{space} range 0x{address:X}+0x{length:X} exceeds 0x{limit:X}")

    def read_memory(self, space: str, address: int, length: int) -> bytes:
        self._require_halted()
        space = space.lower()
        if space == "sfr":
            if address < 0x80:
                raise ValueError("an SFR address is 0x80..0xFF")
            self._range(address, length, 0x100, space)
            if not length:
                return b""
            if self._fast:
                return self.transport.read_sfr_block(address, length)
            return bytes(self.read_sfr(address + offset) for offset in range(length))
        if space not in ("xram", "iram", "code"):
            raise ValueError("space must be 'sfr', 'xram', 'iram', or 'code'")
        self._range(address, length, 0x100 if space == "iram" else 0x10000, space)
        if not length:
            return b""
        if self._fast:
            if space == "code":
                return self.transport.read_code(address, length)
            if space == "xram":
                return self.transport.read_xram(address, length)
            return self.transport.read_iram(address, length)

        if space == "iram":
            saved_r0 = self._save_r0()
            try:
                out = bytearray()
                for current in range(address, address + length):
                    self._exec(bytes((0x78, current)))
                    value = self._exec(b"\x86\x8F")
                    if value is None:
                        raise DebugError(f"IRAM 0x{current:02X} read returned no value")
                    out.append(value)
                return bytes(out)
            finally:
                self._restore_r0(saved_r0)

        if space == "code":
            saved_pc = self.read_pc()
            saved_acc = self.read_sfr(p.ACC)
            saved_codeconfig = self.read_sfr(p.CODECONFIG)
            try:
                clear = saved_codeconfig & 0xF0
                if self._exchanges:     # GPIO: also drop the code cache, as the RP2350 does
                    clear |= 0x10
                self.write_sfr(p.CODECONFIG, clear)
                out = bytearray()
                if callable(getattr(self.transport, "sequence", None)):
                    clear_acc = p.exec_instruction(bytes((0x75, p.ACC, 0)))
                    movc, value = p.exec_instruction(b"\x83"), p.exec_instruction(b"\xF5\x8F")
                    for start in range(address, address + length, 64):
                        steps = []
                        for current in range(start, min(start + 64, address + length)):
                            steps += [(clear_acc, False, 0), (bytes((p.OP_WRITE_PC_L, current & 0xFF)), False, 0),
                                      (bytes((p.OP_WRITE_PC_H, current >> 8)), False, 0),
                                      (movc, False, 0), (value, True, 0)]
                        out += bytes(self._sequence(steps))
                    return bytes(out)
                for current in range(address, address + length):
                    self.write_sfr(p.ACC, 0)
                    self.write_pc(current)
                    self._exec(b"\x83")  # MOVC A,@A+PC with a zero ACC offset.
                    value = self._exec(b"\xF5\x8F")
                    if value is None:
                        raise DebugError(f"code 0x{current:04X} read returned no value")
                    out.append(value)
                return bytes(out)
            finally:
                self.write_sfr(p.ACC, saved_acc)
                self.write_pc(saved_pc)
                self.write_sfr(p.CODECONFIG, saved_codeconfig)

        saved = self._save_dptr_acc()
        try:
            out = bytearray()
            for current in range(address, address + length):
                self._exec(bytes((0x90, current >> 8, current & 0xFF)))
                self._exec(b"\xE0")
                value = self._exec(b"\xF5\x8F")
                if value is None:
                    raise DebugError(f"{space} 0x{current:04X} read returned no value")
                out.append(value)
            return bytes(out)
        finally:
            self._restore_dptr_acc(saved)

    def write_memory(self, space: str, address: int, data: bytes) -> None:
        self._require_halted()
        space = space.lower()
        data = bytes(data)
        if space == "code":
            raise ValueError("use erase_page/program_block for flash, not a raw code write")
        if space == "sfr":
            if address < 0x80:
                raise ValueError("an SFR address is 0x80..0xFF")
            self._range(address, len(data), 0x100, space)
            if not data:
                return
            if self._fast:
                self.transport.write_sfr_block(address, data)
                return
            for offset, value in enumerate(data):
                self.write_sfr(address + offset, value)
            return
        if space not in ("xram", "iram"):
            raise ValueError("write space must be 'sfr', 'xram', or 'iram'")
        self._range(address, len(data), 0x100 if space == "iram" else 0x10000, space)
        if not data:
            return
        if self._fast:
            if space == "xram":
                self.transport.write_xram(address, data)
            else:
                self.transport.write_iram(address, data)
            return

        if space == "iram":
            saved_r0 = self._save_r0()
            try:
                for offset, value in enumerate(data):
                    self._exec(bytes((0x78, address + offset)))
                    self._exec(bytes((0x76, value)))
            finally:
                self._restore_r0(saved_r0)
            return

        saved = self._save_dptr_acc()
        try:
            for offset, value in enumerate(data):
                current = address + offset
                self._exec(bytes((0x90, current >> 8, current & 0xFF)))
                self._exec(bytes((0x74, value)))
                self._exec(b"\xF0")
        finally:
            self._restore_dptr_acc(saved)

    def _require_flash_unlocked(self) -> None:
        status = self.read_sfr(p.NVSTATUS)
        if not status & p.NV_UNLOCK:
            self.write_sfr(p.NVKEY, 0x41)
            self.write_sfr(p.NVKEY, 0x78)
            status = self.read_sfr(p.NVSTATUS)
        if not status & p.NV_UNLOCK:
            raise FlashError("the flash controller is locked (NVUNLOCK is clear)")

    def _wait_flash(self) -> int:
        deadline = self._monotonic() + self.timeout
        while True:
            status = self.read_sfr(p.NVSTATUS)
            if not status & p.NV_UNLOCK:
                raise FlashError("the flash controller lost NVUNLOCK during the operation")
            if not status & p.NV_BUSY:
                return status
            if self._monotonic() >= deadline:
                raise FlashError("timed out waiting for NVBUSY to clear")
            self._sleep(self.poll_interval)

    def _check_flash_range(self, address: int, length: int, allow_calibration: bool) -> None:
        self._range(address, length, p.FLASH_SIZE, "flash")
        if not allow_calibration and address < p.CALIBRATION_PAGE + p.FLASH_PAGE_SIZE \
                and address + length > p.CALIBRATION_PAGE:
            raise FlashError("the factory calibration page is protected; pass allow_calibration=True to override")

    def erase_page(self, address: int, *, allow_calibration: bool = False) -> None:
        self._require_halted()
        if address & (p.FLASH_PAGE_SIZE - 1):
            raise ValueError("a flash page address must be 1 KiB aligned")
        self._check_flash_range(address, p.FLASH_PAGE_SIZE, allow_calibration)
        if self._fast:
            try:
                self.transport.flash_erase_page(address)
            except DebugError as exc:
                raise FlashError(str(exc)) from exc
            return
        self._require_flash_unlocked()
        self.write_sfr(p.NVADDR1, address >> 8)
        self.write_sfr(p.NVADDR0, address & 0xFF)
        self.write_sfr(p.NVDATA1, 0)
        self.write_sfr(p.NVDATA0, 0)
        self.write_sfr(p.NVSTATUS, p.NV_CMD_PAGE_ERASE)
        self._wait_flash()

    def program_block(self, address: int, data: bytes, *, allow_calibration: bool = False) -> int:
        """Program even-addressed 16-bit words and return the number written."""
        self._require_halted()
        data = bytes(data)
        if address & 1 or len(data) & 1:
            raise ValueError("flash words require an even address and even byte count")
        self._check_flash_range(address, len(data), allow_calibration)
        if not data or data == b"\xFF" * len(data):
            return 0
        if self._fast:
            try:
                return self.transport.flash_program(address, data)
            except DebugError as exc:
                raise FlashError(str(exc)) from exc
        self._require_flash_unlocked()
        saved_codeconfig = self.read_sfr(p.CODECONFIG)
        written = 0
        try:
            self.write_sfr(p.CODECONFIG, 0xD0)
            if callable(getattr(self.transport, "sequence", None)):
                return self._program_words(address, data)
            for offset in range(0, len(data), 2):
                value = data[offset] | (data[offset + 1] << 8)
                if value == 0xFFFF:
                    continue
                current = address + offset
                self.write_sfr(p.NVADDR1, current >> 8)
                self.write_sfr(p.NVADDR0, current & 0xFF)
                self.write_sfr(p.NVDATA1, value >> 8)
                self.write_sfr(p.NVDATA0, value & 0xFF)
                self.write_sfr(p.NVSTATUS, p.NV_CMD_WORD_WRITE)
                self._wait_flash()
                written += 1
        finally:
            self.write_sfr(p.CODECONFIG, saved_codeconfig)
        return written

    def _program_words(self, address: int, data: bytes) -> int:
        """program_block's word writes, 32 at a time. Each waits until NVBUSY clears."""
        def write(sfr: int, value: int) -> tuple[bytes, bool, int]:
            return p.exec_instruction(bytes((0x75, sfr, value))), False, 0

        busy = (p.exec_instruction(bytes((0x85, p.NVSTATUS, p.WBTEST))), True, p.NV_BUSY)
        words = [offset for offset in range(0, len(data), 2) if data[offset:offset + 2] != b"\xFF\xFF"]
        for start in range(0, len(words), 32):
            steps = []
            for offset in words[start:start + 32]:
                current = address + offset
                steps += [write(p.NVADDR1, current >> 8), write(p.NVADDR0, current & 0xFF),
                          write(p.NVDATA1, data[offset + 1]), write(p.NVDATA0, data[offset]),
                          write(p.NVSTATUS, p.NV_CMD_WORD_WRITE), busy]
            for status in self._sequence(steps):
                if status & p.NV_BUSY:
                    raise FlashError("timed out waiting for NVBUSY to clear")
                if not status & p.NV_UNLOCK:
                    raise FlashError("the flash controller lost NVUNLOCK during the operation")
        return len(words)

    def verify_block(self, address: int, expected: bytes) -> None:
        expected = bytes(expected)
        actual = self.read_memory("code", address, len(expected))
        if actual != expected:
            offset = next(index for index, (a, b) in enumerate(zip(actual, expected)) if a != b)
            raise FlashError(
                f"verify failed at 0x{address + offset:04X}: got 0x{actual[offset]:02X}, "
                f"expected 0x{expected[offset]:02X}"
            )

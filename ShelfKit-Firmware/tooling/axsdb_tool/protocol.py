"""AX8052 debug-wire framing and opcode constants.

The adapter sends one byte in 16 clocks: six idle ones, a zero start bit,
eight data bits LSB first, and a one stop bit. Target replies use the same
start/data/stop framing but do not include the six idle bits.
"""

from __future__ import annotations

from collections.abc import Iterable

OP_END_OF_COMMUNICATION = 0x01
OP_GET_STATUS = 0x35
OP_GET_STATUS2 = 0x36
OP_GET_VERSION_A = 0x37
OP_GET_VERSION_B = 0x38
OP_GET_VERSION_C = 0x39
OP_UNLOCK = 0x3A
OP_CFG_MUX_FLASH = 0x50
OP_CFG_MUX_IRAM = 0x51
OP_CFG_CPU_EXEC = 0x52
OP_CFG_CPU_DL = 0x53
OP_CFG_SET_BULK_ERASE = 0x54  # Defined for completeness; the host tool never sends it.
OP_CFG_SET_TX_EN = 0x55
OP_CFG_SET_HALT = 0x56
OP_CFG_CLR_HALT = 0x57
OP_CFG_EXEC_STEP = 0x58
OP_CFG_SET_CPU_RESET = 0x59
OP_CFG_CLR_CPU_RESET = 0x5A
OP_WRITE_MEM = 0x5B
OP_READ_PC_L = 0x5C
OP_READ_PC_H = 0x5D
OP_WRITE_PC_L = 0x5E
OP_WRITE_PC_H = 0x5F
OP_EXEC_INSTR1 = 0x60
OP_EXEC_INSTR2 = 0x61
OP_EXEC_INSTR3 = 0x62
OP_DBGLINK_RX = 0x70
OP_DBGLINK_TX = 0x71
OP_READ_PINEMUL = 0x72
OP_WRITE_PINEMUL = 0x73
OP_CFG_SET_FORCE_HALT = 0xF6

STATUS_CPURESET = 0x01
STATUS_CPUHALT = 0x02
STATUS_DBGTXENA = 0x04
STATUS_CPUDL = 0x08
STATUS_CPUPROGIRAM = 0x10
STATUS_DBGUNLOCK = 0x20
STATUS_DBGREQ = 0x40
STATUS_DBGFORCE = 0x80

STATUS2_CPU_WBTEST_STALL = 0x01
STATUS2_CPU_REQ_HALT = 0x02
STATUS2_DBGLNK_TX_FULL = 0x04
STATUS2_DBGLNK_RX_EMPTY = 0x08

ACC = 0xE0
DPL = 0x82
DPH = 0x83
DPL1 = 0x84
DPH1 = 0x85
DPS = 0x86
CODECONFIG = 0x97
PSW = 0xD0
NVSTATUS = 0x91
NVADDR0 = 0x92
NVADDR1 = 0x93
NVDATA0 = 0x94
NVDATA1 = 0x95
NVKEY = 0x96
NV_BUSY = 0x01
NV_UNLOCK = 0x02
NV_CMD_PAGE_ERASE = 0x20
NV_CMD_WORD_WRITE = 0x30
WBTEST = 0x8F

# Host-to-firmware pin mask (not the FTDI ADBUS/ACBUS bit numbering).
PIN_DBG_EN = 0x01
PIN_RST_N = 0x02
PIN_DATA_PULL = 0x04
PIN_PB3 = 0x08
PIN_LED_GREEN = 0x10
PIN_LED_RED = 0x20

FLASH_SIZE = 0x10000
FLASH_PAGE_SIZE = 0x400
CALIBRATION_PAGE = 0xFC00

# Binary v2 USB-CDC framing and opcodes (must match telescopes/axsdb/include/board_config.h).
BIN_MAGIC = 0x02
BIN_OK = 0x00
BIN_ERR = 0x01
BIN_MAX_PAYLOAD = 4096

BIN_OP_EXCHANGE = 0x01
BIN_OP_BATCH = 0x02
BIN_OP_READ_CODE = 0x10
BIN_OP_READ_XRAM = 0x11
BIN_OP_WRITE_XRAM = 0x12
BIN_OP_READ_IRAM = 0x13
BIN_OP_WRITE_IRAM = 0x14
BIN_OP_READ_SFR = 0x15
BIN_OP_WRITE_SFR = 0x16
BIN_OP_FLASH_ERASE_PAGE = 0x20
BIN_OP_FLASH_PROGRAM = 0x21
BIN_OP_BULK_DATA = 0x30
BIN_OP_BULK_COMMIT = 0x31

BATCH_COUNT_MASK = 0x0F
BATCH_OMIT_REPLY = 0x40
BATCH_CHECK_ACK = 0x80


def encode_batch(ops: Iterable[tuple[bytes, int, bool, bool]]) -> bytes:
    """Encode (tx_bytes, expected_replies, check_ack, omit_reply) tuples for BIN_OP_BATCH."""
    out = bytearray()
    for tx, expected_replies, check_ack, omit_reply in ops:
        tx = bytes(tx)
        if not 1 <= len(tx) <= 32:
            raise ValueError("batch command length must be 1..32 bytes")
        if not 0 <= expected_replies <= 15:
            raise ValueError("batch expected_replies must be 0..15")
        if check_ack and expected_replies == 0:
            raise ValueError("batch check_ack requires at least one reply byte")
        ctrl = expected_replies
        if check_ack:
            ctrl |= BATCH_CHECK_ACK
        if omit_reply:
            ctrl |= BATCH_OMIT_REPLY
        out.append(len(tx))
        out.append(ctrl)
        out.extend(tx)
    return bytes(out)


class ReplyError(ValueError):
    """A target reply was malformed, truncated, or absent."""


def encode_host_frame(value: int) -> int:
    """Return the 16 clock bits for one host byte, in chronological LSB order."""
    if not 0 <= value <= 0xFF:
        raise ValueError(f"frame value is not a byte: {value!r}")
    return 0x003F | ((value & 0xFF) << 7) | 0x8000


def unpack_lsb_bits(packed: bytes, count: int) -> list[int]:
    """Unpack chronological bits from little-endian, LSB-first packed bytes."""
    if count < 0 or count > len(packed) * 8:
        raise ValueError("bit count lies outside the packed data")
    return [(packed[index // 8] >> (index % 8)) & 1 for index in range(count)]


class ReplyDecoder:
    """Decode a continuous target-reply bitstream, including split read windows."""

    def __init__(self) -> None:
        self._bits: list[int] = []

    def _drop_idle(self) -> None:
        index = 0
        while index < len(self._bits) and self._bits[index] == 1:
            index += 1
        if index:
            del self._bits[:index]

    def feed(self, bits: Iterable[int]) -> list[int]:
        """Consume bits and return every complete reply byte now available."""
        self._bits.extend(1 if bit else 0 for bit in bits)
        decoded: list[int] = []
        while True:
            self._drop_idle()
            if not self._bits:
                break
            if len(self._bits) < 10:
                break
            if self._bits[9] != 1:
                raise ReplyError("target reply has a zero stop bit")
            value = sum(self._bits[1 + bit] << bit for bit in range(8))
            decoded.append(value)
            del self._bits[:10]
        return decoded

    def finish(self) -> None:
        """Reject a partial non-idle frame at the end of a read window."""
        self._drop_idle()
        if self._bits:
            raise ReplyError("target reply ends in a partial frame")


def exec_instruction(instruction: bytes) -> bytes:
    """Prefix one to three 8051 instruction bytes with their exec opcode."""
    instruction = bytes(instruction)
    if not 1 <= len(instruction) <= 3:
        raise ValueError("an injected 8051 instruction must contain 1 to 3 bytes")
    return bytes((OP_EXEC_INSTR1 + len(instruction) - 1,)) + instruction

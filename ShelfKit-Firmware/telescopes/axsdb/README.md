
# AXSDB RP2350 debug-wire adapter

> Fleet name: **AXSDB**. Board card and current hardware status:
> [Documentation/fleet/axsdb.md](../../../Documentation/fleet/axsdb.md)

AXSDB replaces the FTDI MPSSE adapter with an RP2350. Protocol v1 exposes pinned, timed bit
primitives (`S`/`R`/`I`/`H`/`P`/`D`/`V`), while protocol v2 adds a unified 15 MHz bidirectional
PIO transceiver (`pio1`) and binary-framed batched debug, memory, and normal-unlock flash
operations so flashing and debugging run at wire speed without per-instruction USB round-trips.
The Python host in `../../tooling/axsdb_tool/` owns unlock keys, calibration protection, and image
planning. It is not command-compatible with the vendor `axsdb.exe` and needs no FTDI driver.

## Target wiring

Defaults are in [include/board_config.h](include/board_config.h):

| RP2350 pin | AX8052 / function | Direction and notes |
|---|---|---|
| GP0 | `DBG_CLK` | Output, 15 MHz |
| GP1 | `DBG_DATA` | Bidirectional, released for target replies |
| GP2 | `RESET_N` | Output, active low |
| GP3 | `DBG_EN` | Output |
| GP4 | External 2k2 pull-up control | High when `P` bit `0x04` is set; input when clear |
| GP5 | `PB3` | Open-drain boot pulse; low when `P` bit `0x08` is clear |
| GP6, GP7 | Green, red LEDs | Optional outputs |
| GND | Target ground | Must be common |

The target is powered separately. Disconnect releases CLK and DATA, drives `DBG_EN` low, leaves
`RESET_N` inactive, releases PB3 and the pull-up control, and turns the LEDs off. The RP2350's
internal data pull-up is not enabled by the default firmware.

## Build and flash the RP2350

Use Pico SDK 2.x and the repository's Pico build integration:

```bash
python ShelfKit-Firmware/tooling/build-all.py --targets axsdb
# Throwaway build; does not update version.json or build-log.md:
python ShelfKit-Firmware/tooling/build-all.py --targets axsdb --no-record --out <folder>
```

The recorded build writes `Release/shelfkit-axsdb-latest.uf2`. Hold BOOTSEL while connecting USB,
or open the running CDC port at 1200 baud, then run:

```bash
picotool load -v -x Release/shelfkit-axsdb-latest.uf2
```

Normal enumeration is USB `CAFE:4014`, product `ShelfKit AXSDB (RP2350)`, with the RP2350 unique ID
as serial. `V` returns seven bytes: protocol version, firmware major/minor/patch, build low/high,
and board ID `0xE2`.

## USB-CDC protocol

### Protocol v1 (ASCII lines)

Send ASCII lines terminated by `\n` (`\r` is ignored). Replies are `OK`, `OK <hex>`, or
`ERR <text>`.

| Command | Meaning |
|---|---|
| `S <hex>` | Send up to 32 target bytes; each expands to one 16-clock host frame |
| `R <clocks>` | Release DATA, sample a positive multiple of 32 clocks up to 1024, return packed bits LSB-first |
| `I <clocks>` | Generate released-data idle clocks, up to 1,000,000 |
| `H <clocks>` | Generate idle clocks while driving DATA high |
| `P <mask>` | Set the output mask: DBG_EN `01`, RST_N `02`, pull-up `04`, PB3 `08`, LEDs `10`/`20` |
| `D` | Disconnect and release the target pins |
| `V` | Return protocol/firmware/board version bytes (`02 ...` for protocol v2) |

Host frames contain six idle-one bits, a zero start bit, eight data bits LSB-first, and a one stop
bit. Target replies use the same start/data/stop framing without the six idle bits. Reply frames
can span read windows; the Python decoder handles that alignment.

### Protocol v2 (binary packets)

When a command starts with `0x02` (`STX`), the firmware switches to a binary frame
`[0x02][op][len_lo][len_hi][payload...]` (up to 4096 bytes) and responds with
`[0x02][status][len_lo][len_hi][payload...]` (`status = 0x00` OK, `0x01` ERR). Operations execute
on a unified 15 MHz bidirectional PIO state machine (`axsdb_fast` on `pio1`, 10 cycles/clock at
150 MHz) that switches `DBG_DATA` direction in a single PIO cycle and hardware-decodes target reply
frames:

| Opcode | Name | Purpose |
|---|---|---|
| `0x01` | `EXCHANGE` | Single send + hardware-decoded reply exchange in one USB round-trip |
| `0x02` | `BATCH` | Execute multiple debug commands back-to-back with optional `0x01` ACK checks |
| `0x10` | `READ_CODE` | Bulk code read (up to 4 KiB/packet) via `MOVC A,@A+PC`, saving/restoring `PC`, `ACC`, `CODECONFIG` |
| `0x11` / `0x12` | `READ_XRAM` / `WRITE_XRAM` | Bulk XRAM access using `INC DPTR`, saving/restoring active `DPTR` and `ACC` |
| `0x13` / `0x14` | `READ_IRAM` / `WRITE_IRAM` | Bulk IRAM access (direct `< 0x80`, `INC R0` `>= 0x80`, restoring `R0`) |
| `0x15` / `0x16` | `READ_SFR` / `WRITE_SFR` | Contiguous SFR block read/write |
| `0x20` | `FLASH_ERASE_PAGE` | Normal `NVKEY 41 → 78` unlock + 1 KiB page erase with local `NVBUSY` polling |
| `0x21` | `FLASH_PROGRAM` | Normal unlock + `CODECONFIG = 0xD0` word programming (skips `0xFFFF`, caches `NVADDR1`/`NVDATA0`/`NVDATA1`, local `NVBUSY` polling) |

`SerialTransport.probe_fast()` checks `V` once and uses protocol v2 automatically when
`version[0] >= 2`, falling back to v1 on older adapters or fake transports.

## AX8052 host operations

From the repository root, with `pyserial` installed:

```bash
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 info
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 read --space sfr --addr 0x91 --len 1
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 dump --space code --addr 0 --len 0x10000 --out dump.bin
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 flash --full image.hex
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 verify --full image.hex
```

The default debug key is eight `FF` bytes; use `--key <16 hex digits>` for a different normal key.
Memory operations require a successful debug unlock and a halted CPU. Flash operations additionally
use the documented `NVKEY=0x41`, then `NVKEY=0x78` sequence and poll `NVBUSY`/`NVUNLOCK`.
Programming uses 128-byte chunks and verifies every programmed page. Erase leaves CODECONFIG
unchanged; programming temporarily selects the vendor's `0xD0` value and restores it afterward.

No bulk/secure erase or key-bypass operation is implemented. The RP2350 firmware intentionally clocks
any bytes supplied through `S`; these safety restrictions are enforced by the Python host, not by a
firmware firewall. The calibration page `0xFC00..0xFFFF` is refused for erase/program unless
`--allow-calibration` is explicit. `--full` fills every application
gap through `0xFBFF` with `0xFF` and rejects calibration-page input, so an exact first flash cannot
leave stale bytes in HEX gaps. Without `--full`, sparse HEX data merges with current page contents.
Code reads use the vendor's PC-relative `MOVC A,@A+PC` (`0x83`) sequence and restore PC, ACC, and
CODECONFIG afterward.

## Server flashing

The ShelfKit server Flash screen offers **RP2350 AXSDB** (`method="rp2350"`), using this same
client in process so the page receives real progress and cancellation between pages. Select the
adapter's `CAFE:4014` port; a pane using that port is closed and reopened around the transfer.
The runner preflights all pages, erases/programs/verifies each 1 KiB page, performs a final
readback through `0xFBFF`, compares the calibration page, and resets/runs the target. Full images
are preferred; partial images require explicit confirmation, and calibration input is always
rejected.

## Hardware verification

On COM16 with RP2350 firmware `1.1.1-80` (protocol v2), a full Europa + bootloader image
(`Release/shelfkit-europa-full-latest.hex`) was erased, programmed, and verified on real hardware:

- Connect + unlock + halt: **7.3 ms**; `status()` round-trip: **0.15 ms/call**
- Debug reads: XRAM 8 KiB in **127 ms** (64.3 KB/s), IRAM 256 B in **2.9 ms**, SFR 16 B in **0.5 ms**
- Full 63-page erase (**356 ms**, 5.65 ms/page) + 17,901-word program (**923 ms**, 51.6 µs/word) +
  64,512-byte readback verify (**1.24 s**, 51.9 KB/s) = **2.52 s total**
- Calibration page unchanged (1,024 B) and target left reset and running (`status=20/0a`)
- Independent CLI `verify --full` completed in **1.43 s** (`verify ok`), CLI incremental
  `flash --full` in **1.97 s**, and server `rp2350.run_flash` in **2.67 s** (`result=ok`)

## Tests

The host suites use fake transports/targets and need no hardware:

```bash
for test in ShelfKit-Firmware/tests/axsdb_*_test.py; do python "$test" || exit 1; done
```

They cover framing and split replies, normal unlock rejection, register save/restore, flash unlock
failure before erase, busy polling, CODECONFIG handling, calibration protection, Intel HEX
validation, sparse page merging, and CLI error paths. Real-target timing and flash readback were
validated separately on hardware, as recorded above and on the fleet page.


# AXSDB RP2350 debug-wire adapter

> Fleet name: **AXSDB**. Board card and current hardware status:
> [Documentation/fleet/axsdb.md](../../../Documentation/fleet/axsdb.md)

AXSDB replaces the FTDI MPSSE adapter with an RP2350. The firmware is only a pinned, timed bit
bridge: the Python host in `../../tooling/axsdb_tool/` owns AX8052 opcodes, injected instructions,
memory algorithms, normal unlock, page erase, word programming, and verification. It is not
command-compatible with the vendor `axsdb.exe` and needs no FTDI driver.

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

## USB-CDC line protocol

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
| `V` | Return protocol/firmware/board version bytes |

Host frames contain six idle-one bits, a zero start bit, eight data bits LSB-first, and a one stop
bit. Target replies use the same start/data/stop framing without the six idle bits. Reply frames
can span read windows; the Python decoder handles that alignment.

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

On COM16, the full Europa image was flashed and read back through both the production CLI and the
real server `Flasher` runner. All 63 application pages passed: 64,512 bytes compared, 17,901
non-`0xFFFF` words, calibration unchanged, and the target left reset and running. The independent
CLI `verify --full Release/shelfkit-europa-full-latest.hex` exited 0 with `verify ok`. The HTTP
route is covered by the server smoke suite with a stubbed runner. The live server was restarted
after the hardware run; the served Flash assets and RP2350-specific API validation were checked,
with no flash active.

## Tests

The host suites use fake transports/targets and need no hardware:

```bash
for test in ShelfKit-Firmware/tests/axsdb_*_test.py; do python "$test" || exit 1; done
```

They cover framing and split replies, normal unlock rejection, register save/restore, flash unlock
failure before erase, busy polling, CODECONFIG handling, calibration protection, Intel HEX
validation, sparse page merging, and CLI error paths. Real-target timing and flash readback were
validated separately on hardware, as recorded above and on the fleet page.

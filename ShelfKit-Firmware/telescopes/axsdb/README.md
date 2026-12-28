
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
| GP0 | `DBG_CLK` | Output: 3.75 MHz for the text commands, 15 MHz / `F` for the binary ones |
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
| `F <n>` | Clock of the fast transceiver = 15 MHz / n (1..64), until the adapter restarts. The host tool connects at n = 4 and then takes the fastest clock that reads back without errors |
| `B 1` / `B 2` / `B 0` | Start / start with debug lines / stop [bulk mode](#bulk-flashing); while it runs every other command gets `ERR` |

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

| `0x30` | `BULK_DATA` | Put image bytes in RAM: offset (2 bytes, LE) + data |
| `0x31` | `BULK_COMMIT` | CRC-32 (4 bytes, LE) of the whole 64,512-byte image; bulk mode only starts after a match |

`SerialTransport.probe_fast()` checks `V` once and uses protocol v2 automatically when
`version[0] >= 2`, falling back to v1 on older adapters or fake transports.

## Bulk flashing

Flash board after board without the server: double-click `bulk-flash.cmd` in the repository root, or

```bash
bulk-flash.cmd europa                 # or callisto, galileo, or a .hex file; --port if needed
python ShelfKit-Firmware/tooling/bulk-flash.py europa
```

A name takes the newest build in `Release/`: the full image, or the application when that is newer. An application
gets the newest bootloader with it. The script puts the image (bootloader + application) in the adapter's RAM and starts bulk mode.
The adapter then does everything itself:

1. It looks for a chip about eight times a second, at 3.75 MHz: through pogo pins 15 MHz answered wrong most of the time.
2. A locked chip (a tag with its original firmware) is **erased completely as soon as it answers**, see below. That
   firmware sleeps nearly all the time and a sleeping chip is silent, so while the pins touch the adapter keeps
   listening and tries to wake it: hold still.
3. An unlocked board: the LED flashes orange for 1 s. One missed answer is forgiven, two in a row are not, and a
   last check connects again from scratch. If either fails, nothing is written and it looks again.
4. It finds the fastest clock that reads back without errors, from 15 MHz down.
5. It erases, writes and reads back all 63 pages, checks that the calibration page did not change, and
   starts the board.
6. The result flashes for 5 s (2 s after a failure), the time to change boards. Then it looks again.

| State | GP6 green + GP7 red | Onboard LED |
|---|---|---|
| Looking | off | short blink |
| Only one of CLK and DATA touches: tilt or shift the programmer | red, flashing fast | same |
| Found | orange (both), flashing | flashing |
| Unlocking or flashing: do not lift | orange, steady | steady |
| Unlocked: lift the board and press again | green and red in turn | steady |
| Passed | green, flashing for 5 s, then steady until the board is lifted | same |
| Failed | red, flashing for 2 s, then steady until the board is lifted | same |

- **Locked tags.** A tag with its original firmware has the manufacturer's debug key. The chip's secure
  erase needs no key: command `0x54` right after connecting, then keep the clock running until the chip
  answers `01` (about 0.4 s). It removes the original firmware, the key **and the factory calibration
  page** for good. The chip reads its new key only after a power-up or a real reset, so without
  `RESET_N` on the programmer the board has to be lifted and pressed on again (with a battery in it:
  take that out for a moment).
- **A board is flashed once per contact.** One that passed is recognised as long as it keeps its power. To
  flash it again, take its power off first.
- **Made for pogo pins:** a short loss of contact while flashing is retried from the same page, and a board
  that passed counts as lifted only after about 0.8 s without contact. One that failed, or that was just
  unlocked, can be pressed on again at once. `RESET_N` (GP2) may be missing; without it
  only the second press for locked tags is needed.
- **A tag that already ran ShelfKit keeps its id and radio settings:** they are in the external flash, which
  is not touched.
- A pass means the flash contents are right and the CPU was started. It does not prove that the application
  works.
- The adapter does not power the board.
- Bulk mode stops with Ctrl+C or when the port closes; a board in progress is finished first. The image
  stays in RAM until the adapter loses power, so a serial terminal can start it again with `B 1`.
- The tag's green and blue LEDs flicker while the adapter talks: they are on the data and clock pins.

- **A tag that will not connect:** `bulk-flash.py europa --debug log.txt` writes a line for every attempt: how far it
  came (`step`), and how long each pin takes to rise (`clk`, `data`, `en`, `pb3`, `rst`). On the pogo programmer an open
  CLK reads about 11 and an open DATA about 17; on a board they read about 150, 0 or 2000. The other three say
  nothing about contact there.

Status lines on the serial port start with `BULK `:

```
BULK looking for a board
BULK #1 found a board (locked)
BULK #1 is locked: erasing it completely
BULK #1 unlocked: lift it off and press it on again
BULK looking for a board
BULK #1 found a board
BULK #1 connected, clock 7500 kHz
BULK #1 flashing
BULK #1 verifying
BULK #1 PASS in 2.6 s (1 passed, 0 failed)
BULK waiting 5 s for the next board
BULK #1 is still connected: take it off
BULK #2 FAIL write 0x7400: target reply timeout (1 passed, 1 failed)
```

The times are `AXSDB_BULK_FOUND_MS`, `_WAIT_MS` and `_FAIL_WAIT_MS` in `include/board_config.h`.

## AX8052 host operations

From the repository root, with `pyserial` installed:

```bash
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 info
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 read --space sfr --addr 0x91 --len 1
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 dump --space code --addr 0 --len 0x10000 --out dump.bin
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 flash --full image.hex
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 verify --full image.hex
```

On a Raspberry Pi the same commands work [without the adapter](#without-the-adapter-raspberry-pi-gpio):
`--gpio` in place of `--port`.

The default debug key is eight `FF` bytes; use `--key <16 hex digits>` for a different normal key.
Memory operations require a successful debug unlock and a halted CPU. Flash operations additionally
use the documented `NVKEY=0x41`, then `NVKEY=0x78` sequence and poll `NVBUSY`/`NVUNLOCK`.
Programming uses 128-byte chunks and verifies every programmed page. Erase leaves CODECONFIG
unchanged; programming temporarily selects the vendor's `0xD0` value and restores it afterward.

The command line has no bulk/secure erase or key-bypass operation. Locked chips are erased by
[bulk mode](#bulk-flashing), and by the server's RP2350 AXSDB and Raspberry Pi GPIO methods when they write firmware
(`AxdbgClient.erase_locked`, the same steps). The RP2350 firmware intentionally clocks
any bytes supplied through `S`; these safety restrictions are enforced by the Python host, not by a
firmware firewall. The calibration page `0xFC00..0xFFFF` is refused for erase/program unless
`--allow-calibration` is explicit. `--full` fills every application
gap through `0xFBFF` with `0xFF` and rejects calibration-page input, so an exact first flash cannot
leave stale bytes in HEX gaps. Without `--full`, sparse HEX data merges with current page contents.
Code reads use the vendor's PC-relative `MOVC A,@A+PC` (`0x83`) sequence and restore PC, ACC, and
CODECONFIG afterward.

## Without the adapter: Raspberry Pi GPIO

A Raspberry Pi can drive the debug wire from its own 40-pin header, so a Pi that runs ShelfKit can
debug and flash AX8052 boards with no RP2350. On 2026-12-28 a Raspberry Pi 3B erased a locked board, wrote Galileo and read all of it back without an error; other models are not tried yet.

| AX8052 / function | BCM | Header pin | Power-on pull of the Pi | Direction and notes |
|---|---|---|---|---|
| `DBG_CLK` | GPIO19 | 35 | down | Output |
| `DBG_DATA` | GPIO26 | 37 | down | Bidirectional, released for target replies |
| `RESET_N` | GPIO5 | 29 | up | Output, active low. Optional (`--pin-reset none`) |
| `DBG_EN` | GPIO13 | 33 | down | Output |
| 2k2 data pull-up | GPIO16 | 36 | down | 2k2 resistor from this pin to `DBG_DATA`; driven high or released |
| `PB3` | GPIO6 | 31 | up | Open drain: driven low for the boot pulse, else released |
| Target ground | GND | 39 | | Must be common |

The AX8052 and the Pi both use 3.3 V: no level shifter. Power the target from its own supply.
Keep the wires short. Other free pins work (`--pin-clk`, `--pin-data`, ...; BCM numbers). GPIO0, 1,
14 and 15 are refused (HAT EEPROM and the Pi's UART), and so are pins that
[Settings > Raspberry Pi GPIO](../../../ShelfKit-Server/README.md#reset-and-boot-on-raspberry-pi-gpio-pins)
gives a hub.

```bash
python ShelfKit-Firmware/tooling/axsdb.py build-gpio               # once, and after an update
python ShelfKit-Firmware/tooling/axsdb.py --gpio info
python ShelfKit-Firmware/tooling/axsdb.py --gpio flash --full image.hex
python ShelfKit-Firmware/tooling/axsdb.py --gpio --pin-reset none verify --full image.hex
```

`build-gpio` compiles `axsdb_tool/gpio_wire.c` with `cc` (no other packages) to
`axsdb_tool/build/axsdb_wire-<id>.so`. Without it the same wire runs in Python through libgpiod
(`python3-libgpiod`), many times slower. The user needs the `gpio` group, not root.

**How it works.** `client.py`, the unlock, the page-by-page flash and the calibration protection are
the ones the RP2350 uses (over its ASCII-protocol path, not the v2 firmware operations). Only the
wire is different: both paths use the kernel's GPIO character device (Linux 5.10+), which is the same
on a Pi 0-4 and a Pi 5 and needs no chip registers. `--gpio-chip` names another chip; on a machine
that isn't a Raspberry Pi it must be given.

**Speed.** On a Pi 3B a page (1 KiB) reads in about 2.5 s and is written and checked in 4.5 s: writing Galileo with
its bootloader takes **about 5 minutes** on a locked board, and 8 on one whose contents must be read first. Without
the helper it is **hours**. The RP2350 does it in 2.5 s.

**Timing is the open question.** The wire is synchronous to our clock, and every command is sent with
its reply in one call, but Linux can pause a program between any two edges, and the clock is far
slower and less even than the adapter's (which goes down to 234 kHz). The AX8052 accepts
that (60 of 60 connects at 50 kHz, 200 kHz and full speed, and a whole flash). There is no extra retry: an error stops the run, and flashing again recovers.
`--gpio-khz` caps the clock if long wires need it.

**Pins on exit.** After an error, Ctrl+C, SIGTERM or a dropped terminal: `DBG_CLK`, `DBG_DATA`, `PB3`
and the pull-up are released, `DBG_EN` is driven low and `RESET_N` high, then both are left as inputs
with a pull-down and a pull-up. After `kill -9` or a crash of the helper nothing runs; the kernel then
takes the lines back, and their state depends on its driver.

## Server flashing

The ShelfKit server Flash screen offers **RP2350 AXSDB** (`method="rp2350"`), using this same
client in process so the page receives real progress and cancellation between pages. Select the
adapter's `CAFE:4014` port; a pane using that port is closed and reopened around the transfer.
The runner preflights all pages, erases/programs/verifies each 1 KiB page, performs a final
readback through `0xFBFF`, compares the calibration page, and resets/runs the target. Full images
are preferred; partial images require explicit confirmation, and calibration input is always
rejected.

On a Raspberry Pi the screen also has **Raspberry Pi GPIO** (`method="gpio"`): the same runner over
the header pins above, with no port to pick. `shelfkit-server.py --axsdb-pins
clk=19,data=26,dbg_en=13,reset=5,pull=16,pb3=6` moves the wires (`reset=none` if it isn't wired).
Build the helper first (`axsdb.py build-gpio`).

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
python ShelfKit-Server/tests/axsdb_gpio_test.py      # the GPIO transport, on a simulated target
```

The GPIO test compiles the C helper and runs it against the same target only on Linux with a C
compiler (on Windows: run it in WSL). Real kernel GPIO lines are not part of it.

They cover framing and split replies, normal unlock rejection, register save/restore, flash unlock
failure before erase, busy polling, CODECONFIG handling, calibration protection, Intel HEX
validation, sparse page merging, and CLI error paths. Real-target timing and flash readback were
validated separately on hardware, as recorded above and on the fleet page.

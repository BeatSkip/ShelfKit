
| | |
|---|---|
| **Name** | AXSDB (telescope) |
| **Board ID** | `0xE2` |
| **Kind** | tool |
| **Model** | Raspberry Pi Pico 2 / RP2350 USB-CDC and PIO debug-wire adapter |
| **MCU** | RP2350, ARM Cortex-M33, 520 KB SRAM, external flash |
| **Radio** | none |
| **Panel** | none |
| **Power** | USB; the target keeps its own supply |
| **Firmware** | `ShelfKit-Firmware/telescopes/axsdb` (build-all `axsdb`) |
| **Release file** | `shelfkit-axsdb-latest.uf2` |
| **Flash with** | RP2350 BOOTSEL or a 1200-baud touch, then `picotool load -v -x Release/shelfkit-axsdb-latest.uf2`; AX8052 targets through `python ShelfKit-Firmware/tooling/axsdb.py --port COMx ...` or the server Flash method **RP2350 AXSDB** (`rp2350`). Without the adapter, from a Raspberry Pi's pins: `axsdb.py --gpio` or the method **Raspberry Pi GPIO** (`gpio`) |
| **USB identity** | `CAFE:4014`, product `ShelfKit AXSDB (RP2350)`, serial = RP2350 unique ID |
| **Talks to** | AX8052 debug targets; the PC over USB CDC |
| **Status** | **Verified:** RP2350 firmware 1.1.1-80 (protocol v2) on COM16; full 63-page Europa erase + 17,901-word program + 64,512-byte verify in 2.52 s (calibration unchanged, target running) |
| **Units** | one RP2350 adapter, serial `040451C243BB27B3` |
| **Skill / deep docs** | [`telescopes/axsdb/README.md`](../../ShelfKit-Firmware/telescopes/axsdb/README.md): wiring, line protocol, build and host commands |

## Pins

Default RP2350 wiring; every assignment can be overridden at build time in
[`include/board_config.h`](../../ShelfKit-Firmware/telescopes/axsdb/include/board_config.h).

| RP2350 | Target / function | Note |
|---|---|---|
| GP0 | `DBG_CLK` | Synchronous clock: 3.75 MHz to find and unlock a chip, up to 15 MHz after that |
| GP1 | `DBG_DATA` | Bidirectional data; released while the target replies |
| GP2 | `RESET_N` | Target reset, active low |
| GP3 | `DBG_EN` | Target debug enable |
| GP4 | External 2k2 data pull-up control | Driven high when mask bit `0x04` is set, high-impedance when clear; the RP2350 internal pull-up is not used |
| GP5 | `PB3` boot-pin pulse | Open-drain: driven low when mask bit `0x08` is clear, released when set |
| GP6 / GP7 | Green / red LED | Optional; both on = orange in bulk mode |
| Onboard LED | Bulk mode status | Follows GP6/GP7 |
| GND | Target GND | Common ground required |

The adapter does not power the target or measure its supply. Use the target's normal supply and
observe its logic-level requirements.

## Without the adapter (Raspberry Pi GPIO)

A Raspberry Pi can be the adapter itself, on header pins 29-39 by default (BCM 19 clock, 26 data,
13 `DBG_EN`, 5 `RESET_N`, 16 pull-up through 2k2, 6 `PB3`). Same Python client, same protection of
the calibration page. Wiring table, commands, speed estimates and limits:
[Without the adapter](../../ShelfKit-Firmware/telescopes/axsdb/README.md#without-the-adapter-raspberry-pi-gpio).

**Status: works.** On 2026-12-28 a Raspberry Pi 3B erased a locked board, wrote Galileo and read all of it back without an error,
at about 2.5 s to read a page and 4.5 s to write and check one. Other Pi models are not tried yet.

## Flashing

Build and flash the RP2350 from the repository root:

```bash
python ShelfKit-Firmware/tooling/build-all.py --targets axsdb
picotool load -v -x Release/shelfkit-axsdb-latest.uf2
```

Connect to an AX8052 and inspect it:

```bash
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 info
python ShelfKit-Firmware/tooling/axsdb.py --port COM16 dump --space code --addr 0 --len 0x10000 --out dump.bin
```

The normal 64-bit debug key defaults to eight `FF` bytes. There is no lock bypass, and the command line has
no secure erase; the server's RP2350 and GPIO methods erase a locked chip before they write (`client.erase_locked`); the low-level firmware will clock arbitrary supplied bytes,
so these restrictions are a host enforcement boundary, not a firmware firewall. Page erase and word
programming use the vendor's normal `NVKEY 41 → 78`
flash-unlock sequence. The factory calibration page at `0xFC00..0xFFFF` is protected unless
`--allow-calibration` is explicitly supplied.

For an exact first flash, use `flash --full image.hex` (and `verify --full image.hex` afterward).
This fills every gap through `0xFBFF` with `0xFF`, replacing all 63 application pages, and rejects
input that contains calibration-page data. Without `--full`, sparse HEX data is merged with the
existing contents of each dirty page.

The ShelfKit server exposes the same operation as **Flash → RP2350 AXSDB** (`method="rp2350"`).
Select the adapter's `CAFE:4014` port and a file. As with the Pi's pins, it goes in one go: a locked chip is erased
completely and reset first, an application gets the newest bootloader with it, and **Check the wiring** writes nothing.
(That part is tested with a simulated chip behind the adapter's protocol, not yet with the adapter itself.) The in-process runner preflights every page, erases/programs/verifies each
1 KiB page, reads back all 64,512 application bytes through `0xFBFF`, compares the calibration page,
and then resets and runs the target. It always rejects calibration-page input. A pane using the
adapter port is closed during the transfer and reopened afterwards.

Many boards in a row: `bulk-flash.cmd` in the repository root, no server needed. The adapter finds,
flashes and checks each board by itself; see
[Bulk flashing](../../ShelfKit-Firmware/telescopes/axsdb/README.md#bulk-flashing).

## Status

- **Build `1.3.0-102` is on the adapter (COM16) since 2026-12-28.** Since 99 it reads a locked tag right whenever the pins touch. Up to 90 it looked
  for them at 15 MHz. Measured on a locked tag through the pogo programmer: right in 80 of about 383 tries at 15 MHz, and
  in all 1,532 at 7.5 MHz and slower. It now finds and unlocks at 3.75 MHz. Three locked tags after that all passed
  (Europa 1.3.0-93, 4.4 to 4.5 s).
- **Why locked tags took minutes of fiddling**, measured on 2026-12-28 with `bulk-flash.py --debug`:
  1. **Stock firmware sleeps, and then the chip does not answer.** The debug interface is in the microcontroller's
     power domain, and only PB3 low ends deep sleep (datasheet). With CLK and DATA both touching, locked tags were silent
     for seconds, answered for 0.1 s, and were silent again; unlocked ones answered at once. The adapter wanted 1.6 s of
     steady answers. Since `1.3.0-102` it keeps `DBG_EN` high, pulses PB3, asks all the time and erases at the first
     confirmed answer: the first chips it caught that way answered within 84 to 122 ms of listening. Whether the pulse
     or the waiting does it is not known.
  2. After the unlock the second press only counted when the board had been gone for 0.8 s; after a quicker lift a tag
     that answered "ready" was ignored, for 71 s in one case. Fixed in `1.3.0-101`.
  3. DATA sometimes does not touch while CLK does. The red LED flashes fast then.

  The adapter cannot feel `DBG_EN` and PB3 (`en` and `pb3` read the same with and without a board). The Flash page and
  the Pi's pins do not listen like this yet: they try a locked chip once.
- **Bulk mode** came with build `1.2.0-90` (2026-12-23). Two stock Europa tags passed
  (Europa 1.2.0-85, 4.0 s each, clock 7.5 MHz on the pogo programmer). The second went through bulk mode
  completely: locked, erased, lifted, pressed on again, flashed. New tags on this build start up and join a hub.
- **A locked tag needs two presses without `RESET_N`.** After the secure erase the chip kept its old key
  through debug reset (`59`/`5A`), new links and 2 s with debug off; only a power-up loaded the new one.
- RP2350 firmware `1.1.1-80` (protocol v2 binary framing + unified 15 MHz `pio1` transceiver) was
  used for the measurements below; backwards-compatible with v1 ASCII commands.
- Full `Release/shelfkit-europa-full-latest.hex` hardware benchmark on COM16:
  - Connect/unlock/halt **7.3 ms**, `status()` **0.15 ms/call**, XRAM 8 KiB **127 ms** (64.3 KB/s),
    IRAM 256 B **2.9 ms**, SFR 16 B **0.5 ms**.
  - Full 63-page erase (**356 ms**) + 17,901-word program (**923 ms**, 51.6 µs/word) + 64,512-byte
    verify (**1.24 s**, 51.9 KB/s) = **2.52 s total**; calibration unchanged; target reset and running.
- CLI `axsdb.py verify --full` passed in **1.43 s** (`verify ok`), CLI incremental `flash --full`
  passed in **1.97 s**, and server `rp2350.run_flash` passed in **2.67 s** (`result=ok`).
- Host protocol/client/image/serial/CLI and server RP2350/smoke suites pass.

## Sources

- `ShelfKit-Firmware/telescopes/axsdb/` — RP2350 firmware and pin defaults.
- `ShelfKit-Firmware/tooling/axsdb_tool/` — host protocol, client, image, serial and GPIO transport
  (`gpio_transport.py`, `gpio_wire.c`).
- onsemi AND9349/D — AX8052 registers, normal flash unlock and page/word commands.

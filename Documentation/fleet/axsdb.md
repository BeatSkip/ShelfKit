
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
| **Flash with** | RP2350 BOOTSEL or a 1200-baud touch, then `picotool load -v -x Release/shelfkit-axsdb-latest.uf2`; AX8052 targets through `python ShelfKit-Firmware/tooling/axsdb.py --port COMx ...` or the server Flash method **RP2350 AXSDB** (`rp2350`) |
| **USB identity** | `CAFE:4014`, product `ShelfKit AXSDB (RP2350)`, serial = RP2350 unique ID |
| **Talks to** | AX8052 debug targets; the PC over USB CDC |
| **Status** | **Verified:** RP2350 firmware 1.1.1-77 on COM16; full AX8052 application + bootloader flash and readback passed through both the CLI and the real server runner (64,512 bytes, calibration unchanged, target running) |
| **Units** | one RP2350 adapter, serial `040451C243BB27B3` |
| **Skill / deep docs** | [`telescopes/axsdb/README.md`](../../ShelfKit-Firmware/telescopes/axsdb/README.md): wiring, line protocol, build and host commands |

## Pins

Default RP2350 wiring; every assignment can be overridden at build time in
[`include/board_config.h`](../../ShelfKit-Firmware/telescopes/axsdb/include/board_config.h).

| RP2350 | Target / function | Note |
|---|---|---|
| GP0 | `DBG_CLK` | 15 MHz synchronous clock |
| GP1 | `DBG_DATA` | Bidirectional data; released while the target replies |
| GP2 | `RESET_N` | Target reset, active low |
| GP3 | `DBG_EN` | Target debug enable |
| GP4 | External 2k2 data pull-up control | Driven high when mask bit `0x04` is set, high-impedance when clear; the RP2350 internal pull-up is not used |
| GP5 | `PB3` boot-pin pulse | Open-drain: driven low when mask bit `0x08` is clear, released when set |
| GP6 / GP7 | Green / red LED | Optional |
| GND | Target GND | Common ground required |

The adapter does not power the target or measure its supply. Use the target's normal supply and
observe its logic-level requirements.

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

The normal 64-bit debug key defaults to eight `FF` bytes. There is no lock bypass, bulk erase, or
secure erase command in the Python host; the low-level firmware will clock arbitrary supplied bytes,
so these restrictions are a host enforcement boundary, not a firmware firewall. Page erase and word
programming use the vendor's normal `NVKEY 41 → 78`
flash-unlock sequence. The factory calibration page at `0xFC00..0xFFFF` is protected unless
`--allow-calibration` is explicitly supplied.

For an exact first flash, use `flash --full image.hex` (and `verify --full image.hex` afterward).
This fills every gap through `0xFBFF` with `0xFF`, replacing all 63 application pages, and rejects
input that contains calibration-page data. Without `--full`, sparse HEX data is merged with the
existing contents of each dirty page.

The ShelfKit server exposes the same operation as **Flash → RP2350 AXSDB** (`method="rp2350"`).
Select the adapter's `CAFE:4014` port and prefer a `*-full-*.hex` image; a partial image requires
explicit confirmation. The in-process runner preflights every page, erases/programs/verifies each
1 KiB page, reads back all 64,512 application bytes through `0xFBFF`, compares the calibration page,
and then resets and runs the target. It always rejects calibration-page input. A pane using the
adapter port is closed during the transfer and reopened afterwards.

## Status

- RP2350 firmware 1.1.1-77 is flashed; USB version responses and AX8052 connect/unlock work.
- The full `Release/shelfkit-europa-full-latest.hex` image was programmed and independently
  verified through the CLI: all 63 application pages, 64,512 bytes compared, 17,901 non-`0xFFFF`
  words, calibration unchanged, and the target reset and running. The production
  `axsdb.py verify --full ...` command exited 0 with `verify ok`.
- The real server `Flasher.start("rp2350", ..., port="COM16")` run also finished with `result=ok`,
  all four steps done, 64,512 bytes verified, calibration unchanged, and `Target running`.
  HTTP `POST /api/flash` coverage uses a stubbed runner in the smoke suite. The live server was
  restarted after the hardware run; its served Flash assets and RP2350-specific API validation
  were checked, with no flash active.
- Host protocol/client/image/serial/CLI suites pass.

## Sources

- `ShelfKit-Firmware/telescopes/axsdb/` — RP2350 firmware and pin defaults.
- `ShelfKit-Firmware/tooling/axsdb_tool/` — host protocol, client, image and serial transport.
- onsemi AND9349/D — AX8052 registers, normal flash unlock and page/word commands.

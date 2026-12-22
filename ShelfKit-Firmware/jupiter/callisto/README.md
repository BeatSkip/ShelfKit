# jupiter/callisto — the US Vusion 2.2" tag

> Fleet name: **Callisto** (board ID `0x14`).

The US SES-imagotag Vusion 2.2" BWR (UU340, FCC ID 2APO5-ESL) is the Europa board with a
different antenna band and panel: same AX8052F143, same pin map, same bootloader. So this target
has no sources of its own; it builds [`../europa`](../europa) with three switches:

| Define | Effect |
|---|---|
| `SHELF_RADIO_HOME=0x10` | It starts on the US band (profile 0 = 915.000 MHz), the one its antenna is matched to. The band is a setting (`shelfradio.h`): the server can change it, and `build-all.py --band eu` makes an image that starts on the other one. |
| `SHELF_PANEL=SHELF_PANEL_E2213JS0` | Pervasive Displays E2213JS0 (marked SE2213JS0E1), 104 x 212: `../europa/src/panels/e2213js0.h` has its size, its own init, power-on before the refresh and inverted bytes (1 = ink). `epd.c` and `eco_rx.c` take the rest from there. |
| `SHELF_BOARD_ID=SHELF_BOARD_CALLISTO` | `0x14` in the image and in the poll |

Build: `python ShelfKit-Firmware/tooling/build-all.py --targets callisto` writes
`shelfkit-callisto-latest.hex` (OTA, serial bootloader). Together with `bootloader` (as in `all`)
it also writes `shelfkit-callisto-full-latest.hex`, for the first flash of a blank board.

The port is by Mark Arvidson.

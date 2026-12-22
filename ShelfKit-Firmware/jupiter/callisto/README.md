# jupiter/callisto — the US Vusion 2.2" tag

> Fleet name: **Callisto** (board ID `0x14`).

The US SES-imagotag Vusion 2.2" BWR (UU340, FCC ID 2APO5-ESL) is the Europa board with a
different radio band and panel: same AX8052F143, same pin map, same bootloader. So this target
has no sources of its own; it builds [`../europa`](../europa) with three switches:

| Define | Effect |
|---|---|
| `SHELF_RF_US=1` | US channel table in `ax5043_phy.c`: profile 0 = 915.000 MHz (902-928 MHz matching network). The hub must be built with it too. |
| `SHELF_PANEL_22=1` | Pervasive Displays E2213JS0 (marked SE2213JS0E1), 104 x 212, in `epd.c/h`: its own init, power-on before the refresh, inverted bytes (1 = ink). `eco_rx.c` takes the size from `epd.h`. |
| `SHELF_BOARD_ID=SHELF_BOARD_CALLISTO` | `0x14` in the image and in the poll |

Build: `python ShelfKit-Firmware/tooling/build-all.py --targets callisto`.

# Callisto — SES-imagotag Vusion 2.2" BWR (US)

| | |
|---|---|
| **Name** | Callisto (Jupiter = SES-imagotag) |
| **Board ID** | `0x14` |
| **Kind** | tag |
| **Model** | Vusion 2.2 BWR shelf label, UU340 R2.0, US market (FCC ID 2APO5-ESL). PCB ASKPCB E239218 2, the same board as Europa |
| **MCU** | Axsem/onsemi AX8052F143, as on [Europa](europa.md): 8051 core + AX5043, 26 MHz crystal |
| **Radio** | AX5043, US 902-928 MHz matching network. Starts on the US band: 915.000 MHz on profile 0, same modem as Europa (2-FSK, 100 kbit/s, 25 kHz deviation, FEC). Profiles 1-6 are 913-917 MHz, see [radio-profiles.md](../radio-profiles.md). The band is a setting; on 868 MHz it has less range |
| **Panel** | Pervasive Displays E2213JS0 "Spectra" (marked SE2213JS0E1): 212×104 black/white/red, driven as 104 × 212 portrait, two 2,756-byte planes. Its controller wants 1 = ink, so the driver inverts each byte on the way out |
| **Power** | 2× CR2450 in parallel |
| **Firmware** | `ShelfKit-Firmware/jupiter/callisto` (build-all `callisto`): Europa's sources with `SHELF_RADIO_HOME=0x10` (US) and `SHELF_PANEL=SHELF_PANEL_E2213JS0`; `platform/ax8052/bootloader` as for Europa |
| **Release file** | `shelfkit-callisto-latest.hex` (application: serial bootloader or OTA) and `shelfkit-callisto-full-latest.hex` (bootloader + application, for a blank board) |
| **Flash with** | As Europa: the AXSDB debugger for a blank board, then `axsem-flasher.py` over the serial bootloader, or OTA from the server |
| **Talks to** | A Galileo on the US band: the normal `shelfkit-galileo-latest.hex` with **Hubs > the hub > Radio band and channel** on US, or one built with `--band us` (`shelfkit-galileo-us-latest.hex`), which starts there. If the hub is itself a 2.2" board, set its panel to 2.2" on the Hubs page (hub firmware 1.2.0-86) |
| **Status** | Bring-up on the 1.1.1 tree: 1.1.1-84 updated over the air from a 1.1.0-56 build, kept its id, draws and serves its NFC link (2026-12-21). About 20 tags in service on 1.1.0 builds of this port |
| **Units** | Callisto-3BD7 on 1.1.1-84; the rest on 1.1.0 |
| **Skill / deep docs** | `axsem-expert` skill; [europa.md](europa.md) for everything the boards share |

## Hardware

Same PCB, MCU, flash, NFC chip (FM11NT081DS), LEDs and pin map as Europa; see
[europa.md](europa.md) and [signal-list.md](../signal-list.md). The differences are the radio's
matching network (902-928 MHz), the panel, and two coin cells instead of one.

## Pins

As Europa. The panel uses the same pins: PA0 D/C, PA1 CS, PB2 BUSY (low = busy, read as
`PINB_2`), PB5 RST (shared with UART0 RX), PA5 panel supply (active low).

## Flashing

```
python ShelfKit-Firmware/tooling/build-all.py --targets callisto
python ShelfKit-Firmware/tooling/axsem-flasher.py Release/shelfkit-callisto-latest.hex -p COM7
```

Or OTA from the server once the tag polls. A tag from before 1.1.0-69 reports no board ID; the
server takes one heard by a hub on the US band for a Callisto.

## Gotchas

- Hub and tags must be on the same band: a hub on the EU band never hears a US tag.
- The panel's init and refresh differ from the Z39 (`panels/e2213js0.h`): soft reset,
  temperature (the chip's own reading, 0 to 40 °C; 25 °C fixed up to build 94), PSR `CF 8D`, and power on (`0x04`) only after the planes, just before `0x12`. The
  first power-up after boot can hold BUSY low for a while; `epd_open()` waits for ready first.
- Tag ids are random on first boot and the entropy is weak: two of our boards both came up as
  2AEA. Check a new tag's id against the fleet.

## Status and next steps

- 2026-12-21: 1.1.1-84 on one tag, see above.
- 2026-12-23: the server knows the 2.2" panel (preset `vusion-2.2-bwr`): pushes, previews and a
  service label of its own size. The panel driver moved to its own file and the band became a
  setting (1.2.0-85).
- 2026-12-26: 1.3.0-94 tried by a user in the US: nine of nine tags updated over the air, locking works,
  and so does the 2.2" panel on a hub ([issue #2](https://github.com/BeatSkip/ShelfKit/issues/2)).

## Sources

- Pervasive Displays PDLS_EXT3_Basic_Global library (`COG_SmallCJ_*`) for the panel's init.
- FCC ID 2APO5-ESL filings for the US variant.

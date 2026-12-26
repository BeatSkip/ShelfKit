# Code and documents by others

ShelfKit's own code is under the [MIT licence](LICENSE). **What is listed here is not**: it belongs to others and
keeps its own terms, which you have to follow when you copy it or build with it.

## In this repository

| Where | What | Whose, and the terms |
|---|---|---|
| `ShelfKit-Firmware/platform/ax8052/sdk/`, `platform/ax8052/lib/` | SDK for the AX8052 chip: libmf, libaxdvk2, libax5042, libaxdsp, libmfcrypto | Axsem / onsemi: limited terms, stated in each file; not open source. `libmfcrypto/COPYING` calls that library proprietary |
| inside that SDK: some compiler headers | SDCC headers | GPL with a linking exception, stated in each file |
| inside that SDK: `CMSIS_5` | CMSIS | Arm, Apache 2.0 and the terms in its files |
| `ShelfKit-Firmware/platform/ax8052/bootloader/src/crtstart.asm` | start-up code, changed for ShelfKit | Erik Petrich (SDCC): GPL 2.1 or later as stated in the file, with an exception for linking |
| `ShelfKit-Firmware/platform/efr32xg22/rail/` | RAIL radio library | Silicon Labs: the headers say Zlib, the library (`.a`) is under the Silicon Labs MSLA |
| `ShelfKit-Firmware/probes/voyager/pico_sdk_import.cmake`, the same file in `telescopes/axsdb/` | finds the Pico SDK | Raspberry Pi: BSD 3-clause, in the file |
| `ShelfKit-Server/shelfkit/fonts/` | DejaVu fonts | Bitstream Vera and Arev terms, in `LICENSE` there |
| `Documentation/`: the PDF files, `AND9349D.txt`, `FM11NT0X1D.txt`; `.agents/skills/axsem-expert/references/vendor/` | datasheets and manuals, and their text | their makers; here for reference only |

## Built firmware

Firmware for Europa, Callisto and Galileo contains parts of onsemi's libmf, and firmware for Ganymede contains Silicon
Labs' RAIL. The MIT licence covers ShelfKit's part of those files, not theirs.

## Not in this repository

The server uses pyserial, Pillow, paho-mqtt and, when installed, the anthropic and openai packages; pip fetches them
with their own licences. What the browser demo comes with is in [Demo/web/licenses.txt](Demo/web/licenses.txt).

## Thanks to

- [OpenEPaperLink](https://github.com/OpenEPaperLink/OpenEPaperLink), and dovjonu's port to the 7.4" tag, for Ganymede's pins and
  the idea behind the check-in backoff.
- atc1441, for how the G1 panel is driven.
- Pervasive Displays, whose PDLS library showed the start-up sequences of Callisto's panel.
- Mark Arvidson (sagacis), for Callisto and the meds and slogan apps.

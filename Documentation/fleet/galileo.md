# Galileo — the AX8052 hub (868 / 915 MHz)

| | |
|---|---|
| **Name** | Galileo (probe) |
| **Board ID** | `0xA1` |
| **Kind** | hub |
| **Model** | a Europa board (Vusion 2.6" UU340) running hub firmware; a Callisto board (2.2") should do too, not tried yet, on a USB-serial adapter |
| **MCU** | AX8052F143 (see [europa.md](europa.md)) |
| **Radio** | AX5043, EU (868/869 MHz) or US (913-917 MHz) band with radio profiles 0-6 each, switched by the server (`F<hh>`; per hub under Hubs > the hub > Radio band and channel, defaults under Settings > Hub). One firmware for both; `build-all.py --band us` only changes the band it starts on |
| **Panel** | 2.6" or 2.2", a setting since 1.2.0-86 (**Hubs > the hub's own panel > Panel**, sent as `E0`/`E1`; the 2.2" is untested). On since 1.1.1-82 (`HUB_DISPLAY 1`): the hub collects the picture in its flash and draws it while the PC is quiet (a full refresh, ~20 s) |
| **Power** | USB, through the adapter |
| **Firmware** | `ShelfKit-Firmware/probes/galileo` (build-all `galileo`) |
| **Release file** | `shelfkit-galileo-latest.hex` (application only; `shelfkit-galileo-us-latest.hex` from a `--band us` build) |
| **Flash with** | `python ShelfKit-Firmware/tooling/axsem-flasher.py Release/shelfkit-galileo-latest.hex -p COM3`, or the server's Flash button / MCP `shelfkit_flash_serial` |
| **Talks to** | Europa, Callisto: the tags on its band and profile |
| **Status** | **In service** (fw 1.3.0-97 on two of the three), 460800 baud negotiated by the server (DMA0 UART RX) |
| **Units** | Three: one on the PC (COM4, 1.3.0-97), one on the Raspberry Pi's serial pins (1.3.0-97), and Galileo-1 (1.2.0-91), moving from the PC to the Pi's USB |
| **Skill / deep docs** | `axsem-expert` skill; [`probes/galileo/README.md`](../../ShelfKit-Firmware/probes/galileo/README.md) (host protocol, banner flags, memory) |

Connecting one over USB, on a Raspberry Pi's pins or over Wi-Fi: [Connecting a hub](../hub/README.md).

The host protocol in full: windows (`N`), multicast (`M`), un-arm (`U`), one-shot wait (`W`),
radio profiles (`F`) and fast UART (`H4`/`H1`). The other hubs implement the base set
(`P V Q L G S B`) and say what they support in their banner.

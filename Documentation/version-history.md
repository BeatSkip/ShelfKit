# Version history

What changed in every firmware build, newest first. One counter, [`version.json`](../ShelfKit-Firmware/version.json), numbers the builds of all boards together, so a build often is for one board only.

- **Made on** is the commit the source was at. Nearly every build was made *before* its changes were committed; a few (47, 55) also carry changes from the commits just before this one.
- **In git** is the commit on `main` where `version.json` first reached that number. The changes are in there, or in the commits between the two.
- Sizes and checksums of every file: [build-log.md](../ShelfKit-Firmware/build-log.md). Server changes have no build number; they are in [Commits](#commits) and the release notes.
- Boards have the names they have now. Europa was called *Vusion* and Galileo *Vusion-Hub* until December 2026.

## Releases

A release has its own version, which is not the firmware's. Each file in it carries its own build number.

| Release | Commit | Firmware in it |
|---|---|---|
| [1.4.5](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.4.5) | the tag `v1.4.5`, 2026-12-28 | Ganymede 1.3.0-98; the rest as in 1.4.4. Pictures on Ganymede survive a weak signal. The server is the same as in 1.4.4 |
| [1.4.4](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.4.4) | the tag `v1.4.4`, 2026-12-28 | The same firmware as 1.4.3. Server: a faster page, compiled parts that arrive by themselves after an update, a check that updates break nothing |
| [1.4.3](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.4.3) | the tag `v1.4.3`, 2026-12-28 | Galileo 1.3.0-97; the rest as in 1.4.2. Server: faster, with compiled parts; the work channel; tags handed over to another ShelfKit; flashing over a Pi's pins in one go |
| [1.4.2](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.4.2) | the tag `v1.4.2`, 2026-12-27 | The same firmware as 1.4.1. Server: the Develop agent knows the ShelfKit system, `tag.server()` for apps, short names for USB hubs, Juno on the one serial port of an older Pi |
| [1.4.1](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.4.1) | the tag `v1.4.1`, 2026-12-27 | Juno and Ganymede 1.3.0-96; Callisto 1.3.0-94, Europa 1.3.0-93, Galileo 1.2.0-91, AXSDB 1.2.0-90, Hubble 1.1.1-76. Server: installer for Linux, updates from the page, hub types |
| [1.4.0](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.4.0) | the tag `v1.4.0`, 2026-12-27 | Callisto 1.3.0-94; Europa 1.3.0-93, Galileo 1.2.0-91, AXSDB 1.2.0-90, Juno and Hubble 1.1.1-76, Ganymede 1.1.1-72. Server only: screen sets, a layout per screen |
| [1.3.0](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.3.0) | [`0c18776`](https://github.com/BeatSkip/ShelfKit/commit/0c18776) 2026-12-26 | Europa 1.3.0-93, Galileo 1.2.0-91, AXSDB 1.2.0-90, Callisto 1.2.0-85, Juno and Hubble 1.1.1-76, Ganymede 1.1.1-72 |
| [1.2.0](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.2.0) | [`a262679`](https://github.com/BeatSkip/ShelfKit/commit/a262679) 2026-12-25 | Europa 1.2.0-92, Galileo 1.2.0-91, AXSDB 1.2.0-90, Callisto 1.2.0-85, Juno and Hubble 1.1.1-76, Ganymede 1.1.1-72 |
| [1.1.3](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.1.3) | [`44daf93`](https://github.com/BeatSkip/ShelfKit/commit/44daf93) 2026-12-25 | Europa and Callisto 1.2.0-85, Galileo 1.2.0-86, AXSDB 1.2.0-90, Juno and Hubble 1.1.1-76, Ganymede 1.1.1-72 |
| [1.1.2](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.1.2) | [`be1a597`](https://github.com/BeatSkip/ShelfKit/commit/be1a597) 2026-12-25 | Europa and Callisto 1.2.0-85, Galileo 1.2.0-86, AXSDB 1.2.0-90, Juno and Hubble 1.1.1-76, Ganymede 1.1.1-72 |
| [1.1.1](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.1.1) | [`a580d57`](https://github.com/BeatSkip/ShelfKit/commit/a580d57) 2026-12-25 | Europa and Callisto 1.2.0-85, Galileo 1.2.0-86, AXSDB 1.2.0-90, Juno and Hubble 1.1.1-76, Ganymede 1.1.1-72 |
| [1.1.0](https://github.com/BeatSkip/ShelfKit/releases/tag/v1.1.0) | [`93e4b98`](https://github.com/BeatSkip/ShelfKit/commit/93e4b98) 2026-12-25 | Europa and Callisto 1.2.0-85, Galileo 1.2.0-86, AXSDB 1.2.0-90, Juno and Hubble 1.1.1-76, Ganymede 1.1.1-72 |
| 1.0.0 (tag only) | [`efbdd4b`](https://github.com/BeatSkip/ShelfKit/commit/efbdd4b) 2026-10-25 | From before the build counter |

## Builds

### 1.3.0

2026-12-26. Quick, partial screen updates on Europa.

| Build | Date | For | What changed | Made on | In git |
|---|---|---|---|---|---|
| **102** | 2026-12-28 | AXSDB | **AXSDB catches a locked tag while it is awake.** Stock firmware sleeps nearly all the time, and a sleeping chip does not answer its debug interface; the adapter wanted 1.6 s of steady answers and so took minutes. It now keeps debug on, pulses PB3 to wake the chip, and erases at the first confirmed answer. Tried on two locked Europas ([axsdb.md](fleet/axsdb.md#status)). | [`6456b1f`](https://github.com/BeatSkip/ShelfKit/commit/6456b1f) with these changes | [`e3c3ff4`](https://github.com/BeatSkip/ShelfKit/commit/e3c3ff4) |
| **101** | 2026-12-28 | AXSDB | **AXSDB goes on by itself after an unlock.** It wanted the board to be gone for 0.8 s; after a quicker lift it ignored a tag that was ready (once for 71 s). A failed board can be pressed on again at once, a page is retried for longer, and the red LED flashes fast while only one of CLK and DATA touches. Tried on one locked Europa ([axsdb.md](fleet/axsdb.md#status)). | [`6456b1f`](https://github.com/BeatSkip/ShelfKit/commit/6456b1f) with these changes | [`e3c3ff4`](https://github.com/BeatSkip/ShelfKit/commit/e3c3ff4) |
| **100** | 2026-12-28 | AXSDB | AXSDB: debug lines in bulk mode (`B 2`, `bulk-flash.py --debug`): why each attempt to connect failed and which pins touch. | [`6456b1f`](https://github.com/BeatSkip/ShelfKit/commit/6456b1f) with these changes | [`e3c3ff4`](https://github.com/BeatSkip/ShelfKit/commit/e3c3ff4) |
| **99** | 2026-12-28 | AXSDB | **AXSDB reads locked tags at a safe clock.** It looked for a chip at 15 MHz, which through pogo pins went wrong in about four of five tries, so the LED flashed and it started over. Finding and unlocking now run at 3.75 MHz, and one missed answer no longer starts it over. Writing still takes the fastest clock that works. Three locked Europas erased and flashed with it; pogo pins that do not touch well still take several presses ([axsdb.md](fleet/axsdb.md#status)). | [`39afec1`](https://github.com/BeatSkip/ShelfKit/commit/39afec1) with these changes | [`386df2d`](https://github.com/BeatSkip/ShelfKit/commit/386df2d) |
| **98** | 2026-12-28 | Ganymede | **A picture survives a weak signal.** When the hub misses an ACK, the server sends the whole batch of 16 blocks again. Ganymede took a block it already had for an error and dropped the picture ("did not arrive in one piece"); it skips it now, as Europa does. Tested with the real decoder on a PC (`tests/ganymede_repeat_test.py`), and in use on Ganymede-B0CD: updated over the air and a picture shown at about -99 dBm. | after [`7278942`](https://github.com/BeatSkip/ShelfKit/commit/7278942) | [`6d972db`](https://github.com/BeatSkip/ShelfKit/commit/6d972db) |
| **97** | 2026-12-28 | Galileo, Juno, Mariner, Voyager | **A hub no longer confirms packets of tags that aren't its own.** With `own=1` it already left their check-ins alone, but still sent an ACK for their other packets, on top of the ACK of the hub they belong to. Locking and long transfers failed on that when two ShelfKits were in range. In use on two Galileos; the other three are only compiled. Some unrecorded test builds of Ganymede also called themselves 1.3.0-97. | after [`9ef038e`](https://github.com/BeatSkip/ShelfKit/commit/9ef038e) | [`1e92bb7`](https://github.com/BeatSkip/ShelfKit/commit/1e92bb7) |
| **96** | 2026-12-27 | Ganymede, Juno | **Juno no longer passes on damaged packets.** When it began to send while a packet came in, the cut-off start stayed in its receive buffer and the next packet was glued to it. Measured with Ganymede-B0CD, Juno sending through the tag's stream: 4 of 2,057 packets damaged before, 0 of 6,382 after. **Ganymede waits up to 90 s for a refresh** instead of 60: below about 15 °C the panel's own waveform takes about 57 s. Not tried in the cold. | [`039139b`](https://github.com/BeatSkip/ShelfKit/commit/039139b) | [`968fd61`](https://github.com/BeatSkip/ShelfKit/commit/968fd61) |
| **95** | 2026-12-27 | Ganymede, Juno, Mariner | **Ganymede wakes for a phone**, as Europa does: a check-in at once and one 5 s later, or never in battery saver ([how](ganymede-bringup.md#a-phone-wakes-the-tag)). **Juno and Mariner pass on a tag's settings, taps and battery load** (`radio= pf= sag= temp= esag=`), as Galileo does; without that the server cannot see a tap. Tried on Ganymede-B0CD with Juno-2; Mariner is only compiled. The `-full-` image of Ganymede is still the older build. | [`88c11fe`](https://github.com/BeatSkip/ShelfKit/commit/88c11fe) | [`d57e88e`](https://github.com/BeatSkip/ShelfKit/commit/d57e88e) |
| **94** | 2026-12-26 | Callisto, Ganymede, Juno, Voyager | The other boards catch up with 1.2.0. **Callisto and Ganymede can be locked** ([wireless-security.md](wireless-security.md)). **Juno and Voyager answer only the tags on the server's list** (`own=1`), as Galileo does since 91. Since tried on Callisto by a user in the US: nine of nine updates over the air, locking, and the 2.2" panel on a hub. Not yet on Ganymede, Juno or Voyager. The `-full-` images for a first flash are still the older builds. | [`9b3aedb`](https://github.com/BeatSkip/ShelfKit/commit/9b3aedb) | [`dabd34c`](https://github.com/BeatSkip/ShelfKit/commit/dabd34c) |
| **93** | 2026-12-26 | Europa | **Europa: partial refresh.** A small change in black and white takes about 2 s instead of 15, without flashing; the server decides when ([partial-refresh.md](partial-refresh.md)). Tried on one unlocked tag with a test build of the same source; on a locked tag only in simulation. | [`500ed80`](https://github.com/BeatSkip/ShelfKit/commit/500ed80) | [`0c18776`](https://github.com/BeatSkip/ShelfKit/commit/0c18776) |

### 1.2.0

2026-12-23 to 2026-12-25. Radio band as a setting, bulk flashing, and tags that can be locked to their owner.

| Build | Date | For | What changed | Made on | In git |
|---|---|---|---|---|---|
| **92** | 2026-12-25 | Europa | **Europa: locking works.** The random numbers for the key exchange now come from the noise generator on a clock that runs; on 91 a tag could not make a key. First build a tag can be locked with. | [`44daf93`](https://github.com/BeatSkip/ShelfKit/commit/44daf93) | [`a262679`](https://github.com/BeatSkip/ShelfKit/commit/a262679) |
| **91** | 2026-12-25 | Europa, Galileo | **Europa: key exchange**, and proofs on commands, pictures and firmware ([wireless-security.md](wireless-security.md)). **Galileo: answers only the tags on the server's list** (`O` command, `own=1` in the banner). | [`44daf93`](https://github.com/BeatSkip/ShelfKit/commit/44daf93) | [`a262679`](https://github.com/BeatSkip/ShelfKit/commit/a262679) |
| **90** | 2026-12-23 | AXSDB | **AXSDB: bulk flashing.** The adapter finds, flashes and checks board after board, with its LEDs as status. The build that went into use. | [`5cf5925`](https://github.com/BeatSkip/ShelfKit/commit/5cf5925) | [`8a46694`](https://github.com/BeatSkip/ShelfKit/commit/8a46694) |
| **89** | 2026-12-23 | AXSDB | AXSDB: step towards bulk flashing, not described separately. | [`5cf5925`](https://github.com/BeatSkip/ShelfKit/commit/5cf5925) | [`8a46694`](https://github.com/BeatSkip/ShelfKit/commit/8a46694) |
| **88** | 2026-12-23 | AXSDB | AXSDB: step towards bulk flashing, not described separately. | [`5cf5925`](https://github.com/BeatSkip/ShelfKit/commit/5cf5925) | [`8a46694`](https://github.com/BeatSkip/ShelfKit/commit/8a46694) |
| **87** | 2026-12-23 | AXSDB | AXSDB: first bulk flashing build. | [`5cf5925`](https://github.com/BeatSkip/ShelfKit/commit/5cf5925) | [`8a46694`](https://github.com/BeatSkip/ShelfKit/commit/8a46694) |
| **86** | 2026-12-23 | Galileo | **Galileo drives a 2.6" or a 2.2" panel**, a setting (`E0`/`E1`, `panel=` in the banner). | [`ea30a5c`](https://github.com/BeatSkip/ShelfKit/commit/ea30a5c) | [`5cf5925`](https://github.com/BeatSkip/ShelfKit/commit/5cf5925) |
| **85** | 2026-12-23 | Europa, Callisto, Galileo, AX8052 bootloader | **868 or 915 MHz is a setting** of Europa, Callisto and Galileo (`band=` in the banner). Panel drivers in files of their own, Callisto in the normal build with its own first-flash image. | [`726c15c`](https://github.com/BeatSkip/ShelfKit/commit/726c15c) | [`ea30a5c`](https://github.com/BeatSkip/ShelfKit/commit/ea30a5c) |

### 1.1.1

2026-12-15 to 2026-12-21. New boards: Ganymede, Callisto and AXSDB. Europa's sleep current fixed.

| Build | Date | For | What changed | Made on | In git |
|---|---|---|---|---|---|
| **84** | 2026-12-21 | Callisto | **Callisto**, the US 2.2" tag on 915 MHz: first build. Port by Mark Arvidson. | [`61bb60e`](https://github.com/BeatSkip/ShelfKit/commit/61bb60e) | [`76e3da0`](https://github.com/BeatSkip/ShelfKit/commit/76e3da0) |
| **83** | 2026-12-21 | Europa, Galileo, AX8052 bootloader | Same source as 82, with the bootloader, so there is a first-flash image too. This is the one that went on the devices. | [`abb95be`](https://github.com/BeatSkip/ShelfKit/commit/abb95be) | [`61bb60e`](https://github.com/BeatSkip/ShelfKit/commit/61bb60e) |
| **82** | 2026-12-21 | Europa, Galileo | **Europa: NFC tap without holding the power rail**, about 400 → 18 µA in Sleep on the meter. **Galileo: its own panel works on an unmodified board** and is on by default; image buffer overflow fixed, which had made the hub fall back to 115200 baud. | [`abb95be`](https://github.com/BeatSkip/ShelfKit/commit/abb95be) | [`61bb60e`](https://github.com/BeatSkip/ShelfKit/commit/61bb60e) |
| **81** | 2026-12-21 | AXSDB | AXSDB: keeps PB3 high while idle. | [`d35e801`](https://github.com/BeatSkip/ShelfKit/commit/d35e801) | [`abb95be`](https://github.com/BeatSkip/ShelfKit/commit/abb95be) |
| **80** | 2026-12-21 | AXSDB | **AXSDB: protocol v2**, binary with a faster transceiver. Whole Europa erased, written and checked in 2.5 s. | [`f314609`](https://github.com/BeatSkip/ShelfKit/commit/f314609) | [`d35e801`](https://github.com/BeatSkip/ShelfKit/commit/d35e801) |
| **79** | 2026-12-21 | AXSDB | AXSDB: step towards protocol v2, not described separately. | [`f314609`](https://github.com/BeatSkip/ShelfKit/commit/f314609) | [`d35e801`](https://github.com/BeatSkip/ShelfKit/commit/d35e801) |
| **78** | 2026-12-21 | AXSDB | AXSDB: first protocol v2 build. | [`f314609`](https://github.com/BeatSkip/ShelfKit/commit/f314609) | [`d35e801`](https://github.com/BeatSkip/ShelfKit/commit/d35e801) |
| **77** | 2026-12-20 | AXSDB | **AXSDB**, a debug and flash adapter on an RP2350: first build. | [`b2e8800`](https://github.com/BeatSkip/ShelfKit/commit/b2e8800) | [`d705fd5`](https://github.com/BeatSkip/ShelfKit/commit/d705fd5) |
| **76** | 2026-12-20 | Europa, Galileo, AX8052 bootloader, Io, Io probe, Mariner, Juno, Saturn, Hubble | One number for all boards again. Joins the Europa sleep fix (73) with the Juno work (73 to 75). | [`bf1dcb1`](https://github.com/BeatSkip/ShelfKit/commit/bf1dcb1) | [`b2e8800`](https://github.com/BeatSkip/ShelfKit/commit/b2e8800) |
| **73** | 2026-12-20 | Europa, Galileo, AX8052 bootloader, Io, Io probe, Mariner, Juno, Saturn, Hubble | **Europa: Sleep went from about 486 to 2 µA.** A clock calibration kept the 20 MHz oscillator running. Also a leak through the NFC select pin (−39.5 µA), a new small radio driver, and code down from 42.6 to 27.4 KB. First logged Europa build that says which board it is and refuses firmware for another one. Galileo got smaller too. *This number was used twice.* | [`1a7eb07`](https://github.com/BeatSkip/ShelfKit/commit/1a7eb07) | [`bf1dcb1`](https://github.com/BeatSkip/ShelfKit/commit/bf1dcb1) |
| **75** | 2026-12-17 | Juno | Juno: last of three steps, and the one that went on both sticks. See 73. | [`1a7eb07`](https://github.com/BeatSkip/ShelfKit/commit/1a7eb07) | [`b2e8800`](https://github.com/BeatSkip/ShelfKit/commit/b2e8800) |
| **74** | 2026-12-17 | Juno | Juno: second of three steps. See 73. | [`1a7eb07`](https://github.com/BeatSkip/ShelfKit/commit/1a7eb07) | [`b2e8800`](https://github.com/BeatSkip/ShelfKit/commit/b2e8800) |
| **73** | 2026-12-17 | Juno | **Juno: serial link on the side pins** next to USB, and quieter LEDs: green at start-up only, red on a fault only. | [`1a7eb07`](https://github.com/BeatSkip/ShelfKit/commit/1a7eb07) | [`b2e8800`](https://github.com/BeatSkip/ShelfKit/commit/b2e8800) |
| **72** | 2026-12-17 | Ganymede, EFR32 bootloader | **Ganymede: says why it did not show a picture**: wrong size, or a transfer that broke off. | [`f377da0`](https://github.com/BeatSkip/ShelfKit/commit/f377da0) | [`708c6e8`](https://github.com/BeatSkip/ShelfKit/commit/708c6e8) |
| **71** | 2026-12-15 | Hubble, Juno, Voyager | Hubble: 10 Ω shunt, so finer readings. Juno, Hubble and Voyager: their own USB name and serial number. | [`6b85a01`](https://github.com/BeatSkip/ShelfKit/commit/6b85a01) | [`dbeadbb`](https://github.com/BeatSkip/ShelfKit/commit/dbeadbb) |
| **70** | 2026-12-15 | Ganymede, EFR32 bootloader | Ganymede: second bring-up build, the one tag B0CD was first flashed with. (Notes from that week also mention Europa and Galileo on 1.1.1-70. The log does not list those.) | [`dd4efdd`](https://github.com/BeatSkip/ShelfKit/commit/dd4efdd) | [`6b85a01`](https://github.com/BeatSkip/ShelfKit/commit/6b85a01) |
| **69** | 2026-12-15 | Ganymede, EFR32 bootloader | **Ganymede**, the 7.4" four-colour tag: first build. Radio, compressed colour pictures, sleep, and its own bootloader with wireless updates. | [`dd4efdd`](https://github.com/BeatSkip/ShelfKit/commit/dd4efdd) | [`6b85a01`](https://github.com/BeatSkip/ShelfKit/commit/6b85a01) |

### 1.1.0

2026-11-11 to 2026-12-14. Real Sleep, NFC links, faster and parallel transfers.

| Build | Date | For | What changed | Made on | In git |
|---|---|---|---|---|---|
| **68** | 2026-12-14 | Europa, Galileo | Europa: the panel's busy signal is read from the right place (every refresh had reported "did not react"), and no pull-up leak or power glitch around the panel and flash. Galileo: the same busy fix. | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) | [`d4442fe`](https://github.com/BeatSkip/ShelfKit/commit/d4442fe) |
| **67** | 2026-12-14 | Galileo, Europa | Europa: acknowledges a window before it unpacks the picture (about 0.5 s), so the hub no longer gives up on the last frame. | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) | [`d4442fe`](https://github.com/BeatSkip/ShelfKit/commit/d4442fe) |
| **66** | 2026-12-14 | Galileo, Europa | Galileo: serial input through hardware DMA, so nothing is lost at 460800 baud during radio traffic. | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) | [`d4442fe`](https://github.com/BeatSkip/ShelfKit/commit/d4442fe) |
| **65** | 2026-12-14 | Galileo, Europa | Galileo: windowed sends work (they failed with `ERR send`), and better error lines. | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) | [`d4442fe`](https://github.com/BeatSkip/ShelfKit/commit/d4442fe) |
| **64** | 2026-12-14 | Galileo, Europa | **Galileo: serial link four times as fast** (460800 baud), agreed on with the server, falling back by itself. | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) | [`d4442fe`](https://github.com/BeatSkip/ShelfKit/commit/d4442fe) |
| **63** | 2026-12-13 | Europa, Galileo, AX8052 bootloader | **Faster transfers and radio profiles**: 128-byte frames in windows, seven profiles, one firmware update to many tags at once. Better battery readings, with load and temperature. | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) | [`d4442fe`](https://github.com/BeatSkip/ShelfKit/commit/d4442fe) |
| **62** | 2026-12-13 | Europa, Galileo, AX8052 bootloader | **Europa: NFC tap or battery saver**, a setting. Galileo: own panel off, because it shares a pin with the serial input. | [`19145a4`](https://github.com/BeatSkip/ShelfKit/commit/19145a4) | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) |
| **61** | 2026-12-13 | Europa, Galileo, AX8052 bootloader | **Galileo: several transfers side by side**: disarm and wait commands, 32 tags at once, panel refresh in the background. | [`19145a4`](https://github.com/BeatSkip/ShelfKit/commit/19145a4) | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) |
| **60** | 2026-12-13 | Europa, AX8052 bootloader | Rebuild by accident, replaced by 61. | [`19145a4`](https://github.com/BeatSkip/ShelfKit/commit/19145a4) | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) |
| **59** | 2026-12-13 | Europa, AX8052 bootloader | Hub left out by mistake, replaced by 61. | [`19145a4`](https://github.com/BeatSkip/ShelfKit/commit/19145a4) | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) |
| **58** | 2026-12-13 | Europa | Comparison build C for the power study: 56 with the power rail off between uses and no NFC tap. | [`19145a4`](https://github.com/BeatSkip/ShelfKit/commit/19145a4) | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) |
| **57** | 2026-12-13 | Europa | Comparison build B for the power study: 56 with a shorter radio preamble. | [`19145a4`](https://github.com/BeatSkip/ShelfKit/commit/19145a4) | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) |
| **56** | 2026-12-13 | Europa, Galileo, AX8052 bootloader | **Europa: lower current**: flash chip and panel in deep sleep, a much shorter clock calibration after each wake, log off, less memory used. | [`19145a4`](https://github.com/BeatSkip/ShelfKit/commit/19145a4) | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) |
| **55** | 2026-11-22 | Europa, Galileo, AX8052 bootloader | **Galileo: the green LED can be switched off** (`G0`/`G1`), and its panel can be reset without the reset wire. Europa: no change noted. | [`81a1ecf`](https://github.com/BeatSkip/ShelfKit/commit/81a1ecf) | [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) |
| **54** | 2026-11-15 | Europa, Galileo, AX8052 bootloader | **Europa: the server writes the NFC link over the radio**, and the tag no longer wipes it at start-up. | [`832c046`](https://github.com/BeatSkip/ShelfKit/commit/832c046) | [`7bd1e6b`](https://github.com/BeatSkip/ShelfKit/commit/7bd1e6b) |
| **53** | 2026-11-15 | Europa, Galileo, AX8052 bootloader | No firmware change: same source as 51. | [`9b991fb`](https://github.com/BeatSkip/ShelfKit/commit/9b991fb) | [`832c046`](https://github.com/BeatSkip/ShelfKit/commit/832c046) |
| **52** | 2026-11-14 | Europa, Galileo, AX8052 bootloader | No firmware change: same source as 51. | [`9b991fb`](https://github.com/BeatSkip/ShelfKit/commit/9b991fb) | [`832c046`](https://github.com/BeatSkip/ShelfKit/commit/832c046) |
| **51** | 2026-11-14 | Europa, Galileo, AX8052 bootloader | Europa: the rail stays on after a picture (chips had been drawing milliamps through their pins), and it reports how its last refresh went. | [`cd64ba5`](https://github.com/BeatSkip/ShelfKit/commit/cd64ba5) | [`9b991fb`](https://github.com/BeatSkip/ShelfKit/commit/9b991fb) |
| **50** | 2026-11-14 | Europa, Galileo, AX8052 bootloader | No firmware change noted: same size as 49. The mA drain that 51 fixes was seen on this build. | [`cd64ba5`](https://github.com/BeatSkip/ShelfKit/commit/cd64ba5) | [`9b991fb`](https://github.com/BeatSkip/ShelfKit/commit/9b991fb) |
| **49** | 2026-11-14 | Europa, Galileo, AX8052 bootloader | **Europa: no longer hangs after showing a picture.** Sleep had switched off the connection to the panel, and the tag waited for it for ever at full current. | [`eb765f4`](https://github.com/BeatSkip/ShelfKit/commit/eb765f4) | [`71abdc8`](https://github.com/BeatSkip/ShelfKit/commit/71abdc8) |
| **48** | 2026-11-14 | Europa, Galileo, AX8052 bootloader | Same size as 47, no change noted. | [`eb765f4`](https://github.com/BeatSkip/ShelfKit/commit/eb765f4) | [`71abdc8`](https://github.com/BeatSkip/ShelfKit/commit/71abdc8) |
| **47** | 2026-11-14 | Europa, Galileo, AX8052 bootloader | **Europa: the check-in interval is a setting**, sent over the radio and kept on the tag. Had the hang that 49 fixes. Galileo remembers 32 waiting tags instead of 4 (in this build, 48 or 49; the log does not say which). | [`eb765f4`](https://github.com/BeatSkip/ShelfKit/commit/eb765f4) | [`71abdc8`](https://github.com/BeatSkip/ShelfKit/commit/71abdc8) |
| **46** | 2026-11-14 | Europa, Galileo, AX8052 bootloader | **Europa: real Sleep that wakes up again.** Sleep restarts in the bootloader, which now hands back to the tag's program (needs the new bootloader). No Sleep while the receiver is on, and no crash on the first picture after a Sleep. | [`ca55e1e`](https://github.com/BeatSkip/ShelfKit/commit/ca55e1e) | [`0b4bac3`](https://github.com/BeatSkip/ShelfKit/commit/0b4bac3) |
| **45** | 2026-11-14 | Europa, Galileo, AX8052 bootloader | Europa and Galileo: unused radio modes left out, about 18 KB less in the file. Still crashed on the first picture after a Sleep. | [`ca55e1e`](https://github.com/BeatSkip/ShelfKit/commit/ca55e1e) | [`0b4bac3`](https://github.com/BeatSkip/ShelfKit/commit/0b4bac3) |
| **44** | 2026-11-14 | Europa, Galileo, AX8052 bootloader | Europa: first try at real Sleep with the new bootloader. Went deaf in the middle of a transfer. | [`ca55e1e`](https://github.com/BeatSkip/ShelfKit/commit/ca55e1e) | [`0b4bac3`](https://github.com/BeatSkip/ShelfKit/commit/0b4bac3) |
| **43** | 2026-11-13 | Europa, Galileo, AX8052 bootloader | Europa: the oscillator fix from build 38 becomes the normal build, with the sleep fix off. | [`64aaf91`](https://github.com/BeatSkip/ShelfKit/commit/64aaf91) | [`ac0af6b`](https://github.com/BeatSkip/ShelfKit/commit/ac0af6b) |
| **42** | 2026-11-13 | Europa, AX8052 bootloader | Comparison build D with the bootloader, for a test over the serial cable. | [`13752fa`](https://github.com/BeatSkip/ShelfKit/commit/13752fa) | [`64aaf91`](https://github.com/BeatSkip/ShelfKit/commit/64aaf91) |
| **41** | 2026-11-13 | Europa | Comparison build E: both fixes, no NFC. Not flashed. | [`13752fa`](https://github.com/BeatSkip/ShelfKit/commit/13752fa) | [`64aaf91`](https://github.com/BeatSkip/ShelfKit/commit/64aaf91) |
| **40** | 2026-11-13 | Europa | Comparison build D: both fixes. The tag stopped after its first Sleep. | [`13752fa`](https://github.com/BeatSkip/ShelfKit/commit/13752fa) | [`64aaf91`](https://github.com/BeatSkip/ShelfKit/commit/64aaf91) |
| **39** | 2026-11-13 | Europa | Comparison build C: sleep fix only. The tag stopped after its first Sleep. | [`13752fa`](https://github.com/BeatSkip/ShelfKit/commit/13752fa) | [`64aaf91`](https://github.com/BeatSkip/ShelfKit/commit/64aaf91) |
| **38** | 2026-11-13 | Europa | **Comparison build B: oscillator fix only.** The big drain was gone: a crystal oscillator without a crystal had been forced on. | [`13752fa`](https://github.com/BeatSkip/ShelfKit/commit/13752fa) | [`64aaf91`](https://github.com/BeatSkip/ShelfKit/commit/64aaf91) |
| **37** | 2026-11-13 | Europa | Comparison build A: neither fix, to compare with. A battery lasted less than a day. | [`13752fa`](https://github.com/BeatSkip/ShelfKit/commit/13752fa) | [`64aaf91`](https://github.com/BeatSkip/ShelfKit/commit/64aaf91) |
| **36** | 2026-11-11 | Europa, Galileo, AX8052 bootloader | Rebuild of 35 after it went into git. No firmware change found. | [`27287e6`](https://github.com/BeatSkip/ShelfKit/commit/27287e6) | [`0f9d264`](https://github.com/BeatSkip/ShelfKit/commit/0f9d264) |
| **35** | 2026-11-11 | Europa, Galileo, AX8052 bootloader | **Galileo: a repeated check-in gets the same answer**, and the LED flash no longer makes it miss commands. **Europa:** reports its version after every restart, measures the battery before the radio is on, and gives phones an empty NFC link. | [`d1c8da5`](https://github.com/BeatSkip/ShelfKit/commit/d1c8da5) | [`27287e6`](https://github.com/BeatSkip/ShelfKit/commit/27287e6) |
| **34** | 2026-11-11 | Europa, Galileo, AX8052 bootloader | The same as 35, numbered 1.2.0 by mistake. | [`d1c8da5`](https://github.com/BeatSkip/ShelfKit/commit/d1c8da5) | [`27287e6`](https://github.com/BeatSkip/ShelfKit/commit/27287e6) |
| **33** | 2026-11-11 | not known | See 32. |  | [`27287e6`](https://github.com/BeatSkip/ShelfKit/commit/27287e6) |
| **32** | 2026-11-11 | not known | Not in the log: the rows were lost when `version.json` was restored from git. Two tags did run 1.1.0-32. |  | [`27287e6`](https://github.com/BeatSkip/ShelfKit/commit/27287e6) |

### 1.0.0

2026-11-09 to 2026-11-11. The first numbered builds that worked.

| Build | Date | For | What changed | Made on | In git |
|---|---|---|---|---|---|
| **31** | 2026-11-11 | Europa, Galileo, AX8052 bootloader | Work towards 35. Made after the counter had been put back by mistake. | [`d1c8da5`](https://github.com/BeatSkip/ShelfKit/commit/d1c8da5) | [`27287e6`](https://github.com/BeatSkip/ShelfKit/commit/27287e6) |
| **30** | 2026-11-10 | Europa, Galileo, AX8052 bootloader | **Europa: estimates its own current and battery life** from the time spent in each state. | [`5951d28`](https://github.com/BeatSkip/ShelfKit/commit/5951d28) | [`d1c8da5`](https://github.com/BeatSkip/ShelfKit/commit/d1c8da5) |
| **5–29** | 2026-11-09 to 2026-11-10 | Europa, Galileo, AX8052 bootloader | 25 builds in under two hours, looking for a tag that stopped after an NFC tap with its log off. Not described one by one. 29 is the one that worked: **the firmware knows its version**, a tapped tag reports it with its power figures, and short waits around the radio's sleep replaced the time the log used to take. | [`3b065a0`](https://github.com/BeatSkip/ShelfKit/commit/3b065a0) | [`5951d28`](https://github.com/BeatSkip/ShelfKit/commit/5951d28) |

### 0.0.1

2026-11-09. Trying out the numbering.

Builds 1 to 4, for Europa, Galileo and the bootloader, made on [`3b065a0`](https://github.com/BeatSkip/ShelfKit/commit/3b065a0) and in git with [`5951d28`](https://github.com/BeatSkip/ShelfKit/commit/5951d28). Nobody wrote down what changed between them; the version number itself was new.

## Commits

Every commit on `main` since the counter started, newest first, with the number in `version.json` at that point. Where the number does not change, there was no new firmware build.

| Commit | Date | Build | What it says |
|---|---|---|---|
| [`0c18776`](https://github.com/BeatSkip/ShelfKit/commit/0c18776) | 2026-12-26 | 1.3.0-93 | ShelfKit 1.3.0: quick, partial screen updates on Europa |
| [`500ed80`](https://github.com/BeatSkip/ShelfKit/commit/500ed80) | 2026-12-26 | 1.2.0-92 | Webhooks, links to MQTT topics and web addresses, and a queue that survives a restart |
| [`a262679`](https://github.com/BeatSkip/ShelfKit/commit/a262679) | 2026-12-25 | 1.2.0-92 | ShelfKit 1.2.0: Home Assistant and Gladys, tags locked to their owner, reliable transfers with several hubs |
| [`44daf93`](https://github.com/BeatSkip/ShelfKit/commit/44daf93) | 2026-12-25 | 1.2.0-90 | Templates UI: inline rename, AI activity trace and Stop; add Google Antigravity |
| [`be1a597`](https://github.com/BeatSkip/ShelfKit/commit/be1a597) | 2026-12-25 | 1.2.0-90 | AI chats: model picker with favourites and search; one Enabled switch per service |
| [`a580d57`](https://github.com/BeatSkip/ShelfKit/commit/a580d57) | 2026-12-25 | 1.2.0-90 | Merge PR #3: medicine reminders and slogan as bundled apps |
| [`1cee1af`](https://github.com/BeatSkip/ShelfKit/commit/1cee1af) | 2026-12-22 | 1.2.0-86 | Apps: meds (medicine reminders, large print) and slogan |
| [`93e4b98`](https://github.com/BeatSkip/ShelfKit/commit/93e4b98) | 2026-12-25 | 1.2.0-90 | Hubs: own order, enable/disable and Connect all; model and effort picker in the AI chats |
| [`69865f0`](https://github.com/BeatSkip/ShelfKit/commit/69865f0) | 2026-12-25 | 1.2.0-90 | AI services: Claude Code and Mistral Vibe on the owner's own plan, without a key |
| [`d858a6e`](https://github.com/BeatSkip/ShelfKit/commit/d858a6e) | 2026-12-25 | 1.2.0-90 | Fleet: Update firmware gives each selected tag the newest build for its own board |
| [`2b3b13b`](https://github.com/BeatSkip/ShelfKit/commit/2b3b13b) | 2026-12-25 | 1.2.0-90 | Templates screen, a tabbed tag inspector, pictures and links in the AI chats |
| [`8a46694`](https://github.com/BeatSkip/ShelfKit/commit/8a46694) | 2026-12-25 | 1.2.0-90 | Firmware 1.2.0-90: AXSDB bulk flashing |
| [`938851f`](https://github.com/BeatSkip/ShelfKit/commit/938851f) | 2026-12-25 | 1.2.0-86 | Hubs: each hub can have its own radio band and channel |
| [`5cf5925`](https://github.com/BeatSkip/ShelfKit/commit/5cf5925) | 2026-12-23 | 1.2.0-86 | Firmware 1.2.0-86: Galileo drives the 2.6" or the 2.2" panel, a setting |
| [`ea30a5c`](https://github.com/BeatSkip/ShelfKit/commit/ea30a5c) | 2026-12-23 | 1.2.0-85 | Firmware 1.2.0-85: Callisto panel and label, radio band as a setting |
| [`726c15c`](https://github.com/BeatSkip/ShelfKit/commit/726c15c) | 2026-12-23 | 1.1.1-84 | Merge Mark Arvidson's Callisto port (US Vusion 2.2" tag, 915 MHz) |
| [`1181100`](https://github.com/BeatSkip/ShelfKit/commit/1181100) | 2026-12-21 | 1.1.1-84 | Callisto: fleet page, fleet tables, skill and agent notes |
| [`76e3da0`](https://github.com/BeatSkip/ShelfKit/commit/76e3da0) | 2026-12-21 | 1.1.1-84 | Callisto: US Vusion 2.2" target (915 MHz band, Pervasive 2.2" panel) |
| [`61bb60e`](https://github.com/BeatSkip/ShelfKit/commit/61bb60e) | 2026-12-21 | 1.1.1-83 | Record firmware 1.1.1-83 (Europa, Galileo, bootloader) |
| [`abb95be`](https://github.com/BeatSkip/ShelfKit/commit/abb95be) | 2026-12-21 | 1.1.1-81 | Europa NFC tap without the held rail, hub panel on, sharper service labels |
| [`d35e801`](https://github.com/BeatSkip/ShelfKit/commit/d35e801) | 2026-12-21 | 1.1.1-80 | Optimize RP2350 AXSDB flasher with v2 binary protocol and fast PIO transceiver |
| [`f314609`](https://github.com/BeatSkip/ShelfKit/commit/f314609) | 2026-12-21 | 1.1.1-77 | updated skills |
| [`d705fd5`](https://github.com/BeatSkip/ShelfKit/commit/d705fd5) | 2026-12-21 | 1.1.1-77 | Add RP2350 AXSDB debug adapter and server flashing |
| [`b2e8800`](https://github.com/BeatSkip/ShelfKit/commit/b2e8800) | 2026-12-20 | 1.1.1-76 | Merge Juno UART side pins, quieter LEDs, and hub rename from europa-power-study-juno-uart, record fw 1.1.1-76 |
| [`bf1dcb1`](https://github.com/BeatSkip/ShelfKit/commit/bf1dcb1) | 2026-12-20 | 1.1.1-73 | Fix AX8052 ~465 uA Sleep bug, optimize Europa architecture, calibrate power model, record fw 1.1.1-73 |
| [`1a7eb07`](https://github.com/BeatSkip/ShelfKit/commit/1a7eb07) | 2026-12-17 | 1.1.1-72 | Move ShelfKit-Portable off main |
| [`a112c8c`](https://github.com/BeatSkip/ShelfKit/commit/a112c8c) | 2026-12-17 | 1.1.1-72 | Add ShelfKit-Portable (BLE Ganymede firmware, Android app, and server OTA support) |
| [`708c6e8`](https://github.com/BeatSkip/ShelfKit/commit/708c6e8) | 2026-12-17 | 1.1.1-72 | Tell AI agents about the project and the shelfkit MCP, fix setup.cmd, record fw 1.1.1-72 |
| [`f377da0`](https://github.com/BeatSkip/ShelfKit/commit/f377da0) | 2026-12-17 | 1.1.1-71 | Install apps from a git link, typed app settings, bundled fonts, and show when a tag dropped its picture |
| [`f07fa90`](https://github.com/BeatSkip/ShelfKit/commit/f07fa90) | 2026-12-17 | 1.1.1-71 | Fix Ganymede getting Europa images, wide tags on the Fleet screen, and a setup script |
| [`fdd5cbb`](https://github.com/BeatSkip/ShelfKit/commit/fdd5cbb) | 2026-12-15 | 1.1.1-71 | Fix Europa PB1 sleep leak, auto-reopen hub ports on restart, and log Hubble power study |
| [`dbeadbb`](https://github.com/BeatSkip/ShelfKit/commit/dbeadbb) | 2026-12-15 | 1.1.1-71 | Add multi-hub support, Windows USB codenames, and Hubble 10R bring-up (fw 1.1.1-71) |
| [`6b85a01`](https://github.com/BeatSkip/ShelfKit/commit/6b85a01) | 2026-12-15 | 1.1.1-70 | Ganymede 7.4-inch BWRY firmware, EFR32FG22 OTA bootloader, multi-colour ECO and planet/moon service tags |
| [`dd4efdd`](https://github.com/BeatSkip/ShelfKit/commit/dd4efdd) | 2026-12-15 | 1.1.0-68 | Fleet layout: folders, build targets and release files named after the fleet |
| [`5584b51`](https://github.com/BeatSkip/ShelfKit/commit/5584b51) | 2026-12-15 | 1.1.0-68 | Board IDs: one byte per board, sent by tags, enforced for OTA |
| [`ae10fef`](https://github.com/BeatSkip/ShelfKit/commit/ae10fef) | 2026-12-15 | 1.1.0-68 | Fleet naming scheme: Documentation/fleet, shelfkit-fleet skill, build-all aliases |
| [`ee9bf52`](https://github.com/BeatSkip/ShelfKit/commit/ee9bf52) | 2026-12-15 | 1.1.0-68 | RP2350 hub (CC2500 + CC1101), hubs/ folder, CH552 power meter |
| [`d4442fe`](https://github.com/BeatSkip/ShelfKit/commit/d4442fe) | 2026-12-14 | 1.1.0-68 | Radio profiles, windowed/multicast transfers, 460800 DMA0 hub UART, tag power/EPD_BUSY fixes, MCP server & supervisor |
| [`de87f1b`](https://github.com/BeatSkip/ShelfKit/commit/de87f1b) | 2026-12-13 | 1.1.0-62 | Parallel pushes, power mode switch, hub panel off, start scripts |
| [`19145a4`](https://github.com/BeatSkip/ShelfKit/commit/19145a4) | 2026-12-13 | 1.1.0-54 | Texas CC2510/CC2531 firmware, G1 4.4" label, V300 notes, Axsem power fixes |
| [`dfb8d65`](https://github.com/BeatSkip/ShelfKit/commit/dfb8d65) | 2026-11-22 | 1.1.0-54 | Hubs: remove a hub and add one with a serial-port picker; list /dev/serial0 |
| [`d005abb`](https://github.com/BeatSkip/ShelfKit/commit/d005abb) | 2026-11-22 | 1.1.0-54 | Settings > Raspberry Pi GPIO: reset/BOOT pins per pane, only on a Pi |
| [`81a1ecf`](https://github.com/BeatSkip/ShelfKit/commit/81a1ecf) | 2026-11-22 | 1.1.0-54 | Reset and BOOT on Raspberry Pi GPIO pins instead of RTS/DTR |
| [`45f0102`](https://github.com/BeatSkip/ShelfKit/commit/45f0102) | 2026-11-22 | 1.1.0-54 | Hub panel: SPI soft reset; landscape fleet view with a server stats line |
| [`fc6f403`](https://github.com/BeatSkip/ShelfKit/commit/fc6f403) | 2026-11-21 | 1.1.0-54 | ShelfKit-Solum skeleton: solum/label for Solum labels with the ZBS243 |
| [`e2ba38e`](https://github.com/BeatSkip/ShelfKit/commit/e2ba38e) | 2026-11-21 | 1.1.0-54 | Board definitions in ShelfKit-Firmware/boards; no per-project .vscode |
| [`5985138`](https://github.com/BeatSkip/ShelfKit/commit/5985138) | 2026-11-21 | 1.1.0-54 | Board definitions in each project's .vscode/boards; drop axsem/boards and components |
| [`b019685`](https://github.com/BeatSkip/ShelfKit/commit/b019685) | 2026-11-21 | 1.1.0-54 | Firmware layout by chip platform: axsem/{label,hub,bootloader}, texas/label, silabs/label |
| [`0fd5dc5`](https://github.com/BeatSkip/ShelfKit/commit/0fd5dc5) | 2026-11-20 | 1.1.0-54 | Hub LED switch: G0/G1 on the hub, Settings > General > Hub on the server |
| [`dd52c7b`](https://github.com/BeatSkip/ShelfKit/commit/dd52c7b) | 2026-11-19 | 1.1.0-54 | Firmware families: ShelfKit-Axsem (renamed from Vusion), ShelfKit-Texas and ShelfKit-Silabs skeletons |
| [`69bb24a`](https://github.com/BeatSkip/ShelfKit/commit/69bb24a) | 2026-11-19 | 1.1.0-54 | Diagnostics: Fleet and One tag modes |
| [`5df17a4`](https://github.com/BeatSkip/ShelfKit/commit/5df17a4) | 2026-11-19 | 1.1.0-54 | Settings › Develop: permissions, capabilities and skill files for the AI agent; web search per service |
| [`2784c12`](https://github.com/BeatSkip/ShelfKit/commit/2784c12) | 2026-11-19 | 1.1.0-54 | InkLayout: 20 more icons, 31 big black-and-red pictures, and &lt;chart> |
| [`c5d69bf`](https://github.com/BeatSkip/ShelfKit/commit/c5d69bf) | 2026-11-19 | 1.1.0-54 | InkLayout: 39 more pixel icons, and &lt;image> app sprites (.png and .sprite) |
| [`68ace52`](https://github.com/BeatSkip/ShelfKit/commit/68ace52) | 2026-11-19 | 1.1.0-54 | Hub heartbeat: P -> PONG when the port opens and after a quiet spell |
| [`9aea552`](https://github.com/BeatSkip/ShelfKit/commit/9aea552) | 2026-11-19 | 1.1.0-54 | Apps: screen orientation per app; wizard interval in minutes, hours or days |
| [`fd8ada7`](https://github.com/BeatSkip/ShelfKit/commit/fd8ada7) | 2026-11-19 | 1.1.0-54 | Apps hear NFC taps from the tag itself (@app.on_tap) |
| [`b148764`](https://github.com/BeatSkip/ShelfKit/commit/b148764) | 2026-11-17 | 1.1.0-54 | Settings trimmed; README and screenshots brought up to date |
| [`1582ed5`](https://github.com/BeatSkip/ShelfKit/commit/1582ed5) | 2026-11-17 | 1.1.0-54 | changed settings layout and sped up loading of settings |
| [`4fbdcf5`](https://github.com/BeatSkip/ShelfKit/commit/4fbdcf5) | 2026-11-17 | 1.1.0-54 | Settings: the category list stays in view while the settings scroll |
| [`a77d00a`](https://github.com/BeatSkip/ShelfKit/commit/a77d00a) | 2026-11-17 | 1.1.0-54 | Settings: sections as a vertical list beside the content |
| [`df0013b`](https://github.com/BeatSkip/ShelfKit/commit/df0013b) | 2026-11-16 | 1.1.0-54 | Develop: the agent edits the phone page and the app's settings |
| [`3368f01`](https://github.com/BeatSkip/ShelfKit/commit/3368f01) | 2026-11-16 | 1.1.0-54 | Develop: explorer context menu, app Settings tab |
| [`072171c`](https://github.com/BeatSkip/ShelfKit/commit/072171c) | 2026-11-16 | 1.1.0-54 | Develop: Virtual tag and Phone tabs; side by side by default |
| [`abda1fe`](https://github.com/BeatSkip/ShelfKit/commit/abda1fe) | 2026-11-16 | 1.1.0-54 | Develop: Side by side layout |
| [`b096de9`](https://github.com/BeatSkip/ShelfKit/commit/b096de9) | 2026-11-16 | 1.1.0-54 | Develop: a better-informed agent, a movable virtual tag, steady file switching |
| [`c12d597`](https://github.com/BeatSkip/ShelfKit/commit/c12d597) | 2026-11-16 | 1.1.0-54 | Develop: IDE-style code tab with highlighting and code references |
| [`c8c276d`](https://github.com/BeatSkip/ShelfKit/commit/c8c276d) | 2026-11-16 | 1.1.0-54 | Sidebar: fold to icons for more room (button by the logo, Ctrl+B) |
| [`80c00a1`](https://github.com/BeatSkip/ShelfKit/commit/80c00a1) | 2026-11-16 | 1.1.0-54 | Develop screen with an AI agent, Settings > AI services |
| [`badb6b5`](https://github.com/BeatSkip/ShelfKit/commit/badb6b5) | 2026-11-16 | 1.1.0-54 | Add the Apps layout reference screenshot |
| [`82c1e4a`](https://github.com/BeatSkip/ShelfKit/commit/82c1e4a) | 2026-11-16 | 1.1.0-54 | Apps: full-width app page, as in the mockup |
| [`c2b0681`](https://github.com/BeatSkip/ShelfKit/commit/c2b0681) | 2026-11-16 | 1.1.0-54 | Apps: open-app view follows the mockup layout |
| [`61e0234`](https://github.com/BeatSkip/ShelfKit/commit/61e0234) | 2026-11-16 | 1.1.0-54 | Apps: rail of apps beside an open app |
| [`04f5b31`](https://github.com/BeatSkip/ShelfKit/commit/04f5b31) | 2026-11-16 | 1.1.0-54 | gitignore |
| [`cbc5fd9`](https://github.com/BeatSkip/ShelfKit/commit/cbc5fd9) | 2026-11-16 | 1.1.0-54 | Server UI: sidebar layout, Hubs screen, Settings tabs |
| [`1a37b7a`](https://github.com/BeatSkip/ShelfKit/commit/1a37b7a) | 2026-11-16 | 1.1.0-54 | Stop tracking ignored files; fix the new-style.png rule |
| [`1be984a`](https://github.com/BeatSkip/ShelfKit/commit/1be984a) | 2026-11-16 | 1.1.0-54 | Remove the image Editor, to focus on apps |
| [`802130e`](https://github.com/BeatSkip/ShelfKit/commit/802130e) | 2026-11-16 | 1.1.0-54 | Battery plots: 'This firmware' period |
| [`247d8c7`](https://github.com/BeatSkip/ShelfKit/commit/247d8c7) | 2026-11-16 | 1.1.0-54 | Server: listen on 0.0.0.0 by default |
| [`82f7684`](https://github.com/BeatSkip/ShelfKit/commit/82f7684) | 2026-11-16 | 1.1.0-54 | Server: no traceback when a browser drops its connection |
| [`bf859aa`](https://github.com/BeatSkip/ShelfKit/commit/bf859aa) | 2026-11-15 | 1.1.0-54 | Fleet: update firmware on every selected tag |
| [`436b1d3`](https://github.com/BeatSkip/ShelfKit/commit/436b1d3) | 2026-11-15 | 1.1.0-54 | changed gitignore |
| [`4ffa21a`](https://github.com/BeatSkip/ShelfKit/commit/4ffa21a) | 2026-11-15 | 1.1.0-54 | added serena |
| [`7bd1e6b`](https://github.com/BeatSkip/ShelfKit/commit/7bd1e6b) | 2026-11-15 | 1.1.0-54 | 1.1.0-54: write the tag's NFC link over the radio |
| [`832c046`](https://github.com/BeatSkip/ShelfKit/commit/832c046) | 2026-11-15 | 1.1.0-53 | app ui rework, battery consumption seems stable |
| [`a66b768`](https://github.com/BeatSkip/ShelfKit/commit/a66b768) | 2026-11-15 | 1.1.0-51 | Skill: shelfkit-apps, how InkServices apps and their UI work today |
| [`98ea17a`](https://github.com/BeatSkip/ShelfKit/commit/98ea17a) | 2026-11-15 | 1.1.0-51 | Shelf: Ctrl/Shift-click selection; keep queued push thumbnails |
| [`9b991fb`](https://github.com/BeatSkip/ShelfKit/commit/9b991fb) | 2026-11-14 | 1.1.0-51 | 1.1.0-51: keep the NFC rail up after an image, report the last refresh |
| [`cd64ba5`](https://github.com/BeatSkip/ShelfKit/commit/cd64ba5) | 2026-11-14 | 1.1.0-49 | Track which firmware a tag ran when |
| [`0e3eba0`](https://github.com/BeatSkip/ShelfKit/commit/0e3eba0) | 2026-11-14 | 1.1.0-49 | Diagnostics: Y range button for the battery plot |
| [`6e7688a`](https://github.com/BeatSkip/ShelfKit/commit/6e7688a) | 2026-11-14 | 1.1.0-49 | Don't hold the queue while a tag refreshes its panel |
| [`01f617e`](https://github.com/BeatSkip/ShelfKit/commit/01f617e) | 2026-11-14 | 1.1.0-49 | Stop a firmware update when the tag polls in the middle of it |
| [`71abdc8`](https://github.com/BeatSkip/ShelfKit/commit/71abdc8) | 2026-11-14 | 1.1.0-49 | Diagnostics screen, per-job cancel, 32 pre-arms, panel power-off hang fix |
| [`eb765f4`](https://github.com/BeatSkip/ShelfKit/commit/eb765f4) | 2026-11-14 | 1.1.0-46 | added ping interval selection |
| [`0b4bac3`](https://github.com/BeatSkip/ShelfKit/commit/0b4bac3) | 2026-11-14 | 1.1.0-46 | functioning sleep finally |
| [`ca55e1e`](https://github.com/BeatSkip/ShelfKit/commit/ca55e1e) | 2026-11-14 | 1.1.0-43 | added axsem skills |
| [`ac0af6b`](https://github.com/BeatSkip/ShelfKit/commit/ac0af6b) | 2026-11-13 | 1.1.0-43 | fixed re-ordering of tags on the shelf and added animations |
| [`64aaf91`](https://github.com/BeatSkip/ShelfKit/commit/64aaf91) | 2026-11-13 | 1.1.0-42 | found battery drain issue with oscillator. invesigating battery usage further |
| [`13752fa`](https://github.com/BeatSkip/ShelfKit/commit/13752fa) | 2026-11-12 | 1.1.0-36 | started InkServices |
| [`0f9d264`](https://github.com/BeatSkip/ShelfKit/commit/0f9d264) | 2026-11-11 | 1.1.0-36 | starting apps |
| [`27287e6`](https://github.com/BeatSkip/ShelfKit/commit/27287e6) | 2026-11-11 | 1.1.0-35 | power usage improvement, connection reliability, version reporting, server improvements |
| [`d1c8da5`](https://github.com/BeatSkip/ShelfKit/commit/d1c8da5) | 2026-11-10 | 1.0.0-30 | Fable 5.2 review |
| [`5951d28`](https://github.com/BeatSkip/ShelfKit/commit/5951d28) | 2026-11-10 | 1.0.0-29 | again working, build 29 all functionality. new service tag rendering |

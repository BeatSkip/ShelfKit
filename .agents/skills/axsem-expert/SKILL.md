---
name: ax8052-ax5043-firmware
description: Use for any firmware work on the AX8052F143 (Axsem/onsemi 8051 MCU with the integrated AX5043 sub-GHz radio). That covers ShelfKit-Firmware (jupiter/europa, probes/galileo, platform/ax8052/bootloader), SDCC/8051 C or assembly, libmf, the axradio PHY driver (ax5043_phy.c), AX5043 registers, the radio FIFO, power modes (standby, sleep, deep sleep), the wake-up timers, clocks and oscillators, GPIO, interrupts, flash/OTA, and battery or power debugging. Load it before writing, reviewing or debugging code for this chip, even for a small change.
---

# AX8052F143 + AX5043 firmware

The AX8052F143 is one die-package with two halves:

- **AX8052**: a single-cycle 8052-compatible MCU at up to 20 MIPS. It has 64 KB flash, 256 B IRAM, 8 KB XRAM and low-power oscillators, plus wake-up timers, UARTs, SPI, an ADC, AES, a random number generator, DMA and DebugLink.
- **AX5043**: a sub-GHz transceiver (27-1050 MHz). It is wired internally to the MCU and memory-mapped into X space at `0x4000`. Its 256-byte FIFO carries "chunks" (framed records), not raw bytes.

The two halves have **separate power states, clocks and resets**. Most bugs on this chip come from forgetting that one half lost its state while the other did not.

This repository (`ShelfKit-Firmware/`) runs it on reused SES-imagotag Vusion 2.6" e-paper shelf tags and on a hub with identical hardware. The toolchain is SDCC 3.6.0, `--model-small`, with the vendor library **libmf** and the project's own radio driver **`ax5043_phy.c`** (`platform/ax8052/shared/axradio`), which holds the AX-RadioLAB register table.

## How to use this skill

1. Read **Critical rules** below. Every one of them has cost real debugging time on this project.
2. Open the reference for the area you are touching:

| Working on | Read |
|---|---|
| Memory spaces, SFR/X space map, flash layout, code size, startup | [references/mcu-core-memory.md](references/mcu-core-memory.md) |
| Clocks, oscillators, power modes, sleep/standby, wake-up timers, watchdog, **measuring Sleep current** | [references/clocks-power.md](references/clocks-power.md) |
| Interrupts, GPIO, pin change, EXTIRQ, UART, SPI, timers, ADC, flash writes | [references/interrupts-gpio-peripherals.md](references/interrupts-gpio-peripherals.md) |
| Anything radio: power modes, FIFO chunks, TX/RX flow, ranging, deep sleep, registers | [references/radio-ax5043.md](references/radio-ax5043.md) |
| libmf APIs, the wtimer scheduler, the axradio PHY driver (`ax5043_phy.c`), ShelfLink | [references/libmf-axradio.md](references/libmf-axradio.md) |
| Writing C or assembly that SDCC compiles well and correctly for the 8051 | [references/sdcc-8051-c-asm.md](references/sdcc-8051-c-asm.md) |
| This board: pin map, rails, panel, NFC, LEDs, bootloader, build/flash workflow, known traps | [references/board-vusion.md](references/board-vusion.md) |
| Silicon errata and which ones matter here | [references/errata.md](references/errata.md) |
| A register's address or exact name | [references/register-index.md](references/register-index.md) (generated from the SDK headers) |

3. For bit-level detail not in the references, **grep the vendor text** in `references/vendor/` (see the next section). Do not guess register bit layouts. Read them.

## Vendor documentation (grep, don't read whole)

These are plain-text extractions of the PDFs in `Documentation/`. They are large (3-9k lines each), so search them with Grep and read around the hits.

| File | What it is | Grep for |
|---|---|---|
| `AX8052-programming-manual-AND9349.txt` | MCU register-level manual: every SFR/XREG with bit tables, power modes, oscillators, peripherals | `Register: <NAME>`, `Table <n>`, a register name |
| `AX8052F143-datasheet.txt` | Chip datasheet: pinout, electrical specs, current figures, the F143-specific radio interface | `RADIOMUX`, `Sleep`, `mA`, a pin name |
| `AX8052-errata.txt` | Silicon errata V1/V1C/V2 | erratum titles |
| `AX5043-programming-manual-AND9347.txt` | Radio programming manual: FIFO, chunk formats, programming flow, every register in detail | register name, `FIFO`, `chunk`, `PWRMODE` |
| `AX5043-datasheet-onsemi.txt` / `-axsem-v1.6a.txt` | Radio datasheet: specs, timing, current per mode, register summary | `Table`, `IDD`, `ms` |
| `LibMF-user-manual.txt` | The libmf API reference | function name in CAPS, e.g. `WTIMER_IDLE` |
| `AX-RadioLAB-user-manual.txt` | The tool whose register export fills `phy_init_tbl[]` in `ax5043_phy.c` | `mode`, `framing` |
| `AX8052-serial-bootloader-AND9331.txt` | The app note our bootloader is ported from: memory layout, reset-vector redirect, power-fail-safe erase order | `0xE7FE`, `Erase` |
| `AX8052-crypto-programming-manual.txt` | AES engine and true RNG registers (X 0x7080-0x7098) | `AESMODE`, `RNGMODE` |
| `LibMFCrypto-user-manual.txt` | libmfcrypto API: AES-128 setup/encrypt/decrypt, DES | `AES_ENCRYPT` |
| `board-*.txt` | Not the MCU: the NFC chip (FM11NT, English spec + Chinese datasheet with the EEPROM FD config), the GDEW026Z39 panel, the ECO image compression | register or command name |
| `SDCC-user-manual.txt` | Current SDCC manual. The project uses **3.6.0**, so newer features (e.g. `--std-sdcc2x` extras) may not exist | `__critical`, `nooverlay`, `__interrupt`, `reentrant` |

PDF extraction artefact: the micro sign is lost, so "230 A", "mA" or "ms" in a current or timing figure is often **µA / µs**. Sanity-check the magnitude against the tables in the references.

## Critical rules (read every time)

**Power and clocks**
1. **Never enable the MCU's XOSC** (`OSCFORCERUN` bit 2, or a clock source `CLKSRC_XOSC`). Its pins PA0/PA1 are the panel D/C and CS on this board, and there is no crystal there. Once started it keeps running (and draws current) until a reset or falling edges on its pins. The bootloader forces it on at every reset, so the app calls `turn_off_xosc()` (`SHELF_FIX_XOSC=1`). The radio's 26 MHz crystal is a *different* oscillator inside the AX5043.
2. **Never write `PCON` from a running path** (`PCON |= x` included). `PCON.SWRESET` (bit 4) reads back 1 after a software reset, and writing it back resets again, which boot-loops the tag. Only `shelfhw_init` writes it, once, as `PCON = SHELF_XRAM_KEEP` (no read-back); `ota_cpu_reset()` sets SWRESET on purpose. Enter low-power modes with libmf (`wtimer_idle`, `enter_standby`, `enter_sleep*`), which add the required NOP and debugger handling.
3. **Sleep and deep sleep restart the CPU at 0x0000**, which on these tags is the **bootloader**. The bootloader's `crtstart.asm` steps aside when `PCON.WAKEUP` is set and libmf's resume marker is in IRAM, so `enter_sleep_cont()` (via `wtimer_idle(WTFLAG_CANSLEEPCONT ...)`) resumes the app. That needs the new bootloader on the tag (wired flash only). MCU Sleep is on (`SHELF_MCU_SLEEP 1`) and is chosen only while the radio is in deep sleep. Plain `enter_sleep()` / `enter_deepsleep()` have no resume path: the bootloader runs, leaves `GPIOENABLE = 0`, and with PB3 frozen low it parks in its command loop at ~4.5 mA.
4. After any MCU Sleep wake, peripherals are reset: `GPIOENABLE` is 0 (pins frozen), `IE` and `EXTIRQ` are cleared, `CLKCON` is FRC/2, the FRC calibration, UART, SPI master, `RADIOMUX` and wtimer1 are gone. `shelfhw_poll()` restores them (`GPIOENABLE=1`, `shelfhw_resume_clocks()`, `IE`, UART, NFC re-arm); the radio interface is rebuilt by `shelfhw_radio_wake()`. Anything new that a Sleep resets must be restored there too.
5. **The Sleep floor is ~2 µA, and one register can add 460 µA.** Clear `FRCOSCCONFIG = 0x00` as soon as an FRC calibration ends (the calibrator is opportunistic and keeps the 20 MHz FRC running all through Sleep while its LPXOSC reference runs), and set `LPOSCCONFIG = 0x00` on LPXOSC builds. Keep `OSCFORCERUN` bit 3 set while wtimer0 runs on LPXOSC: clearing it stops the wake timer and the tag sleeps forever (wired recovery). Measure any change that touches Sleep with Hubble (clocks-power.md, *Measuring Sleep current*).
6. Anything that keeps a `wtimer_cansleep()` veto alive (a UART TX interrupt flag, a DebugLink buffer, a wtimer1 event) silently turns every Sleep into Standby (~300 µA board current instead of ~2 µA). `log_putc` setting `U0TXIE` did exactly that.

**Radio**
7. The AX5043 has its own power state (`AX5043_PWRMODE`). Radio **deep sleep loses every register** (and the FIFO). After wake, the frequency, the PLL ranging and the pin functions must be reprogrammed. The driver's wake path writes `PLLLOOP = 0x89`, programs `FREQA` and `PLLRANGINGA`, then `PLLLOOP = 0x09` so FREQA latches. Retry the wake (up to 8x, about 4 ms apart).
8. Talk to the radio through libmf/axradio (`radio_read8/radio_write8`, `axradio_set_mode`, `axradio_transmit`). Don't hand-poke PWRMODE or the FIFO in application code. If you must, follow the programming-manual flow: STANDBY, wait for XTAL, FULLTX, check `POWSTAT.SVMODEM`, write chunks, COMMIT, wait for idle. Go **FULLRX → FULLTX through an intermediate state**. Re-range the VCO for jumps >5 MHz (868/915) or >2.5 MHz (433).
9. 868.3 MHz is a **1 % duty-cycle** sub-band (EU). Keep transmissions short and polls infrequent.

**Memory and compiler**
10. IRAM is full (154 B for the stack in 1.2.0-92). New buffers, structs and anything larger than a few bytes go in `__xdata`. **XRAM Bank 1 (0x1000-0x1FFF) is lost in Sleep** (`PCON` XRAMKEEP = `SHELF_XRAM_KEEP` = 0x04): state that must survive an idle goes in Bank 0; buffers live only while awake go in Europa's `scratch` union (`src/scratch.h`, `__at(0x1000)`). Prefer `uint8_t` everywhere. Avoid deep call chains and `__reentrant` locals (they live on the IRAM stack).
11. Functions called through a pointer with **two or more parameters must be `__reentrant`** (SDCC passes only the first parameter in registers). Functions called from an ISR must be reentrant or under `#pragma nooverlay`. Multi-byte variables shared with an ISR are `volatile` and accessed inside `__critical { }` (or with that interrupt masked).
12. An ISR's prototype must be visible in the file that contains `main()`, or SDCC won't put it in the vector table. Use the `INT_*` numbers from `ax8052.h`, e.g. `__interrupt(INT_RADIO)`.
13. Use explicit-space pointers (`__xdata uint8_t *`) instead of generic ones in hot paths. Generic pointers are 3 bytes and go through a library call on every access.

**Board**
14. PA5 (U4) is the panel, flash and NFC rail, **active low**; holding it on (`rail=hold`) costs ~343 µA at 3.0 V. NFC tap wake does not need it: the phone's field powers the chip. With the rail off, park every signal into the rail's chips low or as an input without pull-up; PB1 (NFC CS, external ~84 kΩ pull-up) must be a Hi-Z input (driving it low cost 39.5 µA). PB5 is both UART0 RX and the panel reset (enabling RX kills reset). PB3 is both the NFC field-detect and the **BOOT strap**: the serial adapter's DTR is on it. Panel BUSY is active low.
15. LEDs (PB0 white, PB7 blue, PB6 green, PC4 red) sit behind the e-paper glass. Use **pulses only, never hold one on**.

**Workflow (user rules)**
16. Test builds: `python ShelfKit-Firmware/tooling/build-all.py ... --no-record`. Never restore `version.json` or `build-log.md` from git.
17. Serial flashing: flash the **app-only `Release/shelfkit-europa-*.hex`** with `tooling/axsem-flasher.py -p COMx`. The bootloader always answers `ERR-FLASH write error` to the record at address 0 (it compares the moved reset vector wrongly, and drops the rest of that record); any other one is real. The server's flasher knows that. **Never flash `shelfkit-europa-full-*.hex` over serial** unless the user explicitly asks; the full image also targets the bootloader region. App-only is safe: the bootloader redirects the app's reset jump into its vector at 0xD7FE.
18. Commit only when the user asks.

## Workflow for a change

1. Find where the behaviour lives (target `src/`, or `platform/ax8052/shared/{shelfhw,shelflink,shelfota,shelfid,axradio}`). Read the relevant project doc in `Documentation/` (power-study-hubble-2026-12-15 for anything about current, power-findings, wireless-link, ota-update, nfc-field-detect, pa2-pa5-findings, deepsleep-debugging-fix). Several of them record hard-won hardware facts.
2. Check the memory cost. Build with `build-all.py --no-record` and read the printed sizes, or the `.mem`/`.map` in `build/`. Code limit 59,389 B (the bootloader sits at 0xD800); Europa is ~37.5 KB, leaving ~5.4 KB in the OTA window. IRAM and stack are the real constraint.
3. Think through every power transition your change crosses: what each half (MCU, radio) loses and who restores it.
4. Verify on hardware with the serial log (115200 on the app, 38400 on the bootloader) when it touches power, radio or boot, and with Hubble when it can change the Sleep current. State plainly what was and wasn't verified.

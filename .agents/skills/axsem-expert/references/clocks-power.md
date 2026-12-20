# Clocks, oscillators, power modes, wake-up timers, watchdog

Sources: AND9349/D "Power Modes", "Clock", "Wakeup Timer", the F143 datasheet, LibMF manual §3.3 and §3.10,
`Documentation/power-findings-2026-11-13.md`, `power-audit.md`, `deepsleep-debugging-fix.md`.
The MCU and the radio have **separate** power states. This file covers the MCU. The radio is in radio-ax5043.md.

## Oscillators

| Oscillator | Freq | Pins | Use here |
|---|---|---|---|
| **FRCOSC** | 20 MHz RC (calibratable) | - | System clock (`CLKCON = 0`), UART baud, wtimer1 |
| **LPOSC** | 640 Hz or 10.24 kHz RC | - | Fallback wake-timer source (`SHELF_WAKE_LPXOSC` undefined), about 10 % slow uncalibrated |
| **LPXOSC** | 32.768 kHz crystal | **PA3/PA4** | Wake-up timer 0 (512 Hz with prescaler 7). FRCOSC calibration reference |
| **XOSC** | external crystal (MCU's own) | **PA0/PA1** | **Never.** No crystal on this board: PA0 = panel D/C, PA1 = panel CS |
| **RSYSCLK** | from the AX5043 (its 26 MHz crystal, divided) | internal | Optional precise clock. Costs radio current, so leave it off |

- `CLKCON` (SFR 0xC6): CLKSRC bits 2:0 (000 FRCOSC, 001 LPOSC, 010 XOSC, 011 LPXOSC, 100 RSYSCLK), CLKPRE bits 5:3 (prescaler; the reset value is ÷2), CLKMON bits 7:6. `CLKSTAT` shows the actual source. A clock monitor can fall back to FRCOSC if the selected source stops.
- `OSCFORCERUN`: bit 0 FRC, bit 1 LPOSC, **bit 2 XOSC**, bit 3 LPXOSC. These force-run an oscillator even when nobody requests it. The manual says never enable a crystal oscillator without a crystal. Once XOSC is running it keeps going until a reset or falling edges on its pins. libmf `turn_off_xosc()` / `turn_off_lpxosc()` clear the force bit and toggle the pins to stop it.
- `MISCCTRL` bit 0 LPXOSCDIS and bit 1 XOSCDIS permanently disable an oscillator (V1C and later). XOSCDIS is a candidate hardening for this board. Not applied yet: ask before changing.
- `LPXOSCGM` sets the LPXOSC transconductance (0x90 here).
- **FRCOSC calibration against LPXOSC** (the bootloader's sequence, repeated in `shelfhw_init`):
  - Set `FRCOSCREF = 19531` (the target ratio for 20 MHz against the 32.768 kHz crystal at this divider setting; the formula is under `Register: FRCOSCREF` in AND9349), `FRCOSCKFILT = 2800`, `FRCOSCCONFIG = (6<<3) | CLKSRC_LPXOSC`.
  - Start `OSCCALIB = 0x01` and enable the clock-management interrupt `IE_5`.
  - Loop 128 times: `while (!(OSCCALIB & 0x40)) enter_standby(); (void)FRCOSCFREQ1;`.
  - Then `IE_5 = 0`, `OSCCALIB = 0`, and **`FRCOSCCONFIG = 0x00`** (tags only; hub keeps tracking). **Never leave `FRCOSCCONFIG.CALSRC = CLKSRC_LPXOSC` when entering Sleep**: AND9349/D's opportunistic calibrator runs whenever its reference oscillator (`LPXOSC`) is running, which keeps the 20 MHz `FRCOSC` alive throughout Sleep (`+461 µA`!). Also set `LPOSCCONFIG = 0x00` when `SHELF_WAKE_LPXOSC = 1` (`−3.8 µA`).

  This is needed for exact 38400/115200 baud. **Sleep resets the calibration**, and nothing restores it on wake.
- Errata (V1 only, so not this silicon, but the libmf helpers handle it): switching clock sources could enable XOSC/LPXOSC by accident. `wtimer*_setclksrc` "take care not to accidentally enable a crystal oscillator". Use them rather than writing `WTCFGx` directly.

## MCU power modes (`PCON` bits 1:0)

| Mode | PCON.PWRMODE | Current (datasheet) | Kept | Wake sources | Restarts at |
|---|---|---|---|---|---|
| Running | 00 | ~150 µA/MHz | all | - | - |
| **Standby** | 01 | **~85 µA** + running peripherals | everything: RAM, all registers | **any enabled interrupt** | continues after the instruction |
| **Sleep** | 10 | 0.5-1.5 µA (0.9 µA with 256 B RAM, 1.5 µA with 4 KB XRAM, 2.2 µA with 8 KB) | IRAM, chosen XRAM halves (`PCON` XRAMKEEP 3:2), SCRATCH0-3, wake timer, GPIO logic | wake-up timer, **port change** interrupt | **0x0000** (reset vector) |
| Deep Sleep | 11 | ~50-100 nA | SCRATCH0-3 only. Pins frozen (`GPIOENABLE=0`) | **only the dedicated pin PB3 going low** (and reset) | 0x0000 |

Facts that matter:

- **Standby** needs an interrupt **enabled** (its `IE_x` bit and `EA`) to wake. In this project that is the wake-up timer, `IE_1`. The vendor demo enabled `IE_3`, which was wrong here. Enter it with `enter_standby()` (it adds the NOP the manual demands after writing PWRMODE=01) or `wtimer_idle(WTFLAG_CANSTANDBY)`.
- **Sleep and Deep Sleep restart at 0x0000.** Peripheral registers are reset "similar to power-on reset". `PCON.WAKEUP` (bit 6) tells a wake from a reset. Peripherals that are reset include the UART, timers, SPI, ADC, radio interface (`RADIOMUX`), FRC calibration, IE/EIE/E2IE, `EXTIRQ`, and `GPIOENABLE` (0 after deep sleep, and `enter_sleep_cont` also clears it).
- A connected **debugger keeps the MCU domain powered**, so Sleep and Deep Sleep behave differently (and draw more current) with DebugLink attached. Use libmf `enter_sleep()` / `enter_deepsleep()`.
- `PCON` bits 7:4 are status flags (BROWNOUT, WAKEUP, WDTRESET, SWRESET). **SWRESET is RW: writing 1 resets the chip, and it reads 1 after a software reset.** Any read-modify-write of PCON after a software reset therefore resets again: a boot loop. That happened on this project. Write PCON only as `PCON = SHELF_XRAM_KEEP;` (bits 3:2 only: `0x04` = Bank 0 `0x0000..0x0FFF`, `0x0C` = both banks) and only once at init. Europa places all retained XRAM in Bank 0 (`<1 KB`) and transient buffers in Bank 1 (`scratch` `__at(0x1000)`), setting `SHELF_XRAM_KEEP = 0x04` (`−0.7 µA` in Sleep). The rest of the time use libmf entry functions.
- **2026-12-20 Hubble Sleep fix (`5F6C`):** Clearing `FRCOSCCONFIG = 0x00` after `frc_calibrate()` (and `LPOSCCONFIG = 0x00` when `SHELF_WAKE_LPXOSC=1`) dropped scheduled Sleep from `485.7 µA` true to **`20.5 µA` true** (`−465 µA`, matching `enter_deepsleep()` while keeping 32.768 kHz `wtimer0` intact — see `Documentation/power-study-hubble-2026-12-15.md` §5).
- **Brown-out**: the power-management interrupt (`INT_POWERMGMT`, `IE_6`) fires with `PCON.7` set. The project's handler freezes the GPIOs, disables interrupts and parks in standby forever. Brown-out is about 1.3 V. The supply range is 1.8-3.6 V.

### libmf entry points (AX8052, SDCC)

| Call | Behaviour |
|---|---|
| `enter_standby()` | write PWRMODE=01 + NOP. Returns after the interrupt |
| `enter_sleep()` | Sleep, `noreturn`. Wake restarts through reset. Set XRAMKEEP in PCON yourself first (bits 1:0 written 00) |
| `enter_sleep_cont()` | Sleep, then **returns** after wake. libmf saves SP + a signature at the top of IRAM. The startup (`_sdcc_external_startup` is called again) recognises it and resumes. All peripherals except the system controller must be re-initialised. SDCC only, not with `--xstack` |
| `enter_deepsleep()` | Deep sleep, `noreturn` |
| `wtimer_idle(flags)` | Scheduler-aware idle: standby or sleep depending on flags and pending timers. Returns `WTIDLE_WORK` (events pending), `WTIDLE_SLEEP` (came back from sleep_cont: **re-initialise peripherals now**), or 0 |
| `wtimer_cansleep()` | 0 if wtimer1 has events, or a UART / DebugLink still has TX queued (vetoes linked into section `WTCANSLP*`) |

### The open Sleep problem on these tags (as of 2026-11-13)

- **Fault 1 (found)**: `log_putc()` set `U0CTRL` bit 3 (U0TXIE) after every character. Nothing cleared it, so libmf's UART veto made `wtimer_cansleep()` false forever and the MCU only ever reached Standby. Switch: `SHELF_FIX_UART_SLEEP` (default **0** = old behaviour).
- **Fault 2 (fixed)**: `OSCFORCERUN |= 0x04` forced XOSC on with no crystal. The bootloader still does this on every reset, so the app calls `turn_off_xosc()` (`SHELF_FIX_XOSC=1`). In the comparison test this alone stopped the fast voltage drop.
- **Root cause found (2026-11-14), fix written, not yet installed or tested on hardware:** the bootloader at 0x0000 ran a full boot on every Sleep wake. Damage:
  - it clobbered the app's IRAM 0x08-0x7F
  - it never set `GPIOENABLE`
  - it forced XOSC on
  - `run_application()` reset `CLKCON`/`WTCFGB`/`IE`
  - an NFC tap sent it into the command loop

  `platform/ax8052/bootloader/src/crtstart.asm` now jumps straight to the app when `PCON.WAKEUP` is set and libmf's marker (IRAM 0xFF=0xBE, 0xFE=0x37) is present. `ota_rx.c` `ota_cpu_reset()` clears the marker before SWRESET. `__sdcc_gsinit_startup` must stay at 0xD838. The new bootloader can't be installed over OTA or the serial bootloader. The history below is kept for context.
- **With real Sleep enabled the tag never comes back** (builds C/D). Most likely cause, unproven: wake restarts at 0x0000 = **the bootloader**, which knows nothing about `enter_sleep_cont`. It resets SP, rewrites the ports, recalibrates, powers the flash rail and leaves `GPIOENABLE=0`. Other suspects:
  - the resume marker at IRAM 0xFD-0xFF colliding with a full stack
  - `wtimer_init()` keeping the queue on a wake
  - `WTCFGB` being switched off
  - lost FRC calibration
- Options, none tried:
  1. Plain `enter_sleep()`, treating every wake as a restart, with state in SCRATCH0-3 or retained XRAM.
  2. A new bootloader that checks `PCON.WAKEUP` first and jumps straight to the app. This needs every tag reflashed by wire.
  3. Stay in Standby.
- **Baseline: build B** (XOSC fix on, Sleep fix off), so the MCU uses Standby between polls and the radio is in deep sleep. Keep it unless the user says otherwise.

### After a Sleep wake (what `shelfhw_poll` restores)

```c
woke = wtimer_idle(WTFLAG_CANSLEEPCONT | WTFLAG_CANSLEEP | WTFLAG_CANSTANDBY);
if (woke == WTIDLE_SLEEP) {
    GPIOENABLE = 1;              /* pins were frozen */
    IE = 0x40;                   /* IE_6 power management; EA set later */
    log_uart_start();            /* UART was reset */
    if (!radio_deep) {
        axradio_commsleepexit(); /* RADIOMUX etc. */
        axradio_setup_pincfg2(); /* PORTR without PR6/PR7 pull-ups */
        enable_radio_interrupt_in_mcu_pin();
    }
}
/* NFC: re-arm EXTIRQ / INTCHGB, they were reset too */
```

## Wake-up timer (WTIMER)

- Two 32-bit counters: **wtimer0** (slow clock, keeps running in Sleep) and **wtimer1** (fast clock, stops in Sleep). There are four event (match) registers.
- Registers:
  - `WTCFGA` / `WTCFGB`: clock source and divider.
  - `WTCNTA*`, `WTCNTB*`: counters. Reading the low byte latches the rest (`WTCNTR1`).
  - `WTEVTA*` .. `WTEVTD*`: match registers.
  - `WTIRQEN`: interrupt enables.
  - `WTSTAT`: **clear-on-read with level semantics**. Read it, update the WTEVT, then read again.
- The interrupt is `INT_WAKEUPTIMER` (1), enable `IE_1`. libmf owns it (`wtimer_irq`).
- Here:
  - `wtimer0_setclksrc(CLKSRC_LPXOSC, 7)` gives **512 Hz**. `SHELFHW_TICKS_PER_S = 512`. Prescaler 6 measured as ~1024 Hz.
  - `wtimer1_setclksrc(CLKSRC_FRCOSC, 7)`.
  - One arm holds at most 128 s (`SHELF_POLL_ARM_MAX_S`). Longer waits wake up to step a counter.
- Prescaler argument for `wtimerN_setclksrc`: 1 → ÷1, 2 → ÷2, 3 → ÷4 ... 7 → ÷64. 0 is a special value; the PDF extraction garbled its meaning, so check LibMF §3.10.9 before using it. Measure the real rate on hardware: the project's datasheet arithmetic was off by one step once.
- Use libmf's scheduler (`wtimer0_addrelative` and friends) rather than raw registers. See libmf-axradio.md.

## Watchdog

- `WDTCFG`: bit 4 WDTENA, bit 5 WDTLCK (locks the config until reset), plus clock source and divider. Kick it by writing **0xAE to `WDTRESET`**.
- After a watchdog reset `PCON.WDTRESET` reads 1. Not currently enabled in ShelfKit. If you add it:
  - the watchdog clock keeps counting through standby
  - check what it does in Sleep
  - kick it in the main loop, never in an ISR

## SCRATCH registers

`SCRATCH0`-`SCRATCH3` (32 bits) survive Deep Sleep and Sleep. They are the place for state across a restart-style wake, e.g. a "woke from planned sleep" flag and a sequence counter.

## Current budget reference (Europa tag, Hubble-calibrated 2026-12-20)

Measured directly on `5F6C` (Hubble INA219, 10 Ω shunt, `3.335 V` direct supply, no switching regulator — see `Documentation/power-study-hubble-2026-12-15.md` §5–§6) and encoded in `shelf_config.h`:

| Item | Current / Charge | Notes |
|---|---|---|
| MCU running on 20 MHz FRC | `4.3 mA` (`SHELF_PWR_MCU_UA = 4300`) | Hubble measured `4.3–4.4 mA` |
| MCU Standby | `~300 µA` (`SHELF_PWR_STANDBY_UA = 300`) | While radio/timers wait |
| Radio wake + RX (on top of MCU) | `11.5 mA` (`SHELF_PWR_RADIO_UA = 11500`) | `15.1 mA` wake, `12.0 mA` FULLRX total |
| TX (15 dBm, per frame on top of RX) | `240 µAs` (`SHELF_PWR_TX_UAS = 240`) | `~705 µAs` total per 36.2 ms idle poll |
| BWR panel refresh | `5.2 mA` (`SHELF_PWR_PANEL_UA = 5200`) | `117.9 mAs` over `21.6 s`; `~195 mAs` full ECO push |
| Sleep, `rail=off` (NFC OFF) | `~2 µA` true (`SHELF_PWR_SLEEP_OFF_UA = 3`) | `15.53 µA` raw @ `3.335 V` minus `~13.5–14 µA` INA219 bias; `3 µA` incl. `~1 µA` cell self-discharge |
| Sleep, `rail=hold` (NFC ON) | `346 µA` @ `3.0 V` (`SHELF_PWR_SLEEP_HOLD_UA = 346`) | `+381.2 µA` delta @ `3.331 V` → `+343.3 µA` @ `3.0 V` (`PA5` 10 kΩ pull-up + rail loads) |

Things outside the MCU dominate idle when enabled:

- PA5 rail held on (`rail=hold`: `+343 µA` @ `3.0 V`, drops CR2450 life from multi-year to ~74 d)
- `PB1` (`CS_NFC`) driven low instead of Hi-Z in `rail=off` (`+39.5 µA`, fixed in `pwr.c`)
- `FRCOSCCONFIG` left at `CLKSRC_LPXOSC` during Sleep (`+461 µA`, fixed in `shelfhw.c`)
- LED pulses or forced oscillators (`XOSC` / `LPOSC`)

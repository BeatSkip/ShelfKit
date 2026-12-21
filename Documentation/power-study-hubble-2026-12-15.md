# Europa (`5F6C`) Hubble Power Study — 2026-12-15

First direct current measurements on a Vusion 2.6" BWR (**Europa**, `AX8052F143` + `AX5043`, unit `5F6C`) using **Hubble** (`telescopes/hubble`, CH552T + INA219, 10 Ω shunt, `1.0 µA/LSB`, `COM8`, `fw=1.1.1-71`) wired in series directly with `5F6C`'s CR2450 battery terminals at **3.332 V** (no serial adapter or debugger attached).

> **Zero-offset note:** Open-load check (tag `+` disconnected) measured **`+15–16 µA`** INA219 `VIN-` input bias current across the 10 Ω shunt (`ofs_10uv=0`). All **"true"** currents below subtract this deterministic `16 µA` offset (or were measured with `TARE` active).

---

## 1. Summary of Measured Baselines (`5F6C`, `fw=1.1.1-70`, 300 s polls)

| Mode | Raw Hubble (`ofs=0`) | **True board current** | CR2450 life (527 mAh) | Notes |
|---|---:|---:|---:|---|
| **Power Saving OFF** (`rail_off = 0`, `rail=hold`) | `900.1 µA` (sd `1.0 µA`) | **`884 µA`** | ~24.8 d | Matches `3DEA`'s real CR2450 death (**24.0 d** on `1.1.0-54`) |
| **Power Saving ON** (`rail_off = 1`, `rail=off`) | `566.5 µA` (sd `1.0 µA`) | **`550 µA`** | ~39.9 d | `−334 µA` (`−38%`): matches `3.332 V / 10 kΩ = 333 µA` `PA5` pull-up + ~10 µA rail loads |
| **+ `PB1` (`CS_NFC`) fix** (`pwr.c`, Hi-Z input) | `527.0 µA` | **`511 µA`** | ~43.0 d | `−39.5 µA`: eliminates fight against ~84 kΩ external pull-up on `CS_NFC` |
| **Target** (stock 3–5 yr CR2450) | — | **`5–12 µA`** | 3–5+ yr | **`~500 µA` mystery floor remains** (see §4) |

### Active Check-in Profile (Matches Earlier Power Audit Within ~1%)
- **Duration:** `36.1–36.2 ms` total in both rail modes (`~10 ms` wake + `frc_calibrate(8)` + ADC @ `4.3 mA`, `~11 ms` radio wake + settle @ `15.2 mA`, `~5 ms` 15 dBm TX [clipped at 32 mA PGA ceiling on 10 Ω shunt], `~8 ms` Standby + FULLRX RSP wait @ `11.6 mA`, `~2 ms` radio deep sleep).
- **Net charge per idle poll:** `~531–540 µAs` raw → **`~702–711 µAs`** correcting for the unclipped ~55 mA TX crest (**`2.34 µA`** average at 300 s polls, matching `Documentation/power-audit-2026-12-12.md`'s `~700 µAs`).
- **Config commands (`SM_OP_SET_POLL`):** hold `FULLRX` open for the full `2,042 ms` listen window (`~24 mAs`).

---

## 2. Diagnostic Sweeps on `5F6C` (OTA + Hubble)

### Sweep #1 & Sweep #2 — GPIO, Standby, Radio, and Flash Isolation
| Test condition | Raw Hubble | True current | Delta vs `rail=off` | Conclusion |
|---|---:|---:|---:|---|
| Baseline (`rail_off = 1`, stock `pwr.c`) | `566.5 µA` | `550.5 µA` | `0 µA` | Reference |
| **`PB1` (`CS_NFC`) Hi-Z or HIGH** | `527.0 µA` | **`511.0 µA`** | **`−39.5 µA`** | **Bug fixed in `jupiter/europa/src/pwr.c`** (`~84 kΩ` external pull-up) |
| All 16 other GPIOs (`PA0/1/2`, `PB0/2–7`, `PC0–4`) Hi-Z | `527.0 µA` | `511.0 µA` | `−39.5 µA` | No other external GPIO fighting a pull resistor |
| `MCU Standby` + `AXRADIO_MODE_OFF` (`PWRMODE=0x00`) | `846.5 µA` | `830.5 µA` | `+280.0 µA` (`+319.5 µA` vs PB1-fixed) | Proves MCU **is** entering true Sleep (`85 µA` IVSUP + `210 µA` FRC + timers ≈ `319 µA`) |
| SPI flash `0xB9` DPD (with `CS_FLASH`/`CS_NFC` HIGH) | `527.5 µA` | `511.5 µA` | `−39.0 µA` | Flash DPD already works (`0 µA` extra delta) |
| `DIRR = 0x01; PORTR = 0x01` override | `597.5 µA` | `581.5 µA` | `+31.0 µA` (`+70.5 µA` vs libmf) | Worse than libmf `ax5043_enter_deepsleep()` `PORTR` state |

### Sweep #3 — Boot-Stage & Oscillator Bisection
| Step | Condition | Raw Hubble | True current | Conclusion |
|---|---|---:|---:|---|
| **Step 0** (`t = 0..5.9 s`) | Right after `shelfhw_init()` + `pwr_init()` + `PB1` Hi-Z + `AX5043` Deep Sleep — **before** `shelf_id_boot()`, `shelf_cfg_boot()`, `extflash`, `epd`, `nfc`, and `sl_init()` | `527.0 µA` | **`511.0 µA`** | `extflash`, `epd`, `nfc`, and `sl_init()` are **100% innocent** |
| **Step 1** (`t = 5.9 s+`) | Forced `turn_off_xosc()` (both `ANALOGA=0x1B` and `0x18`) + `OSCFORCERUN = 0x00` | `527–529 µA` | **`511–513 µA`** | `XOSC` and `LPXOSC` are **100% innocent** |

> **AX8052 hardware quirk found in Sweep #3 Step 1:** Clearing `OSCFORCERUN` bit 3 (`LPXOSC FRUN`) stops `wtimer0` (running on `LPXOSC`, `SHELF_WAKE_LPXOSC=1`) from waking the MCU out of `enter_sleep_cont()`. Never clear `OSCFORCERUN` bit 3 when `wtimer0` uses `LPXOSC`. (`5F6C` remained parked in Step 1 Sleep at `529 µA` after this test and requires a wired serial/AXSDB flash to recover.)

---

## 3. Firmware Fix Applied
- **[ShelfKit-Firmware/jupiter/europa/src/pwr.c](../ShelfKit-Firmware/jupiter/europa/src/pwr.c):**
  - `pwr_park_rail_pins()` now leaves `PB1` (`CS_NFC`) as a Hi-Z input without pull-up (`DIRB &= ~0x06`) instead of driving it LOW against its external ~84 kΩ pull-up (**saves `39.5 µA`** in `rail_off = 1` mode).
  - `pwr_on()` restores `DIRB |= 0x02` when driving `PB1` HIGH before SPI transactions.
  - Verified clean build (`42,644 / 42,992 B`, 348 B free in OTA window).

---

## 4. Remaining `511 µA` Floor — Suspects Tested (2026-12-20)

Because `3DEA` also drained a CR2450 in 24.0 days on `1.1.0-54` (`~884 µA`) while stock SES-imagotag firmware lasts 3–5 years (`< 12 µA`) on the exact same UU340 hardware, the remaining `511 µA` was known to be board-wide and software-controllable. All three suspects from the 2026-12-15 list were tested on `5F6C` on **2026-12-20** with a voltage regulator inserted between Hubble and `5F6C` (`vbus = 3.080 V`, `10 Ω` shunt, `−16 µA` INA219 `VIN-` bias offset).

### Voltage-Scaling & Regulator Observation
- Adding the regulator dropped `vbus` from `3.332 V → 3.080 V` (`−7.6%`) and introduced a **48.9 Hz** PFM/burst-mode switching ripple (`~40 ↔ 1,180 µA` at 12-bit, `vbus` rising on high-current bursts as the regulator recharges its output capacitor).
- Comparing `3.332 V` vs `3.080 V` proved the floor is **not** a passive resistor: the known `PB1` `84 kΩ` external pull-up scaled linearly (`39.5 µA → 36.2 µA`, `−8.4%`), whereas the floor barely moved (`511.0 µA → 507.6 µA`, `−0.66%` across `−7.6%` V), characteristic of an internally regulated / constant-current or active CMOS block.

### Sweep #4 — Suspects 1, 2 & Bonus Checks (All Eliminated)
| Step | Condition (`5F6C` @ `3.080 V`, `N 15` 128× avg) | Raw Hubble | **True current** | Delta vs Step 0 | Verdict |
|---|---|---:|---:|---:|---|
| Pre-OTA | `1.1.1-70` (`PB1` LOW, `enter_sleep_cont`) | `559.7 µA` | `543.7 µA` | `+36.2 µA` | Baseline before `PB1` fix |
| **Step 0** | `PB1` Hi-Z, `enter_sleep_cont()` (`PCON = 0x0E`) | `523.6 µA` | **`507.6 µA`** | `0.0 µA` | Reference |
| **Step 1** | Suspect 1a: `PINFUNCSYSCLK = 0x00` + no `PR1` pull-up | `523.6 µA` | `507.6 µA` | `+0.1 µA` | **Eliminated** (X-ray also confirms QFN-40 Pin 12 is NC) |
| **Step 2** | Suspect 1b: `PINFUNCSYSCLK = 0x02` (Hi-Z) + no `PR1` pull-up | `523.0 µA` | `507.0 µA` | `−0.5 µA` | **Eliminated** |
| **Step 3** | Suspect 2: `PA5` (`U4`) analog Hi-Z (`DIRA &= ~0x20`, `ANALOGA |= 0x20`) | `523.6 µA` | `507.6 µA` | `0.0 µA` | **Eliminated** |
| **Step 4** | Bonus: `LPXOSCGM = 0x08` (boost off, 4.6 µS), `LPOSCCONFIG = 0x01` | `522.5 µA` | `506.5 µA` | `−1.1 µA` | **Eliminated** |
| **Step 5** | Bonus: `enter_sleep()` (`PCON = 0x02`, `XRAMKEEP = 00`) | `522.2 µA` | **`506.2 µA`** | **`−1.3 µA`** | **Eliminated** — exact match to datasheet `ISL8K (2.2 µA) → ISL256 (0.9 µA)` |

*(Note: in Sweep #4, Step 6 did not run because `enter_sleep()` restarted into the bootloader with `GPIOENABLE = 0` and `PB3` frozen LOW, dropping into the bootloader command loop at `4.55 mA`. Suspect 3 was therefore run in a dedicated 1-step OTA build that skipped `enter_sleep()` and set `PB3` HIGH first.)*

### Suspect 3 — `enter_deepsleep()` (`PCON = 0x03`) Breakthrough
| Condition (`5F6C` @ `3.08 V`) | Hubble mode | Raw mean | **True board current** | `vbus` | Delta vs Sleep |
|---|---|---:|---:|---:|---:|
| Baseline (`enter_sleep_cont()`, `PCON = 0x0E`) | `N 15` (128× avg) | `523.7 µA` | **`507.6 µA`** | `3080.0 mV` | `0 µA` |
| `enter_sleep()` (`PCON = 0x02`, `XRAMKEEP = 00`) | `N 15` (128× avg) | `522.2 µA` | **`506.2 µA`** | `3080.0 mV` | `−1.3 µA` |
| **`enter_deepsleep()` (`PCON = 0x03`)** | `N 0` (9-bit, 84 µs, unavg) | `27.1 µA` | **`~11 µA`** | `3084.4 mV` | **`−496 µA`** |
| **`enter_deepsleep()` (`PCON = 0x03`)** | `N 3` (12-bit, 532 µs, G3) | `11.1–41.9 µA` | **`~0–26 µA`** | `3085.7 mV` | **`−482 to −508 µA`** |
| **`enter_deepsleep()` (`PCON = 0x03`)** | `N 3` (12-bit, 532 µs, G0 ±40 mV) | `32.6 µA` | **`~16 µA`** | `3085.7 mV` | **`−491 µA`** |

- **Independent `vbus` cross-check:** `vbus` on the output side of the `10 Ω` shunt rose by **`+5.7 mV`** (`3080.0 → 3085.7 mV`), corresponding to `ΔI ≈ 5.7 mV / 10 Ω = 570 µA` (within the INA219's `4 mV` bus LSB).
- **INA219 averaging caveat discovered:** In `enter_deepsleep()`, the regulator ripple crossed `0 mV` (`−76 µA` trough to `+1,090 µA` recharge burst). Whenever shunt samples alternate sign around zero, the INA219 hardware averager (`N 9..N 15`) wraps by `−65536 / N` (`−32,768` at 2×, `−16,384` at 4×, `−512·k` at 128×), producing bogus `−5,100` to `−11,250 µA` readings. Always verify near-zero / zero-crossing waveforms with unaveraged `N 3` (12-bit) or `N 0` (9-bit).

---

## 5. Root Cause Found & Fixed (2026-12-20) — Sweeps #5 & #6

### What Was Proven by Suspect 3 (`enter_deepsleep()`)
Comparing `libmf`'s `enter_sleep()` (`sleep.c`, `506.2 µA`) and `enter_deepsleep()` (`deepsleep.c`, `~12–26 µA`), the assembly sequences are identical except for bit 0 of `PCON` (`0x02` Sleep vs `0x03` Deep Sleep) with identical frozen pin latches (`GPIOENABLE = 0`). That proved **`~485 µA` was inside the AX8052F143's Sleep domain**.

### Sweep #5 — Pin Buffers, Peripherals & Clock Isolation (on Phase 1+2 firmware, `N 3` 12-bit unaveraged)
| Step | Condition (`5F6C` @ `3.08 V`, `N 3` unaveraged) | Raw mean | **True current** | `vbus` | Verdict |
|---|---|---:|---:|---:|---|
| Pre-OTA | `1.1.1-70` | `527.4 µA` | `511.4 µA` | `3082.9 mV` | Reference |
| **Step 0** | Phase 1+2 baseline (`PCON = 0x04` Bank 0 only, `LPXOSC`) | `506.9 µA` | `490.9 µA` | `3082.8 mV` | `−20.5 µA` (Bank 1 off + clean UART/PHY) |
| **Step 1** | `ANALOGA = 0xFF`, `PB2`/`PC3`/`PC5–7` driven LOW | `505.0 µA` | `489.0 µA` | `3082.9 mV` | Floating GPIO buffers **eliminated** |
| **Step 2** | All Port A/B/C pins driven as outputs (zero inputs) | `509.0 µA` | `493.0 µA` | `3082.9 mV` | Eliminated |
| **Step 3** | All peripherals, `PALT*`, `PINSEL`, `INTCHG*` zeroed | `507.0 µA` | `491.0 µA` | `3082.9 mV` | Eliminated |
| **Step 4** | `wtimer0 = CLKSRC_LPOSC` + `OSCFORCERUN = 0` + `LPXOSCDIS` | **`45.0 µA`** | **`29.0 µA`** | **`3085.6 mV`** | **`−462 µA` DROP — woke cleanly on schedule!** |
| **Step 5** | Step 4 + `DIRR = 0`, `PORTR = 0` | **`36.2 µA`** | **`20.2 µA`** | **`3085.6 mV`** | **`−471 µA` total — woke cleanly & rebooted** |

### Sweep #6 — Exact 1-Line Root Cause (`FRCOSCCONFIG`)
| Step | Condition (`5F6C` @ `3.08 V`, `N 3` unaveraged, inner 4 s) | Raw mean | **True current** | `vbus` | Delta vs Step 0 |
|---|---|---:|---:|---:|---:|
| **Step 0** | Baseline (`FRCOSCCONFIG = (6<<3) \| CLKSRC_LPXOSC`, `LPOSCCONFIG = 0x09`) | `501.7 µA` | `485.7 µA` | `3083.0 mV` | `0 µA` |
| **Step A** | **`FRCOSCCONFIG = 0x00` ONLY** (`LPXOSC` 32.768 kHz still running!) | **`40.3 µA`** | **`24.3 µA`** | **`3085.5 mV`** | **`−461.4 µA`** |
| **Step B** | **`FRCOSCCONFIG = 0x00` + `LPOSCCONFIG = 0x00`** (`LPXOSC` still running!) | **`36.5 µA`** | **`20.5 µA`** | **`3085.5 mV`** | **`−465.2 µA`** |
| **Step C** | `CLKSRC_LPOSC` + `LPXOSCDIS` | `41.8 µA` | `25.8 µA` | `3085.4 mV` | `−459.9 µA` (`LPXOSC` uses less than `LPOSC`!) |

### Exact Mechanism (AND9349/D, p. 36 — `FRCOSCCONFIG`)
1. Both `shelfhw_init()` and `shelfhw_resume_clocks()` wrote `FRCOSCCONFIG = (6 << 3) | CLKSRC_LPXOSC;` to calibrate the 20 MHz `FRCOSC` against the 32.768 kHz crystal and **never cleared `FRCOSCCONFIG` afterwards**.
2. Per **AND9349/D**, the AX8052's FRC calibrator is **opportunistic**: *"the calibration logic is always turned on, but is inactive until the reference oscillator is needed for another purpose."*
3. Because `SHELF_WAKE_LPXOSC = 1` keeps `LPXOSC` running during Sleep to clock `wtimer0`, leaving `FRCOSCCONFIG.CALSRC = CLKSRC_LPXOSC` kept the **20 MHz `FRCOSC` oscillator powered ON continuously during Sleep** (`~461 µA`, constant-current self-biased RC oscillator — explaining the voltage-independent `−0.66%` slope!).
4. Similarly, leaving `LPOSCCONFIG = 0x09` kept the unused `LPOSC` calibrator active (`~3.8 µA`).

### Permanent Firmware Fix Applied ([`platform/ax8052/shared/shelfhw/shelfhw.c`](../ShelfKit-Firmware/platform/ax8052/shared/shelfhw/shelfhw.c))
- **`frc_calibrate()`**: sets `FRCOSCCONFIG = (6 << 3) | CLKSRC_LPXOSC;` before calibrating and clears **`FRCOSCCONFIG = 0x00;`** (`CALSRC = Off`) as soon as calibration finishes (retained only on `SHELF_HOST_RX_ISR` hubs for continuous 460800-baud tracking).
- **`shelfhw_init()` & `shelfhw_resume_clocks()`**: sets **`LPOSCCONFIG = 0x00;`** when `SHELF_WAKE_LPXOSC == 1` (keeping `0x09` only on `LPOSC` builds).
- **Combined with `PB1` Hi-Z (`pwr.c`) and Bank 0–only XRAM retention (`SHELF_XRAM_KEEP = 0x04`):**
  - **Live end-to-end verification on `5F6C`** (`27,323 B` Phase 1+2 + Sleep-fix OTA, `N 3` unaveraged 12-bit, `3.085 V` bench regulator):
    - Before fix (pre-OTA, 21 s, `n = 7,085`): `502.05 µA` raw / **`486.05 µA` true** (`vbus = 3083.00 mV`)
    - After fix — 58 s steady scheduled Sleep (`n = 20,246`): `34.41 µA` raw / **`18.41 µA` true** (`vbus = 3085.44 mV`, **`−467.6 µA` / `−96.2%`**)
    - Scheduled 60 s poll landed right on time (`up=61s`, `att=1`, `rssi=-26`) and returned immediately to **`20.09 µA` true** Sleep; full 60 s cycle average including poll = **`25.14 µA` true**.
  - Projected CR2450 battery life (620 mAh, 300 s polls = `~2.3 µA` avg + `18.4 µA` sleep = **`20.7 µA`** on the bench regulator; lower on a bare cell without regulator quiescent draw): **3.4 to 5+ years** (up from 24–40 days).

---

## 6. Clean Direct-Supply Measurements (2026-12-20, No Regulator): NFC ON vs OFF, ECO Image Push & Calibrated Model

Removing the bench PFM voltage regulator (`3.335 V` direct supply through Hubble's `10 Ω` shunt, `N 3` 12-bit unaveraged, `TARE 0`) eliminated the regulator's `~16–35 µA` light-load quiescent current and ~50% light-load PFM efficiency artifact (which had inflated `rail=hold` to `~700–736 µA` through the regulator).

### Direct-Supply Sleep: NFC OFF (`rail=off`) vs NFC ON (`rail=hold`)

> **Solved 2026-12-21:** NFC tap mode no longer holds the rail (from 1.1.1-82). 5F6C on Hubble: 400 µA raw
> before, 18.2 µA after, against 15.5-18.1 µA in battery saver. The `rail=hold` figures below describe
> firmware up to 1.1.1-81. See [nfc-field-detect.md](nfc-field-detect.md).

Measured across a live `SM_OP_SET_RAIL` transition on `5F6C` running the Phase 1+2 + Sleep-fix firmware (with `SPMODE=0`/`SPCLKSRC=0x07` in `extflash_power_down()` and `EXTIRQ1` gated off during Sleep in `shelfhw_poll()`):

| Mode | Raw Hubble (`3.33 V`, `N 3`) | True current @ `3.33 V` | Scaled to `3.0 V` CR2450 | Notes |
|---|---:|---:|---:|---|
| **NFC OFF** (`rail=off`, `pf=01`, `n=13,648`) | **`15.53 µA`** (`sd=17.5`) | **`~1.5–2.5 µA`** | **`~2 µA`** (modeled **`3.0 µA`** incl. `~1 µA` self-discharge) | Right at INA219 `VIN-` input bias (`~13.5–14 µA` @ `3.335 V`); matches AX8052 `ISL4K` (`1.5 µA`) + AX5043 Deep Sleep (`0.3 µA`)! |
| **NFC ON** (`rail=hold`, `pf=00`, `n=18,366`) | **`396.74 µA`** (`sd=17.7`) | **`~383 µA`** | **`346 µA`** | Exact offset-free delta **`+381.21 µA`** @ `3.331 V` → **`+343.3 µA`** @ `3.0 V` (`~300 µA` `PA5` `10 kΩ` pull-up + `~43 µA` switched rail loads) |

> **NFC ON vs OFF summary:** Keeping NFC tap wake enabled (`rail=hold`) adds **`+343 µA`** continuous at `3.0 V` (**`~70×` higher** total idle draw at 5-minute check-ins, dropping CR2450 life from **multi-year shelf-life limited** down to **`~74 days`**). The server's **Power mode** switch (`SM_OP_SET_RAIL`) toggles between both modes over the air on the next check-in and now displays the live battery-life impact right next to the dropdown.

### Live ECO Image Push Verification (`service-5F6C.png`, 13 frames, BWR 152×296)
- **Transfer:** 13 windowed ECO DATA frames delivered in **`4.4 s`** with `att=1` on every frame (0 retries), decoded cleanly via Bank 1 `scratch.eco`.
- **ECO RX + decode + EPD init (`4.56 s`):** `75.44 mAs` raw (`~76.5 mAs` incl. TX peaks, `16.5 mA` avg).
- **IL0373 BWR refresh waveform (`21.63 s`):** **`117.88 mAs`** (`5.45 mA` avg, `13.8 mA` peak, `0` overflows).
- **Total per ECO image update:** **`~195 mAs`** (`0.054 mAh` = **`0.0087%`** of a 620 mAh CR2450, or **`+2.26 µA`** average per daily image push).

### Calibrated Battery-Life Model (Firmware `shelf_config.h` + Server `app.py` / `app.js` / `diag.js`)
Constants calibrated directly to the Hubble measurements above (`620 mAh` nominal CR2450, `85%` = `527 mAh` usable to 2.0 V):
- `SHELF_PWR_SLEEP_OFF_UA = 3`, `SHELF_PWR_SLEEP_NFC_UA = 6` for NFC tap mode (`RAIL_SLEEP_UA()` in `pow_update()`; up to 1.1.1-81 `SHELF_PWR_SLEEP_HOLD_UA = 346`)
- `SHELF_PWR_MCU_UA = 4300`, `SHELF_PWR_STANDBY_UA = 300`, `SHELF_PWR_RADIO_UA = 11500`, `SHELF_PWR_PANEL_UA = 5200`, `SHELF_PWR_TX_UAS = 240` (`~705 µAs`/poll, `~195 mAs`/ECO push)

| Check-in interval | NFC OFF (`rail=off`), 0 pushes/d | NFC OFF (`rail=off`), 1 push/d | NFC ON (`rail=hold`), 0 pushes/d |
|---|---:|---:|---:|
| **1 min (`60 s`)** | `14.8 µA` → **`4.8 yr`** (`4.1 yr` usable) | `17.0 µA` → **`4.2 yr`** (`3.5 yr` usable) | `357.8 µA` → **`72 d`** (`61 d` usable) |
| **5 min (`300 s`)** | `5.4 µA` → **`13.2 yr`** *(cell shelf-life limited ~5–7 yr)* | `7.6 µA` → **`9.3 yr`** (`7.9 yr` usable) | `348.4 µA` → **`74 d`** (`63 d` usable) |
| **30 min (`1800 s`)** | `3.4 µA` → *(cell shelf-life limited)* | `5.6 µA` → **`12.5 yr`** *(shelf-life limited)* | `346.4 µA` → **`75 d`** (`63 d` usable) |
| **2 hours (`7200 s`)** | `3.1 µA` → *(cell shelf-life limited)* | `5.4 µA` → **`13.2 yr`** *(shelf-life limited)* | `346.1 µA` → **`75 d`** (`63 d` usable) |

/**
 * @file pm.h
 * @brief BURTC 1024 Hz monotonic timer and EM1/EM2 low-power sleep for Ganymede
 */

#ifndef PM_H
#define PM_H

#include <stdint.h>

/* Starts BURTC on LFRCO at 1024 Hz (runs continuously across EM0, EM1 and EM2). */
void     pm_init(void);

/* Monotonic milliseconds since pm_init() (derived from BURTC->CNT). */
uint32_t pm_ms(void);

/* An interrupt that wants the main loop back calls this: it ends pm_sleep_s() early. */
void     pm_wake(void);

/* Sleeps for `seconds` seconds, or until pm_wake() (the BURTC compare interrupt wakes it).
 * Restores HFXO 38.4 MHz SYSCLK on wakeup. Returns elapsed seconds. */
uint32_t pm_sleep_s(uint16_t seconds);

/* Triggers a clean Cortex-M33 system reset. */
void     pm_chip_reset(void);

#endif /* PM_H */

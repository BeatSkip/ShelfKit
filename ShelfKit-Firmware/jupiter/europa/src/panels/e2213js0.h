/**
 * @file e2213js0.h
 * @brief Callisto's panel: Pervasive Displays E2213JS0 "Spectra" BWR, 104 x 212
 *
 * The US Vusion 2.2" label, marked SE2213JS0E1. 13 bytes per row, MSB first. Its controller
 * wants 1 = ink in both planes, the reverse of the Z39, so EPD_OUT inverts every byte on the
 * way out and the rest of the firmware and the server keep 0 = ink. Sequences from Pervasive's
 * PDLS_EXT3_Basic_Global library (COG_SmallCJ_*). BUSY is low while busy, as on the Z39.
 *
 * Driver by Mark Arvidson (github.com/sagacis).
 *
 * Included twice: by epd.h for the size, and by epd.c (EPD_PANEL_CODE) for the sequences.
 */
#ifndef PANEL_E2213JS0_H
#define PANEL_E2213JS0_H

#define EPD_W   104     /* portrait: 104 wide ...            */
#define EPD_H   212     /* ... x 212 tall                    */
#define EPD_OUT(b) ((uint8_t)~(b))   /* 1 = ink on this panel */

#endif

#ifdef EPD_PANEL_CODE

#include <libmfadc.h>

/* BUSY has a fixed polarity here: low while busy, high when ready. Wait up to ms for ready;
 * 1 = ready, 0 = still busy. */
static uint8_t panel_wait_ready(uint16_t ms)
{
    while (!EPD_BUSY && ms) {
        delay(1000);
        ms--;
    }
    return EPD_BUSY ? 1 : 0;
}

/* The waveform follows the temperature we give it. The chip's own sensor is a few degrees off at
 * most; a reading that cannot be right counts as 25 C. */
static uint8_t panel_temp(void)
{
    uint8_t t = (uint8_t)((uint16_t)(adc_measure_temperature() + 128) >> 8);    /* whole degrees */

    if (t & 0x80)                       /* below zero: the coldest the panel is made for */
        return (t >= (uint8_t)-30) ? 0 : 25;
    if (t > 70)
        return 25;
    return (t > 40) ? 40 : t;
}

static inline void panel_init(void)
{
    /* Soft reset, temperature, panel setting. The resolution is fixed by the panel; power on
     * comes after the data, in panel_before_refresh(). The first power-up after boot can leave
     * BUSY low for a while, and commands sent then draw nothing, so wait for ready first, as
     * Pervasive does. */
    (void)panel_wait_ready(2000);
    epd_cmd(0x00);                      /* soft reset */
    epd_data(0x0E);
    epd_delay_ms(5);
    (void)panel_wait_ready(2000);
    epd_cmd(0xE5);                      /* input temperature, 0 to 40 C */
    epd_data(panel_temp());
    epd_cmd(0xE0);                      /* active temperature */
    epd_data(0x02);
    epd_cmd(0x00);                      /* PSR */
    epd_data(0xCF);
    epd_data(0x8D);
}

/* This panel powers its booster after the frame data, just before the refresh. */
static inline uint8_t panel_before_refresh(void)
{
    epd_cmd(0x04);
    (void)panel_wait_ready(2500);
    return 1;                           /* high = ready */
}

#endif /* EPD_PANEL_CODE */

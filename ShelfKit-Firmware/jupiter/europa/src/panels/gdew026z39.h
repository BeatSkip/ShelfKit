/**
 * @file gdew026z39.h
 * @brief Europa's panel: Good Display GDEW026Z39, 2.6" BWR, 152 x 296, IL0373 controller
 *
 * Included twice: by epd.h for the size, and by epd.c (EPD_PANEL_CODE) for the sequences.
 * What a panel file must define is listed in epd.h.
 */
#ifndef PANEL_GDEW026Z39_H
#define PANEL_GDEW026Z39_H

#define EPD_W   152     /* portrait: 152 wide ...            */
#define EPD_H   296     /* ... x 296 tall (rotated 296x152)  */
#define EPD_OUT(b) (b)  /* 0 = ink, as the server sends it   */

#endif

#ifdef EPD_PANEL_CODE

static inline void panel_init(void)
{
    /* Booster soft start */
    epd_cmd(0x06);
    epd_data(0x17);
    epd_data(0x17);
    epd_data(0x17);

    /* Power on, then wait for the booster */
    (void)epd_cmd_wait(0x04, 300, 2500);

    /* Panel setting: LUT from OTP, BWR format */
    epd_cmd(0x00);
    epd_data(0x0F);

    /* Resolution: 152 (wide) x 296 (tall) - the proven 3-byte form */
    epd_cmd(0x61);
    epd_data((uint8_t)EPD_W);           /* 0x98 */
    epd_data((uint8_t)(EPD_H >> 8));    /* 0x01 */
    epd_data((uint8_t)EPD_H);           /* 0x28 */

    /* VCOM and data interval */
    epd_cmd(0x50);
    epd_data(0x77);
}

/* Just before the refresh command: the level BUSY has while the panel is idle. */
static inline uint8_t panel_before_refresh(void)
{
    return EPD_BUSY;
}

#endif /* EPD_PANEL_CODE */

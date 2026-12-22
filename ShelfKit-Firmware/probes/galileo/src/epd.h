/**
 * @file epd.h
 * @brief Minimal driver for the SES-Imagotag e-paper displays: both panels, chosen at run time
 *
 * EPD_PANEL_E2213: Callisto's 2.2" (104 x 212), sequences from jupiter/europa/src/panels/e2213js0.h.
 * EPD_PANEL_Z39, described below: Europa's 2.6".
 *
 * Display: Good Display GDEW026Z39 (2.6", native 296x152, black/white/red)
 * with the IL0373 controller, driven **rotated** as 152 wide x 296 tall -
 * exactly how the stock imagotag firmware drives the tag.
 *
 * Wiring (this board, see documentation/signal-list.md):
 *   PA0 = D/C      (0 = command, 1 = data)
 *   PA1 = CS       (active low)
 *   PB2 = BUSY     (input; LOW = busy on these tags - see epd.c)
 *   PB5 = RST      (active low; NOTE: shared with the UART RX function -
 *                   UART0 must be off while the panel is driven)
 *   SPI: PC1 = SCK, PC2 = MOSI (see spi.h)
 *
 * Framebuffer format (BWR, one bit per pixel per plane):
 *   black/white plane: 0 = black ink, 1 = white
 *   red plane:         0 = red ink,   1 = white
 *   one byte holds 8 horizontal pixels, MSB = leftmost pixel:
 *   byte index = (y * width + x) / 8, bit = 0x80 >> (x & 7)
 *
 * Sizes: 5624 bytes per plane (the 2.2": 2756). Both planes together (11.2 KB) exceed the
 * 8 KB XRAM, so stream the frame in pieces: epd_stream_begin() / epd_stream_write().
 */

#ifndef EPD_DRIVER_H
#define EPD_DRIVER_H

#include <ax8052f143.h>
#include <libmftypes.h>

/* ── Panel selection ──────────────────────────────────────────────────── */
#define EPD_PANEL_Z39       0       /* 152 x 296, GDEW026Z39 (Europa board)  */
#define EPD_PANEL_E2213     1       /* 104 x 212, E2213JS0 (Callisto board) */

extern uint8_t __xdata epd_panel;           /* EPD_PANEL_*: read it, set it with epd_select() */
extern uint16_t __xdata epd_plane_bytes;    /* bytes per monochrome plane */

/* Choose the panel. Nothing is sent to it until the next picture. */
void epd_select(uint8_t panel);

/* ── API ──────────────────────────────────────────────────────────────── */
/* Reset the panel and run its init sequence (OTP LUT). Requires spi_init() first. */
void epd_open(void);

/* Stream a plane in pieces: epd_stream_begin(0x10 or 0x13) selects the plane,
 * then any number of epd_stream_write() calls append bytes to it. */
void epd_stream_begin(uint8_t cmd);
void epd_stream_write(const uint8_t __xdata *data, uint8_t len);

/* Power the panel off (POF), then deep sleep - unless the panel is reset over SPI
 * (HUB_EPD_SOFT_RESET), because only the RST pin leaves deep sleep. */
void epd_sleep(void);

/* ── BUSY result codes (see epd_cmd_wait in epd.c) ────────────────────── */
/* Whatever a command that makes the panel busy reported. A refresh that does
 * not reach EPD_BUSY_DONE did not happen, no matter what the panel was sent:
 * EPD_BUSY_NONE in particular means the IL0373 never reacted at all (no supply,
 * no reset, wrong pin) - that is a wiring/power fault, not a timing one. */
#define EPD_BUSY_NONE       0   /* BUSY never left idle: nothing happened */
#define EPD_BUSY_DONE       1   /* BUSY pulsed and came back: command ran  */
#define EPD_BUSY_TIMEOUT    2   /* still busy when the wait ran out         */

/* Start a screen refresh (IL0373 0x12) without blocking; epd_busy_active() says whether the
 * waveform is still running. */
void epd_refresh_begin(void);
uint8_t epd_busy_active(void);

#endif /* EPD_DRIVER_H */

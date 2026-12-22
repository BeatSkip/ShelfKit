/**
 * @file epd.h
 * @brief Minimal driver for the SES-Imagotag e-paper display
 *
 * Display: Good Display GDEW026Z39 (2.6", native 296x152, black/white/red)
 * with the IL0373 controller, driven **rotated** as 152 wide x 296 tall -
 * exactly how the stock imagotag firmware drives the tag.
 * (GDEW0213Z16 2.13" panels: change EPD_W/EPD_H and the epd_open() TRES
 * bytes accordingly.)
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
 *   byte index = (y * EPD_W + x) / 8, bit = 0x80 >> (x & 7)
 *
 * Sizes: 5624 bytes per plane. Both planes together (11.2 KB) exceed the
 * 8 KB XRAM, so stream the frame in two steps with epd_upload() (see
 * epd_display()); a static image can live in CODE (const) memory instead.
 */

#ifndef EPD_DRIVER_H
#define EPD_DRIVER_H

#include <ax8052f143.h>
#include <libmftypes.h>

/* ── Panel selection ──────────────────────────────────────────────────── */
/* SHELF_PANEL_22=1 (Callisto): the US Vusion 2.2" BWR, whose panel is marked SE2213JS0E1 -
 * a Pervasive Displays E2213JS0 "Spectra" 2.13" BWR, 104 x 212 (13 bytes per row, MSB first).
 * Its controller wants 1 = ink in both planes, the reverse of the Z39, so the driver inverts
 * every byte on the way out (EPD_OUT) and the rest of the firmware and the server keep the
 * Z39's 0 = ink convention. Init sequence from Pervasive's PDLS_EXT3_Basic_Global library
 * (COG_SmallCJ_*). BUSY is low while busy, as on the Z39. */
#if defined(SHELF_PANEL_22) && SHELF_PANEL_22
#define EPD_W   104     /* portrait: 104 wide ...            */
#define EPD_H   212     /* ... x 212 tall                    */
#define EPD_OUT(b) ((uint8_t)~(b))   /* 1 = ink on this panel */
#else
#define EPD_W   152     /* portrait: 152 wide ...            */
#define EPD_H   296     /* ... x 296 tall (rotated 296x152)  */
#define EPD_OUT(b) (b)
#endif

/* Bytes per monochrome plane: round up (W*H/8). 32-bit math: W*H does
 * not fit SDCC's 16-bit int. */
#define EPD_PLANE_BYTES  ((uint16_t)(((uint32_t)EPD_W * EPD_H + 7u) / 8u))

/* ── API ──────────────────────────────────────────────────────────────── */
/* Everything needed to open the IL0373 panel (OTP LUT) for streaming. */
void epd_open(void);

/* Stream a plane in pieces: epd_stream_begin(0x10 or 0x13) selects the plane,
 * then any number of epd_stream_write() calls append bytes to it. */
void epd_stream_begin(uint8_t cmd);
void epd_stream_write(const uint8_t __xdata *data, uint8_t len);

/* Put the panel into deep sleep (minimal power). */
void epd_sleep(void);

/* ── BUSY result codes (see epd_cmd_wait in epd.c) ────────────────────── */
/* Whatever a command that makes the panel busy reported. A refresh that does
 * not reach EPD_BUSY_DONE did not happen, no matter what the panel was sent:
 * EPD_BUSY_NONE in particular means the IL0373 never reacted at all (no supply,
 * no reset, wrong pin) - that is a wiring/power fault, not a timing one. */
#define EPD_BUSY_NONE       0   /* BUSY never left idle: nothing happened */
#define EPD_BUSY_DONE       1   /* BUSY pulsed and came back: command ran  */
#define EPD_BUSY_TIMEOUT    2   /* still busy when the wait ran out         */

/* Start a screen refresh (IL0373 0x12) without blocking: epd_refresh_begin()
 * notes the idle level of BUSY, epd_busy_active() says whether the waveform is
 * still running so the caller can sleep between polls. */
void epd_refresh_begin(void);
uint8_t epd_busy_active(void);

#endif /* EPD_DRIVER_H */

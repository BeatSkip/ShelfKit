/**
 * @file epd.c
 * @brief The hub's panel driver: IL0373 / GDEW026Z39 (2.6", 152x296 BWR) and, when the host
 * chose it, E2213JS0 (2.2", 104x212 BWR)
 *
 * The 2.2" sequences are Callisto's own (e2213js0.h, by Mark Arvidson). It wants 1 = ink, and
 * powers its booster after the data; the host and the flash keep 0 = ink for both.
 *
 * The 2.6":
 * Init sequence is byte-for-byte the sequence proven on this exact panel
 * on the SES-Imagotag tag, from three independent implementations:
 *   - andrei-tatar/imagotag-hack  firmware/src/display/epd.c  (8051, CC2510 tag)
 *   - angrymew/firmware-cc2510    src/display/epd.c           (identical)
 *   - michaelkamprath/ePaperDriverLib (GDEW026Z39 configuration)
 * See GDEW026Z39-init-reference.md in the repo root for the full notes.
 *
 *   BTST 0x06 = 0x17,0x17,0x17      booster soft start
 *   PON  0x04                        power on, wait BUSY
 *   PSR  0x00 = 0x0F                 LUT from OTP, BWR format
 *   TRES 0x61 = 0x98,0x01,0x28       resolution 152 x 296 (3 bytes)
 *   CDI  0x50 = 0x77                 VCOM and data interval
 *
 * No LUT tables are uploaded (OTP LUT), no PWR/PLL/VCM_DC commands -
 * those belong to other IL0373 panels, not the Z39.
 *
 * Refresh: 0x10 = black/white plane, 0x13 = red plane (5624 bytes each),
 * 0x12 = refresh. Bit value 0 = ink, 1 = white in both planes.
 */

#include "epd.h"
#include "spi.h"
#include "board.h"
#include "shelf_config.h"

/* the 2.6" panel's size, for its TRES command */
#define Z39_W               152
#define Z39_H               296
#define Z39_PLANE_BYTES     5624u
#define E2213_PLANE_BYTES   2756u

#if HUB_DISPLAY       /* shelf_config.h: no panel on this hub build */

/* ── low level ────────────────────────────────────────────────────────── */

static void epd_cmd(uint8_t cmd)
{
    EPD_DC = 0;
    spi_select(SPI_DEV_EPD);
    spi_transfer(cmd);
    spi_deselect(SPI_DEV_EPD);
    EPD_DC = 1;
}

static void epd_data(uint8_t data)
{
    spi_select(SPI_DEV_EPD);
    spi_transfer(data);
    spi_deselect(SPI_DEV_EPD);
}

/* libmf's delay() takes microseconds and tops out at ~65 ms per call. */
static void epd_delay_ms(uint16_t ms)
{
    while (ms--)
        delay(1000);
}

/* Send a command that makes the panel busy and wait it out. Polarity-agnostic and
 * bounded, like the boot demo that is proven on this hardware: the idle level is
 * sampled before the command, then BUSY must leave it (up to start_ms) and come
 * back (up to done_ms). An unbounded wait here hangs the whole tag, which then
 * stops acknowledging the image frames that follow BEGIN.
 *
 * The return value says what the panel did, which is the difference between
 * "refreshed" and "never had power" and is logged by the caller:
 *   0 = BUSY never left idle, the panel did not react at all
 *   1 = BUSY pulsed and came back, the command really ran
 *   2 = BUSY stayed asserted, the wait ran out (long refresh, do not power off) */
static uint8_t epd_cmd_wait(uint8_t cmd, uint16_t start_ms, uint16_t done_ms)
{
    uint8_t idle = EPD_BUSY;
    uint16_t t;

    epd_cmd(cmd);
    for (t = start_ms; EPD_BUSY == idle; t--) {
        if (!t)
            return EPD_BUSY_NONE;
        delay(1000);
    }
    for (t = done_ms; EPD_BUSY != idle; t--) {
        if (!t)
            return EPD_BUSY_TIMEOUT;
        delay(1000);
    }
    return EPD_BUSY_DONE;
}

/* Callisto's panel: panel_init(), panel_before_refresh() and EPD_OUT() */
#define EPD_PANEL_CODE
#include "e2213js0.h"

uint8_t __xdata epd_panel = HUB_PANEL;
uint16_t __xdata epd_plane_bytes = HUB_PANEL ? E2213_PLANE_BYTES : Z39_PLANE_BYTES;

/* ── public API ───────────────────────────────────────────────────────── */

void epd_select(uint8_t panel)
{
    epd_panel = panel;
    epd_plane_bytes = panel == EPD_PANEL_E2213 ? E2213_PLANE_BYTES : Z39_PLANE_BYTES;
}

void epd_open(void)
{
    /* Control pins: DC out, RST out, BUSY in. CS (PA1) is set up by
     * spi_init(). NOTE: RST shares PB5 with the UART RX function - the
     * UART must not be enabled while the panel is being driven (the boot
     * demo in main.c therefore does not init UART0). */
    DIRA |= 0x01;                       /* DC on PA0, output */
    DIRB &= (uint8_t)~0x04;             /* BUSY on PB2, input */
    EPD_DC = 1;
    /* Hub: PB5 is the serial RX, so it is left alone. */
    epd_delay_ms(100);
    if (epd_panel == EPD_PANEL_E2213) {
        panel_init();                   /* has its own soft reset */
        return;
    }
#if HUB_EPD_SOFT_RESET
    /* Soft reset over SPI: RST_N (PSR bit 0) low resets the controller's registers and
     * stops the booster, as the RST pin would; set it again before anything else, because
     * with RST_N low every driver function is disabled. The full PSR follows below. */
    epd_cmd(0x00);
    epd_data(0x0E);
    epd_delay_ms(10);
    epd_cmd(0x00);
    epd_data(0x0F);
    epd_delay_ms(10);
#endif
    /* Either way img_rx.c has just cycled the panel's rail, which resets it too. */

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
    epd_data((uint8_t)Z39_W);           /* 0x98 */
    epd_data((uint8_t)(Z39_H >> 8));    /* 0x01 */
    epd_data((uint8_t)Z39_H);           /* 0x28 */

    /* VCOM and data interval */
    epd_cmd(0x50);
    epd_data(0x77);
}

void epd_stream_begin(uint8_t cmd)
{
    epd_cmd(cmd);
}

void epd_stream_write(const uint8_t __xdata *data, uint8_t len)
{
    spi_select(SPI_DEV_EPD);
    if (epd_panel == EPD_PANEL_E2213) {
        while (len--) {
            spi_transfer(EPD_OUT(*data));
            data++;
        }
    }
    else {
        while (len--)
            spi_transfer(*data++);
    }
    spi_deselect(SPI_DEV_EPD);
}

void epd_sleep(void)
{
    (void)epd_cmd_wait(0x02, 500, 2500);    /* power off */
#if !HUB_EPD_SOFT_RESET
    epd_cmd(0x07);                          /* deep sleep */
    epd_data(0xA5);
#endif
    /* With the soft reset there is no deep sleep: only the RST pin, which this hub does
     * not drive, would bring the panel out of it. The caller cuts the rail anyway. */
}

/* The refresh without the wait (as on the tag): epd_refresh_begin() notes BUSY's idle level
 * and sends 0x12, epd_busy_active() says whether the waveform is running. img_rx.c polls it
 * from the main loop, so the hub keeps answering polls during its own ~15 s refresh. */
static uint8_t __xdata refresh_idle;

void epd_refresh_begin(void)
{
    if (epd_panel == EPD_PANEL_E2213)
        refresh_idle = panel_before_refresh();
    else
        refresh_idle = EPD_BUSY;
    epd_cmd(0x12);
}

uint8_t epd_busy_active(void)
{
    return EPD_BUSY != refresh_idle;
}

#endif /* HUB_DISPLAY */

/**
 * @file img_rx.c
 * @brief The hub's own panel: picture receiver, see img_rx.h
 *
 * PB5 is both the serial RX and the panel's RST, so every byte from the host resets the panel
 * and a picture cannot be streamed into it. It is staged in the SPI flash instead, and the
 * panel is only touched once the host has gone quiet:
 *
 *   BEGIN   powers the rail (the flash is on it) and picks the next flash slot
 *   CHUNK   goes to the flash; a sector is erased when the first chunk reaches it
 *   END     checks that both planes are complete, then img_rx_poll() does the rest from the
 *           main loop: rail off (the panel's reset), rail on, init, copy both planes from the
 *           flash, refresh, rail off. The answer to END is printed when that is over.
 *
 * From END until its answer (~25 s) the host must not send a single byte. The radio keeps
 * working: tags that poll meanwhile are answered.
 *
 * Answers to END: "OK img"; "ERR incomplete" (chunks are missing); "ERR flash" (what came back
 * from the flash is not what went in; the panel keeps its old picture); "ERR panel" (it did not
 * react, never finished, or stopped early, which is what a byte on the serial line does).
 * "img done busy=1 21.6s" in the log is what the panel did: busy=0 never reacted, 2 still busy
 * when the wait ran out (it is then left powered rather than cut off mid-waveform).
 */

#include <libmf.h>
#include <libmfwtimer.h>
#include "board.h"
#include "epd.h"
#include "flash.h"
#include "pwr.h"
#include "shelfhw.h"
#include "shelf_config.h"
#include "shelfmsg.h"
#include "spi.h"

extern uint8_t __xdata hub_led;        /* main.c: the green activity flashes, set by 'G' */
#include "img_rx.h"

#if HUB_DISPLAY       /* shelf_config.h: no panel on this hub build */

/* The hub can be busy with another tag's poll or a retry for a few seconds, so a
 * short gap is normal mid-transfer. */
#define IMG_TIMEOUT_TICKS   (30u * SHELFHW_TICKS_PER_S)

/* Sectors 0-2 hold the OTA header, the identity and the settings (shelfota.h): never touch
 * them. The slots after them take turns, which spreads the wear; four fit even a 64 KB chip. */
#define SLOT_BASE           0x3000UL
#define SLOT_SECTORS        3u
#define SLOT_BYTES          (SLOT_SECTORS * 4096UL)
#define SLOTS               4u
#define IMG_BYTES           (2u * epd_plane_bytes)

#define RAIL_OFF_TICKS      SHELFHW_MS_TO_TICKS(300)
#define RAIL_ON_TICKS       SHELFHW_MS_TO_TICKS(100)
#define REFRESH_START_TICKS (3u * SHELFHW_TICKS_PER_S)
#define REFRESH_MIN_TICKS   (5u * SHELFHW_TICKS_PER_S)  /* a full waveform takes 15 s or more */
#define REFRESH_DONE_TICKS  (60u * SHELFHW_TICKS_PER_S)

#define COPY_CHUNK          128u

/* Internal RAM is nearly full on the hub: everything lives in XRAM */
static uint8_t __xdata active;          /* between BEGIN and END */
static uint8_t __xdata slot;
static uint32_t __xdata base;           /* flash address of this picture */
static uint16_t __xdata pos;            /* bytes stored so far, both planes in a row */
static uint8_t __xdata erased;          /* sectors of the slot erased so far */
static uint16_t __xdata sum_in;         /* checksum of what was stored ... */
static uint16_t __xdata sum_out;        /* ... and of what was read back */
static uint16_t __xdata last_rx;

static enum {
    DRAW_NONE = 0,
    DRAW_RAIL_OFF,                      /* the panel's supply drains: its reset */
    DRAW_RAIL_ON,                       /* the supply settles */
    DRAW_COPY,                          /* flash -> panel, one piece per main loop pass */
    DRAW_START,                         /* refresh sent, BUSY not seen yet */
    DRAW_RUN                            /* the waveform is running */
} __xdata draw;
static uint16_t __xdata draw_t0;        /* when this step started */
static uint8_t __xdata copy_buf[COPY_CHUNK];

/* Switch the rail off with every line into its chips low. A high line feeds the unpowered
 * chips through their protection diodes (1.1 mA measured on the tag), and the panel would
 * then keep enough supply to miss its reset. PB1 (NFC CS) has its own pull-up: an input. */
static void rail_off(void)
{
    SPMODE = 0x00;
    SPCLKSRC = 0x07;
    PORTC &= (uint8_t)~0x0F;            /* flash CS, SCK, MOSI, and MISO's pull-up */
    PORTA &= (uint8_t)~0x03;            /* D/C, panel CS */
    DIRB &= (uint8_t)~0x02;
    PORTB &= (uint8_t)~0x06;            /* no pull-ups on NFC CS and BUSY */
    pwr_init();                         /* PA5 an output, driven off */
}

static void draw_step(uint8_t to)
{
    draw = to;
    draw_t0 = (uint16_t)wtimer0_curtime();
}

static uint8_t on_begin(void)
{
    static uint8_t __xdata id[3];
    uint8_t i;

    log_puts("img begin\r\n");
    if (hub_led)
        shelfhw_led_pulse(SHELFHW_LED_GREEN, SHELFHW_LED_PULSE_MS);
    active = 0;
    pwr_init();
    pwr_on();
    spi_init();
    for (i = 0; i < 10; i++)            /* the rail and the flash need ~5 ms */
        delay(1000);
    extflash_release_powerdown();
    delay(50);
    extflash_read_jedec_id(id);
    if (id[0] == 0x00 || id[0] == 0xFF) {
        log_puts("img no flash\r\n");
        rail_off();
        return IMG_RX_FLASH;
    }
    slot++;
    if (slot >= SLOTS)
        slot = 0;
    base = SLOT_BASE + slot * SLOT_BYTES;
    pos = 0;
    erased = 0;
    sum_in = 0;
    active = 1;
    return IMG_RX_OK;
}

static const uint8_t __xdata * __xdata msg;
static uint16_t __xdata n;              /* data bytes in this chunk */
static uint16_t __xdata off;
static uint32_t __xdata at;

static uint8_t on_chunk(void)
{
    uint8_t i;

    if (!active)
        return IMG_RX_OK;               /* END will say that the picture is incomplete */
    if (msg[1] > SM_PLANE_RED)
        return IMG_RX_BAD;
    off = (uint16_t)msg[2] | ((uint16_t)msg[3] << 8);
    if (off >= epd_plane_bytes || n > epd_plane_bytes - off)
        return IMG_RX_BAD;
    if (msg[1] == SM_PLANE_RED)
        off += epd_plane_bytes;
    if (off != pos)                     /* a repeat (lost answer) or a gap: END will tell */
        return IMG_RX_OK;

    msg += SM_IMG_HDR;
    while (((uint16_t)erased << 12) < pos + n) {
        at = base;
        at += (uint16_t)erased << 12;
        if (!extflash_erase_sector(at))
            goto failed;
        erased++;
    }
    at = base;
    at += pos;
    if (!extflash_write(at, msg, n))
        goto failed;
    for (i = (uint8_t)n; i; i--) {
        sum_in = (uint16_t)((sum_in << 1) | (sum_in >> 15));
        sum_in += *msg;
        msg++;
    }
    pos += n;
    return IMG_RX_OK;

failed:
    active = 0;
    rail_off();
    return IMG_RX_FLASH;
}

static uint8_t on_end(void)
{
    if (!active || pos != IMG_BYTES) {
        log_puts("img incomplete at=");
        log_dec(pos);
        log_puts("\r\nERR incomplete\r\n");
        if (active)
            rail_off();
        active = 0;
        return IMG_RX_PENDING;          /* answered */
    }
    active = 0;
    rail_off();
    draw_step(DRAW_RAIL_OFF);
    return IMG_RX_PENDING;
}

static void refresh_done(uint8_t st)
{
    uint16_t dt = (uint16_t)wtimer0_curtime() - draw_t0;

    draw = DRAW_NONE;
    log_puts("img done busy=");
    log_dec(st);
    log_puts(" ");
    log_dec((uint16_t)(dt / SHELFHW_TICKS_PER_S));
    log_putc('.');
    log_dec((uint16_t)((uint16_t)(dt % SHELFHW_TICKS_PER_S) * 10u / SHELFHW_TICKS_PER_S));
    log_puts("s\r\n");
    /* Cutting the supply in the middle of a waveform damages the picture: a panel that is
     * still busy is left to complete. The next BEGIN or END cycles the rail. */
    if (st == EPD_BUSY_DONE)
        epd_sleep();
    if (st != EPD_BUSY_TIMEOUT)
        rail_off();
    if (st == EPD_BUSY_DONE && dt >= REFRESH_MIN_TICKS)
        log_puts("OK img\r\n");
    else
        log_puts("ERR panel\r\n");
}

static void copy_step(void)
{
    uint8_t i;

    if (pos == 0)
        epd_stream_begin(0x10);         /* black/white plane */
    else if (pos == epd_plane_bytes)
        epd_stream_begin(0x13);         /* red plane */
    n = COPY_CHUNK;
    if (pos < epd_plane_bytes && epd_plane_bytes - pos < COPY_CHUNK)
        n = epd_plane_bytes - pos;
    else if (IMG_BYTES - pos < COPY_CHUNK)
        n = IMG_BYTES - pos;
    at = base;
    at += pos;
    extflash_read(at, copy_buf, n);
    for (i = 0; i < (uint8_t)n; i++) {
        sum_out = (uint16_t)((sum_out << 1) | (sum_out >> 15));
        sum_out += copy_buf[i];
    }
    epd_stream_write(copy_buf, (uint8_t)n);
    pos += n;
    if (pos < IMG_BYTES)
        return;
    if (sum_out != sum_in) {
        log_puts("img flash mismatch\r\n");
        epd_sleep();
        rail_off();
        draw = DRAW_NONE;
        log_puts("ERR flash\r\n");
        return;
    }
    log_puts("img refresh\r\n");
    epd_refresh_begin();
    draw_step(DRAW_START);
}

void img_rx_poll(void)
{
    static uint16_t __xdata dt;

    if (draw == DRAW_NONE) {
        if (active && (uint16_t)((uint16_t)wtimer0_curtime() - last_rx) > IMG_TIMEOUT_TICKS) {
            active = 0;                 /* the host went away: do not leave the rail on */
            rail_off();
        }
        return;
    }
    dt = (uint16_t)wtimer0_curtime() - draw_t0;
    switch (draw) {
    case DRAW_RAIL_OFF:
        if (dt >= RAIL_OFF_TICKS) {
            spi_init();                 /* chip selects high before the chips wake up */
            pwr_on();
            draw_step(DRAW_RAIL_ON);
        }
        break;
    case DRAW_RAIL_ON:
        if (dt >= RAIL_ON_TICKS) {
            extflash_release_powerdown();
            epd_open();
            pos = 0;
            sum_out = 0;
            draw_step(DRAW_COPY);
        }
        break;
    case DRAW_COPY:
        copy_step();
        break;
    case DRAW_START:
        if (epd_busy_active())
            draw = DRAW_RUN;
        else if (dt >= REFRESH_START_TICKS)
            refresh_done(EPD_BUSY_NONE);
        break;
    case DRAW_RUN:
        if (!epd_busy_active())
            refresh_done(EPD_BUSY_DONE);
        else if (dt >= REFRESH_DONE_TICKS)
            refresh_done(EPD_BUSY_TIMEOUT);
        break;
    }
}

uint8_t img_rx_panel(uint8_t panel)
{
    if (active || draw != DRAW_NONE)
        return 0;
    epd_select(panel);
    return 1;
}

uint8_t img_rx_data(const uint8_t __xdata *payload, uint8_t len)
{
    if (len < 1)
        return IMG_RX_BAD;
    if (draw != DRAW_NONE)
        return IMG_RX_BUSY;
    last_rx = (uint16_t)wtimer0_curtime();
    switch (payload[0]) {
    case SM_OP_IMG_BEGIN:
        return on_begin();
    case SM_OP_IMG_CHUNK:
        if (len <= SM_IMG_HDR)
            return IMG_RX_OK;
        msg = payload;
        n = (uint8_t)(len - SM_IMG_HDR);
        return on_chunk();
    case SM_OP_IMG_END:
        return on_end();
    default:
        return IMG_RX_BAD;
    }
}

#endif /* HUB_DISPLAY */

/**
 * @file keys.c
 * @brief What the tag's key (common/shelfkey/tagkey.c) needs from this board
 *
 * The key lives twice in the SPI flash, in the two sectors above the update area
 * (0xE000 and 0xF000); no other firmware part touches them, and cmd_rx.c never reads them out.
 */

#include <libmf.h>
#include <libmfwtimer.h>

#include "flash.h"
#include "img_rx.h"
#include "keys.h"
#include "scratch.h"
#include "shelfhw.h"
#include "tagkey.h"

/* AX8052 true random number generator (AX8052 crypto manual, chapter 4) */
static volatile uint8_t __xdata __at(0x7080) RNG_MODE;
static volatile uint8_t __xdata __at(0x7081) RNG_BYTE;
static volatile uint8_t __xdata __at(0x7082) RNG_CLK0;
static volatile uint8_t __xdata __at(0x7083) RNG_CLK1;
#define RNG_AVAILABLE   0x80

static uint32_t __xdata slot_addr;

static void slot_open(uint8_t which)
{
    slot_addr = which ? KEY_SLOT_B : KEY_SLOT_A;
    extflash_open();
}

uint8_t tk_flash_alive(void)
{
    static uint8_t __xdata id[3];
    uint8_t v;

    extflash_open();
    delay(2000);                        /* tPUW, as in shelf_id_boot() */
    extflash_read_jedec_id(id);
    extflash_power_down();
    v = id[0];
    return !((v == 0xFF || v == 0x00) && id[1] == v && id[2] == v);
}

void tk_slot_read(uint8_t which)
{
    slot_open(which);
    extflash_read(slot_addr, tk_slot, TK_SLOT_BYTES);
    extflash_power_down();
}

uint8_t tk_slot_erase(uint8_t which)
{
    uint8_t ok;

    slot_open(which);
    ok = extflash_erase(slot_addr, 4096);
    extflash_power_down();
    return ok;
}

/* The first bytes, which make it a key, go in last: a write that is cut short is no key */
uint8_t tk_slot_write(uint8_t which)
{
    uint8_t ok;

    slot_open(which);
    ok = (uint8_t)(extflash_erase(slot_addr, 4096)
                   && extflash_write(slot_addr + 4, tk_slot + 4, TK_SLOT_BYTES - 4)
                   && extflash_write(slot_addr, tk_slot, 4));
    extflash_power_down();
    return ok;
}

/* The slow oscillator samples the fast one, and the generator folds 1024 (best) or 128 samples
 * into each byte: measured 72 and 9 ms with the slow one at 10.24 kHz, 16x that at its usual
 * 640 Hz. The byte that is there first was made of whatever came before: not used. */
uint8_t tk_noise(uint8_t best)
{
    static uint16_t __xdata wait;
    uint8_t i, keep = LPOSCCONFIG;

    LPOSCCONFIG = keep | 0x40;
    RNG_MODE = best ? 0x0F : 0x09;
    RNG_CLK0 = 0x09;
    RNG_CLK1 = 0x00;
    for (i = 0; i <= 32; i++) {
        for (wait = 6000; !(RNG_MODE & RNG_AVAILABLE) && wait; wait--)
            delay(50);
        if (!wait)
            break;
        tk_noise_buf[i & 31] = RNG_BYTE;
    }
    RNG_CLK0 = 0x0F;                    /* off, as after a reset: Sleep current */
    RNG_CLK1 = 0x07;
    LPOSCCONFIG = keep;
    /* not relied on, but it costs nothing: when this happened */
    tk_noise_buf[0] ^= (uint8_t)wtimer0_curtime();
    return i > 32;
}

void tk_show_code(void)
{
    img_show_code();
}

void tk_log(const char *text)
{
    log_puts(text);
    log_nl();
}

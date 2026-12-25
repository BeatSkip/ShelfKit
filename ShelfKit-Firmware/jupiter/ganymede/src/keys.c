/**
 * @file keys.c
 * @brief What the tag's key (common/shelfkey/tagkey.c) needs from this board
 *
 * The key lives twice in the W25Q80, in the two sectors below the identity record (idrec.c).
 */

#include "keys.h"
#include "pm.h"
#include "rf_rail.h"
#include "spiflash.h"
#include "tagkey.h"

static uint32_t slot_addr(uint8_t which)
{
    return which ? KEY_SLOT_B : KEY_SLOT_A;
}

uint8_t tk_flash_alive(void)
{
    uint8_t id[3] = { 0, 0, 0 };

    spiflash_open();
    spiflash_jedec_id(id);
    spiflash_close();
    return !((id[0] == 0xFFu || id[0] == 0u) && id[1] == id[0] && id[2] == id[0]);
}

void tk_slot_read(uint8_t which)
{
    spiflash_open();
    spiflash_read(slot_addr(which), tk_slot, TK_SLOT_BYTES);
    spiflash_close();
}

uint8_t tk_slot_erase(uint8_t which)
{
    spiflash_open();
    bool ok = spiflash_erase_sector(slot_addr(which));
    spiflash_close();
    return ok ? 1u : 0u;
}

/* The first bytes, which make it a key, go in last: a write that is cut short is no key */
uint8_t tk_slot_write(uint8_t which)
{
    uint32_t addr = slot_addr(which);

    spiflash_open();
    bool ok = spiflash_erase_sector(addr)
           && spiflash_page_program(addr + 4u, tk_slot + 4, TK_SLOT_BYTES - 4u)
           && spiflash_page_program(addr, tk_slot, 4u);
    spiflash_close();
    return ok ? 1u : 0u;
}

uint8_t tk_noise(uint8_t best)
{
    uint32_t t = pm_ms();
    (void)best;                         /* the radio gives good noise at once */
    uint8_t ok = rf_rail_noise(tk_noise_buf, 32u) ? 1u : 0u;

    /* not relied on, but it costs nothing */
    for (uint8_t i = 0u; i < 4u; i++) {
        tk_noise_buf[i] ^= (uint8_t)(t >> (8u * i));
    }
    return ok;
}

void tk_log(const char *text)
{
    (void)text;                         /* no console on this board */
}

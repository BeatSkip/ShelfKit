/**
 * @file cmd_rx.c
 * @brief Tag admin/config commands and SPI flash / NFC dump streamer
 *
 * Handles SM_OP_FLASH_DUMP, SM_OP_WIPE, SM_OP_SET_ID, SM_OP_SET_POLL,
 * SM_OP_SET_RAIL, SM_OP_SET_RADIO and SM_OP_NFC_WRITE; forwards OTA opcodes
 * to ota_rx.c. Uses Bank 1 transient XRAM (scratch.misc.dump_frame).
 */

#include <libmf.h>

#include "flash.h"
#include "fw_rx.h"
#include "keys.h"
#include "nfc_cfg.h"
#include "scratch.h"
#include "shelfhw.h"
#include "shelf_id.h"
#include "shelflink.h"
#include "shelfmsg.h"
#include "tagkey.h"

#define dump_frame (scratch.misc.dump_frame)

/* 0 = idle, 1 = ready to send, 2 = frame in flight, 3 = aborted */
static uint32_t __xdata dump_addr;
static uint16_t __xdata dump_left;
static uint8_t  __xdata dump_active;
static uint8_t  __xdata dump_fail;

static void delayed_reset(void)
{
    uint8_t i;
    /* Let the link-layer ACK finish transmitting before resetting */
    for (i = 0; i < 50; i++)
        delay(1000);
    ota_cpu_reset();
}

uint8_t fw_rx_data(const uint8_t __xdata *msg, uint8_t len) __reentrant
{
    uint16_t id;
    uint8_t res;

    if (len < 1)
        return 0;
    if (ota_rx_data(msg, len))
        return 1;

    switch (msg[0]) {
    case SM_OP_FLASH_DUMP:
        if (len < 6)
            return 1;
        if (dump_active == 1 || dump_active == 2) {
            log_puts("dump busy\r\n");
            break;
        }
        dump_addr = (uint32_t)msg[1] | ((uint32_t)msg[2] << 8) | ((uint32_t)msg[3] << 16);
        dump_left = (uint16_t)msg[4] | ((uint16_t)msg[5] << 8);
        if (!dump_left || dump_left > SM_DUMP_MAX) {
            log_puts("dump bad len\r\n");
            break;
        }
        if (!(msg[3] & SM_DUMP_NFC)) {
            /* never the key, whoever asks */
            if ((uint16_t)dump_addr >= KEY_AREA || (uint16_t)dump_addr + dump_left > KEY_AREA) {
                log_puts("dump refused\r\n");
                break;
            }
            extflash_open();
        }
        dump_fail = 0;
        dump_active = 1;
        log_puts("dump ");
        log_hex16((uint16_t)dump_addr);
        log_puts(" len=");
        log_dec(dump_left);
        log_nl();
        break;
    case SM_OP_WIPE:
        log_puts("factory reset\r\n");
        tk_forget();
        (void)shelf_id_factory_reset();
        ota_cpu_reset();
        break;
    case SM_OP_SET_ID:
        if (len < 3)
            return 1;
        id = (uint16_t)msg[1] | ((uint16_t)msg[2] << 8);
        if (shelf_id_assign(id)) {
            log_puts("id set ");
            log_hex16(id);
            log_nl();
        } else {
            log_puts("id set FAILED\r\n");
        }
        break;
    case SM_OP_SET_POLL:
        if (len < 3)
            return 1;
        id = (uint16_t)msg[1] | ((uint16_t)msg[2] << 8);
        res = shelf_cfg_set_poll(id);
        log_puts(res ? "poll set " : "poll set FAILED ");
        log_dec(id);
        log_nl();
        break;
    case SM_OP_SET_RAIL:
        if (len < 2)
            return 1;
        res = shelf_cfg_set_rail(msg[1]);
        log_puts(res == 0 ? "rail set FAILED " : "rail set ");
        log_puts(msg[1] ? "off\r\n" : "hold\r\n");
        if (res == 2)
            delayed_reset();
        break;
    case SM_OP_SET_RADIO:
        if (len < 2)
            return 1;
        res = shelf_cfg_set_radio(msg[1]);
        log_puts(res == 0 ? "radio set FAILED " : "radio set ");
        log_hex8(msg[1]);
        log_nl();
        if (res == 2)
            delayed_reset();
        break;
    case SM_OP_NFC_WRITE:
        id = (uint16_t)msg[1] | ((uint16_t)msg[2] << 8);
        res = (uint8_t)(len - SM_NFC_HDR);
        if (len <= SM_NFC_HDR || (res & 3) || (id & 3)
            || id < SM_NFC_LO || id + res > SM_NFC_HI) {
            log_puts("nfc wr bad\r\n");
            break;
        }
        nfc_addr = id;
        nfc_len  = res;
        nfc_wsrc = msg + SM_NFC_HDR;
        log_puts("nfc wr ");
        log_hex16(id);
        res = nfc_write();
        log_puts(res ? " ok\r\n" : " FAILED\r\n");
        break;
    default:
        return 0;
    }
    return 1;
}

uint8_t fw_dump_active(void)
{
    return (uint8_t)((dump_active && dump_active != 3) || ota_mc_report_pending() || tk_busy());
}

void fw_dump_step(void) __reentrant
{
    uint8_t n, i;

    if (tk_busy())
        tk_step();
    if (dump_active != 1 || sl_busy())
        return;
    n = (dump_left > SM_DUMP_CHUNK) ? SM_DUMP_CHUNK : (uint8_t)dump_left;
    dump_frame[0] = SM_OP_FLASH_DATA;
    dump_frame[1] = (uint8_t)dump_addr;
    dump_frame[2] = (uint8_t)(dump_addr >> 8);
    dump_frame[3] = (uint8_t)(dump_addr >> 16);
    dump_frame[4] = n;
    if ((uint8_t)(dump_addr >> 16) & SM_DUMP_NFC) {
        nfc_addr = (uint16_t)dump_addr;
        nfc_len  = n;
        nfc_read();
        for (i = 0; i < n; i++)
            dump_frame[SM_DUMP_HDR + i] = nfc_buf[i];
    } else {
        extflash_read(dump_addr, dump_frame + SM_DUMP_HDR, n);
    }

    dump_active = 2;
    if (sl_send(SL_NODE_HUB, SL_T_DATA, dump_frame, (uint8_t)(SM_DUMP_HDR + n)) != SL_OK)
        dump_active = 1;
}

uint8_t fw_dump_done(uint8_t result)
{
    if (tk_done(result) || ota_mc_report_done(result))
        return 1;
    if (dump_active != 2)
        return 0;
    if (result != SL_OK) {
        if (++dump_fail >= 3) {
            dump_active = 3;
            extflash_power_down();
            log_puts("dump aborted\r\n");
            return 1;
        }
        dump_active = 1;
        return 1;
    }
    dump_fail = 0;
    dump_addr += dump_frame[4];
    dump_left -= dump_frame[4];
    if (!dump_left) {
        dump_active = 0;
        extflash_power_down();
        log_puts("dump done\r\n");
    } else {
        dump_active = 1;
    }
    return 1;
}

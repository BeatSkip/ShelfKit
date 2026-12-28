#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "board_config.h"
#include "bulk.h"
#include "pico/bootrom.h"
#include "pico/stdlib.h"
#include "pico/time.h"
#include "transport.h"
#include "tusb.h"

#define LINE_CAPACITY 128

static const char *init_error;
static char line[LINE_CAPACITY];
static size_t line_length;
static bool line_overflow;
static volatile bool host_left;       /* the PC closed the port */
static uint8_t send_bytes[AXSDB_MAX_SEND_BYTES];
static uint8_t read_bytes[AXSDB_MAX_READ_BYTES];
static uint8_t version_bytes[7];
static uint8_t bin_rx[AXSDB_BIN_MAX_PAYLOAD];
static uint8_t bin_tx[4u + AXSDB_BIN_MAX_PAYLOAD];

static void usb_write(const void *data, size_t length)
{
    const uint8_t *ptr = (const uint8_t *)data;
    absolute_time_t deadline = make_timeout_time_ms(500);

    while (length && tud_cdc_n_connected(0)) {
        uint32_t room = tud_cdc_n_write_available(0);
        if (!room) {
            if (time_reached(deadline))
                break;
            tud_cdc_n_write_flush(0);
            tud_task();
            continue;
        }
        if (room > length)
            room = (uint32_t)length;
        tud_cdc_n_write(0, ptr, room);
        ptr += room;
        length -= room;
        deadline = make_timeout_time_ms(500);
    }
    tud_cdc_n_write_flush(0);
}

void usb_print(const char *text)
{
    if (!host_left)
        usb_write(text, strlen(text));
}

static bool usb_read_exact(uint8_t *dst, size_t length, uint32_t timeout_ms)
{
    absolute_time_t deadline = make_timeout_time_ms(timeout_ms);
    size_t got = 0u;

    while (got < length) {
        uint32_t avail = tud_cdc_n_available(0);
        if (avail) {
            uint32_t want = (uint32_t)(length - got);
            if (avail > want)
                avail = want;
            got += tud_cdc_n_read(0, dst + got, avail);
            deadline = make_timeout_time_ms(timeout_ms);
        } else {
            if (!tud_cdc_n_connected(0) || time_reached(deadline))
                return false;
            tud_task();
        }
    }
    return true;
}

static void respond_error(const char *message)
{
    char response[192];
    int length = snprintf(response, sizeof(response), "ERR %s\n",
                          message ? message : "unknown error");
    if (length < 0)
        return;
    if ((size_t)length >= sizeof(response))
        length = sizeof(response) - 1;
    usb_write(response, (size_t)length);
}

static void respond_ok(const uint8_t *data, size_t length)
{
    static const char hex[] = "0123456789abcdef";
    char response[4 + 2 * AXSDB_MAX_READ_BYTES];
    size_t position = 0, index;

    response[position++] = 'O';
    response[position++] = 'K';
    if (length) {
        response[position++] = ' ';
        for (index = 0; index < length; index++) {
            response[position++] = hex[data[index] >> 4];
            response[position++] = hex[data[index] & 0x0F];
        }
    }
    response[position++] = '\n';
    usb_write(response, position);
}

static void respond_bin_ok(size_t payload_len)
{
    bin_tx[0] = AXSDB_BIN_MAGIC;
    bin_tx[1] = AXSDB_BIN_OK;
    bin_tx[2] = (uint8_t)(payload_len & 0xFFu);
    bin_tx[3] = (uint8_t)(payload_len >> 8);
    usb_write(bin_tx, 4u + payload_len);
}

static void respond_bin_error(const char *message)
{
    const char *text = message ? message : "unknown error";
    size_t len = strlen(text);
    if (len > AXSDB_BIN_MAX_PAYLOAD)
        len = AXSDB_BIN_MAX_PAYLOAD;
    bin_tx[0] = AXSDB_BIN_MAGIC;
    bin_tx[1] = AXSDB_BIN_ERR;
    bin_tx[2] = (uint8_t)(len & 0xFFu);
    bin_tx[3] = (uint8_t)(len >> 8);
    memcpy(&bin_tx[4], text, len);
    usb_write(bin_tx, 4u + len);
}

static int hex_value(char c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    if (c >= 'A' && c <= 'F')
        return c - 'A' + 10;
    return -1;
}

static bool parse_hex_bytes(const char *text, uint8_t *output, size_t *length)
{
    size_t digits = strlen(text), index;

    if (!digits || (digits & 1u) || digits / 2u > AXSDB_MAX_SEND_BYTES)
        return false;
    for (index = 0; index < digits; index += 2) {
        int high = hex_value(text[index]);
        int low = hex_value(text[index + 1]);
        if (high < 0 || low < 0)
            return false;
        output[index / 2u] = (uint8_t)((high << 4) | low);
    }
    *length = digits / 2u;
    return true;
}

static bool parse_u32(const char *text, int base, uint32_t maximum, uint32_t *value)
{
    char *end;
    unsigned long parsed;

    if (!text || !*text)
        return false;
    errno = 0;
    parsed = strtoul(text, &end, base);
    if (errno == ERANGE || *end || parsed > maximum)
        return false;
    *value = (uint32_t)parsed;
    return true;
}

static void handle_binary(void)
{
    uint8_t hdr[3];
    uint8_t op;
    uint16_t length;
    size_t resp_len = 0u;
    const char *error = NULL;
    uint8_t *resp = &bin_tx[4];

    if (!usb_read_exact(hdr, sizeof(hdr), AXSDB_USB_RX_TIMEOUT_MS)) {
        respond_bin_error("binary header timeout");
        return;
    }
    op = hdr[0];
    length = (uint16_t)hdr[1] | ((uint16_t)hdr[2] << 8);
    if (length > AXSDB_BIN_MAX_PAYLOAD) {
        respond_bin_error("binary payload exceeds maximum length");
        return;
    }
    if (length && !usb_read_exact(bin_rx, length, AXSDB_USB_RX_TIMEOUT_MS)) {
        respond_bin_error("binary payload timeout");
        return;
    }
    if (init_error) {
        respond_bin_error(init_error);
        return;
    }

    if (bulk_running()) {
        respond_bin_error("bulk mode is running; send B 0 first");
        return;
    }

    switch (op) {
    case AXSDB_BIN_OP_EXCHANGE:
        if (length < 4u) {
            error = "exchange expects header and tx bytes";
        } else {
            uint8_t exp_rx = bin_rx[0];
            uint16_t timeout_clks = (uint16_t)bin_rx[1] | ((uint16_t)bin_rx[2] << 8);
            error = transport_exchange(&bin_rx[3], length - 3u, exp_rx,
                                       timeout_clks, resp, &resp_len);
        }
        break;
    case AXSDB_BIN_OP_BATCH:
        error = transport_batch(bin_rx, length, resp, AXSDB_BIN_MAX_PAYLOAD, &resp_len);
        break;
    case AXSDB_BIN_OP_READ_CODE:
        if (length != 4u) {
            error = "read_code expects 4-byte addr/len";
        } else {
            uint16_t addr = (uint16_t)bin_rx[0] | ((uint16_t)bin_rx[1] << 8);
            uint16_t count = (uint16_t)bin_rx[2] | ((uint16_t)bin_rx[3] << 8);
            error = transport_read_code(addr, count, resp);
            resp_len = count;
        }
        break;
    case AXSDB_BIN_OP_READ_XRAM:
        if (length != 4u) {
            error = "read_xram expects 4-byte addr/len";
        } else {
            uint16_t addr = (uint16_t)bin_rx[0] | ((uint16_t)bin_rx[1] << 8);
            uint16_t count = (uint16_t)bin_rx[2] | ((uint16_t)bin_rx[3] << 8);
            error = transport_read_xram(addr, count, resp);
            resp_len = count;
        }
        break;
    case AXSDB_BIN_OP_WRITE_XRAM:
        if (length < 3u) {
            error = "write_xram expects addr and data";
        } else {
            uint16_t addr = (uint16_t)bin_rx[0] | ((uint16_t)bin_rx[1] << 8);
            error = transport_write_xram(addr, &bin_rx[2], (uint16_t)(length - 2u));
        }
        break;
    case AXSDB_BIN_OP_READ_IRAM:
        if (length != 3u) {
            error = "read_iram expects addr and 16-bit len";
        } else {
            uint8_t addr = bin_rx[0];
            uint16_t count = (uint16_t)bin_rx[1] | ((uint16_t)bin_rx[2] << 8);
            error = transport_read_iram(addr, count, resp);
            resp_len = count;
        }
        break;
    case AXSDB_BIN_OP_WRITE_IRAM:
        if (length < 2u) {
            error = "write_iram expects addr and data";
        } else {
            error = transport_write_iram(bin_rx[0], &bin_rx[1], (uint16_t)(length - 1u));
        }
        break;
    case AXSDB_BIN_OP_READ_SFR:
        if (length != 2u) {
            error = "read_sfr expects addr and len";
        } else {
            error = transport_read_sfr(bin_rx[0], bin_rx[1], resp);
            resp_len = bin_rx[1];
        }
        break;
    case AXSDB_BIN_OP_WRITE_SFR:
        if (length < 2u || length - 1u > 128u) {
            error = "write_sfr expects addr and 1..128 bytes";
        } else {
            error = transport_write_sfr(bin_rx[0], &bin_rx[1], (uint8_t)(length - 1u));
        }
        break;
    case AXSDB_BIN_OP_FLASH_ERASE_PAGE:
        if (length != 2u) {
            error = "flash_erase_page expects 2-byte page address";
        } else {
            uint16_t addr = (uint16_t)bin_rx[0] | ((uint16_t)bin_rx[1] << 8);
            error = transport_flash_erase_page(addr);
        }
        break;
    case AXSDB_BIN_OP_FLASH_PROGRAM:
        if (length < 2u) {
            error = "flash_program expects 2-byte address and word data";
        } else {
            uint16_t addr = (uint16_t)bin_rx[0] | ((uint16_t)bin_rx[1] << 8);
            uint16_t written = 0u;
            error = transport_flash_program(addr, &bin_rx[2],
                                            (uint16_t)(length - 2u), &written);
            if (!error) {
                resp[0] = (uint8_t)(written & 0xFFu);
                resp[1] = (uint8_t)(written >> 8);
                resp_len = 2u;
            }
        }
        break;
    case AXSDB_BIN_OP_BULK_DATA:
        if (length < 3u)
            error = "bulk_data expects a 2-byte offset and data";
        else
            error = bulk_data((uint16_t)(bin_rx[0] | (bin_rx[1] << 8)), &bin_rx[2], length - 2u);
        break;
    case AXSDB_BIN_OP_BULK_COMMIT:
        if (length != 4u)
            error = "bulk_commit expects a 4-byte CRC";
        else
            error = bulk_commit((uint32_t)bin_rx[0] | ((uint32_t)bin_rx[1] << 8) |
                                ((uint32_t)bin_rx[2] << 16) | ((uint32_t)bin_rx[3] << 24));
        break;
    default:
        error = "unknown binary command";
        break;
    }

    if (error)
        respond_bin_error(error);
    else
        respond_bin_ok(resp_len);
}

static void handle_line(char *text)
{
    char command;
    const char *error = NULL;
    uint32_t number;
    size_t length;

    while (*text == ' ' || *text == '\t')
        text++;
    length = strlen(text);
    while (length && (text[length - 1] == ' ' || text[length - 1] == '\t'))
        text[--length] = '\0';
    if (!*text) {
        respond_error("empty command");
        return;
    }

    command = *text++;
    while (*text == ' ' || *text == '\t')
        text++;
    if (init_error) {
        respond_error(init_error);
        return;
    }

    if (bulk_running() && command != 'B') {
        respond_error("bulk mode is running; send B 0 first");
        return;
    }

    switch (command) {
    case 'B':
        if (!strcmp(text, "1") || !strcmp(text, "2")) {
            bulk_debug(text[0] == '2');
            error = bulk_start();
        } else if (!strcmp(text, "0")) {
            bulk_stop();
        } else {
            respond_error("B expects 1 (start), 2 (start, with debug lines) or 0 (stop)");
            return;
        }
        break;
    case 'S':
        if (!parse_hex_bytes(text, send_bytes, &length)) {
            respond_error("S expects an even-length hex byte string");
            return;
        }
        error = transport_send(send_bytes, length);
        break;
    case 'R':
        if (!parse_u32(text, 10, AXSDB_MAX_READ_CLOCKS, &number) || !number ||
            (number & 31u)) {
            respond_error("R expects a positive multiple of 32 clocks");
            return;
        }
        error = transport_read(number, read_bytes, &length);
        if (!error)
            respond_ok(read_bytes, length);
        break;
    case 'I':
    case 'H':
        if (!parse_u32(text, 10, AXSDB_MAX_IDLE_CLOCKS, &number) || !number) {
            respond_error("idle expects a positive clock count");
            return;
        }
        error = transport_idle(number, command == 'H');
        break;
    case 'P':
        if (!parse_u32(text, 16, 0xFFu, &number)) {
            respond_error("P expects an 8-bit hex mask");
            return;
        }
        error = transport_set_pins((uint8_t)number);
        break;
    case 'F':
        if (!parse_u32(text, 10, 64u, &number) || !number) {
            respond_error("F expects a clock divider of 1..64");
            return;
        }
        transport_set_fast_divider((uint8_t)number);
        break;
    case 'D':
        if (*text) {
            respond_error("D takes no argument");
            return;
        }
        error = transport_disconnect();
        break;
    case 'V':
        if (*text) {
            respond_error("V takes no argument");
            return;
        }
        transport_version(version_bytes, &length);
        respond_ok(version_bytes, length);
        return;
    default:
        respond_error("unknown command");
        return;
    }

    if (error)
        respond_error(error);
    else if (command != 'R')
        respond_ok(NULL, 0);
}

void tud_cdc_line_coding_cb(uint8_t itf, cdc_line_coding_t const *coding)
{
    (void)itf;
    if (coding->bit_rate == 1200)
        rom_reset_usb_boot(0, 0);
}

/* Bulk mode belongs to the PC program that started it: it ends when the port closes. */
void tud_cdc_line_state_cb(uint8_t itf, bool dtr, bool rts)
{
    (void)itf;
    (void)rts;
    if (!dtr)
        host_left = true;
}

int main(void)
{
    init_error = transport_init();
    tusb_init();

    for (;;) {
        uint8_t c;
        tud_task();
        if (host_left) {
            bulk_stop();
            host_left = false;
        }
        bulk_task();
        while (tud_cdc_n_available(0)) {
            if (tud_cdc_n_read(0, &c, 1) != 1)
                break;
            if (line_length == 0u && !line_overflow && c == AXSDB_BIN_MAGIC) {
                handle_binary();
                continue;
            }
            if (c == '\r')
                continue;
            if (c == '\n') {
                if (line_overflow) {
                    respond_error("command line is too long");
                    line_overflow = false;
                } else {
                    line[line_length] = '\0';
                    handle_line(line);
                }
                line_length = 0;
            } else if (!line_overflow) {
                if (line_length < sizeof(line) - 1u) {
                    line[line_length++] = (char)c;
                } else {
                    line_overflow = true;
                    line_length = 0;
                }
            }
        }
    }
}

#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "board_config.h"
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
static uint8_t send_bytes[AXSDB_MAX_SEND_BYTES];
static uint8_t read_bytes[AXSDB_MAX_READ_BYTES];
static uint8_t version_bytes[7];

static void usb_write(const char *data, size_t length)
{
    absolute_time_t deadline = make_timeout_time_ms(100);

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
        tud_cdc_n_write(0, data, room);
        data += room;
        length -= room;
        deadline = make_timeout_time_ms(100);
    }
    tud_cdc_n_write_flush(0);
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

    switch (command) {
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

int main(void)
{
    init_error = transport_init();
    tusb_init();

    for (;;) {
        uint8_t c;
        tud_task();
        while (tud_cdc_n_available(0)) {
            if (tud_cdc_n_read(0, &c, 1) != 1)
                break;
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

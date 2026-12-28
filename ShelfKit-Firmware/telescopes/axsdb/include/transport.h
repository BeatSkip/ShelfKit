#ifndef AXSDB_TRANSPORT_H
#define AXSDB_TRANSPORT_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* All functions return NULL on success or a static error string. */
const char *transport_init(void);
const char *transport_send(const uint8_t *data, size_t length);
const char *transport_read(uint32_t clocks, uint8_t *output, size_t *output_length);
const char *transport_idle(uint32_t clocks, bool drive_high);
const char *transport_set_pins(uint8_t mask);
const char *transport_disconnect(void);
/* Which pins touch a board, for debugging the contact: CLK, DATA, DBG_EN, PB3, RST_N. */
#define AXSDB_FELT_PINS 5u
#define AXSDB_RISE_MAX  2000u
void transport_feel_pins(uint16_t rise[AXSDB_FELT_PINS]);
/* While claimed, the LED bits of the pin mask are ignored. */
void transport_claim_leds(bool claimed);
/* One command and its one-byte reply over the slower v1 primitives, which also work where the
 * fast transceiver misreads (long or springy wires). A length of 0 only waits for a reply. */
const char *transport_command(const uint8_t *tx, size_t length, uint32_t clocks, uint8_t *reply);
/* Fast transceiver clock = 15 MHz / divider. Stays until the adapter restarts. */
void transport_set_fast_divider(uint8_t divider);
void transport_version(uint8_t *output, size_t *output_length);

/* High-speed v2 operations executed on the unified PIO transceiver. */
const char *transport_exchange(const uint8_t *tx, size_t tx_len,
                               uint8_t expected_replies, uint16_t timeout_clocks,
                               uint8_t *rx, size_t *rx_len);
const char *transport_batch(const uint8_t *cmds, size_t cmds_len,
                            uint8_t *out, size_t out_cap, size_t *out_len);
const char *transport_read_code(uint16_t addr, uint16_t length, uint8_t *out);
const char *transport_read_xram(uint16_t addr, uint16_t length, uint8_t *out);
const char *transport_write_xram(uint16_t addr, const uint8_t *data, uint16_t length);
const char *transport_read_iram(uint8_t addr, uint16_t length, uint8_t *out);
const char *transport_write_iram(uint8_t addr, const uint8_t *data, uint16_t length);
const char *transport_read_sfr(uint8_t addr, uint8_t length, uint8_t *out);
const char *transport_write_sfr(uint8_t addr, const uint8_t *data, uint8_t length);
const char *transport_flash_erase_page(uint16_t addr);
const char *transport_flash_program(uint16_t addr, const uint8_t *data,
                                    uint16_t length, uint16_t *written_out);

#endif /* AXSDB_TRANSPORT_H */

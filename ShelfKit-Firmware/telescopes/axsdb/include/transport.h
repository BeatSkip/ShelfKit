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
void transport_version(uint8_t *output, size_t *output_length);

#endif /* AXSDB_TRANSPORT_H */

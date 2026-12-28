#ifndef AXSDB_BULK_H
#define AXSDB_BULK_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Bulk mode: flash board after board from an image held in RAM. All functions that
 * return a string return NULL on success or a static error string. */
const char *bulk_data(uint16_t offset, const uint8_t *data, size_t length);
const char *bulk_commit(uint32_t crc);
const char *bulk_start(void);
/* Also report every attempt to connect: why it failed, and which pins touch. */
void bulk_debug(bool on);
void bulk_stop(void);
bool bulk_running(void);
void bulk_task(void);

/* Provided by main.c: writes text to the USB serial port. */
void usb_print(const char *text);

#endif /* AXSDB_BULK_H */

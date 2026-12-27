/**
 * @file nfc.h
 * @brief NXP NTAG I2C (0x55) driver on I2C0 (Ganymede / RFRTx026D)
 */

#ifndef NFC_H
#define NFC_H

#include <stdint.h>
#include <stdbool.h>

/* Safe writable user area: blocks 1..0x0B. Never touches block 0 (UID/I2C addr)
 * or blocks 0x0C..0x0E (Imagotag provisioning data). */
#define NFC_FIRST_DATA_BLOCK    1u
#define NFC_LAST_DATA_BLOCK     0x0Bu

/* Reads one 16-byte block (0..0x3F). Powers NFC on, reads, powers off. */
bool nfc_read_block(uint8_t block, uint8_t data[16]);

/* Writes one 16-byte block in NFC_FIRST_DATA_BLOCK..NFC_LAST_DATA_BLOCK and verifies it. */
bool nfc_write_block(uint8_t block, const uint8_t data[16]);

/*
 * A phone held to the label: the chip pulls its field-detect pin low, powered by the phone's own
 * field, so its supply can stay off.
 *
 * nfc_tap_arm() goes right before the sleep: the next phone then ends it (pm_wake()).
 * nfc_tap_take() goes right after: it stops watching and says whether a phone was seen.
 */
void    nfc_tap_arm(void);
bool    nfc_tap_take(void);

#endif /* NFC_H */

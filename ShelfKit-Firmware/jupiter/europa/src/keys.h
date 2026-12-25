/**
 * @file keys.h
 * @brief Where the tag's key is in the SPI flash, see keys.c
 */

#ifndef KEYS_H
#define KEYS_H

#define KEY_SLOT_A      0xE000UL
#define KEY_SLOT_B      0xF000UL
/* A read-back must stay below this, whatever the upper address bits say: a 64 KB chip
 * ignores them */
#define KEY_AREA        0xE000u

#endif /* KEYS_H */

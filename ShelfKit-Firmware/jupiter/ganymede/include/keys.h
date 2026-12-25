/**
 * @file keys.h
 * @brief Where the tag's key is in the W25Q80, see keys.c
 */

#ifndef KEYS_H
#define KEYS_H

#define KEY_SLOT_A      0x0FD000UL
#define KEY_SLOT_B      0x0FE000UL
#define KEY_AREA_END    0x0FF000UL
#define FLASH_ADDR_MASK 0x0FFFFFUL      /* 1 MB: the chip ignores the bits above */

#endif /* KEYS_H */

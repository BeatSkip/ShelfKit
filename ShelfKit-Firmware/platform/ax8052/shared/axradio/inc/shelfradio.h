#ifndef SHELFRADIO_H
#define SHELFRADIO_H

#include <libmftypes.h>

/*
 * Radio profiles: which channel, transmit power and coding the AX5043 uses. Hub and tag must
 * run the same profile to hear each other. Profile 0 is the original AX-RadioLAB setup
 * (868.3 MHz, 15 dBm, rate-1/2 FEC, 112-bit preamble): every tag before 1.1.0-63 runs it,
 * and a tag falls back to it when it loses the hub on another one.
 *
 *   0  868.300 MHz  15 dBm  FEC   868.0-868.6 MHz sub-band, 1 % duty cycle (shared with LoRaWAN uplinks)
 *   1  869.525 MHz  15 dBm  FEC   869.4-869.65 MHz, 10 %, 500 mW allowed (LoRaWAN downlink / Meshtastic channel)
 *   2  869.850 MHz   6 dBm  FEC   869.7-870.0 MHz, no duty-cycle limit at <= 5 mW
 *   3  869.525 MHz  15 dBm  fast  as 1, uncoded with a 64-bit preamble: ~2.5x less air time
 *   4  869.850 MHz   6 dBm  fast  as 2, uncoded
 *   5  868.100 MHz  15 dBm  FEC   1 %, a second hub in the original sub-band
 *   6  868.500 MHz  15 dBm  FEC   1 %, a third
 *
 * That is the EU band. The US band (902-928 MHz) has its own seven channels with the same power
 * and coding per slot: 915, 916, 917, 916, 917, 914, 913 MHz. The AX5043 does both, so the band
 * is a setting, not a build. What is fixed is a board's antenna matching (Europa 868 MHz,
 * Callisto 915 MHz): the other band works, with less range. Which one is allowed depends on
 * the country.
 *
 * A "radio code" is both in one byte: SHELF_RADIO_US or 0, plus the profile. The hub's F
 * command, SM_OP_SET_RADIO and the poll carry it. EU codes are the plain profile numbers that
 * firmware before 1.2.0 used.
 *
 * Select BEFORE axradio_init() (sl_init); the register writes and the channel set-up after a
 * deep-sleep wake read these values, so a running node switches with a re-init.
 */
#define SHELF_RADIO_PROFILES    7
#define SHELF_RADIO_US          0x10
#define SHELF_RADIO_NUM(code)   ((uint8_t)((code) & 0x0F))
#define SHELF_RADIO_BAND(code)  ((uint8_t)((code) & SHELF_RADIO_US))
#define SHELF_RADIO_VALID(code) (((code) & 0xE0) == 0 && SHELF_RADIO_NUM(code) < SHELF_RADIO_PROFILES)

/* What a board runs until it is told otherwise: the build's default band. Callisto's project sets
 * SHELF_RADIO_US; build-all.py --band eu|us sets it for a region. */
#ifndef SHELF_RADIO_HOME
#define SHELF_RADIO_HOME        0x00
#endif

extern uint8_t __xdata shelf_radio_profile;     /* the radio code in use */
extern uint8_t __xdata shelf_radio_fec;         /* AX5043_REG_FEC */
extern uint8_t __xdata shelf_radio_addrcfg;     /* AX5043_REG_PKTADDRCFG */
extern uint16_t __xdata shelf_radio_txpwr;      /* AX5043_REG_TXPWRCOEFFB */

/* takes a radio code; 1 = selected, 0 = no such band or profile (nothing changed) */
uint8_t shelf_radio_select(uint8_t code) __reentrant;

#endif /* SHELFRADIO_H */

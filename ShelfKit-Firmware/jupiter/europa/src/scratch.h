/**
 * @file scratch.h
 * @brief Transient Bank 1 XRAM (0x1000..0x1FFF) for Europa
 *
 * Every buffer here is only live while the MCU is awake or in Standby
 * (never across MCU Sleep). Keeping all retained state in Bank 0
 * (0x0001..0x0FFF) lets PCON.XRAMKEEP = 0x04 power off Bank 1 during Sleep
 * (-0.7 uA per AX8052F143 datasheet: 2.2 uA -> 1.5 uA).
 */

#ifndef SCRATCH_H
#define SCRATCH_H

#include <libmftypes.h>
#include "shelfmsg.h"

#define ECO_RING_LEN        32u
#define ECO_BAND_BYTES_LEN  760u
#define MC_FRAME_LEN        (4u + ((SM_MC_MAX_CHUNKS + 7u) / 8u))
#define DUMP_FRAME_LEN      (SM_DUMP_HDR + SM_DUMP_CHUNK)

union europa_scratch {
    struct {
        uint8_t  buf[SM_ECO_MAX];               /* 2560 B: compressed plane */
        uint8_t  band[ECO_BAND_BYTES_LEN];      /*  760 B: 40-row decode band */
        uint16_t ring_pos[ECO_RING_LEN];        /*   64 B */
        uint16_t ring_pend[ECO_RING_LEN];       /*   64 B */
        uint16_t ring_len[ECO_RING_LEN];        /*   64 B */
        uint8_t  ring_ctx[ECO_RING_LEN];        /*   32 B */
    } eco;                                      /* 3544 B total */
    struct {
        uint8_t  mc_frame[MC_FRAME_LEN];        /*   94 B: MC_MISS / OTA CRC verify */
        uint8_t  dump_frame[DUMP_FRAME_LEN];    /*   31 B: flash / NFC dump */
        uint8_t  nfc_buf[64];                   /*   64 B: NFC SPI block buffer */
        uint8_t  nfc_ee[8];                     /*    8 B: NFC EEPROM page scratch */
    } misc;                                     /*  197 B total */
};

extern union europa_scratch __xdata __at(0x1000) scratch;

#endif /* SCRATCH_H */

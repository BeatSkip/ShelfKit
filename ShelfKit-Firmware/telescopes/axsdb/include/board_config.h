#ifndef AXSDB_BOARD_CONFIG_H
#define AXSDB_BOARD_CONFIG_H

/* Default wiring for a Pico 2 / RP2350 at 3.3 V. Every pin can be overridden
 * with -D through build-all.py's Pico HUB_DEFINES argument. */
#ifndef PIN_CLK
#define PIN_CLK             0
#endif
#ifndef PIN_DATA
#define PIN_DATA            1       /* bidirectional DBG_DATA */
#endif
#ifndef PIN_RST_N
#define PIN_RST_N           2
#endif
#ifndef PIN_DBG_EN
#define PIN_DBG_EN          3
#endif
#ifndef PIN_DATA_PULL
#define PIN_DATA_PULL       4       /* external 2k2 pull-up control */
#endif
#ifndef PIN_PB3
#define PIN_PB3             5       /* open-drain boot-pin pulse */
#endif
#ifndef PIN_LED_GREEN
#define PIN_LED_GREEN       6
#endif
#ifndef PIN_LED_RED
#define PIN_LED_RED         7
#endif

#define PIN_DATA_TX         PIN_DATA
#define PIN_DATA_RX         PIN_DATA

/* Host P mask bits. PB3 and DATA_PULL are released when their bit is set. */
#define AXSDB_MASK_DBG_EN   0x01u
#define AXSDB_MASK_RST_N    0x02u
#define AXSDB_MASK_DATA_PULL 0x04u
#define AXSDB_MASK_PB3      0x08u
#define AXSDB_MASK_LED_GREEN 0x10u
#define AXSDB_MASK_LED_RED  0x20u

#define AXSDB_PROTOCOL_VERSION  0x02u
#define AXSDB_CLOCK_HZ          15000000u
/* The single commands (find a board, unlock, erase a locked one) are few, so they run at a clock that
 * survives long wires and pogo pins. Measured on the pogo programmer with a locked tag, 2026-12-28: right
 * 1 time in 5 at 15 MHz, always at 7.5 MHz and below. */
#define AXSDB_COMMAND_HZ        3750000u
/* Two PIO instructions make one clock period in the v1 programs. */
#define AXSDB_SM_HZ             (AXSDB_COMMAND_HZ * 2u)
/* Ten PIO cycles (5 high, 5 low) make one clock period in the v2 fast program. */
#define AXSDB_FAST_SM_HZ        (AXSDB_CLOCK_HZ * 10u)
#define AXSDB_MAX_SEND_BYTES    32u
#define AXSDB_MAX_READ_CLOCKS   1024u
#define AXSDB_MAX_READ_BYTES    (AXSDB_MAX_READ_CLOCKS / 8u)
#define AXSDB_MAX_IDLE_CLOCKS   1000000u
#define AXSDB_PIO_TIMEOUT_MS    1000u
#define AXSDB_FLASH_TIMEOUT_MS  2000u
#define AXSDB_USB_RX_TIMEOUT_MS 2000u
#define AXSDB_REPLY_TIMEOUT_CLKS 128u
#define AXSDB_AUTO_TAIL_CLKS    32u

/* Binary v2 USB-CDC framing: [0x02][op/status][len_lo][len_hi][payload...]. */
#define AXSDB_BIN_MAGIC         0x02u
#define AXSDB_BIN_OK            0x00u
#define AXSDB_BIN_ERR           0x01u
#define AXSDB_BIN_MAX_PAYLOAD   4096u

/* Binary v2 opcodes. */
#define AXSDB_BIN_OP_EXCHANGE         0x01u
#define AXSDB_BIN_OP_BATCH            0x02u
#define AXSDB_BIN_OP_READ_CODE        0x10u
#define AXSDB_BIN_OP_READ_XRAM        0x11u
#define AXSDB_BIN_OP_WRITE_XRAM       0x12u
#define AXSDB_BIN_OP_READ_IRAM        0x13u
#define AXSDB_BIN_OP_WRITE_IRAM       0x14u
#define AXSDB_BIN_OP_READ_SFR         0x15u
#define AXSDB_BIN_OP_WRITE_SFR        0x16u
#define AXSDB_BIN_OP_FLASH_ERASE_PAGE 0x20u
#define AXSDB_BIN_OP_FLASH_PROGRAM    0x21u
#define AXSDB_BIN_OP_BULK_DATA        0x30u
#define AXSDB_BIN_OP_BULK_COMMIT      0x31u

/* Bulk mode: everything below the calibration page, and its pauses. */
#define AXSDB_BULK_IMAGE_SIZE   0xFC00u
#ifndef AXSDB_BULK_FOUND_MS
#define AXSDB_BULK_FOUND_MS     1000u   /* steady contact needed before the flash starts */
#endif
#ifndef AXSDB_BULK_WAIT_MS
#define AXSDB_BULK_WAIT_MS      5000u   /* time to change boards */
#endif
#ifndef AXSDB_BULK_FAIL_WAIT_MS
#define AXSDB_BULK_FAIL_WAIT_MS 2000u   /* the same after a failure */
#endif

/* BIN_OP_BATCH sub-op control flags (bits 3:0 hold expected reply count). */
#define AXSDB_BATCH_COUNT_MASK  0x0Fu
#define AXSDB_BATCH_OMIT_REPLY  0x40u
#define AXSDB_BATCH_CHECK_ACK   0x80u

#endif /* AXSDB_BOARD_CONFIG_H */

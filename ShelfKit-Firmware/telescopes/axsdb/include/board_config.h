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

#define AXSDB_PROTOCOL_VERSION 0x01u
#define AXSDB_CLOCK_HZ        15000000u
/* Two PIO instructions make one clock period (rising then falling). */
#define AXSDB_SM_HZ           30000000u
#define AXSDB_MAX_SEND_BYTES  32u
#define AXSDB_MAX_READ_CLOCKS 1024u
#define AXSDB_MAX_READ_BYTES  (AXSDB_MAX_READ_CLOCKS / 8u)
#define AXSDB_MAX_IDLE_CLOCKS 1000000u
#define AXSDB_PIO_TIMEOUT_MS  1000u

#endif /* AXSDB_BOARD_CONFIG_H */

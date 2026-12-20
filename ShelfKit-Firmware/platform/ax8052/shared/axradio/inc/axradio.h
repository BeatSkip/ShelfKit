/**
 * @file axradio.h
 * @brief AX5043 PHY interface shared by Europa and Galileo
 */

#ifndef AXRADIO_H
#define AXRADIO_H

#include <libmftypes.h>

#define AXRADIO_MODE_UNINIT          0x00
#define AXRADIO_MODE_OFF             0x01
#define AXRADIO_MODE_DEEPSLEEP       0x02
#define AXRADIO_MODE_ASYNC_RECEIVE   0x20

#define AXRADIO_ERR_NOERROR          0x00
#define AXRADIO_ERR_NOTSUPPORTED     0x01
#define AXRADIO_ERR_BUSY             0x02
#define AXRADIO_ERR_TIMEOUT          0x03
#define AXRADIO_ERR_INVALID          0x04
#define AXRADIO_ERR_NOCHIP           0x05
#define AXRADIO_ERR_RANGING          0x06

#define AXRADIO_STAT_RECEIVE         0x00

struct axradio_address {
    uint8_t addr[5];
};

struct axradio_address_mask {
    uint8_t addr[5];
    uint8_t mask[5];
};

struct axradio_status {
    uint8_t status;
    uint8_t error;
    union {
        struct {
            struct {
                int16_t rssi;
            } phy;
            const __xdata uint8_t *pktdata;
            uint16_t pktlen;
        } rx;
    } u;
};

uint8_t  axradio_init(void);
__reentrantb uint8_t axradio_cansleep(void) __reentrant;
uint8_t  axradio_set_mode(uint8_t mode);
uint8_t  axradio_get_mode(void);
uint16_t axradio_get_pllrange(void);
void     axradio_set_local_address(const struct axradio_address_mask __xdata *addr);
uint8_t  axradio_transmit(const struct axradio_address __xdata *addr,
                          const uint8_t __xdata *pkt, uint16_t pktlen);
void     axradio_statuschange(struct axradio_status __xdata *st);

__reentrantb void axradio_setup_pincfg1(void) __reentrant;
__reentrantb void axradio_setup_pincfg2(void) __reentrant;
void axradio_dbg_snapshot(uint8_t __xdata *out);

#if defined(SDCC)
#define INT_RADIO 4
extern void axradio_isr(void) __interrupt INT_RADIO;
#endif

#endif /* AXRADIO_H */

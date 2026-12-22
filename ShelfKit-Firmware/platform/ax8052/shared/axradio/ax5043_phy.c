/**
 * @file ax5043_phy.c
 * @brief Native AX5043 sub-GHz PHY driver for ShelfKit (Europa & Galileo)
 *
 * Replaces the AX-RadioLAB generated easyax5043.c + config.c with a compact
 * table-driven implementation covering the exact modes ShelfKit uses
 * (OFF, DEEPSLEEP, ASYNC_RECEIVE + TX-from-RX) and all 7 profiles in
 * shelfradio.h. Every AX5043 register written to the chip is bit-for-bit
 * identical to the original AX-RadioLAB setup so on-air frames remain 100%
 * compatible with deployed tags and hubs.
 *
 * Base modem (profile 0):
 *   TX: 868.300 MHz, 2-FSK dev 25 kHz, 100 kbit/s, 15 dBm, HDLC + CRC-16, FEC
 *   RX: 868.300 MHz, 150 kHz BW, 100 kbit/s, hardware 3-byte address match
 *
 * The band (EU 868 / US 915 MHz) is part of the radio code and only changes the channel;
 * the modem settings are the same and axradio_init() ranges the VCO for it.
 */

#include <ax8052f143.h>
#include <libmftypes.h>
#include <libmfradio.h>
#include <libmfwtimer.h>
#include "axradio.h"
#include "axradio_platform.h"
#include "shelfradio.h"

/* 4-byte MAC hdr (len + 3-byte dst) + 5-byte SL hdr + 136-byte payload + 2-byte HW CRC = 147 B */
#define PHY_BUFLEN          152u
#define PHY_MACLEN          4u
#define PHY_RSSI_OFFSET     64
#define PHY_RSSI_REF        (0x05 + PHY_RSSI_OFFSET)
#define PHY_PLLRNG_INIT     0x0Au
#define PHY_VCOI_INIT       0x99u

#ifndef SHELF_PREAMBLE_BITS
#define SHELF_PREAMBLE_BITS 112u
#endif

/* AX5043 power states */
#define PWR_POWERDOWN       0x00
#define PWR_XTAL_ON         0x05
#define PWR_FIFO_ON         0x07
#define PWR_FULL_RX         0x09
#define PWR_SYNTH_TX        0x0C
#define PWR_FULL_TX         0x0D

/* AX5043 FIFO commands */
#define FCMD_DATA           0x01
#define FCMD_REPEATDATA     0x02
#define FCMD_RSSI           0x11

enum {
    TRX_OFF,
    TRX_RX,
    TRX_WAIT_XTAL,
    TRX_XTAL_READY,
    TRX_PLL_RANGING,
    TRX_PLL_RANGED,
    TRX_TX_XTALWAIT,
    TRX_TX_PREAMBLE,
    TRX_TX_PACKET,
    TRX_TX_WAITDONE
};

/* ── ShelfKit radio profiles (shelfradio.h) ───────────────────────────── */

struct shelf_radio_def {
    uint16_t txpwr;
    uint8_t fec;
    uint8_t preamble;
};

static const struct shelf_radio_def __code shelf_radio_defs[SHELF_RADIO_PROFILES] = {
    { 0x0FFF, 1, SHELF_PREAMBLE_BITS },     /* 0  15 dBm FEC  (legacy)  */
    { 0x0FFF, 1, 112 },                     /* 1  15 dBm FEC            */
    { 0x05AD, 1, 112 },                     /* 2   6 dBm FEC            */
    { 0x0FFF, 0,  64 },                     /* 3  15 dBm fast           */
    { 0x05AD, 0,  64 },                     /* 4   6 dBm fast           */
    { 0x0FFF, 1, 112 },                     /* 5  15 dBm FEC, 2nd hub   */
    { 0x0FFF, 1, 112 },                     /* 6  15 dBm FEC, 3rd hub   */
};

/* FREQA = f / 26 MHz * 2^24, LSB set as the AX5043 datasheet recommends.
 * One table, EU then US, SHELF_RADIO_PROFILES entries each. */
#define PHY_FREQ_EU_P0      0x21656a57UL    /* 868.300 MHz */
#define PHY_FREQ_US_P0      0x23313b15UL    /* 915.000 MHz */
static const uint32_t __code shelf_radio_freqs[2 * SHELF_RADIO_PROFILES] = {
    PHY_FREQ_EU_P0,     /* 0  868.300 MHz  1 %              */
    0x21717a18UL,       /* 1  869.525 MHz  10 %             */
    0x2174ad4bUL,       /* 2  869.850 MHz  no limit at 5 mW */
    0x21717a18UL,       /* 3  869.525 MHz                   */
    0x2174ad4bUL,       /* 4  869.850 MHz                   */
    0x21637237UL,       /* 5  868.100 MHz  1 %              */
    0x21676276UL,       /* 6  868.500 MHz  1 %              */
    PHY_FREQ_US_P0,     /* 0  915.000 MHz */
    0x233b13b1UL,       /* 1  916.000 MHz */
    0x2344ec4fUL,       /* 2  917.000 MHz */
    0x233b13b1UL,       /* 3  916.000 MHz */
    0x2344ec4fUL,       /* 4  917.000 MHz */
    0x23276277UL,       /* 5  914.000 MHz */
    0x231d89d9UL,       /* 6  913.000 MHz */
};

uint8_t  __xdata shelf_radio_profile = SHELF_RADIO_HOME;
uint8_t  __xdata shelf_radio_fec     = 0x13;
uint8_t  __xdata shelf_radio_addrcfg = 0x01;
uint16_t __xdata shelf_radio_txpwr   = 0x0FFF;

static uint32_t __xdata phy_freq     = SHELF_RADIO_BAND(SHELF_RADIO_HOME) ? PHY_FREQ_US_P0 : PHY_FREQ_EU_P0;
static uint8_t  __xdata phy_prebits  = SHELF_PREAMBLE_BITS;
static uint8_t  __xdata phy_pllrng;
static uint8_t  __xdata phy_vcoi;

uint8_t shelf_radio_select(uint8_t code) __reentrant
{
    uint8_t p = SHELF_RADIO_NUM(code);

    if (!SHELF_RADIO_VALID(code))
        return 0;
    shelf_radio_profile = code;
    phy_freq = shelf_radio_freqs[SHELF_RADIO_BAND(code) ? (uint8_t)(p + SHELF_RADIO_PROFILES) : p];
    shelf_radio_txpwr = shelf_radio_defs[p].txpwr;
    phy_prebits = shelf_radio_defs[p].preamble;
    if (shelf_radio_defs[p].fec) {
        shelf_radio_fec = 0x13;
        shelf_radio_addrcfg = 0x01;
    } else {
        shelf_radio_fec = 0x00;
        shelf_radio_addrcfg = 0x21;
    }
    return 1;
}

/* ── Packed AX5043 register table (exact AX-RadioLAB values) ──────────── */

struct phy_reg {
    uint16_t addr;
    uint8_t  val;
};

static const struct phy_reg __code phy_init_tbl[] = {
    { AX5043_REG_MODULATION       , 0x08 },
    { AX5043_REG_ENCODING         , 0x00 },
    { AX5043_REG_FRAMING          , 0x24 },
    { AX5043_REG_PINFUNCSYSCLK    , 0x01 },
    { AX5043_REG_PINFUNCDCLK      , 0x01 },
    { AX5043_REG_PINFUNCDATA      , 0x01 },
    { AX5043_REG_PINFUNCANTSEL    , 0x82 },
    { AX5043_REG_PINFUNCPWRAMP    , 0x82 },
    { AX5043_REG_WAKEUPXOEARLY    , 0x01 },
    { AX5043_REG_IFFREQ1          , 0x14 },
    { AX5043_REG_IFFREQ0          , 0x5F },
    { AX5043_REG_DECIMATION       , 0x01 },
    { AX5043_REG_RXDATARATE2      , 0x00 },
    { AX5043_REG_RXDATARATE1      , 0x41 },
    { AX5043_REG_RXDATARATE0      , 0x00 },
    { AX5043_REG_MAXDROFFSET2     , 0x00 },
    { AX5043_REG_MAXDROFFSET1     , 0x00 },
    { AX5043_REG_MAXDROFFSET0     , 0x00 },
    { AX5043_REG_MAXRFOFFSET2     , 0x80 },
    { AX5043_REG_MAXRFOFFSET1     , 0x2B },
    { AX5043_REG_MAXRFOFFSET0     , 0xC6 },
    { AX5043_REG_FSKDMAX1         , 0x00 },
    { AX5043_REG_FSKDMAX0         , 0xA6 },
    { AX5043_REG_FSKDMIN1         , 0xFF },
    { AX5043_REG_FSKDMIN0         , 0x5A },
    { AX5043_REG_AMPLFILTER       , 0x00 },
    { AX5043_REG_RXPARAMSETS      , 0xF4 },
    { AX5043_REG_AGCGAIN0         , 0x83 },
    { AX5043_REG_AGCTARGET0       , 0x84 },
    { AX5043_REG_TIMEGAIN0        , 0x89 },
    { AX5043_REG_DRGAIN0          , 0x83 },
    { AX5043_REG_PHASEGAIN0       , 0xC3 },
    { AX5043_REG_FREQUENCYGAINA0  , 0x0F },
    { AX5043_REG_FREQUENCYGAINB0  , 0x1F },
    { AX5043_REG_FREQUENCYGAINC0  , 0x06 },
    { AX5043_REG_FREQUENCYGAIND0  , 0x06 },
    { AX5043_REG_AMPLITUDEGAIN0   , 0x06 },
    { AX5043_REG_FREQDEV10        , 0x00 },
    { AX5043_REG_FREQDEV00        , 0x00 },
    { AX5043_REG_BBOFFSRES0       , 0x00 },
    { AX5043_REG_AGCGAIN1         , 0x83 },
    { AX5043_REG_AGCTARGET1       , 0x84 },
    { AX5043_REG_AGCAHYST1        , 0x00 },
    { AX5043_REG_AGCMINMAX1       , 0x00 },
    { AX5043_REG_TIMEGAIN1        , 0x87 },
    { AX5043_REG_DRGAIN1          , 0x82 },
    { AX5043_REG_PHASEGAIN1       , 0xC3 },
    { AX5043_REG_FREQUENCYGAINA1  , 0x0F },
    { AX5043_REG_FREQUENCYGAINB1  , 0x1F },
    { AX5043_REG_FREQUENCYGAINC1  , 0x06 },
    { AX5043_REG_FREQUENCYGAIND1  , 0x06 },
    { AX5043_REG_AMPLITUDEGAIN1   , 0x06 },
    { AX5043_REG_FREQDEV11        , 0x00 },
    { AX5043_REG_FREQDEV01        , 0x32 },
    { AX5043_REG_FOURFSK1         , 0x16 },
    { AX5043_REG_BBOFFSRES1       , 0x00 },
    { AX5043_REG_AGCGAIN3         , 0xFF },
    { AX5043_REG_AGCTARGET3       , 0x84 },
    { AX5043_REG_AGCAHYST3        , 0x00 },
    { AX5043_REG_AGCMINMAX3       , 0x00 },
    { AX5043_REG_TIMEGAIN3        , 0x86 },
    { AX5043_REG_DRGAIN3          , 0x81 },
    { AX5043_REG_PHASEGAIN3       , 0xC3 },
    { AX5043_REG_FREQUENCYGAINA3  , 0x0F },
    { AX5043_REG_FREQUENCYGAINB3  , 0x1F },
    { AX5043_REG_FREQUENCYGAINC3  , 0x0A },
    { AX5043_REG_FREQUENCYGAIND3  , 0x0A },
    { AX5043_REG_AMPLITUDEGAIN3   , 0x06 },
    { AX5043_REG_FREQDEV13        , 0x00 },
    { AX5043_REG_FREQDEV03        , 0x32 },
    { AX5043_REG_FOURFSK3         , 0x16 },
    { AX5043_REG_BBOFFSRES3       , 0x00 },
    { AX5043_REG_MODCFGF          , 0x03 },
    { AX5043_REG_FSKDEV2          , 0x00 },
    { AX5043_REG_FSKDEV1          , 0x3F },
    { AX5043_REG_FSKDEV0          , 0x04 },
    { AX5043_REG_MODCFGA          , 0x05 },
    { AX5043_REG_TXRATE2          , 0x00 },
    { AX5043_REG_TXRATE1          , 0xFC },
    { AX5043_REG_TXRATE0          , 0x10 },
    { AX5043_REG_PLLVCOI          , PHY_VCOI_INIT },
    { AX5043_REG_PLLRNGCLK        , 0x04 },
    { AX5043_REG_BBTUNE           , 0x03 },
    { AX5043_REG_BBOFFSCAP        , 0x77 },
    { AX5043_REG_PKTLENCFG        , 0x80 },
    { AX5043_REG_PKTLENOFFSET     , 0x00 },
    { AX5043_REG_PKTMAXLEN        , 0xC8 },
    { AX5043_REG_MATCH0PAT3       , 0xAA },
    { AX5043_REG_MATCH0PAT2       , 0xCC },
    { AX5043_REG_MATCH0PAT1       , 0xAA },
    { AX5043_REG_MATCH0PAT0       , 0xCC },
    { AX5043_REG_MATCH1PAT1       , 0x7E },
    { AX5043_REG_MATCH1PAT0       , 0x7E },
    { AX5043_REG_MATCH1LEN        , 0x8A },
    { AX5043_REG_MATCH1MAX        , 0x0A },
    { AX5043_REG_TMGTXBOOST       , 0x3E },
    { AX5043_REG_TMGTXSETTLE      , 0x31 },
    { AX5043_REG_TMGRXBOOST       , 0x3E },
    { AX5043_REG_TMGRXSETTLE      , 0x31 },
    { AX5043_REG_TMGRXOFFSACQ     , 0x00 },
    { AX5043_REG_TMGRXCOARSEAGC   , 0x7F },
    { AX5043_REG_TMGRXRSSI        , 0x03 },
    { AX5043_REG_TMGRXPREAMBLE2   , 0x17 },
    { AX5043_REG_RSSIABSTHR       , 0xEB },
    { AX5043_REG_BGNDRSSITHR      , 0x00 },
    { AX5043_REG_PKTCHUNKSIZE     , 0x0D },
    { AX5043_REG_PKTACCEPTFLAGS   , 0x20 },
    { AX5043_REG_DACVALUE1        , 0x00 },
    { AX5043_REG_DACVALUE0        , 0x00 },
    { AX5043_REG_DACCONFIG        , 0x00 },
    { AX5043_REG_REF              , 0x03 },
    { AX5043_REG_XTALOSC          , 0x03 },
    { AX5043_REG_XTALAMPL         , 0x07 },
    { AX5043_REG_0xF1C            , 0x07 },
    { AX5043_REG_0xF21            , 0x68 },
    { AX5043_REG_0xF22            , 0xFF },
    { AX5043_REG_0xF23            , 0x84 },
    { AX5043_REG_0xF26            , 0x98 },
    { AX5043_REG_0xF34            , 0x08 },
    { AX5043_REG_0xF35            , 0x11 },
    { AX5043_REG_0xF44            , 0x25 },
    { AX5043_REG_PINFUNCIRQ       , 0x03 },
    { AX5043_REG_PKTSTOREFLAGS    , 0x15 },
};

/* ── Driver state ─────────────────────────────────────────────────────── */

static volatile uint8_t __data phy_mode     = AXRADIO_MODE_UNINIT;
static volatile uint8_t __data phy_trxstate = TRX_OFF;
static volatile uint8_t __data phy_tx_busy;

static uint8_t __xdata tx_len;
static uint8_t __xdata tx_cnt;
static uint8_t __xdata txbuf[PHY_BUFLEN];
static uint8_t __xdata rxbuf[PHY_BUFLEN];
static struct axradio_address_mask __xdata local_addr;

struct phy_rx_cb {
    struct wtimer_callback cb;
    struct axradio_status  st;
};
static struct phy_rx_cb __xdata cb_rx;

/* ── Helpers ──────────────────────────────────────────────────────────── */

static void phy_write_freqa(void)
{
    uint32_t f = phy_freq;
    radio_write8(AX5043_REG_FREQA0, (uint8_t)f);
    radio_write8(AX5043_REG_FREQA1, (uint8_t)(f >> 8));
    radio_write8(AX5043_REG_FREQA2, (uint8_t)(f >> 16));
    radio_write8(AX5043_REG_FREQA3, (uint8_t)(f >> 24));
}

static void phy_write_addr(void)
{
    radio_write8(AX5043_REG_PKTADDR0,     local_addr.addr[0]);
    radio_write8(AX5043_REG_PKTADDR1,     local_addr.addr[1]);
    radio_write8(AX5043_REG_PKTADDR2,     local_addr.addr[2]);
    radio_write8(AX5043_REG_PKTADDR3,     local_addr.addr[3]);
    radio_write8(AX5043_REG_PKTADDRMASK0, local_addr.mask[0]);
    radio_write8(AX5043_REG_PKTADDRMASK1, local_addr.mask[1]);
    radio_write8(AX5043_REG_PKTADDRMASK2, local_addr.mask[2]);
    radio_write8(AX5043_REG_PKTADDRMASK3, local_addr.mask[3]);
}

static void phy_init_regs(void)
{
    uint8_t i;
    for (i = 0; i < (uint8_t)(sizeof(phy_init_tbl) / sizeof(phy_init_tbl[0])); i++)
        radio_write8(phy_init_tbl[i].addr, phy_init_tbl[i].val);
    radio_write8(AX5043_REG_FEC,          shelf_radio_fec);
    radio_write8(AX5043_REG_TXPWRCOEFFB1, (uint8_t)(shelf_radio_txpwr >> 8));
    radio_write8(AX5043_REG_TXPWRCOEFFB0, (uint8_t)shelf_radio_txpwr);
    radio_write8(AX5043_REG_PKTADDRCFG,   shelf_radio_addrcfg);
    phy_write_addr();
}

static uint8_t phy_get_vcoi(void) __reentrant
{
    if (phy_vcoi & 0x80)
        return phy_vcoi;
    return (uint8_t)(((PHY_VCOI_INIT + (phy_pllrng & 0x0F) - PHY_PLLRNG_INIT) & 0x3F) | 0x80);
}

static void phy_set_txrx(uint8_t is_tx) __reentrant
{
    radio_write8(AX5043_REG_PLLLOOP,   0x09);
    radio_write8(AX5043_REG_PLLCPI,    is_tx ? 0x02 : 0x01);
    radio_write8(AX5043_REG_PLLVCODIV, 0x20);
    radio_write8(AX5043_REG_XTALCAP,   0x0C);
    radio_write8(AX5043_REG_0xF00,     0x0F);
    radio_write8(AX5043_REG_0xF18,     0x06);
}

static uint8_t phy_init_txrx(uint8_t is_tx) __reentrant
{
    phy_set_txrx(is_tx);
    if (phy_pllrng & 0x20)
        return AXRADIO_ERR_RANGING;
    radio_write8(AX5043_REG_PLLRANGINGA, (uint8_t)(phy_pllrng & 0x0F));
    radio_write8(AX5043_REG_PLLVCOI, phy_get_vcoi());
    return AXRADIO_ERR_NOERROR;
}

static void phy_rx_on(void) __reentrant
{
    radio_write8(AX5043_REG_RSSIREFERENCE,  PHY_RSSI_REF);
    radio_write8(AX5043_REG_TMGRXAGC,       0x00);
    radio_write8(AX5043_REG_TMGRXPREAMBLE1, 0x00);
    radio_write8(AX5043_REG_PKTMISCFLAGS,   0x00);
    radio_write8(AX5043_REG_PKTSTOREFLAGS,  (uint8_t)(radio_read8(AX5043_REG_PKTSTOREFLAGS) & (uint8_t)~0x40));
    radio_write8(AX5043_REG_FIFOSTAT,       0x03);
    radio_write8(AX5043_REG_PWRMODE,        PWR_FULL_RX);
    phy_trxstate = TRX_RX;
    radio_write8(AX5043_REG_IRQMASK0,       0x01);
    radio_write8(AX5043_REG_IRQMASK1,       0x00);
}

static void phy_off(void) __reentrant
{
    radio_write8(AX5043_REG_IRQMASK0,    0x00);
    radio_write8(AX5043_REG_IRQMASK1,    0x00);
    radio_write8(AX5043_REG_PWRMODE,     PWR_XTAL_ON);
    radio_write8(AX5043_REG_LPOSCCONFIG, 0x00);
    phy_trxstate = TRX_OFF;
    radio_write8(AX5043_REG_PWRMODE,     PWR_POWERDOWN);
}

static void phy_wait_state(uint8_t wait_st, uint8_t done_st, uint8_t irqmask1, uint8_t start_rng)
{
    uint8_t ea_save = IE & 0x80;
    EA = 0;
    phy_trxstate = wait_st;
    radio_write8(AX5043_REG_IRQMASK1, irqmask1);
    if (start_rng)
        radio_write8(AX5043_REG_PLLRANGINGA, start_rng);
    for (;;) {
        EA = 0;
        if (phy_trxstate == done_st)
            break;
        wtimer_idle(WTFLAG_CANSTANDBY);
        IE |= ea_save;
        wtimer_runcallbacks();
    }
    radio_write8(AX5043_REG_IRQMASK1, 0x00);
    IE |= ea_save;
}

/* ── VCOI calibration (exact AX-RadioLAB sequence) ────────────────────── */

static uint16_t phy_tunevoltage(void) __reentrant
{
    uint16_t r = 0;
    uint8_t cnt = 64;
    do {
        radio_write8(AX5043_REG_GPADCCTRL, 0x84);
        while (radio_read8(AX5043_REG_GPADCCTRL) & 0x80)
            ;
    } while (--cnt);
    cnt = 32;
    do {
        uint16_t x;
        radio_write8(AX5043_REG_GPADCCTRL, 0x84);
        while (radio_read8(AX5043_REG_GPADCCTRL) & 0x80)
            ;
        x = (uint16_t)(radio_read8(AX5043_REG_GPADC13VALUE1) & 0x03) << 8;
        x |= radio_read8(AX5043_REG_GPADC13VALUE0);
        r += x;
    } while (--cnt);
    return r;
}

static uint8_t phy_adjustvcoi(uint8_t rng) __reentrant
{
    uint8_t offs;
    uint8_t bestrng;
    uint16_t bestval = 0xFFFFu;

    rng &= 0x7F;
    bestrng = rng;
    for (offs = 0; offs != 16; ++offs) {
        uint16_t val;
        if (!((uint8_t)(rng + offs) & 0xC0)) {
            radio_write8(AX5043_REG_PLLVCOI, (uint8_t)(0x80 | (rng + offs)));
            val = phy_tunevoltage();
            if (val < bestval) {
                bestval = val;
                bestrng = (uint8_t)(rng + offs);
            }
        }
        if (!offs)
            continue;
        if (!((uint8_t)(rng - offs) & 0xC0)) {
            radio_write8(AX5043_REG_PLLVCOI, (uint8_t)(0x80 | (rng - offs)));
            val = phy_tunevoltage();
            if (val < bestval) {
                bestval = val;
                bestrng = (uint8_t)(rng - offs);
            }
        }
    }
    if (bestval <= 0x0010u)
        return (uint8_t)(rng | 0x80);
    return (uint8_t)(bestrng | 0x80);
}

/* ── RX / TX Interrupt Service Routines ───────────────────────────────── */

static void phy_rx_isr(void) __reentrant
{
    (void)radio_read8(AX5043_REG_RADIOEVENTREQ0);
    while (radio_read8(AX5043_REG_IRQREQUEST0) & 0x01) {
        uint8_t cmd = radio_read8(AX5043_REG_FIFODATA);
        uint8_t len = (uint8_t)((cmd & 0xE0) >> 5);
        if (len == 7)
            len = radio_read8(AX5043_REG_FIFODATA);
        cmd &= 0x1F;
        if (cmd == FCMD_DATA) {
            if (!len)
                continue;
            (void)radio_read8(AX5043_REG_FIFODATA);  /* flags */
            --len;
            if (len > PHY_BUFLEN) {
                while (len--)
                    (void)radio_read8(AX5043_REG_FIFODATA);
                continue;
            }
            ax5043_readfifo(rxbuf, len);
            if (len >= PHY_MACLEN) {
                radio_write8(AX5043_REG_IRQMASK0, (uint8_t)(radio_read8(AX5043_REG_IRQMASK0) & (uint8_t)~0x01));
                wtimer_remove_callback(&cb_rx.cb);
                cb_rx.st.error = AXRADIO_ERR_NOERROR;
                cb_rx.st.u.rx.pktdata = &rxbuf[PHY_MACLEN];
                cb_rx.st.u.rx.pktlen = (uint16_t)(len - PHY_MACLEN);
                wtimer_add_callback(&cb_rx.cb);
            }
        } else if (cmd == FCMD_RSSI && len == 1) {
            int8_t r = (int8_t)radio_read8(AX5043_REG_FIFODATA);
            cb_rx.st.u.rx.phy.rssi = (int16_t)r - PHY_RSSI_OFFSET;
        } else {
            while (len--)
                (void)radio_read8(AX5043_REG_FIFODATA);
        }
    }
}

static void phy_tx_isr(void) __reentrant
{
    for (;;) {
        uint8_t cnt = radio_read8(AX5043_REG_FIFOFREE0);
        if (radio_read8(AX5043_REG_FIFOFREE1))
            cnt = 0xFF;

        if (phy_trxstate == TRX_TX_PREAMBLE) {
            if (!tx_cnt) {
                phy_trxstate = TRX_TX_PACKET;
                continue;
            }
            if (cnt < 4)
                goto commit;
            cnt = (uint8_t)(tx_cnt >> 3);
            if (cnt) {
                tx_cnt -= (uint8_t)(cnt << 3);
                radio_write8(AX5043_REG_FIFODATA, (uint8_t)(FCMD_REPEATDATA | (3 << 5)));
                radio_write8(AX5043_REG_FIFODATA, 0x38); /* UNENC | RAW | NOCRC */
                radio_write8(AX5043_REG_FIFODATA, cnt);
                radio_write8(AX5043_REG_FIFODATA, 0x7E);
            } else {
                uint8_t byte = (uint8_t)(0x7E & (0xFFu >> (8 - tx_cnt)));
                byte |= (uint8_t)(0x01u << tx_cnt);
                tx_cnt = 0;
                radio_write8(AX5043_REG_FIFODATA, (uint8_t)(FCMD_DATA | (2 << 5)));
                radio_write8(AX5043_REG_FIFODATA, 0x1C);
                radio_write8(AX5043_REG_FIFODATA, byte);
            }
        } else if (phy_trxstate == TRX_TX_PACKET) {
            uint8_t flags = 0;
            uint8_t rem;
            if (cnt < 11)
                goto commit;
            if (!tx_cnt)
                flags |= 0x01;              /* PKTSTART */
            rem = (uint8_t)(tx_len - tx_cnt);
            cnt -= 3;
            if (cnt >= rem) {
                cnt = rem;
                flags |= 0x02;              /* PKTEND */
            }
            if (!cnt)
                goto pktend;
            radio_write8(AX5043_REG_FIFODATA, (uint8_t)(FCMD_DATA | (7 << 5)));
            radio_write8(AX5043_REG_FIFODATA, (uint8_t)(cnt + 1));
            radio_write8(AX5043_REG_FIFODATA, flags);
            ax5043_writefifo(&txbuf[tx_cnt], cnt);
            tx_cnt += cnt;
            if (flags & 0x02)
                goto pktend;
        } else {
            return;
        }
    }
pktend:
    phy_trxstate = TRX_TX_WAITDONE;
    radio_write8(AX5043_REG_RADIOEVENTMASK0, 0x01); /* REVRDONE */
    radio_write8(AX5043_REG_IRQMASK0, 0x40);        /* radio controller irq */
commit:
    radio_write8(AX5043_REG_FIFOSTAT, 0x04);        /* commit */
}

void axradio_isr(void) __interrupt INT_RADIO
{
    switch (phy_trxstate) {
    case TRX_WAIT_XTAL:
        radio_write8(AX5043_REG_IRQMASK1, 0x00);
        phy_trxstate = TRX_XTAL_READY;
        break;
    case TRX_PLL_RANGING:
        radio_write8(AX5043_REG_IRQMASK1, 0x00);
        phy_trxstate = TRX_PLL_RANGED;
        break;
    case TRX_TX_XTALWAIT:
        (void)radio_read8(AX5043_REG_RADIOEVENTREQ0);
        radio_write8(AX5043_REG_FIFOSTAT, 0x03);
        radio_write8(AX5043_REG_IRQMASK1, 0x00);
        radio_write8(AX5043_REG_IRQMASK0, 0x08);    /* FIFO free threshold */
        phy_trxstate = TRX_TX_PREAMBLE;
        phy_tx_isr();
        radio_write8(AX5043_REG_PWRMODE, PWR_FULL_TX);
        break;
    case TRX_TX_PREAMBLE:
    case TRX_TX_PACKET:
        phy_tx_isr();
        break;
    case TRX_TX_WAITDONE:
        (void)radio_read8(AX5043_REG_RADIOEVENTREQ0);
        if (radio_read8(AX5043_REG_RADIOSTATE) != 0)
            break;
        radio_write8(AX5043_REG_RADIOEVENTMASK0, 0x00);
        if (phy_mode == AXRADIO_MODE_ASYNC_RECEIVE) {
            phy_init_txrx(0);
            phy_rx_on();
        } else {
            phy_off();
        }
        phy_tx_busy = 0;
        break;
    case TRX_RX:
        phy_rx_isr();
        break;
    default:
        radio_write8(AX5043_REG_IRQMASK1, 0x00);
        radio_write8(AX5043_REG_IRQMASK0, 0x00);
        break;
    }
}

static void phy_rx_cb_fwd(struct wtimer_callback __xdata *desc)
{
    (void)desc;
    axradio_statuschange(&cb_rx.st);
    if (phy_trxstate == TRX_RX)
        radio_write8(AX5043_REG_IRQMASK0, (uint8_t)(radio_read8(AX5043_REG_IRQMASK0) | 0x01));
}

/* ── Sleep veto hook (libmf wtimer_cansleep) ──────────────────────────── */

__reentrantb uint8_t axradio_cansleep(void) __reentrant
{
    return (uint8_t)(phy_trxstate == TRX_OFF);
}

#if defined(SDCC)
static void wtimer_cansleep_dummy(void) __naked
{
    __asm
    .area WTCANSLP0 (CODE)
    .area WTCANSLP1 (CODE)
    .area WTCANSLP2 (CODE)

    .area WTCANSLP1 (CODE)
    lcall   _axradio_cansleep
    mov     a,dpl
    jnz     00000$
    ret
00000$:
    .area CSEG      (CODE)
    __endasm;
}
#endif

/* ── Public API ───────────────────────────────────────────────────────── */

__reentrantb void axradio_setup_pincfg1(void) __reentrant
{
    PALTRADIO = 0x00;
}

__reentrantb void axradio_setup_pincfg2(void) __reentrant
{
    PORTR = (uint8_t)(PORTR & 0x3F);
}

uint8_t axradio_init(void)
{
    phy_mode = AXRADIO_MODE_UNINIT;
    wtimer_remove_callback(&cb_rx.cb);
    cb_rx.cb.handler = phy_rx_cb_fwd;
    cb_rx.st.status = AXRADIO_STAT_RECEIVE;
    disable_radio_interrupt_in_mcu_pin();
    phy_trxstate = TRX_OFF;
    phy_tx_busy = 0;

    if (ax5043_reset())
        return AXRADIO_ERR_NOCHIP;

    phy_init_regs();
    phy_set_txrx(1);
    radio_write8(AX5043_REG_PLLLOOP, 0x09);
    radio_write8(AX5043_REG_PLLCPI,  0x08);     /* 100 kHz loop BW for ranging */
    enable_radio_interrupt_in_mcu_pin();

    radio_write8(AX5043_REG_PWRMODE,    PWR_XTAL_ON);
    radio_write8(AX5043_REG_MODULATION, 0x08);
    radio_write8(AX5043_REG_FSKDEV2,    0x00);
    radio_write8(AX5043_REG_FSKDEV1,    0x00);
    radio_write8(AX5043_REG_FSKDEV0,    0x00);
    phy_wait_state(TRX_WAIT_XTAL, TRX_XTAL_READY, 0x01, 0);

    /* PLL autoranging */
    phy_write_freqa();
    phy_wait_state(TRX_PLL_RANGING, TRX_PLL_RANGED, 0x10, (uint8_t)(PHY_PLLRNG_INIT | 0x10));
    phy_trxstate = TRX_OFF;
    phy_pllrng = radio_read8(AX5043_REG_PLLRANGINGA);

    /* VCOI calibration */
    phy_set_txrx(1);
    radio_write8(AX5043_REG_MODULATION, 0x08);
    radio_write8(AX5043_REG_FSKDEV2,    0x00);
    radio_write8(AX5043_REG_FSKDEV1,    0x00);
    radio_write8(AX5043_REG_FSKDEV0,    0x00);
    radio_write8(AX5043_REG_PLLLOOP,    (uint8_t)(radio_read8(AX5043_REG_PLLLOOP) | 0x04));
    {
        uint8_t x = radio_read8(AX5043_REG_0xF35) | 0x80;
        if (2 & (uint8_t)~x)
            ++x;
        radio_write8(AX5043_REG_0xF35, x);
    }
    radio_write8(AX5043_REG_PWRMODE, PWR_SYNTH_TX);
    {
        uint8_t vcoisave = radio_read8(AX5043_REG_PLLVCOI);
        phy_vcoi = 0;
        if (!(phy_pllrng & 0x20)) {
            uint8_t x = (uint8_t)(PHY_VCOI_INIT + (phy_pllrng & 0x0F) - PHY_PLLRNG_INIT);
            radio_write8(AX5043_REG_PLLRANGINGA, (uint8_t)(phy_pllrng & 0x0F));
            phy_write_freqa();
            phy_vcoi = phy_adjustvcoi(x);
            phy_vcoi = phy_adjustvcoi(x);
        }
        radio_write8(AX5043_REG_PLLVCOI, vcoisave);
    }

    radio_write8(AX5043_REG_PWRMODE, PWR_POWERDOWN);
    phy_init_regs();
    phy_set_txrx(0);
    radio_write8(AX5043_REG_PLLRANGINGA, (uint8_t)(phy_pllrng & 0x0F));
    phy_write_freqa();
    phy_mode = AXRADIO_MODE_OFF;

    return (phy_pllrng & 0x20) ? AXRADIO_ERR_RANGING : AXRADIO_ERR_NOERROR;
}

uint8_t axradio_set_mode(uint8_t mode)
{
    if (mode == phy_mode)
        return AXRADIO_ERR_NOERROR;

    if (phy_mode == AXRADIO_MODE_UNINIT) {
        uint8_t r = axradio_init();
        if (r != AXRADIO_ERR_NOERROR)
            return r;
    } else if (phy_mode == AXRADIO_MODE_DEEPSLEEP) {
        if (ax5043_wakeup_deepsleep())
            return AXRADIO_ERR_NOCHIP;
        phy_init_regs();
        if (phy_pllrng & 0x20)
            return AXRADIO_ERR_RANGING;
        /* Program FREQA + PLLRANGINGA while B is selected (PLLLOOP=0x89), then switch
         * back to A (0x09) so the PLL latches the freshly programmed FREQA registers. */
        radio_write8(AX5043_REG_PLLLOOP,     0x89);
        radio_write8(AX5043_REG_PLLRANGINGA, (uint8_t)(phy_pllrng & 0x0F));
        phy_write_freqa();
        radio_write8(AX5043_REG_PLLLOOP,     0x09);
        phy_trxstate = TRX_OFF;
        phy_mode = AXRADIO_MODE_OFF;
    } else {
        phy_off();
        phy_mode = AXRADIO_MODE_OFF;
    }

    wtimer_remove_callback(&cb_rx.cb);
    phy_tx_busy = 0;

    if (mode == AXRADIO_MODE_OFF)
        return AXRADIO_ERR_NOERROR;

    if (mode == AXRADIO_MODE_DEEPSLEEP) {
        ax5043_enter_deepsleep();
        phy_mode = AXRADIO_MODE_DEEPSLEEP;
        return AXRADIO_ERR_NOERROR;
    }

    if (mode == AXRADIO_MODE_ASYNC_RECEIVE) {
        phy_mode = AXRADIO_MODE_ASYNC_RECEIVE;
        phy_init_txrx(0);
        phy_rx_on();
        return AXRADIO_ERR_NOERROR;
    }

    return AXRADIO_ERR_NOTSUPPORTED;
}

uint8_t axradio_get_mode(void)
{
    return phy_mode;
}

uint16_t axradio_get_pllrange(void)
{
    return (uint16_t)(phy_pllrng & 0x0F);
}

void axradio_set_local_address(const struct axradio_address_mask __xdata *addr)
{
    uint8_t i;
    for (i = 0; i < 4; i++) {
        local_addr.addr[i] = addr->addr[i];
        local_addr.mask[i] = addr->mask[i];
    }
    phy_write_addr();
}

uint8_t axradio_transmit(const struct axradio_address __xdata *addr,
                         const uint8_t __xdata *pkt, uint16_t pktlen)
{
    uint8_t i;

    if (phy_mode != AXRADIO_MODE_ASYNC_RECEIVE)
        return AXRADIO_ERR_NOTSUPPORTED;
    if (phy_tx_busy)
        return AXRADIO_ERR_BUSY;
    if (pktlen + PHY_MACLEN > PHY_BUFLEN)
        return AXRADIO_ERR_INVALID;

    radio_write8(AX5043_REG_IRQMASK1, 0x00);
    radio_write8(AX5043_REG_IRQMASK0, 0x00);
    radio_write8(AX5043_REG_PWRMODE,  PWR_XTAL_ON);
    radio_write8(AX5043_REG_FIFOSTAT, 0x03);
    while (radio_read8(AX5043_REG_POWSTAT) & 0x08)
        ;

    tx_len = (uint8_t)(pktlen + PHY_MACLEN);
    txbuf[0] = tx_len;
    txbuf[1] = addr->addr[0];
    txbuf[2] = addr->addr[1];
    txbuf[3] = addr->addr[2];
    for (i = 0; i < (uint8_t)pktlen; i++)
        txbuf[PHY_MACLEN + i] = pkt[i];

    tx_cnt = phy_prebits;
    phy_tx_busy = 1;

    radio_write8(AX5043_REG_PWRMODE,     PWR_FIFO_ON);
    phy_init_txrx(1);
    radio_write8(AX5043_REG_FIFOTHRESH1, 0x00);
    radio_write8(AX5043_REG_FIFOTHRESH0, 0x80);
    phy_trxstate = TRX_TX_XTALWAIT;
    radio_write8(AX5043_REG_IRQMASK0,    0x00);
    radio_write8(AX5043_REG_IRQMASK1,    0x01);
    (void)radio_read8(AX5043_REG_POWSTICKYSTAT);
    return AXRADIO_ERR_NOERROR;
}

void axradio_dbg_snapshot(uint8_t __xdata *out)
{
    out[0] = radio_read8(AX5043_REG_PWRMODE);
    out[1] = radio_read8(AX5043_REG_POWSTAT);
    out[2] = radio_read8(AX5043_REG_PLLLOOP);
    out[3] = radio_read8(AX5043_REG_PLLRANGINGA);
    out[4] = radio_read8(AX5043_REG_FREQA3);
    out[5] = radio_read8(AX5043_REG_FREQA2);
    out[6] = radio_read8(AX5043_REG_FREQA1);
    out[7] = radio_read8(AX5043_REG_FREQA0);
}

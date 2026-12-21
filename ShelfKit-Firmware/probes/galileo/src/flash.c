/**
 * @file flash.c
 * @brief Minimal SPI NOR flash driver (25-series command set)
 */

#include <libmf.h>

#include "flash.h"
#include "spi.h"

#define CMD_READ        0x03    /* read data, 3-byte address */
#define CMD_JEDEC_ID    0x9F    /* read JEDEC ID */
#define CMD_RELEASE_PD  0xAB    /* release from deep power-down */
#define CMD_WREN        0x06    /* write enable */
#define CMD_PP          0x02    /* page program, 3-byte address */
#define CMD_SE          0x20    /* erase 4 KB sector, 3-byte address */
#define CMD_RDSR        0x05    /* read status register */

#define FLASH_PAGE              256u    /* page-program granularity */
#define FLASH_POLL_MS_ERASE     500u
#define FLASH_POLL_MS_PROGRAM   20u

void extflash_release_powerdown(void)
{
    spi_select(SPI_DEV_FLASH);
    spi_transfer(CMD_RELEASE_PD);
    spi_deselect(SPI_DEV_FLASH);
}

void extflash_read_jedec_id(uint8_t id[3])
{
    spi_select(SPI_DEV_FLASH);
    spi_transfer(CMD_JEDEC_ID);
    id[0] = spi_transfer(0x00);
    id[1] = spi_transfer(0x00);
    id[2] = spi_transfer(0x00);
    spi_deselect(SPI_DEV_FLASH);
}

/* XRAM: the hub's internal RAM has no room left */
static uint32_t __xdata r_addr;

void extflash_read(uint32_t addr, uint8_t __xdata *buf, uint16_t len)
{
    r_addr = addr;
    spi_select(SPI_DEV_FLASH);
    spi_transfer(CMD_READ);
    spi_transfer((uint8_t)(r_addr >> 16));
    spi_transfer((uint8_t)(r_addr >> 8));
    spi_transfer((uint8_t)r_addr);
    spi_read(buf, len);             /* clocks len bytes out of the chip */
    spi_deselect(SPI_DEV_FLASH);
}

#if HUB_DISPLAY         /* the staged panel picture, see img_rx.c */

/* Everything in XRAM: the hub's internal RAM has no room left for the overlay */
static uint32_t __xdata w_addr;
static const uint8_t __xdata * __xdata w_buf;
static uint16_t __xdata w_len;
static uint16_t __xdata w_n;

static uint8_t wait_ready(uint16_t ms)
{
    uint8_t status;

    for (;;) {
        spi_select(SPI_DEV_FLASH);
        spi_transfer(CMD_RDSR);
        status = spi_transfer(0x00);
        spi_deselect(SPI_DEV_FLASH);
        if (!(status & 0x01))           /* bit 0 = write or erase in progress */
            return 1;
        if (!ms--)
            return 0;                   /* no chip, or a dead bus: never hang the hub */
        delay(1000);
    }
}

/* Write enable, then cmd + w_addr; leaves the chip selected */
static void write_cmd(uint8_t cmd)
{
    spi_select(SPI_DEV_FLASH);
    spi_transfer(CMD_WREN);
    spi_deselect(SPI_DEV_FLASH);
    spi_select(SPI_DEV_FLASH);
    spi_transfer(cmd);
    spi_transfer((uint8_t)(w_addr >> 16));
    spi_transfer((uint8_t)(w_addr >> 8));
    spi_transfer((uint8_t)w_addr);
}

uint8_t extflash_write(uint32_t addr, const uint8_t __xdata *buf, uint16_t len)
{
    w_addr = addr;
    w_buf = buf;
    w_len = len;
    while (w_len) {
        w_n = FLASH_PAGE - ((uint16_t)w_addr & (FLASH_PAGE - 1u));
        if (w_n > w_len)
            w_n = w_len;
        write_cmd(CMD_PP);
        spi_write(w_buf, w_n);
        spi_deselect(SPI_DEV_FLASH);
        if (!wait_ready(FLASH_POLL_MS_PROGRAM))
            return 0;
        w_addr += w_n;
        w_buf += w_n;
        w_len -= w_n;
    }
    return 1;
}

uint8_t extflash_erase_sector(uint32_t addr)
{
    w_addr = addr;
    write_cmd(CMD_SE);
    spi_deselect(SPI_DEV_FLASH);
    return wait_ready(FLASH_POLL_MS_ERASE);
}

#endif /* HUB_DISPLAY */

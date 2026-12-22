/**
 * @file img_rx.h
 * @brief Draws a picture from the host (SM_OP_IMG_* in shelfmsg.h) on the hub's own panel
 */

#ifndef IMG_RX_H
#define IMG_RX_H

#include <libmftypes.h>

/* Feeds one image message (the host's D line). Returns IMG_RX_OK, IMG_RX_PENDING for an END
 * that is answered here (at once, or by img_rx_poll() after the refresh), IMG_RX_BUSY while a
 * refresh is still running, IMG_RX_FLASH when the SPI flash does not take the picture, or IMG_RX_BAD
 * for anything that is not an image message. */
#define IMG_RX_BAD      0
#define IMG_RX_OK       1
#define IMG_RX_PENDING  2
#define IMG_RX_BUSY     3
#define IMG_RX_FLASH    4
uint8_t img_rx_data(const uint8_t __xdata *payload, uint8_t len);

/* Choose the panel (epd.h EPD_PANEL_*). 0 = not now: a picture is on its way. */
uint8_t img_rx_panel(uint8_t panel);

/* Call from the main loop: resets the panel, copies the staged picture into it and watches the
 * refresh, a step at a time, so the radio keeps working. Prints "img done ..." and then the
 * END's answer when the panel has finished (or the wait ran out). */
void img_rx_poll(void);

#endif /* IMG_RX_H */

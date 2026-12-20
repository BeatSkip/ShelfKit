/**
 * @file eco_rx.h
 * @brief ECO (chain code) decoder for one compressed panel plane, see eco_rx.c
 */
#ifndef ECO_RX_H
#define ECO_RX_H

#include <libmftypes.h>
#include "shelfmsg.h"
#include "scratch.h"

/* The compressed file of the plane being received (img_rx.c fills it). */
#define eco_buf (scratch.eco.buf)
extern uint16_t __xdata eco_len;

/* Decode eco_buf into the panel: the caller has already selected the plane with
 * epd_stream_begin(). Writes all EPD_PLANE_BYTES bytes. 1 = ok, 0 = bad file. */
uint8_t eco_decode(void);

#endif /* ECO_RX_H */

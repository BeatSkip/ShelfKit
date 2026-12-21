#ifndef RAIL_H
#define RAIL_H

#include <libmftypes.h>
#include "shelf_config.h"

/*
 * The power mode, set at run time from the server (SM_OP_SET_RAIL, kept in the tag's
 * configuration record, see shelf_id.h). The rail (PA5: panel, flash, NFC chip) is off
 * between uses in both modes.
 *
 *   shelf_rail_off = 0   "NFC tap" (default): a phone wakes the tag through the NFC chip's
 *                        field-detect line (PB3). The phone's field powers the chip.
 *   shelf_rail_off = 1   "battery saver": the NFC wake is off as well, and PB3 is parked low.
 *                        The tag is only reachable at its scheduled polls.
 *
 * Read once at boot (shelf_cfg_boot); a change makes the tag restart, so the boot sequence
 * is always the one for the mode it runs in.
 */
extern uint8_t __xdata shelf_rail_off;

#define NFC_ON()        (SHELF_NFC_POLL && !shelf_rail_off)

/* what Sleep draws in this mode, for the power estimate */
#define RAIL_SLEEP_UA() (NFC_ON() ? SHELF_PWR_SLEEP_NFC_UA : SHELF_PWR_SLEEP_OFF_UA)

#endif /* RAIL_H */

#ifndef NFC_CFG_H
#define NFC_CFG_H

#include <libmftypes.h>
#include "scratch.h"

/* Make sure the FM11NT081D's WIP_FD pin is in field-detect mode. */
void nfc_probe(void);           /* read the UID and verify its check bytes */
void nfc_cfg_fd(void);          /* select field detect on the WIP_FD pin */

/* Raw EEPROM access for the server (SM_OP_NFC_WRITE, SM_OP_FLASH_DUMP + SM_DUMP_NFC). */
extern uint16_t __xdata nfc_addr;
extern uint8_t  __xdata nfc_len;
#define nfc_buf (scratch.misc.nfc_buf)
extern const uint8_t __xdata * __xdata nfc_wsrc;
void    nfc_read(void);
uint8_t nfc_write(void);

#endif

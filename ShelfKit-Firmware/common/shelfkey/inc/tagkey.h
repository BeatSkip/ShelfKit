/**
 * @file tagkey.h
 * @brief A tag's key: binding to a server, sealed commands, and what a locked tag refuses
 *
 * The messages are described in shelfmsg.h (SM_OP_SEAL, SM_OP_BIND), the reasons in
 * Documentation/wireless-security.md. One copy for every tag; the target supplies the
 * functions at the end. Call everything from the main loop or a callback that runs in it,
 * never from an interrupt.
 *
 *   receive   tk_m = message, tk_len = its length; if (tk_rx() == TK_RUN) handle tk_m / tk_len,
 *             which then point at the command inside a sealed one
 *   main loop if (tk_busy()) tk_step();   and no sleep while tk_busy()
 *   sl_done   if (tk_done(result)) return;
 */

#ifndef TAGKEY_H
#define TAGKEY_H

#include <libmftypes.h>
#include "shelfkey.h"

#define TK_DROP     0       /* handled here, or refused */
#define TK_RUN      1

/* The copies of the key in the SPI flash: two sectors, so a lost write costs only one */
#define TK_SLOT_BYTES   74

extern const uint8_t SK_X * SK_X tk_m;
extern uint8_t SK_X tk_len;
extern uint8_t SK_X tk_state;           /* SM_KEY_ST_* */
extern uint8_t SK_X tk_code[4];         /* the digits both ends show, 0..9 */

void tk_boot(void);                     /* the SPI flash is up */
uint8_t tk_rx(void);
uint8_t tk_locked(void);
uint8_t tk_pending(void);               /* a binding runs: check in often */
void tk_polled(void);                   /* once per check-in: an abandoned binding ends */
void tk_forget(void);                   /* factory reset: erase the key */

/* Replies and the slow sums: 1 = something to do, stay awake */
uint8_t tk_busy(void);
void tk_step(void);
uint8_t tk_done(uint8_t result);

/* A picture: start at IMG_BEGIN, add tk_m for each message the panel took. At the end tk_img_ok()
 * says whether the END in tk_m / tk_len carries the right MAC (always 1 on an open tag). */
void tk_img_start(void);
void tk_img_add(void);
uint8_t tk_img_ok(void);

/* A firmware image: start, sk_mac_add() for all of it, then the END. Only when tk_locked(). */
extern uint32_t SK_X tk_fw_len;
void tk_fw_start(void);
uint8_t tk_fw_ok(void);

/* ── from the target ─────────────────────────────────────────────────── */
/* Slot 0 or 1, TK_SLOT_BYTES at tk_slot. Each returns 1 when it worked; write erases first. */
extern uint8_t SK_X tk_slot[TK_SLOT_BYTES];
uint8_t tk_flash_alive(void);
void tk_slot_read(uint8_t which);
uint8_t tk_slot_write(uint8_t which);
uint8_t tk_slot_erase(uint8_t which);
/* 32 bytes from the hardware's noise source at tk_noise_buf; 0 = there are none. `best`: for a
 * secret key, and it may take seconds. Else for a nonce: the server is waiting for the answer. */
extern uint8_t SK_X tk_noise_buf[32];
uint8_t tk_noise(uint8_t best);
/* Seconds of arithmetic follow: radio off. 0 = not now, something else uses sk_x or the panel */
uint8_t tk_quiet(void);
void tk_hurry(void);                    /* ... done: check in now */
void tk_show_code(void);                /* tk_code on the panel */
void tk_log(const char *text);

#endif /* TAGKEY_H */

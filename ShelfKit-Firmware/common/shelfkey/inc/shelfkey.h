/**
 * @file shelfkey.h
 * @brief The arithmetic of a tag's key: AES-128, CMAC, a hash and X25519
 *
 * Portable C, for the 8051 tags (SDCC) and the ARM ones. What it is used for, and the exact
 * messages, are in shelfmsg.h (SM_OP_SEAL, SM_OP_BIND) and Documentation/wireless-security.md.
 * The server's copy is ShelfKit-Server/shelfkit/tagcrypto.py; tests/tagkey_test.py runs both,
 * this one in SDCC's 8051 simulator, against the published test vectors.
 *
 * An 8051 tag has no internal RAM to spare, so arguments travel in the sk_* variables below
 * instead of on the stack, and nothing here may be called from an interrupt.
 */

#ifndef SHELFKEY_H
#define SHELFKEY_H

#include <libmftypes.h>

#if defined(SDCC) || defined(__SDCC)
#define SK_X    __xdata
#define SK_C    __code
#else
#define SK_X
#define SK_C    const
#endif

/* AES-128, encryption only: st = AES(rk, st). Both are used up. */
extern uint8_t SK_X sk_rk[16];
extern uint8_t SK_X sk_st[16];
void sk_aes(void);

/* CMAC (RFC 4493), a piece at a time. sk_key is the tag's key. */
struct sk_mac {
    uint8_t x[16];
    uint8_t buf[16];
    uint8_t n;
};
extern uint8_t SK_X sk_key[16];
extern struct sk_mac SK_X * SK_X sk_m;      /* the MAC the next calls work on */
extern const uint8_t SK_X * SK_X sk_p;      /* the data ... */
extern uint8_t SK_X sk_n;                   /* ... and its length */
void sk_mac_start(uint8_t domain);          /* the first byte of what is signed: SK_D_* */
void sk_mac_add(void);                      /* sk_n bytes at sk_p */
void sk_mac_byte(uint8_t b);
void sk_mac_end(void);                      /* the result is in sk_st */

#define SK_D_SEAL   1       /* a sealed command */
#define SK_D_IMAGE  2       /* a whole picture */
#define SK_D_FW     3       /* a whole firmware image */
#define SK_D_INFO   4       /* the tag proves that it has the key */

/* A hash made of AES-128 (Matyas-Meyer-Oseas, padded with 80 00.. and the length in bits) */
extern uint8_t SK_X sk_h[16];
void sk_hash_start(uint8_t domain);
void sk_hash_add(void);                     /* sk_n bytes at sk_p */
void sk_hash_end(void);                     /* the result is in sk_h */

#define SK_H_COMMIT 0x11
#define SK_H_KEY    0x12
#define SK_H_CODE   0x13
#define SK_H_POOL   0x14

/* X25519 (RFC 7748): sk_x->out = scalar * point. Takes seconds on an 8051.
 * On the 8051 this struct must start at an address that is a multiple of 256; it shares Bank 1
 * with the picture decoder (Europa's scratch.h), as only one of the two is ever at work. */
#define SK_FE   32
struct sk_x25519 {
    uint8_t b[SK_FE];           /* page + 0: what sk_x_mul() multiplies, */
    uint8_t scalar[SK_FE];
    uint8_t point[SK_FE];
    uint8_t out[SK_FE];
    uint8_t spare[128];
    uint8_t r[2 * SK_FE];       /* next page + 0: and the product */
    uint8_t f[9][SK_FE];
};
#if defined(SDCC) || defined(__SDCC)
extern struct sk_x25519 __xdata __at(0x1000) sk_x;
#else
extern struct sk_x25519 sk_x;
#endif
void sk_x25519(void);

#endif /* SHELFKEY_H */

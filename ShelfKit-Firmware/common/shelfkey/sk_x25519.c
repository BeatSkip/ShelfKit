/**
 * @file sk_x25519.c
 * @brief X25519 (RFC 7748) for small tags, see shelfkey.h
 *
 * Numbers are 32 bytes, lowest first, kept below 2^256 and only brought below p = 2^255 - 19
 * at the very end: 2^256 = 38 (mod p), so what overflows is multiplied by 38 and added again.
 * The ladder is a table of steps that work on nine such numbers, which costs an 8051 far less
 * internal RAM and code than calls with arguments. The order of the steps and the memory
 * they touch do not depend on the secret.
 */

#include "shelfkey.h"

#if defined(SDCC) || defined(__SDCC)
struct sk_x25519 __xdata __at(0x1000) sk_x;
#else
struct sk_x25519 sk_x;
#endif

#define F   sk_x.f
#define R   sk_x.r

enum { X1, X2, Z2, X3, Z3, NA, NB, NC, ND };        /* the numbers in F */
enum { ADD, SUB, MUL, M24 };                        /* M24: times 121665 */

static const uint8_t SK_C ladder[][4] = {
    { ADD, NA, X2, Z2 }, { SUB, NB, X2, Z2 }, { ADD, NC, X3, Z3 }, { SUB, ND, X3, Z3 },
    { MUL, ND, ND, NA }, { MUL, NC, NC, NB }, { MUL, NA, NA, NA }, { MUL, NB, NB, NB },
    { ADD, X3, ND, NC }, { MUL, X3, X3, X3 }, { SUB, Z3, ND, NC }, { MUL, Z3, Z3, Z3 },
    { MUL, Z3, Z3, X1 }, { MUL, X2, NA, NB }, { SUB, NB, NA, NB }, { M24, Z2, NB, NB },
    { ADD, Z2, Z2, NA }, { MUL, Z2, Z2, NB },
};

static uint8_t SK_X * SK_X pd;
static const uint8_t SK_X * SK_X pa;
static const uint8_t SK_X * SK_X pb;
static uint8_t SK_X op;
static uint8_t SK_X row;
static uint16_t SK_X acc;

/* R += pa[row] * sk_x.b, shifted `row` bytes: the inner loop of everything */
#if defined(__SDCC_mcs51) || defined(SDCC_mcs51) || defined(__SDCC)
static uint8_t SK_X m_a;

static void mul_row(void)
{
    m_a = pa[row];
    /* r7 = the multiplier, r6 = low address in R, r5 = low address in b, r4 = carry, r2 = left.
     * b and R start on neighbouring pages, so going from one to the other is inc dph. */
    __asm
        push    ar2
        push    ar3
        push    ar4
        push    ar5
        push    ar6
        push    ar7
        mov     dptr,#_m_a
        movx    a,@dptr
        mov     r7,a
        mov     dptr,#_row
        movx    a,@dptr
        mov     r6,a
        mov     r5,#0
        mov     r4,#0
        mov     r2,#32
    00001$:
        mov     dpl,r5
        mov     dph,#(_sk_x >> 8)
        movx    a,@dptr
        mov     b,r7
        mul     ab
        add     a,r4
        mov     r3,a
        clr     a
        addc    a,b
        mov     r4,a
        mov     dpl,r6
        inc     dph
        movx    a,@dptr
        add     a,r3
        movx    @dptr,a
        clr     a
        addc    a,r4
        mov     r4,a
        inc     r5
        inc     r6
        djnz    r2,00001$
        mov     dpl,r6
        mov     a,r4
        movx    @dptr,a
        pop     ar7
        pop     ar6
        pop     ar5
        pop     ar4
        pop     ar3
        pop     ar2
    __endasm;
}
#else
static void mul_row(void)
{
    uint8_t j;

    acc = 0;
    for (j = 0; j < SK_FE; j++) {
        acc = (uint16_t)(acc + (uint16_t)(pa[row] * sk_x.b[j]) + R[row + j]);
        R[row + j] = (uint8_t)acc;
        acc >>= 8;
    }
    R[row + SK_FE] = (uint8_t)acc;
}
#endif

/* pd = R mod 2^256 - 38 */
static void reduce(void)
{
    uint8_t i;

    acc = 0;
    for (i = 0; i < SK_FE; i++) {
        acc += (uint16_t)(R[SK_FE + i] * (uint8_t)38);
        acc += R[i];
        pd[i] = (uint8_t)acc;
        acc >>= 8;
    }
    for (row = 0; row < 2; row++) {             /* the carry, at most 38, and once more */
        acc = (uint16_t)((uint8_t)acc * (uint8_t)38);
        for (i = 0; i < SK_FE; i++) {
            acc += pd[i];
            pd[i] = (uint8_t)acc;
            acc >>= 8;
        }
    }
}

static void mul(void)
{
    uint8_t i;

    for (i = 0; i < SK_FE; i++)
        sk_x.b[i] = pb[i];
    for (i = 0; i < 2 * SK_FE; i++)
        R[i] = 0;
    for (row = 0; row < SK_FE; row++)
        mul_row();
    reduce();
}

static void add(void)
{
    uint8_t i;

    for (i = 0; i < 2 * SK_FE; i++)
        R[i] = 0;
    acc = 0;
    for (i = 0; i < SK_FE; i++) {
        acc += pa[i];
        acc += pb[i];
        R[i] = (uint8_t)acc;
        acc >>= 8;
    }
    R[SK_FE] = (uint8_t)acc;
    reduce();
}

/* a + (2^256 - 1 - b) + 1 = a - b + 2^256, and 2^256 is 38: so take 38 off first */
static void sub(void)
{
    uint8_t i;

    for (i = 0; i < 2 * SK_FE; i++)
        R[i] = 0;
    acc = 0;
    for (i = 0; i < SK_FE; i++) {               /* a + 4p - b, and 4p = 2^257 - 76 */
        acc += pa[i];
        acc += (uint8_t)~pb[i];
        acc += (i == 0) ? 0xB5u : 0xFFu;        /* 2^256 - 75; with ~b + 1 that is 2^257 - 76 */
        R[i] = (uint8_t)acc;
        acc >>= 8;
    }
    R[SK_FE] = (uint8_t)acc;
    reduce();
}

static void mul24(void)
{
    static uint8_t SK_X k24[3];
    uint8_t i;

    k24[0] = 0x41;                              /* 121665 */
    k24[1] = 0xDB;
    k24[2] = 0x01;
    for (i = 0; i < SK_FE; i++)
        sk_x.b[i] = pa[i];
    for (i = 0; i < 2 * SK_FE; i++)
        R[i] = 0;
    pa = k24;
    for (row = 0; row < 3; row++)
        mul_row();
    reduce();
}

static void step(void)
{
    if (op == ADD)
        add();
    else if (op == SUB)
        sub();
    else if (op == MUL)
        mul();
    else
        mul24();
}

/* swap (X2, Z2) and (X3, Z3) when mask is FF; touches the same bytes when it is 0 */
static void swap(uint8_t mask)
{
    uint8_t i, v;

    for (i = 0; i < SK_FE; i++) {
        v = (uint8_t)((F[X2][i] ^ F[X3][i]) & mask);
        F[X2][i] ^= v;
        F[X3][i] ^= v;
        v = (uint8_t)((F[Z2][i] ^ F[Z3][i]) & mask);
        F[Z2][i] ^= v;
        F[Z3][i] ^= v;
    }
}

static uint8_t SK_X bit_no;
static uint8_t SK_X last;
static uint8_t SK_X now;
static uint8_t SK_X k;

void sk_x25519(void)
{
    uint8_t i;

    sk_x.scalar[0] &= 248;
    sk_x.scalar[31] = (uint8_t)((sk_x.scalar[31] & 127) | 64);
    for (i = 0; i < SK_FE; i++) {
        F[X1][i] = F[X3][i] = sk_x.point[i];
        F[X2][i] = F[Z2][i] = F[Z3][i] = 0;
    }
    F[X1][31] &= 127;
    F[X3][31] &= 127;
    F[X2][0] = F[Z3][0] = 1;

    last = 0;
    for (bit_no = 255; bit_no--; ) {            /* 254 .. 0 */
        now = (uint8_t)((sk_x.scalar[bit_no >> 3] >> (bit_no & 7)) & 1);
        swap((uint8_t)(0 - (now ^ last)));
        last = now;
        for (k = 0; k < sizeof(ladder) / sizeof(ladder[0]); k++) {
            op = ladder[k][0];
            pd = F[ladder[k][1]];
            pa = F[ladder[k][2]];
            pb = F[ladder[k][3]];
            step();
        }
    }
    swap((uint8_t)(0 - last));

    /* NA = Z2 ^ (p - 2): every bit of 2^255 - 21 is one, but for bits 2 and 4 */
    for (i = 0; i < SK_FE; i++)
        F[NA][i] = 0;
    F[NA][0] = 1;
    for (bit_no = 255; bit_no--; ) {
        pd = F[NA];
        pa = F[NA];
        pb = F[NA];
        mul();
        if (bit_no != 2 && bit_no != 4) {
            pb = F[Z2];
            mul();
        }
    }
    pd = F[NA];
    pa = F[NA];
    pb = F[X2];
    mul();

    /* below p: twice, add 19 and see whether bit 255 falls out */
    for (k = 0; k < 2; k++) {
        acc = 19;
        for (i = 0; i < SK_FE; i++) {
            acc += F[NA][i];
            F[NB][i] = (uint8_t)acc;
            acc >>= 8;
        }
        now = (uint8_t)((uint8_t)acc | (F[NB][31] >> 7));    /* NA >= p */
        F[NB][31] &= 127;
        now = (uint8_t)(0 - (now & 1));
        for (i = 0; i < SK_FE; i++)
            F[NA][i] = (uint8_t)((F[NA][i] & (uint8_t)~now) | (F[NB][i] & now));
    }
    for (i = 0; i < SK_FE; i++) {
        sk_x.out[i] = F[NA][i];
        sk_x.scalar[i] = 0;                     /* the secret has done its work */
    }
}

/**
 * @file eco_rx.c
 * @brief ECO decoder (Kim, Kim & Cho, IEEE Access 2021), streaming into the panel
 *
 * Mirrors decode() in ShelfKit-Server/shelfkit/eco.py line for line - change both
 * together. Buffers live in Bank 1 transient XRAM (scratch.eco); hot loop state
 * stays in registers/overlay locals for compact, fast 8051 code.
 */

#include "eco_rx.h"
#include "epd.h"

#define ECO_W           ((uint16_t)EPD_W)   /* 152 x 296, or 104 x 212 on Callisto */
#define ECO_H           ((uint16_t)EPD_H)
#define ECO_BITS        ((uint16_t)((uint32_t)EPD_W * EPD_H))
#define ECO_RING        ECO_RING_LEN    /* = RING in eco.py */
#define ECO_BAND_BYTES  ECO_BAND_BYTES_LEN
#define ECO_BAND_BITS   (ECO_BAND_BYTES * 8u)
#define ECO_OUT_CHUNK   190u            /* epd_stream_write() takes up to 255 */

#define T_A     0
#define T_B     1
#define T_C     2
#define CTX_0   0                       /* previous symbol was 0 */
#define CTX_R   1                       /* previous was a run (R) */
#define CTX_X   2                       /* previous was 1 or 2, or the start */

#define band      (scratch.eco.band)
#define ring_pos  (scratch.eco.ring_pos)
#define ring_pend (scratch.eco.ring_pend)
#define ring_len  (scratch.eco.ring_len)
#define ring_ctx  (scratch.eco.ring_ctx)

uint16_t __xdata eco_len;

/* Stream decoder state shared across helper calls (21 B in Bank 0 XRAM) */
static uint16_t __xdata bit_pos, e_bits;
static uint8_t  __xdata e_err, e_alpha, e_most;
static uint16_t __xdata e_count, e_items, e_ccpos;
static uint8_t  __xdata s_ctx;
static uint16_t __xdata s_pend;

static uint8_t get_bit(void)
{
    uint16_t p = bit_pos;
    uint8_t b;

    if (p >= e_bits) {
        e_err = 1;
        return 0;
    }
    b = eco_buf[p >> 3] & (uint8_t)(0x80u >> (p & 7u));
    bit_pos = p + 1u;
    return b ? 1 : 0;
}

static uint8_t get_bits(uint8_t n)
{
    uint8_t out = 0;

    while (n--) {
        out <<= 1;
        out |= get_bit();
    }
    return out;
}

/* α-VarInt (Fig. 7): chunks of [last flag][α data bits], digits 1..2^α, MSB first */
static uint16_t get_varint(void)
{
    uint16_t v = 0;
    uint8_t alpha = e_alpha;
    uint16_t lim = (uint16_t)((0xFFFFu - 16u) >> alpha);
    uint8_t last;

    do {
        last = get_bit();
        if (v > lim) {
            e_err = 1;
            return 1;
        }
        v = (uint16_t)(v << alpha) + get_bits(alpha) + 1u;
    } while (!last && !e_err);
    return v;
}

/* Table 2 per-item type code */
static uint8_t get_type(void)
{
    uint8_t most = e_most;
    uint8_t k;

    if (!get_bit())
        return most;
    k = get_bit();
    if (most == T_A)
        return k ? T_C : T_B;
    if (most == T_B)
        return k ? T_C : T_A;
    return k ? T_B : T_A;
}

/* One chain-code symbol, Table 8 (runs of zeros longer than α+3 come as R) */
static uint8_t get_sym(void)
{
    uint8_t s;

    if (s_pend) {
        s_pend--;
        return 0;
    }
    if (s_ctx == CTX_R) {
        s = (uint8_t)(1u + get_bit());
    } else if (s_ctx == CTX_0) {
        s = get_bit();
        if (s)
            s = (uint8_t)(1u + get_bit());
    } else if (!get_bit()) {
        s = 0;
    } else if (!get_bit()) {
        s_pend = get_varint() + e_alpha + 2u;
        s_ctx = CTX_R;
        return 0;
    } else {
        s = (uint8_t)(1u + get_bit());
    }
    s_ctx = s ? CTX_X : CTX_0;
    return s;
}

static void set_px(uint16_t cpx, uint16_t b_start)
{
    uint16_t k;

    if (cpx < b_start)
        return;
    k = cpx - b_start;
    band[k >> 3] |= (uint8_t)(0x80u >> (k & 7u));
}

static void decode_band(uint16_t b_start, uint16_t b_end)
{
    uint16_t t_pos = e_items;
    uint16_t c_pos = e_ccpos;
    uint16_t c_pend = 0;
    uint8_t  c_ctx = CTX_X;
    uint16_t idx = 0xFFFFu;
    uint16_t n_item, i;

    for (i = 0; i < ECO_BAND_BYTES; i++)
        band[i] = 0;

    for (n_item = 0; n_item < e_count && !e_err; n_item++) {
        uint8_t e_t, slot;
        uint16_t cpx, len;

        bit_pos = t_pos;
        e_t = get_type();
        idx += get_varint();
        if (idx >= b_end)
            return;                     /* starts are in raster order: done */
        slot = (uint8_t)(n_item & (ECO_RING - 1u));
        cpx = idx;
        set_px(cpx, b_start);
        if (e_t == T_A) {
            t_pos = bit_pos;
            ring_len[slot] = 0;
            continue;
        }
        if (e_t == T_B) {
            uint8_t from = (uint8_t)((n_item - get_varint()) & (ECO_RING - 1u));
            t_pos = bit_pos;
            ring_pos[slot]  = bit_pos = ring_pos[from];
            ring_ctx[slot]  = s_ctx   = ring_ctx[from];
            ring_pend[slot] = s_pend  = ring_pend[from];
            ring_len[slot]  = len     = ring_len[from];
        } else {
            len = get_varint();
            t_pos = bit_pos;
            ring_pos[slot]  = bit_pos = c_pos;
            ring_ctx[slot]  = s_ctx   = c_ctx;
            ring_pend[slot] = s_pend  = c_pend;
            ring_len[slot]  = len;
        }
        for (i = 0; i < len; i++) {
            uint8_t s = get_sym();
            cpx += ECO_W;
            if (s == 1)
                cpx--;
            else if (s == 2)
                cpx++;
            if (cpx >= b_end) {
                if (e_t == T_C)         /* the shared stream must stay in step */
                    for (i++; i < len; i++)
                        (void)get_sym();
                break;
            }
            set_px(cpx, b_start);
        }
        if (e_t == T_C) {
            c_pos  = bit_pos;
            c_ctx  = s_ctx;
            c_pend = s_pend;
        }
    }
}

uint8_t eco_decode(void)
{
    uint16_t n_item, b_start;
    uint8_t p = 0;                      /* reverse binary MTF state */

    e_bits = eco_len << 3;
    e_err = 0;
    bit_pos = 0;
    e_alpha = (uint8_t)(get_bits(2) + 1u);
    if (get_varint() != ECO_W || get_varint() != ECO_H)
        return 0;
    if (!get_bit())
        e_most = T_A;
    else
        e_most = get_bit() ? T_C : T_B;
    if (get_varint() != 1)              /* palette size: one colour per file */
        return 0;
    e_count = get_varint() - 1u;
    e_items = bit_pos;
    for (n_item = 0; n_item < e_count && !e_err; n_item++) {
        uint8_t t = get_type();
        (void)get_varint();
        if (t != T_A)
            (void)get_varint();
    }
    e_ccpos = bit_pos;
    if (e_err)
        return 0;

    for (b_start = 0; b_start < ECO_BITS; b_start += ECO_BAND_BITS) {
        uint16_t b_end = b_start + ECO_BAND_BITS;
        uint16_t len, i;

        if (b_end > ECO_BITS)
            b_end = ECO_BITS;
        decode_band(b_start, b_end);
        if (e_err)
            return 0;
        len = (b_end - b_start) >> 3;
        for (i = 0; i < len; i++) {
            uint8_t in = band[i];
            uint8_t out = 0;
            uint8_t k;
            for (k = 0; k < 8; k++) {
                if (in & 0x80u)
                    p ^= 1;
                out = (uint8_t)((out << 1) | (p ^ 1u));   /* 0 = ink */
                in <<= 1;
            }
            band[i] = out;
        }
        for (i = 0; i < len; i += ECO_OUT_CHUNK) {
            uint16_t rem = len - i;
            epd_stream_write(band + i, (uint8_t)(rem > ECO_OUT_CHUNK ? ECO_OUT_CHUNK : rem));
        }
    }
    return 1;
}

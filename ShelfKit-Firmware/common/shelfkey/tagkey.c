/**
 * @file tagkey.c
 * @brief A tag's key, see tagkey.h
 */

#include "tagkey.h"
#include "shelflink.h"
#include "shelfmsg.h"

const uint8_t SK_X * SK_X tk_m;
uint8_t SK_X tk_len;
uint8_t SK_X tk_state;
uint8_t SK_X tk_code[4];
uint8_t SK_X tk_slot[TK_SLOT_BYTES];
uint8_t SK_X tk_noise_buf[32];
uint32_t SK_X tk_fw_len;

/* What SM_DUMP_KEY reads: version, state, nonce, proof, zeros, public key, the server's nonce */
#define I_STATE     1
#define I_NONCE     2
#define I_PROOF     10
#define I_PKT       26
#define I_NS        58
static uint8_t SK_X info[SM_KEY_INFO_ALL];

static uint8_t SK_X nonce_ok;
static uint16_t SK_X last_ctr;
static uint8_t SK_X sealed;             /* the command being handled came sealed */
static struct sk_mac SK_X mac;
static struct sk_mac SK_X img;

static uint8_t SK_X pool[16];
static uint8_t SK_X secret[SK_FE];      /* between START and the third PART */
static uint8_t SK_X commit[16];
static uint8_t SK_X pks[SK_FE];
static uint8_t SK_X parts;
static uint8_t SK_X show;
static uint8_t SK_X work;               /* W_*: what tk_step() has to do */
static uint8_t SK_X waited;             /* check-ins since the last step of a binding */
#define W_NONE      0
#define W_PAIR      1
#define W_AGREE     2

static uint8_t SK_X tx_buf[SM_DUMP_HDR + SM_DUMP_CHUNK];
static uint8_t SK_X tx_off;
static uint8_t SK_X tx_left;
static uint8_t SK_X tx_state;           /* 0 = nothing, 1 = to send, 2 = in flight */
static uint8_t SK_X tx_fail;

/* The helpers' arguments: an 8051 has no stack to spare for them */
static uint8_t SK_X * SK_X to;
static const uint8_t SK_X * SK_X from;
static uint8_t SK_X count;

static void copy(void)
{
    uint8_t i;

    for (i = 0; i < count; i++)
        to[i] = from[i];
}

static void hash_add(void)
{
    sk_p = from;
    sk_n = count;
    sk_hash_add();
}

static void mac_add(void)
{
    sk_p = from;
    sk_n = count;
    sk_mac_add();
}

/* 1 when the 8 bytes at `from` are the MAC just made: all of them are looked at, always */
static uint8_t mac_same(void)
{
    uint8_t i, bad = 0;

    for (i = 0; i < SM_SEAL_MAC; i++)
        bad |= (uint8_t)(sk_st[i] ^ from[i]);
    return bad == 0;
}

/* ── random numbers ───────────────────────────────────────────────────── */

/* 16 bytes in sk_h: fresh noise and everything drawn before, through the hash. What comes out
 * tells nothing about the pool that is kept. 0 = the noise source is dead. */
static uint8_t draw(uint8_t best)
{
    uint8_t i, same = 1;

    if (!tk_noise(best))
        return 0;
    for (i = 1; i < 32; i++)
        if (tk_noise_buf[i] != tk_noise_buf[0])
            same = 0;
    if (same)
        return 0;
    sk_hash_start(SK_H_POOL);
    from = pool;
    count = 16;
    hash_add();
    from = tk_noise_buf;
    count = 32;
    hash_add();
    sk_hash_end();
    to = pool;
    from = sk_h;
    count = 16;
    copy();
    sk_hash_start(SK_H_POOL + 1);
    from = pool;
    hash_add();
    sk_hash_end();
    return 1;
}

/* ── the stored key ───────────────────────────────────────────────────── */
/* "SKKY", version, 0, key[16], public key[32], server's nonce[16], check[4] */
#define S_KEY       6
#define S_PKT       22
#define S_NS        54
#define S_CHECK     70

static void slot_check(void)
{
    sk_hash_start(SK_H_POOL + 2);
    from = tk_slot;
    count = S_CHECK;
    hash_add();
    sk_hash_end();
}

/* 0 = not ours, 1 = good, 2 = ours but damaged */
static uint8_t slot_look(uint8_t which)
{
    uint8_t i;

    tk_slot_read(which);
    if (tk_slot[0] != 'S' || tk_slot[1] != 'K' || tk_slot[2] != 'K' || tk_slot[3] != 'Y')
        return 0;
    slot_check();
    for (i = 0; i < 4; i++)
        if (tk_slot[S_CHECK + i] != sk_h[i])
            return 2;
    return tk_slot[4] == 1 ? 1 : 2;
}

static uint8_t slot_store(void)
{
    static uint8_t SK_X w, good;

    good = 0;
    for (w = 0; w < 2; w++) {
        tk_slot[0] = 'S';
        tk_slot[1] = 'K';
        tk_slot[2] = 'K';
        tk_slot[3] = 'Y';
        tk_slot[4] = 1;
        tk_slot[5] = 0;
        to = tk_slot + S_KEY;
        from = sk_key;
        count = 16;
        copy();
        to = tk_slot + S_PKT;
        from = info + I_PKT;
        count = 48;                     /* the public key and the server's nonce */
        copy();
        slot_check();
        to = tk_slot + S_CHECK;
        from = sk_h;
        count = 4;
        copy();
        if (tk_slot_write(w) && slot_look(w) == 1)
            good++;
    }
    return good;
}

static void clean(void)
{
    uint8_t i;

    for (i = 0; i < sizeof(info); i++)
        info[i] = 0;
    info[0] = 1;
    for (i = 0; i < 16; i++)
        sk_key[i] = 0;
    for (i = 0; i < SK_FE; i++)
        secret[i] = 0;
    parts = 0;
    waited = 0;
    work = W_NONE;
    nonce_ok = 0;
}

void tk_boot(void)
{
    static uint8_t SK_X w, seen, tries;
    uint8_t i;

    for (i = 0; i < 16; i++)
        pool[i] = 0;
    clean();
    tk_state = SM_KEY_ST_FREE;
    sealed = 0;
    tx_state = 0;
    if (!tk_flash_alive()) {
        tk_state = SM_KEY_ST_DEAD;
        tk_log("key: flash dead");
        return;
    }
    seen = 0;
    /* A tag must not come up open because of one bad read */
    for (tries = 0; tries < 3; tries++)
        for (w = 0; w < 2; w++) {
            i = slot_look(w);
            if (i == 1) {
                to = sk_key;
                from = tk_slot + S_KEY;
                count = 16;
                copy();
                to = info + I_PKT;
                from = tk_slot + S_PKT;
                count = 48;
                copy();
                tk_state = SM_KEY_ST_LOCKED;
                tk_log("key: locked");
                return;
            }
            if (i == 2)
                seen = 1;
        }
    if (seen) {
        tk_state = SM_KEY_ST_DAMAGED;
        tk_log("key: damaged");
    } else {
        tk_log("key: none");
    }
}

void tk_forget(void)
{
    (void)tk_slot_erase(0);
    (void)tk_slot_erase(1);
    clean();
    tk_state = SM_KEY_ST_FREE;
}

uint8_t tk_locked(void)
{
    return tk_state == SM_KEY_ST_LOCKED || tk_state == SM_KEY_ST_DAMAGED
           || tk_state == SM_KEY_ST_DEAD;
}

uint8_t tk_pending(void)
{
    return tk_state == SM_KEY_ST_PUBLIC || tk_state == SM_KEY_ST_WAIT || work != W_NONE;
}

void tk_polled(void)
{
    if (tk_pending() && ++waited > 90) {
        clean();
        tk_state = SM_KEY_ST_FREE;
        tk_log("key: binding dropped");
    }
}

/* ── the key state, read by the server ────────────────────────────────── */

static void info_make(void)
{
    uint8_t i;

    info[I_STATE] = tk_state;
    nonce_ok = draw(0);
    for (i = 0; i < 8; i++) {
        info[I_NONCE + i] = nonce_ok ? sk_h[i] : 0;
        info[I_PROOF + i] = 0;
    }
    last_ctr = 0;
    if (nonce_ok && (tk_state == SM_KEY_ST_LOCKED || tk_state == SM_KEY_ST_WAIT)) {
        sk_m = &mac;
        sk_mac_start(SK_D_INFO);
        from = info + I_NONCE;
        count = 8;
        mac_add();
        sk_mac_byte(tk_state);
        sk_mac_end();
        to = info + I_PROOF;
        from = sk_st;
        count = 8;
        copy();
    }
}

static void info_send(void)
{
    if (sl_busy())
        return;
    count = tx_left > SM_DUMP_CHUNK ? SM_DUMP_CHUNK : tx_left;
    tx_buf[0] = SM_OP_FLASH_DATA;
    tx_buf[1] = tx_off;
    tx_buf[2] = 0;
    tx_buf[3] = SM_DUMP_KEY;
    tx_buf[4] = count;
    to = tx_buf + SM_DUMP_HDR;
    from = info + tx_off;
    copy();
    tx_state = 2;
    if (sl_send(SL_NODE_HUB, SL_T_DATA, tx_buf, (uint8_t)(SM_DUMP_HDR + count)) != SL_OK)
        tx_state = 1;
}

uint8_t tk_done(uint8_t result)
{
    if (tx_state != 2)
        return 0;
    if (result != SL_OK) {
        tx_state = (++tx_fail >= 3) ? 0 : 1;
        return 1;
    }
    tx_off += tx_buf[4];
    tx_left -= tx_buf[4];
    tx_fail = 0;
    tx_state = tx_left ? 1 : 0;
    return 1;
}

/* ── binding ──────────────────────────────────────────────────────────── */

static void bind_failed(void)
{
    clean();
    tk_state = SM_KEY_ST_ERROR;
    tk_log("key: binding failed");
}

static uint8_t point_is_zero(void)
{
    uint8_t i, v = 0;

    for (i = 0; i < SK_FE; i++)
        v |= sk_x.out[i];
    return v == 0;
}

static void make_pair(void)
{
    uint8_t i;

    for (i = 0; i < 2; i++) {
        if (!draw(1)) {
            bind_failed();
            return;
        }
        to = secret + (i ? 16 : 0);
        from = sk_h;
        count = 16;
        copy();
    }
    to = sk_x.scalar;
    from = secret;
    count = SK_FE;
    copy();
    for (i = 0; i < SK_FE; i++)
        sk_x.point[i] = 0;
    sk_x.point[0] = 9;
    sk_x25519();
    to = info + I_PKT;
    from = sk_x.out;
    count = SK_FE;
    copy();
    tk_state = SM_KEY_ST_PUBLIC;
    tk_log("key: public key ready");
}

/* PKs and Ns, the end of all three hashes */
static void hash_server(void)
{
    from = pks;
    count = SK_FE;
    hash_add();
    from = info + I_NS;
    count = 16;
    hash_add();
    sk_hash_end();
}

static void agree(void)
{
    uint8_t i, bad = 0;

    sk_hash_start(SK_H_COMMIT);
    hash_server();
    for (i = 0; i < 16; i++)
        bad |= (uint8_t)(sk_h[i] ^ commit[i]);
    if (bad) {                          /* not the server that sent START */
        bind_failed();
        return;
    }
    to = sk_x.scalar;
    from = secret;
    count = SK_FE;
    copy();
    to = sk_x.point;
    from = pks;
    copy();
    sk_x25519();
    if (point_is_zero()) {
        bind_failed();
        return;
    }
    sk_hash_start(SK_H_KEY);
    from = sk_x.out;
    count = SK_FE;
    hash_add();
    from = info + I_PKT;
    hash_add();
    hash_server();
    to = sk_key;
    from = sk_h;
    count = 16;
    copy();
    sk_hash_start(SK_H_CODE);
    from = info + I_PKT;
    count = SK_FE;
    hash_add();
    hash_server();
    for (i = 0; i < 4; i++)
        tk_code[i] = (uint8_t)(sk_h[i] % 10);
    for (i = 0; i < SK_FE; i++) {
        secret[i] = 0;
        sk_x.out[i] = 0;
    }
    nonce_ok = 0;
    tk_state = SM_KEY_ST_WAIT;
    tk_log("key: agreed");
}

static void bind(void)
{
    if (tk_locked())
        return;
    if (tk_len >= 2 && tk_m[1] == SM_BIND_CANCEL) {
        clean();
        tk_state = SM_KEY_ST_FREE;
        return;
    }
    if (tk_len != SM_BIND_LEN)
        return;
    from = tk_m + 3;
    count = 16;
    if (tk_m[1] == SM_BIND_START) {
        clean();                        /* uses neither from nor count */
        tk_state = SM_KEY_ST_FREE;
        show = tk_m[2] & SM_BIND_SHOW;
        to = commit;
        copy();
        work = W_PAIR;
    } else if (tk_m[1] == SM_BIND_PART && tk_state == SM_KEY_ST_PUBLIC && tk_m[2] < 3) {
        to = tk_m[2] == 2 ? info + I_NS : tk_m[2] ? pks + 16 : pks;
        copy();
        parts |= (uint8_t)(1 << tk_m[2]);
        waited = 0;
        if (parts == 7) {
            parts = 0;
            work = W_AGREE;
        }
    }
}

uint8_t tk_busy(void)
{
    return work != W_NONE || tx_state != 0;
}

void tk_step(void)
{
    if (tx_state) {
        if (tx_state == 1)
            info_send();
        return;
    }
    if (work == W_NONE || sl_busy())
        return;
    if (!tk_quiet())
        return;
    if (work == W_PAIR)
        make_pair();
    else
        agree();
    work = W_NONE;
    waited = 0;
    if (tk_state == SM_KEY_ST_WAIT && show)
        tk_show_code();
    tk_hurry();
}

/* ── sealed commands ──────────────────────────────────────────────────── */

static uint8_t open_seal(void)
{
    static uint16_t SK_X ctr;

    if (tk_len <= SM_SEAL_EXTRA || !nonce_ok
        || (tk_state != SM_KEY_ST_LOCKED && tk_state != SM_KEY_ST_WAIT))
        return 0;
    ctr = (uint16_t)tk_m[1] | ((uint16_t)tk_m[2] << 8);
    if (ctr <= last_ctr)
        return 0;                       /* a repeat */
    sk_m = &mac;
    sk_mac_start(SK_D_SEAL);
    from = info + I_NONCE;
    count = 8;
    mac_add();
    sk_mac_byte(tk_m[1]);
    sk_mac_byte(tk_m[2]);
    sk_mac_byte((uint8_t)(tk_len - SM_SEAL_EXTRA));
    from = tk_m + SM_SEAL_HDR;
    count = (uint8_t)(tk_len - SM_SEAL_EXTRA);
    mac_add();
    sk_mac_end();
    from = tk_m + (uint8_t)(tk_len - SM_SEAL_MAC);
    if (!mac_same()) {
        tk_log("key: bad seal");
        return 0;
    }
    last_ctr = ctr;
    tk_m += SM_SEAL_HDR;
    tk_len = (uint8_t)(tk_len - SM_SEAL_EXTRA);
    return 1;
}

uint8_t tk_rx(void)
{
    sealed = 0;
    if (tk_len == 0)
        return TK_DROP;

    if (tk_m[0] == SM_OP_FLASH_DUMP && tk_len >= 6 && (tk_m[3] & SM_DUMP_KEY)
        && !(tk_m[3] & SM_DUMP_NFC)) {
        if (tx_state || work != W_NONE)
            return TK_DROP;
        info_make();
        tx_off = 0;
        tx_left = tk_m[4] > SM_KEY_INFO ? SM_KEY_INFO_ALL : SM_KEY_INFO;
        tx_fail = 0;
        tx_state = 1;
        return TK_DROP;
    }
    if (tk_m[0] == SM_OP_BIND) {
        bind();
        return TK_DROP;
    }
    if (tk_m[0] == SM_OP_SEAL) {
        if (!open_seal())
            return TK_DROP;
        if (tk_m[0] == SM_OP_BIND) {
            if (tk_len < 2)
                return TK_DROP;
            if (tk_m[1] == SM_BIND_COMMIT && tk_state == SM_KEY_ST_WAIT) {
                if (slot_store()) {
                    tk_state = SM_KEY_ST_LOCKED;
                    tk_log("key: locked");
                } else {
                    tk_forget();
                    tk_state = SM_KEY_ST_ERROR;
                    tk_log("key: not stored");
                }
            } else if (tk_m[1] == SM_BIND_FREE && tk_state == SM_KEY_ST_LOCKED) {
                tk_forget();
                tk_log("key: erased");
            }
            return TK_DROP;
        }
        if (tk_state != SM_KEY_ST_LOCKED || tk_m[0] == SM_OP_SEAL)
            return TK_DROP;
        sealed = 1;
        return TK_RUN;
    }
    if (tk_state == SM_KEY_ST_DEAD && SM_NEEDS_SEAL(tk_m[0]))
        tk_boot();                      /* does the flash answer by now? */
    if (tk_locked() && SM_NEEDS_SEAL(tk_m[0])
        && !(tk_state == SM_KEY_ST_DEAD && tk_m[0] == SM_OP_IMG_END)) {
        tk_log("key: refused, not sealed");
        return TK_DROP;
    }
    return TK_RUN;
}

/* ── what an END finishes ─────────────────────────────────────────────── */

void tk_img_start(void)
{
    sk_m = &img;
    sk_mac_start(SK_D_IMAGE);
}

void tk_img_add(void)
{
    if (!tk_locked())
        return;
    sk_m = &img;
    sk_mac_byte(tk_len);
    from = tk_m;
    count = tk_len;
    mac_add();
}

static uint8_t end_ok(void)
{
    sk_mac_end();
    from = tk_m + 1;
    if (sealed && tk_len == 1 + SM_SEAL_MAC && mac_same())
        return 1;
    tk_log("key: content refused");
    return 0;
}

uint8_t tk_img_ok(void)
{
    /* without a flash chip the key can't be read, and nothing that lasts can be changed:
     * such a tag still shows pictures */
    if (!tk_locked() || tk_state == SM_KEY_ST_DEAD)
        return 1;
    sk_m = &img;
    return end_ok();
}

void tk_fw_start(void)
{
    uint8_t i;

    sk_m = &mac;
    sk_mac_start(SK_D_FW);
    for (i = 0; i < 4; i++) {
        sk_mac_byte((uint8_t)tk_fw_len);
        tk_fw_len >>= 8;
    }
}

uint8_t tk_fw_ok(void)
{
    sk_m = &mac;
    return end_ok();
}

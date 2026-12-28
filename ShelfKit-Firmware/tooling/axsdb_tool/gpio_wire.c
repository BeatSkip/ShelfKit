/* The AX8052 debug wire on Linux GPIO lines, for axsdb_tool/gpio_transport.py (loaded with ctypes).
 *
 * It only moves bits: frames out, replies in, and the control pins. What the bits mean (unlock,
 * memory, flash) is client.py's job.
 *
 * It uses the kernel's GPIO character device (linux/gpio.h, uAPI v2, Linux 5.10+), so it is the
 * same code on every Raspberry Pi, Pi 5 included, and touches no chip register.
 *
 * Edges, as telescopes/axsdb/src/axsdb.pio has them: DBG_DATA changes with the rising edge of
 * DBG_CLK, the target's bits are read after the falling edge, and DBG_DATA changes direction only
 * while DBG_CLK is low. Nothing depends on steady timing: Linux may stop us between any two edges.
 *
 * Build: python ShelfKit-Firmware/tooling/axsdb.py build-gpio
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/gpio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

#ifndef AXW_SOURCE_ID
#define AXW_SOURCE_ID 0 /* set by the build: the CRC-32 of this file */
#endif
#define NO_PIN 255u
#define AUTO 0xFF          /* one reply byte, and a second one if it follows */
#define TAIL_CLOCKS 32     /* how long to look for that second one */

/* errors: negative is -errno from the kernel */
#define E_TIMEOUT 1        /* no start bit */
#define E_STOP 2           /* a zero stop bit */
#define E_ARG 3

/* pin mask, the same bits as protocol.py's PIN_* */
#define M_DBG_EN 0x01
#define M_RST_N 0x02
#define M_PULL 0x04
#define M_PB3 0x08

enum { PIN_CLK, PIN_DATA, PIN_EN, PIN_RESET, PIN_PULL, PIN_PB3 };   /* order of `gpios` */
enum { L_CLK = 1, L_DATA = 2 };                                      /* lines of the wire request */

#define F_IN_NONE (GPIO_V2_LINE_FLAG_INPUT | GPIO_V2_LINE_FLAG_BIAS_DISABLED)
#define F_IN_UP (GPIO_V2_LINE_FLAG_INPUT | GPIO_V2_LINE_FLAG_BIAS_PULL_UP)
#define F_IN_DOWN (GPIO_V2_LINE_FLAG_INPUT | GPIO_V2_LINE_FLAG_BIAS_PULL_DOWN)
#define F_OUT (GPIO_V2_LINE_FLAG_OUTPUT | GPIO_V2_LINE_FLAG_BIAS_DISABLED)

typedef int (*ioctl_fn)(int fd, unsigned long request, void *arg);

static int real_ioctl(int fd, unsigned long request, void *arg)
{
    int r;
    do {
        r = ioctl(fd, request, arg);
    } while (r < 0 && errno == EINTR);
    return r < 0 ? -errno : 0;
}

static ioctl_fn do_ioctl = real_ioctl;

/* For the tests: stand in for the kernel. NULL puts the real one back. */
void axw_set_ioctl(ioctl_fn fn) { do_ioctl = fn ? fn : real_ioctl; }

/* So a helper built from an older version of this file is not used. */
uint32_t axw_source_id(void) { return AXW_SOURCE_ID; }

struct axw {
    int chip_fd, wire_fd, ctl_fd;
    int ctl_line[4];          /* index in the control request of EN, RESET, PULL, PB3; -1 = not wired */
    int ctl_count;
    int clk_out, data_out, data;
    uint32_t half_ns;         /* 0 = as fast as the kernel goes */
};

static void pause_half(const struct axw *h)
{
    struct timespec start, now;
    if (!h->half_ns)
        return;
    clock_gettime(CLOCK_MONOTONIC, &start);
    do {
        clock_gettime(CLOCK_MONOTONIC, &now);
    } while ((uint64_t)(now.tv_sec - start.tv_sec) * 1000000000ull + (uint64_t)now.tv_nsec -
             (uint64_t)start.tv_nsec < h->half_ns);
}

/* A line configuration: flags[i] for line i, and the level of the lines that are outputs. */
static void fill_config(struct gpio_v2_line_config *config, const uint64_t *flags, int count,
                        uint64_t levels)
{
    uint64_t outputs = 0;
    int i;

    memset(config, 0, sizeof(*config));
    config->flags = F_IN_NONE;
    for (i = 0; i < count; i++) {
        struct gpio_v2_line_config_attribute *a = &config->attrs[config->num_attrs++];
        a->attr.id = GPIO_V2_LINE_ATTR_ID_FLAGS;
        a->attr.flags = flags[i];
        a->mask = 1ull << i;
        if (flags[i] & GPIO_V2_LINE_FLAG_OUTPUT)
            outputs |= 1ull << i;
    }
    if (outputs) {
        struct gpio_v2_line_config_attribute *a = &config->attrs[config->num_attrs++];
        a->attr.id = GPIO_V2_LINE_ATTR_ID_OUTPUT_VALUES;
        a->attr.values = levels;
        a->mask = outputs;
    }
}

static int request_lines(struct axw *h, const uint32_t *offsets, int count,
                         const uint64_t *flags, uint64_t levels, int *fd)
{
    struct gpio_v2_line_request req;
    int i, err;

    memset(&req, 0, sizeof(req));
    for (i = 0; i < count; i++)
        req.offsets[i] = offsets[i];
    req.num_lines = (uint32_t)count;
    strncpy(req.consumer, "shelfkit axsdb", sizeof(req.consumer) - 1);
    fill_config(&req.config, flags, count, levels);
    err = do_ioctl(h->chip_fd, GPIO_V2_GET_LINE_IOCTL, &req);
    if (!err)
        *fd = req.fd;
    return err;
}

/* Direction of DBG_CLK and DBG_DATA. An output clock is always low here. */
static int wire_mode(struct axw *h, int clk_out, int data_out, int data)
{
    struct gpio_v2_line_config config;
    uint64_t flags[2];
    int err;

    flags[0] = clk_out ? F_OUT : F_IN_DOWN;
    flags[1] = data_out ? F_OUT : F_IN_NONE;
    fill_config(&config, flags, 2, data ? L_DATA : 0);
    err = do_ioctl(h->wire_fd, GPIO_V2_LINE_SET_CONFIG_IOCTL, &config);
    if (!err) {
        h->clk_out = clk_out;
        h->data_out = data_out;
        h->data = data;
    }
    return err;
}

/* Before an operation: clock driven low, data driven (high) or released. */
static int wire_prepare(struct axw *h, int drive_data)
{
    if (h->clk_out && h->data_out == drive_data && (!drive_data || h->data))
        return 0;
    return wire_mode(h, 1, drive_data, 1);
}

static int set_lines(struct axw *h, uint64_t mask, uint64_t bits)
{
    struct gpio_v2_line_values v;
    v.mask = mask;
    v.bits = bits;
    return do_ioctl(h->wire_fd, GPIO_V2_LINE_SET_VALUES_IOCTL, &v);
}

/* One clock. data >= 0: DBG_DATA takes that level with the rising edge (in one call, clock first). */
static int clock_pulse(struct axw *h, int data)
{
    uint64_t mask = L_CLK, bits = L_CLK;
    int err;

    if (data >= 0 && data != h->data) {
        mask |= L_DATA;
        bits |= data ? L_DATA : 0;
        h->data = data;
    }
    err = set_lines(h, mask, bits);
    if (err)
        return err;
    pause_half(h);
    err = set_lines(h, L_CLK, 0);
    pause_half(h);
    return err;
}

/* One clock, then the level the target put on DBG_DATA. */
static int clock_read(struct axw *h, int *bit)
{
    struct gpio_v2_line_values v;
    int err = clock_pulse(h, -1);

    if (err)
        return err;
    v.mask = L_DATA;
    v.bits = 0;
    err = do_ioctl(h->wire_fd, GPIO_V2_LINE_GET_VALUES_IOCTL, &v);
    *bit = (v.bits & L_DATA) != 0;
    return err;
}

/* Six idle ones, start 0, eight data bits LSB first, stop 1. */
static int send_frames(struct axw *h, const uint8_t *tx, int count)
{
    int i, bit, err = wire_prepare(h, 1);

    for (i = 0; !err && i < count; i++) {
        unsigned frame = 0x003Fu | ((unsigned)tx[i] << 7) | 0x8000u;
        for (bit = 0; !err && bit < 16; bit++)
            err = clock_pulse(h, (int)((frame >> bit) & 1u));
    }
    return err;
}

static int read_reply(struct axw *h, int timeout, uint8_t *out)
{
    unsigned value = 0;
    int i, bit = 1, err;

    for (i = 0; bit; i++) {
        if (i >= timeout)
            return E_TIMEOUT;
        err = clock_read(h, &bit);
        if (err)
            return err;
    }
    for (i = 0; i < 9; i++) {
        err = clock_read(h, &bit);
        if (err)
            return err;
        value |= (unsigned)bit << i;
    }
    if (!(value & 0x100u))
        return E_STOP;
    *out = (uint8_t)value;
    return 0;
}

/* Keep the clock low and let go of the data line, whatever happened. */
static int finish(struct axw *h, int err)
{
    int end = wire_mode(h, 1, 0, 1);
    return err ? err : end;
}

int axw_send(struct axw *h, const uint8_t *tx, int count)
{
    if (count <= 0)
        return E_ARG;
    return finish(h, send_frames(h, tx, count));
}

int axw_read(struct axw *h, int clocks, uint8_t *bits)
{
    int i, bit = 0, err = wire_prepare(h, 0);

    for (i = 0; !err && i < clocks; i++) {
        err = clock_read(h, &bit);
        bits[i] = (uint8_t)bit;
    }
    return finish(h, err);
}

int axw_idle(struct axw *h, int clocks, int drive_high)
{
    int i, err = wire_prepare(h, drive_high ? 1 : 0);

    for (i = 0; !err && i < clocks; i++)
        err = clock_pulse(h, -1);
    return finish(h, err);
}

/* Send a command and take its reply. `expected` bytes, or AUTO. */
int axw_exchange(struct axw *h, const uint8_t *tx, int count, int expected, int timeout,
                 uint8_t *rx, int *got)
{
    int i, want, err;

    *got = 0;
    if (count <= 0 || timeout <= 0 || (expected != AUTO && (expected < 0 || expected > 16)))
        return E_ARG;
    want = expected == AUTO ? 1 : expected;
    err = send_frames(h, tx, count);
    if (!err)
        err = wire_mode(h, 1, 0, 1);      /* released while the clock is low */
    for (i = 0; !err && i < want; i++) {
        err = read_reply(h, timeout, &rx[i]);
        if (!err)
            *got = i + 1;
    }
    if (!err && expected == AUTO) {
        err = read_reply(h, TAIL_CLOCKS, &rx[1]);
        if (!err)
            *got = 2;
        else if (err == E_TIMEOUT)
            err = 0;
    }
    return finish(h, err);
}

/* A series of commands in one call, so that Python (and who else waits for its lock) is not in
 * between every two of them. Step i sends len[i] bytes of `tx` and takes want[i] reply bytes into
 * `rx`. poll[i]: repeat the step while the first reply byte has one of these bits, SEQ_POLLS times
 * at most. `done` is how many steps were finished. */
#define SEQ_POLLS 5000
int axw_sequence(struct axw *h, const uint8_t *tx, const uint8_t *len, const uint8_t *want,
                 const uint8_t *poll, int count, int timeout, uint8_t *rx, int *done)
{
    int i, tries, got, err;

    for (*done = 0, i = 0; i < count; i++) {
        if (!want[i] || want[i] > 16)
            return E_ARG;
        tries = 0;
        do {
            err = axw_exchange(h, tx, len[i], want[i], timeout, rx, &got);
            if (err)
                return err;
        } while ((rx[0] & poll[i]) && ++tries < SEQ_POLLS);
        tx += len[i];
        rx += want[i];
        *done = i + 1;
    }
    return 0;
}

/* Set the control lines. A line in `pulled` is an input with that bias. */
static int controls(struct axw *h, uint64_t en, uint64_t reset, uint64_t pull, uint64_t pb3,
                    int en_level, int reset_level)
{
    struct gpio_v2_line_config config;
    uint64_t want[4], flags[4], levels = 0;
    int i;

    want[0] = en;
    want[1] = reset;
    want[2] = pull;
    want[3] = pb3;
    for (i = 0; i < 4; i++) {
        int line = h->ctl_line[i];
        if (line < 0)
            continue;
        flags[line] = want[i];
        /* the pull-up control is only ever driven high, PB3 only ever low */
        if ((i == 0 && en_level) || (i == 1 && reset_level) || i == 2)
            levels |= 1ull << line;
    }
    fill_config(&config, flags, h->ctl_count, levels);
    return do_ioctl(h->ctl_fd, GPIO_V2_LINE_SET_CONFIG_IOCTL, &config);
}

/* DBG_CLK and DBG_DATA released first, as the RP2350 does for every pin change. */
int axw_pins(struct axw *h, int mask)
{
    int err = wire_mode(h, 0, 0, 1);

    if (err)
        return err;
    return controls(h, F_OUT, F_OUT,
                    (mask & M_PULL) ? F_OUT : F_IN_NONE,
                    (mask & M_PB3) ? F_IN_NONE : F_OUT,
                    (mask & M_DBG_EN) != 0, (mask & M_RST_N) != 0);
}

/* Target left alone: wire released, debug off, reset inactive, PB3 and the pull-up released. */
int axw_safe(struct axw *h)
{
    int wire = wire_mode(h, 0, 0, 1);
    int ctl = controls(h, F_OUT, F_OUT, F_IN_NONE, F_IN_NONE, 0, 1);
    return wire ? wire : ctl;
}

/* Safe, then weak pulls so DBG_EN stays low and RESET_N high after the lines are given back. */
void axw_close(struct axw *h)
{
    if (!h)
        return;
    if (h->wire_fd >= 0)
        wire_mode(h, 0, 0, 1);
    if (h->ctl_fd >= 0) {
        controls(h, F_OUT, F_OUT, F_IN_NONE, F_IN_NONE, 0, 1);
        controls(h, F_IN_DOWN, F_IN_UP, F_IN_NONE, F_IN_NONE, 0, 1);
    }
    if (h->wire_fd >= 0)
        close(h->wire_fd);
    if (h->ctl_fd >= 0)
        close(h->ctl_fd);
    if (h->chip_fd >= 0)
        close(h->chip_fd);
    free(h);
}

/* gpios: CLK, DATA, DBG_EN, RESET_N (255 = not wired), pull-up control, PB3. NULL on failure. */
struct axw *axw_open(const char *chip, const uint8_t *gpios, uint32_t half_ns, int *error)
{
    struct axw *h = calloc(1, sizeof(*h));
    uint32_t offsets[4];
    uint64_t flags[4];
    uint64_t levels = 0;
    int i, err;

    if (!h) {
        *error = -ENOMEM;
        return NULL;
    }
    h->wire_fd = h->ctl_fd = -1;
    h->half_ns = half_ns;
    h->chip_fd = open(chip, O_RDWR | O_CLOEXEC);
    if (h->chip_fd < 0) {
        *error = -errno;
        free(h);
        return NULL;
    }

    /* The control lines start safe: debug off, reset inactive, PB3 and pull-up released. */
    for (i = 0; i < 4; i++) {
        uint8_t gpio = gpios[PIN_EN + i];
        h->ctl_line[i] = -1;
        if (gpio == NO_PIN)
            continue;
        offsets[h->ctl_count] = gpio;
        flags[h->ctl_count] = i < 2 ? F_OUT : F_IN_NONE;
        if (i == 1)
            levels |= 1ull << h->ctl_count;
        h->ctl_line[i] = h->ctl_count++;
    }
    err = request_lines(h, offsets, h->ctl_count, flags, levels, &h->ctl_fd);
    if (!err) {
        offsets[0] = gpios[PIN_CLK];
        offsets[1] = gpios[PIN_DATA];
        flags[0] = F_IN_DOWN;
        flags[1] = F_IN_NONE;
        err = request_lines(h, offsets, 2, flags, 0, &h->wire_fd);
    }
    if (err) {
        *error = err;
        axw_close(h);
        return NULL;
    }
    h->data = 1;
    *error = 0;
    return h;
}

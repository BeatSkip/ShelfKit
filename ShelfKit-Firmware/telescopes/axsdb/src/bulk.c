/* Bulk mode: keep looking for an AX8052, flash it, report, wait, and look again.
 *
 * RESET_N may be missing on a pogo pin programmer, so nothing here depends on it: boards are
 * started with debug commands. A finished board is left unlocked and every other one is locked
 * again, so a board that passed is recognised while it keeps its power, and not flashed twice.
 *
 * A chip with a foreign debug key (a tag with its original firmware) is erased completely first.
 * That is the chip's own secure erase: it needs no key, and it takes the calibration page along.
 * The chip only reads its new, empty key when it powers up or gets a real reset. */
#include "bulk.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "board_config.h"
#include "pico/stdlib.h"
#include "pico/time.h"
#include "transport.h"
#include "tusb.h"

#define CAL_PAGE        AXSDB_BULK_IMAGE_SIZE   /* 0xFC00: factory calibration, never written */
#define PAGE            1024u

#define OP_GET_STATUS   0x35u
#define OP_UNLOCK       0x3Au
#define OP_SET_HALT     0x56u
#define OP_FORCE_HALT   0xF6u
#define OP_BULK_ERASE   0x54u
#define OP_CLEAR_HALT   0x57u
#define OP_SET_RESET    0x59u
#define OP_CLEAR_RESET  0x5Au
#define ACK             0x01u
#define ERASE_TIMEOUT_MS 15000u
#define ST_HALTED       0x02u
#define ST_UNLOCKED     0x20u

#define PINS_HOLD       (AXSDB_MASK_PB3)        /* RESET_N and DBG_EN low */
#define PINS_RESET      (AXSDB_MASK_PB3 | AXSDB_MASK_DATA_PULL)
#define PINS_RELEASED   (PINS_RESET | AXSDB_MASK_RST_N)
#define PINS_DEBUG      (PINS_RELEASED | AXSDB_MASK_DBG_EN)

#define PROBE_EVERY_MS  100u
#define SEEN_PROBES     3u      /* answers in a row before a board counts as connected */
#define LOCKED_PROBES   5u      /* ... before it counts as connected but locked */
#define GONE_PROBES     8u      /* silences in a row before it counts as removed, not wobbling */
#define FOUND_MISSES    2u      /* ... before a board that was found counts as not steady */
#define PAGE_RETRIES    5u

typedef enum { CHIP_NONE, CHIP_LOCKED, CHIP_READY } chip_t;
typedef enum { OFF, LOOKING, FOUND, WAITING, REMOVE, PRESS_AGAIN } state_t;
typedef enum { LEDS_LOOKING, LEDS_FOUND, LEDS_FLASHING,
               LEDS_PASS, LEDS_PASS_DONE, LEDS_FAIL, LEDS_FAIL_DONE,
               LEDS_PRESS_AGAIN } leds_t;

static uint8_t image[AXSDB_BULK_IMAGE_SIZE];
static bool image_ready;

static state_t state;
static uint32_t state_since, last_probe;
static uint8_t ready_probes, locked_probes, silent_probes;
static bool removed, last_passed;
static bool found_locked;               /* what the board in FOUND turned out to be */
static bool was_unlocked;               /* before attach() sent the key: a board that passed */
static bool told_done;
static unsigned board_number, passed, failed;
static char failure[96];

static volatile leds_t leds;
static volatile uint8_t led_tick;
static repeating_timer_t led_timer;

static uint32_t now_ms(void)
{
    return to_ms_since_boot(get_absolute_time());
}

static void wait_ms(uint32_t ms)
{
    uint32_t start = now_ms();
    while (now_ms() - start < ms)
        tud_task();
}

static void say(const char *format, ...)
{
    char text[160];
    int used = snprintf(text, sizeof(text), "BULK ");
    va_list args;

    va_start(args, format);
    vsnprintf(text + used, sizeof(text) - (size_t)used - 1u, format, args);
    va_end(args);
    strcat(text, "\n");
    usb_print(text);
}

/* ── LEDs: green + red together make orange ────────────────────────────── */

static bool led_draw(repeating_timer_t *timer)
{
    uint8_t tick = led_tick++;
    bool fast = (tick & 2u) == 0u;          /* 100 ms on, 100 ms off */
    bool slow = (tick % 10u) < 5u;          /* 250 ms on, 250 ms off */
    bool green = false, red = false, board = false;

    switch (leds) {
    case LEDS_LOOKING:   board = (tick & 31u) == 0u; break;
    case LEDS_FOUND:     green = red = fast; break;
    case LEDS_FLASHING:  green = red = true; break;
    case LEDS_PASS:      green = slow; break;
    case LEDS_PASS_DONE: green = true; break;
    case LEDS_FAIL:      red = slow; break;
    case LEDS_FAIL_DONE: red = true; break;
    case LEDS_PRESS_AGAIN: green = slow; red = !slow; break;
    }
    gpio_put(PIN_LED_GREEN, green);
    gpio_put(PIN_LED_RED, red);
    gpio_put(PICO_DEFAULT_LED_PIN, board || green || red);
    return true;
}

static void show(leds_t pattern)
{
    leds = pattern;
    led_tick = 0u;
}

/* ── Image ─────────────────────────────────────────────────────────────── */

const char *bulk_data(uint16_t offset, const uint8_t *data, size_t length)
{
    image_ready = false;
    if (!length || (size_t)offset + length > sizeof(image))
        return "bulk data is outside the image";
    memcpy(&image[offset], data, length);
    return NULL;
}

const char *bulk_commit(uint32_t expected)
{
    uint32_t crc = 0xFFFFFFFFu;             /* the same CRC-32 as zlib */

    for (size_t i = 0; i < sizeof(image); i++) {
        crc ^= image[i];
        for (unsigned bit = 0; bit < 8u; bit++)
            crc = (crc >> 1) ^ ((crc & 1u) ? 0xEDB88320u : 0u);
    }
    image_ready = (crc ^ 0xFFFFFFFFu) == expected;
    return image_ready ? NULL : "bulk image CRC mismatch";
}

/* ── The chip ──────────────────────────────────────────────────────────── */

static const char *command(uint8_t op, uint8_t *reply)
{
    return transport_command(&op, 1u, 64u, reply);
}

static bool acknowledged(uint8_t op)
{
    uint8_t reply;
    return !command(op, &reply) && reply == ACK;
}

static bool send_key(uint8_t fill)
{
    uint8_t tx[9], reply;
    memset(tx, fill, sizeof(tx));
    tx[0] = OP_UNLOCK;
    return !transport_command(tx, sizeof(tx), 64u, &reply) && reply == ACK;
}

/* Open the debug link and unlock the chip. The CPU keeps running (without a reset pin). */
static chip_t attach(void)
{
    static const uint8_t sync[16] = {[0 ... 15] = 0xFF};
    uint8_t line[4], first, second;
    size_t got = 0u;

    transport_set_pins(PINS_RESET);
    wait_ms(10);
    transport_set_pins(PINS_RELEASED);
    transport_set_pins(PINS_DEBUG & ~AXSDB_MASK_PB3);   /* wakes a sleeping chip */
    if (transport_send(sync, 1u))
        return CHIP_NONE;
    transport_set_pins(PINS_DEBUG);
    if (transport_idle(15000u, false) || transport_send(sync, sizeof(sync)) ||
        transport_idle(128u, true) || transport_read(32u, line, &got))
        return CHIP_NONE;
    if (got != 4u || (line[0] & line[1] & line[2] & line[3]) != 0xFFu)
        return CHIP_NONE;
    /* Two equal answers: an open wire can look like one reply, hardly like two. */
    if (command(OP_GET_STATUS, &first) || command(OP_GET_STATUS, &second) || first != second)
        return CHIP_NONE;
    was_unlocked = (first & ST_UNLOCKED) != 0u;
    if (!send_key(0xFF) || command(OP_GET_STATUS, &first))
        return CHIP_NONE;
    return first & ST_UNLOCKED ? CHIP_READY : CHIP_LOCKED;
}

/* Let go of a board that did not pass: a wrong key locks it again. */
static void let_go(void)
{
    send_key(0x00);
    transport_set_pins(PINS_HOLD);
}

static bool halt(void)
{
    static const uint8_t ops[2] = {OP_SET_HALT, OP_FORCE_HALT};
    uint8_t status;

    for (unsigned i = 0; i < 2u; i++) {
        uint32_t start = now_ms();
        if (!acknowledged(ops[i]))
            return false;
        do {
            if (command(OP_GET_STATUS, &status))
                return false;
            if (status & ST_HALTED)
                return true;
            tud_task();
        } while (now_ms() - start < 500u);
    }
    return false;
}

static bool start_board(void)
{
    uint8_t status;

    if (!acknowledged(OP_SET_RESET))
        return false;
    wait_ms(10);
    return acknowledged(OP_CLEAR_RESET) && acknowledged(OP_CLEAR_HALT) &&
           !command(OP_GET_STATUS, &status) && !(status & ST_HALTED);
}

/* The fastest clock at which the fast transceiver reads this contact without an error. */
static unsigned find_speed(void)
{
    static uint8_t reference[256], again[256];
    static const uint8_t op = OP_GET_STATUS;
    uint8_t status, reply;
    size_t got;

    if (command(OP_GET_STATUS, &status))
        return 0u;
    for (unsigned divider = 1u; divider <= 32u; divider *= 2u) {
        bool good = true;
        transport_set_fast_divider((uint8_t)divider);
        for (unsigned i = 0; good && i < 64u; i++)
            good = !transport_exchange(&op, 1u, 1u, 256u, &reply, &got) && reply == status;
        good = good && !transport_read_code(CAL_PAGE, sizeof(reference), reference);
        for (unsigned i = 0; good && i < 4u; i++)
            good = !transport_read_code(CAL_PAGE, sizeof(again), again) &&
                   !memcmp(reference, again, sizeof(again));
        if (good)
            return divider;
    }
    transport_set_fast_divider(1u);
    return 0u;
}

/* The chip answers when the erase is done, as long as the clock keeps running. */
static const char *erase_locked_chip(void)
{
    static const uint8_t op = OP_BULK_ERASE;
    uint32_t start;
    uint8_t reply = 0u;
    const char *error;

    chip_t chip = attach();                 /* also makes the erase the only thing in the link */
    for (unsigned i = 0; chip == CHIP_NONE && i < PAGE_RETRIES; i++) {
        wait_ms(PROBE_EVERY_MS);
        chip = attach();
    }
    if (chip != CHIP_LOCKED)
        return "contact lost, nothing was erased";
    if ((error = transport_send(&op, 1u)))
        return error;
    start = now_ms();
    do {
        error = transport_command(NULL, 0u, 1024u, &reply);
        tud_task();
    } while (error && now_ms() - start < ERASE_TIMEOUT_MS);
    return error ? error : reply == ACK ? NULL : "unexpected answer to the erase";
}

static bool fail(const char *stage, const char *why)
{
    snprintf(failure, sizeof(failure), "%s: %s", stage, why);
    return false;
}

static uint8_t calibration[PAGE], actual[PAGE];

/* Connect and read the calibration page. Nothing on the chip changes. */
static const char *open_board(void)
{
    unsigned divider;

    if (attach() != CHIP_READY || !halt())
        return "contact lost";
    if (!(divider = find_speed()))
        return "the connection is too poor to read back";
    say("#%u connected, clock %u kHz", board_number, 15000u / divider);
    return transport_read_code(CAL_PAGE, PAGE, calibration);
}

static const char *write_page(uint16_t page)
{
    const char *error = transport_flash_erase_page(page);
    return error ? error : transport_flash_program(page, &image[page], PAGE, NULL);
}

static const char *check_page(uint16_t page)
{
    const uint8_t *expected = page == CAL_PAGE ? calibration : &image[page];
    const char *error = transport_read_code(page, PAGE, actual);
    if (error)
        return error;
    if (!memcmp(actual, expected, PAGE))
        return NULL;
    return page == CAL_PAGE ? "the calibration page changed"
                            : "the contents differ from the image";
}

/* Pogo pins can lose contact for a moment: connect again and redo the page. */
static const char *with_retries(const char *(*step)(uint16_t page), uint16_t page)
{
    const char *error = step(page);

    for (unsigned i = 0; error && i < PAGE_RETRIES; i++) {
        wait_ms(PROBE_EVERY_MS);
        if (attach() == CHIP_READY && halt())
            error = step(page);
    }
    return error;
}

static bool flash_board(void)
{
    const char *error;
    char where[48];

    for (uint32_t page = 0; page < sizeof(image); page += PAGE) {
        if ((error = with_retries(write_page, (uint16_t)page))) {
            snprintf(where, sizeof(where), "write 0x%04X", (unsigned)page);
            return fail(where, error);
        }
    }
    say("#%u verifying", board_number);
    for (uint32_t page = 0; page <= CAL_PAGE; page += PAGE) {
        if ((error = with_retries(check_page, (uint16_t)page))) {
            snprintf(where, sizeof(where), "verify 0x%04X", (unsigned)page);
            return fail(where, error);
        }
    }
    return start_board() || fail("start", "the board does not run");
}

/* ── State machine ─────────────────────────────────────────────────────── */

static void enter(state_t next)
{
    state = next;
    state_since = now_ms();
    ready_probes = locked_probes = silent_probes = 0u;
}

/* After a failure the same board is usually pressed on again, so wait less. */
static uint32_t wait_time(void)
{
    return last_passed ? AXSDB_BULK_WAIT_MS : AXSDB_BULK_FAIL_WAIT_MS;
}

static void look(void)
{
    show(LEDS_LOOKING);
    told_done = false;
    say("looking for a board");
    enter(LOOKING);
}

/* The contact was not steady. Nothing was written, so this is not a failed board. */
static void unsteady(const char *why)
{
    say("#%u not flashed, %s: press again", board_number--, why);
    look();
}

static void finish(bool ok, uint32_t duration)
{
    last_passed = ok;
    if (ok) {
        passed++;
        say("#%u PASS in %u.%u s (%u passed, %u failed)", board_number,
            (unsigned)(duration / 1000u), (unsigned)(duration % 1000u / 100u), passed, failed);
    } else {
        failed++;
        say("#%u FAIL %s (%u passed, %u failed)", board_number, failure, passed, failed);
    }
    show(ok ? LEDS_PASS : LEDS_FAIL);
    say("waiting %u s for the next board", (unsigned)(wait_time() / 1000u));
    removed = false;
    enter(WAITING);
}

const char *bulk_start(void)
{
    if (!image_ready)
        return "no bulk image loaded";
    if (state != OFF)
        return NULL;
    board_number = passed = failed = 0u;
    last_passed = false;
    gpio_init(PICO_DEFAULT_LED_PIN);
    gpio_set_dir(PICO_DEFAULT_LED_PIN, GPIO_OUT);
    transport_claim_leds(true);
    show(LEDS_LOOKING);
    if (!add_repeating_timer_ms(-50, led_draw, NULL, &led_timer)) {
        transport_claim_leds(false);
        return "no timer for the LEDs";
    }
    transport_set_pins(PINS_HOLD);
    look();
    return NULL;
}

void bulk_stop(void)
{
    if (state == OFF)
        return;
    state = OFF;
    cancel_repeating_timer(&led_timer);
    gpio_put(PICO_DEFAULT_LED_PIN, false);
    transport_claim_leds(false);
    transport_disconnect();                 /* LEDs off, pins released */
    say("stopped (%u passed, %u failed)", passed, failed);
}

bool bulk_running(void)
{
    return state != OFF;
}

void bulk_task(void)
{
    uint32_t now = now_ms();
    chip_t chip;

    if (state == OFF)
        return;

    if (state == FOUND && now - state_since >= AXSDB_BULK_FOUND_MS) {
        const char *error;

        show(LEDS_FLASHING);
        if (found_locked) {
            say("#%u is locked: erasing it completely", board_number);
            if ((error = erase_locked_chip())) {
                transport_set_pins(PINS_HOLD);
                fail("unlock", error);
                finish(false, 0u);
                return;
            }
            if (attach() != CHIP_READY) {   /* no reset pin: it still has the old key */
                transport_set_pins(PINS_HOLD);
                say("#%u unlocked: lift it off and press it on again", board_number--);
                show(LEDS_PRESS_AGAIN);
                removed = false;
                enter(PRESS_AGAIN);
                return;
            }
        }
        if ((error = open_board())) {
            let_go();
            unsteady(error);
            return;
        }
        say("#%u flashing", board_number);
        bool ok = flash_board();
        if (!ok)
            let_go();
        finish(ok, now_ms() - now);
        return;
    }

    if (now - last_probe >= PROBE_EVERY_MS) {
        uint8_t status;

        if (state == LOOKING || state == FOUND) {
            chip = attach();
            if (chip == CHIP_READY && was_unlocked && last_passed) {
                if (!told_done)
                    say("this board is already done; take its power off to flash it again");
                told_done = true;
                transport_set_pins(PINS_HOLD);
                chip = CHIP_NONE;
            } else {
                let_go();
            }
        } else if (last_passed && state != PRESS_AGAIN) {
            /* It is running: only ask for its status, over the open link. */
            chip = command(OP_GET_STATUS, &status) ? CHIP_NONE : CHIP_READY;
        } else {
            chip = attach();
            let_go();
        }
        last_probe = now_ms();
        if (state == FOUND) {
            /* One missed answer is a finger that moved. Another answer is not what was found. */
            silent_probes = chip == CHIP_NONE ? silent_probes + 1u : 0u;
            if (silent_probes >= FOUND_MISSES ||
                (chip != CHIP_NONE && chip != (found_locked ? CHIP_LOCKED : CHIP_READY)))
                unsteady("contact lost");
            return;
        }
        ready_probes = chip == CHIP_READY ? ready_probes + 1u : 0u;
        locked_probes = chip == CHIP_LOCKED ? locked_probes + 1u : 0u;
        silent_probes = chip == CHIP_NONE ? silent_probes + 1u : 0u;
        if (state != LOOKING) {
            if (silent_probes == GONE_PROBES)
                removed = true;
            ready_probes = locked_probes = 0u;
        }
        if (silent_probes > GONE_PROBES)
            silent_probes = GONE_PROBES + 1u;       /* do not wrap around */
    }

    switch (state) {
    case LOOKING:
        if (ready_probes >= SEEN_PROBES || locked_probes >= LOCKED_PROBES) {
            found_locked = locked_probes != 0u;
            say("#%u found a board%s", ++board_number, found_locked ? " (locked)" : "");
            show(LEDS_FOUND);
            enter(FOUND);
        }
        break;
    case WAITING:
        if (now - state_since < wait_time())
            break;
        if (removed) {
            look();
        } else {
            show(last_passed ? LEDS_PASS_DONE : LEDS_FAIL_DONE);
            say("#%u is still connected: take it off", board_number);
            state = REMOVE;
        }
        break;
    case REMOVE:
    case PRESS_AGAIN:
        if (removed)
            look();
        break;
    default:
        break;
    }
}

#include "transport.h"

#include "axsdb.pio.h"
#include "board_config.h"
#include "hardware/clocks.h"
#include "hardware/gpio.h"
#include "hardware/pio.h"
#include "hardware/sync.h"
#include "libmftypes.h"
#include "pico/stdlib.h"
#include "pico/time.h"
#include "shelfboard.h"
#include "shelfver.h"
#include "tusb.h"

/* AX8052 debug opcodes and SFR addresses used by v2 bulk operations. */
#define AX_OP_READ_PC_L      0x5Cu
#define AX_OP_READ_PC_H      0x5Du
#define AX_OP_WRITE_PC_L     0x5Eu
#define AX_OP_WRITE_PC_H     0x5Fu
#define AX_OP_EXEC_INSTR1    0x60u
#define AX_OP_EXEC_INSTR2    0x61u
#define AX_OP_EXEC_INSTR3    0x62u

#define AX_SFR_DPL           0x82u
#define AX_SFR_DPH           0x83u
#define AX_SFR_DPL1          0x84u
#define AX_SFR_DPH1          0x85u
#define AX_SFR_DPS           0x86u
#define AX_SFR_WBTEST        0x8Fu
#define AX_SFR_NVSTATUS      0x91u
#define AX_SFR_NVADDR0       0x92u
#define AX_SFR_NVADDR1       0x93u
#define AX_SFR_NVDATA0       0x94u
#define AX_SFR_NVDATA1       0x95u
#define AX_SFR_NVKEY         0x96u
#define AX_SFR_CODECONFIG    0x97u
#define AX_SFR_PSW           0xD0u
#define AX_SFR_ACC           0xE0u

#define AX_NV_BUSY           0x01u
#define AX_NV_UNLOCK         0x02u
#define AX_NV_CMD_PAGE_ERASE 0x20u
#define AX_NV_CMD_WORD_WRITE 0x30u

static PIO pio = pio0;
static PIO pio_fast = pio1;
static uint sm_send, sm_read, sm_idle, sm_fast;
static uint offset_send, offset_read, offset_idle, offset_fast;
static pio_sm_config config_send, config_read, config_idle, config_fast;
static bool ready;
static float fast_divider_base;
static bool leds_claimed;

static void init_input(uint pin)
{
    gpio_init(pin);
    gpio_set_function(pin, GPIO_FUNC_SIO);
    gpio_set_dir(pin, GPIO_IN);
    gpio_set_pulls(pin, false, false);
}

static void init_output(uint pin, bool value)
{
    gpio_init(pin);
    gpio_set_function(pin, GPIO_FUNC_SIO);
    gpio_put(pin, value);
    gpio_set_dir(pin, GPIO_OUT);
    gpio_set_pulls(pin, false, false);
}

static void apply_mask(uint8_t mask)
{
    gpio_put(PIN_RST_N, (mask & AXSDB_MASK_RST_N) != 0);
    gpio_set_dir(PIN_RST_N, GPIO_OUT);
    gpio_put(PIN_DBG_EN, (mask & AXSDB_MASK_DBG_EN) != 0);
    gpio_set_dir(PIN_DBG_EN, GPIO_OUT);

    /* The pull-up and PB3 are open-drain controls: set means release. */
    if (mask & AXSDB_MASK_DATA_PULL) {
        gpio_put(PIN_DATA_PULL, true);
        gpio_set_dir(PIN_DATA_PULL, GPIO_OUT);
    } else {
        gpio_set_dir(PIN_DATA_PULL, GPIO_IN);
    }
    if (mask & AXSDB_MASK_PB3) {
        gpio_set_dir(PIN_PB3, GPIO_IN);
    } else {
        gpio_put(PIN_PB3, false);
        gpio_set_dir(PIN_PB3, GPIO_OUT);
    }

    if (leds_claimed)
        return;
    gpio_put(PIN_LED_GREEN, (mask & AXSDB_MASK_LED_GREEN) != 0);
    gpio_set_dir(PIN_LED_GREEN, GPIO_OUT);
    gpio_put(PIN_LED_RED, (mask & AXSDB_MASK_LED_RED) != 0);
    gpio_set_dir(PIN_LED_RED, GPIO_OUT);
}

static void disable_state_machines(void)
{
    pio_sm_set_enabled(pio, sm_send, false);
    pio_sm_set_enabled(pio, sm_read, false);
    pio_sm_set_enabled(pio, sm_idle, false);
    pio_sm_set_enabled(pio_fast, sm_fast, false);
}

/* Full release for pin changes and disconnect. */
static void stop_pio(void)
{
    if (!ready)
        return;
    disable_state_machines();
    gpio_set_function(PIN_CLK, GPIO_FUNC_SIO);
    gpio_set_dir(PIN_CLK, GPIO_IN);
    gpio_set_function(PIN_DATA, GPIO_FUNC_SIO);
    gpio_set_dir(PIN_DATA, GPIO_IN);
}

/* Between wire commands, keep CLK low but release the bidirectional data pin. */
static void finish_operation(void)
{
    disable_state_machines();
    gpio_set_function(PIN_DATA, GPIO_FUNC_SIO);
    gpio_set_dir(PIN_DATA, GPIO_IN);
    gpio_set_function(PIN_CLK, GPIO_FUNC_SIO);
    gpio_put(PIN_CLK, false);
    gpio_set_dir(PIN_CLK, GPIO_OUT);
}

static void prepare_clock(void)
{
    gpio_set_function(PIN_CLK, GPIO_FUNC_SIO);
    gpio_put(PIN_CLK, false);
    gpio_set_dir(PIN_CLK, GPIO_OUT);
    pio_gpio_init(pio, PIN_CLK);
    pio_sm_set_consecutive_pindirs(pio, sm_send, PIN_CLK, 1, true);
    pio_sm_set_consecutive_pindirs(pio, sm_read, PIN_CLK, 1, true);
    pio_sm_set_consecutive_pindirs(pio, sm_idle, PIN_CLK, 1, true);
}

static void prepare_data_output(void)
{
    /* Establish the idle-high level before handing the pad to PIO. */
    gpio_set_function(PIN_DATA, GPIO_FUNC_SIO);
    gpio_put(PIN_DATA, true);
    gpio_set_dir(PIN_DATA, GPIO_OUT);
    pio_gpio_init(pio, PIN_DATA);
    pio_sm_set_consecutive_pindirs(pio, sm_send, PIN_DATA, 1, true);
    pio_sm_set_consecutive_pindirs(pio, sm_idle, PIN_DATA, 1, true);
}

static void prepare_data_input(void)
{
    gpio_set_function(PIN_DATA, GPIO_FUNC_SIO);
    gpio_set_dir(PIN_DATA, GPIO_IN);
    pio_sm_set_consecutive_pindirs(pio, sm_send, PIN_DATA, 1, false);
    pio_sm_set_consecutive_pindirs(pio, sm_read, PIN_DATA, 1, false);
    pio_sm_set_consecutive_pindirs(pio, sm_idle, PIN_DATA, 1, false);
}

static void prepare_operation(bool data_output)
{
    stop_pio();
    prepare_clock();
    if (data_output)
        prepare_data_output();
    else
        prepare_data_input();
}

static void start_state_machine(uint sm)
{
    pio_sm_clear_fifos(pio, sm);
    pio_sm_restart(pio, sm);
    pio_sm_set_enabled(pio, sm, true);
}

static inline bool put_word_on(PIO target_pio, uint sm, uint32_t value)
{
    if (!pio_sm_is_tx_fifo_full(target_pio, sm)) {
        pio_sm_put(target_pio, sm, value);
        return true;
    }
    uint32_t spins = 0u;
    absolute_time_t deadline = nil_time;
    while (pio_sm_is_tx_fifo_full(target_pio, sm)) {
        if ((++spins & 255u) == 0u) {
            if (is_nil_time(deadline))
                deadline = make_timeout_time_ms(AXSDB_PIO_TIMEOUT_MS);
            else if (time_reached(deadline))
                return false;
            tud_task();
        }
    }
    pio_sm_put(target_pio, sm, value);
    return true;
}

static inline bool get_word_on(PIO target_pio, uint sm, uint32_t *value)
{
    uint32_t spins = 0u;
    absolute_time_t deadline = nil_time;

    while (pio_sm_is_rx_fifo_empty(target_pio, sm)) {
        if ((++spins & 511u) == 0u) {
            if (is_nil_time(deadline))
                deadline = make_timeout_time_ms(AXSDB_PIO_TIMEOUT_MS);
            else if (time_reached(deadline))
                return false;
            tud_task();
        }
    }
    *value = pio_sm_get(target_pio, sm);
    return true;
}

static bool put_word(uint sm, uint32_t value)
{
    return put_word_on(pio, sm, value);
}

static bool get_word(uint sm, uint32_t *value)
{
    return get_word_on(pio, sm, value);
}

static const char *operation_error(const char *message)
{
    finish_operation();
    return message;
}

/* ── Fast bidirectional PIO1 engine (v2) ───────────────────────────────── */

static inline uint32_t fast_send_word(uint8_t byte)
{
    uint32_t frame = 0x003Fu | ((uint32_t)byte << 7) | 0x8000u;
    return frame << 1;
}

static inline uint32_t fast_read_word(uint16_t max_clocks)
{
    if (!max_clocks)
        max_clocks = AXSDB_REPLY_TIMEOUT_CLKS;
    return (((uint32_t)(max_clocks - 1u)) << 1) | 1u;
}

static void start_fast_session(void)
{
    stop_pio();
    gpio_set_function(PIN_CLK, GPIO_FUNC_SIO);
    gpio_put(PIN_CLK, false);
    gpio_set_dir(PIN_CLK, GPIO_OUT);
    pio_gpio_init(pio_fast, PIN_CLK);

    gpio_set_function(PIN_DATA, GPIO_FUNC_SIO);
    gpio_set_dir(PIN_DATA, GPIO_IN);
    pio_gpio_init(pio_fast, PIN_DATA);

    pio_sm_set_consecutive_pindirs(pio_fast, sm_fast, PIN_CLK, 1, true);
    pio_sm_set_consecutive_pindirs(pio_fast, sm_fast, PIN_DATA, 1, false);
    pio_sm_clear_fifos(pio_fast, sm_fast);
    pio_sm_restart(pio_fast, sm_fast);
    pio_sm_exec(pio_fast, sm_fast, pio_encode_jmp(offset_fast));
    pio_sm_set_enabled(pio_fast, sm_fast, true);
}

static const char *fast_decode_reply(uint32_t word, uint8_t *out)
{
    if (word == 0xFFFFFFFFu)
        return "target reply timeout";
    if ((word & 0x80000000u) == 0u)
        return "target reply has a zero stop bit";
    *out = (uint8_t)(word >> 23);
    return NULL;
}

/* Execute one command -> reply exchange while sm_fast is already running.
 * expected_replies == 0xFF reads 1 mandatory byte and probes for an optional
 * 2nd byte using AXSDB_AUTO_TAIL_CLKS. */
static const char *fast_exchange_active(const uint8_t *tx, size_t tx_len,
                                        uint8_t expected_replies,
                                        uint16_t timeout_clocks,
                                        uint8_t *rx, size_t *rx_len)
{
    size_t i;
    uint32_t word;
    const char *err;

    if (!tx || !tx_len || tx_len > AXSDB_MAX_SEND_BYTES)
        return "invalid send length";
    if (!timeout_clocks)
        timeout_clocks = AXSDB_REPLY_TIMEOUT_CLKS;

    for (i = 0; i < tx_len; i++) {
        if (!put_word_on(pio_fast, sm_fast, fast_send_word(tx[i])))
            return "fast send FIFO timeout";
    }

    if (expected_replies == 0u) {
        if (!put_word_on(pio_fast, sm_fast, 0u) ||
            !get_word_on(pio_fast, sm_fast, &word))
            return "fast send completion timeout";
        if (rx_len)
            *rx_len = 0u;
        return NULL;
    }

    if (expected_replies == 0xFFu) {
        if (!put_word_on(pio_fast, sm_fast, fast_read_word(timeout_clocks)))
            return "fast read FIFO timeout";
        if (!get_word_on(pio_fast, sm_fast, &word))
            return "fast read completion timeout";
        err = fast_decode_reply(word, &rx[0]);
        if (err)
            return err;

        if (!put_word_on(pio_fast, sm_fast, fast_read_word(AXSDB_AUTO_TAIL_CLKS)))
            return "fast read FIFO timeout";
        if (!get_word_on(pio_fast, sm_fast, &word))
            return "fast read completion timeout";
        if (word == 0xFFFFFFFFu) {
            if (rx_len)
                *rx_len = 1u;
            return NULL;
        }
        err = fast_decode_reply(word, &rx[1]);
        if (err)
            return err;
        if (rx_len)
            *rx_len = 2u;
        return NULL;
    }

    /* Keep one read queued ahead so back-to-back reply bytes have zero gap. */
    if (!put_word_on(pio_fast, sm_fast, fast_read_word(timeout_clocks)))
        return "fast read FIFO timeout";
    for (i = 0; i < expected_replies; i++) {
        if (i + 1u < expected_replies) {
            if (!put_word_on(pio_fast, sm_fast, fast_read_word(timeout_clocks)))
                return "fast read FIFO timeout";
        }
        if (!get_word_on(pio_fast, sm_fast, &word))
            return "fast read completion timeout";
        err = fast_decode_reply(word, &rx[i]);
        if (err)
            return err;
    }
    if (rx_len)
        *rx_len = expected_replies;
    return NULL;
}

static inline const char *ax_cmd1(uint8_t op, uint8_t *reply)
{
    return fast_exchange_active(&op, 1u, 1u, AXSDB_REPLY_TIMEOUT_CLKS, reply, NULL);
}

static inline const char *ax_cmd2_ack(uint8_t b0, uint8_t b1)
{
    uint8_t tx[2] = {b0, b1};
    uint8_t rx[1];
    const char *err = fast_exchange_active(tx, 2u, 1u, AXSDB_REPLY_TIMEOUT_CLKS, rx, NULL);
    if (err)
        return err;
    return rx[0] == 0x01u ? NULL : "unexpected target ack";
}

static inline const char *ax_exec1_ack(uint8_t ins0)
{
    uint8_t tx[2] = {AX_OP_EXEC_INSTR1, ins0};
    uint8_t rx[1];
    const char *err = fast_exchange_active(tx, 2u, 1u, AXSDB_REPLY_TIMEOUT_CLKS, rx, NULL);
    if (err)
        return err;
    return rx[0] == 0x01u ? NULL : "unexpected instruction ack";
}

static inline const char *ax_exec2_ack(uint8_t ins0, uint8_t ins1)
{
    uint8_t tx[3] = {AX_OP_EXEC_INSTR2, ins0, ins1};
    uint8_t rx[1];
    const char *err = fast_exchange_active(tx, 3u, 1u, AXSDB_REPLY_TIMEOUT_CLKS, rx, NULL);
    if (err)
        return err;
    return rx[0] == 0x01u ? NULL : "unexpected instruction ack";
}

static inline const char *ax_exec2_val(uint8_t ins0, uint8_t ins1, uint8_t *val)
{
    uint8_t tx[3] = {AX_OP_EXEC_INSTR2, ins0, ins1};
    uint8_t rx[2];
    const char *err = fast_exchange_active(tx, 3u, 2u, AXSDB_REPLY_TIMEOUT_CLKS, rx, NULL);
    if (err)
        return err;
    if (rx[1] != 0x01u)
        return "unexpected WBTEST reply";
    *val = rx[0];
    return NULL;
}

static inline const char *ax_exec3_ack(uint8_t ins0, uint8_t ins1, uint8_t ins2)
{
    uint8_t tx[4] = {AX_OP_EXEC_INSTR3, ins0, ins1, ins2};
    uint8_t rx[1];
    const char *err = fast_exchange_active(tx, 4u, 1u, AXSDB_REPLY_TIMEOUT_CLKS, rx, NULL);
    if (err)
        return err;
    return rx[0] == 0x01u ? NULL : "unexpected instruction ack";
}

static inline const char *ax_exec3_val(uint8_t ins0, uint8_t ins1, uint8_t ins2, uint8_t *val)
{
    uint8_t tx[4] = {AX_OP_EXEC_INSTR3, ins0, ins1, ins2};
    uint8_t rx[2];
    const char *err = fast_exchange_active(tx, 4u, 2u, AXSDB_REPLY_TIMEOUT_CLKS, rx, NULL);
    if (err)
        return err;
    if (rx[1] != 0x01u)
        return "unexpected WBTEST reply";
    *val = rx[0];
    return NULL;
}

static inline const char *ax_read_direct(uint8_t addr, uint8_t *val)
{
    return ax_exec3_val(0x85u, addr, AX_SFR_WBTEST, val);
}

static inline const char *ax_write_direct(uint8_t addr, uint8_t val)
{
    return ax_exec3_ack(0x75u, addr, val);
}

static const char *ax_require_flash_unlocked(void)
{
    uint8_t status = 0;
    const char *err = ax_read_direct(AX_SFR_NVSTATUS, &status);
    if (err)
        return err;
    if (!(status & AX_NV_UNLOCK)) {
        err = ax_write_direct(AX_SFR_NVKEY, 0x41u);
        if (err)
            return err;
        err = ax_write_direct(AX_SFR_NVKEY, 0x78u);
        if (err)
            return err;
        err = ax_read_direct(AX_SFR_NVSTATUS, &status);
        if (err)
            return err;
    }
    if (!(status & AX_NV_UNLOCK))
        return "the flash controller is locked (NVUNLOCK is clear)";
    return NULL;
}

static const char *ax_wait_flash(void)
{
    absolute_time_t deadline = make_timeout_time_ms(AXSDB_FLASH_TIMEOUT_MS);
    uint8_t status = 0;
    uint32_t polls = 0;

    for (;;) {
        const char *err = ax_read_direct(AX_SFR_NVSTATUS, &status);
        if (err)
            return err;
        if (!(status & AX_NV_UNLOCK))
            return "the flash controller lost NVUNLOCK during the operation";
        if (!(status & AX_NV_BUSY))
            return NULL;
        if (time_reached(deadline))
            return "timed out waiting for NVBUSY to clear";
        if ((++polls & 7u) == 0u)
            tud_task();
    }
}

/* ── Initialization and v1 wire primitives ─────────────────────────────── */

const char *transport_init(void)
{
    float divider, fast_divider;

    ready = false;
    init_input(PIN_CLK);
    init_input(PIN_DATA);
    init_input(PIN_DATA_PULL);
    init_input(PIN_PB3);
    init_output(PIN_RST_N, true);
    init_output(PIN_DBG_EN, false);
    init_output(PIN_LED_GREEN, false);
    init_output(PIN_LED_RED, false);
    apply_mask(AXSDB_MASK_RST_N | AXSDB_MASK_PB3);

    if (!pio_can_add_program(pio, &axsdb_send_program) ||
        !pio_can_add_program(pio, &axsdb_read_program) ||
        !pio_can_add_program(pio, &axsdb_idle_program) ||
        !pio_can_add_program(pio_fast, &axsdb_fast_program))
        return "PIO program memory is unavailable";
    offset_send = pio_add_program(pio, &axsdb_send_program);
    offset_read = pio_add_program(pio, &axsdb_read_program);
    offset_idle = pio_add_program(pio, &axsdb_idle_program);
    offset_fast = pio_add_program(pio_fast, &axsdb_fast_program);

    sm_send = pio_claim_unused_sm(pio, false);
    sm_read = pio_claim_unused_sm(pio, false);
    sm_idle = pio_claim_unused_sm(pio, false);
    sm_fast = pio_claim_unused_sm(pio_fast, false);
    if (sm_send == (uint)-1 || sm_read == (uint)-1 ||
        sm_idle == (uint)-1 || sm_fast == (uint)-1)
        return "PIO state machines are unavailable";

    divider = (float)clock_get_hz(clk_sys) / (float)AXSDB_SM_HZ;
    fast_divider = (float)clock_get_hz(clk_sys) / (float)AXSDB_FAST_SM_HZ;
    if (divider < 1.0f || fast_divider < 1.0f)
        return "system clock is too slow for the debug wire";

    fast_divider_base = fast_divider;

    config_send = axsdb_send_program_get_default_config(offset_send);
    sm_config_set_out_pins(&config_send, PIN_DATA_TX, 1);
    sm_config_set_set_pins(&config_send, PIN_DATA_TX, 1);
    sm_config_set_sideset_pins(&config_send, PIN_CLK);
    sm_config_set_out_shift(&config_send, true, false, 32);
    sm_config_set_clkdiv(&config_send, divider);
    pio_sm_init(pio, sm_send, offset_send, &config_send);

    config_read = axsdb_read_program_get_default_config(offset_read);
    sm_config_set_in_pins(&config_read, PIN_DATA_RX);
    sm_config_set_sideset_pins(&config_read, PIN_CLK);
    /* Right shift puts the first chronological bit at bit zero after 32 inputs. */
    sm_config_set_in_shift(&config_read, true, true, 32);
    sm_config_set_clkdiv(&config_read, divider);
    pio_sm_init(pio, sm_read, offset_read, &config_read);

    config_idle = axsdb_idle_program_get_default_config(offset_idle);
    sm_config_set_set_pins(&config_idle, PIN_DATA_TX, 1);
    sm_config_set_sideset_pins(&config_idle, PIN_CLK);
    sm_config_set_clkdiv(&config_idle, divider);
    pio_sm_init(pio, sm_idle, offset_idle, &config_idle);

    config_fast = axsdb_fast_program_get_default_config(offset_fast);
    sm_config_set_out_pins(&config_fast, PIN_DATA_TX, 1);
    sm_config_set_set_pins(&config_fast, PIN_DATA_TX, 1);
    sm_config_set_in_pins(&config_fast, PIN_DATA_RX);
    sm_config_set_jmp_pin(&config_fast, PIN_DATA_RX);
    sm_config_set_sideset_pins(&config_fast, PIN_CLK);
    sm_config_set_out_shift(&config_fast, true, false, 32);
    sm_config_set_in_shift(&config_fast, true, false, 32);
    sm_config_set_clkdiv(&config_fast, fast_divider);
    pio_sm_init(pio_fast, sm_fast, offset_fast, &config_fast);

    disable_state_machines();
    ready = true;
    return transport_disconnect();
}

const char *transport_send(const uint8_t *data, size_t length)
{
    size_t index;
    uint32_t completion;

    if (!ready)
        return "transport is not initialized";
    if (!data || !length || length > AXSDB_MAX_SEND_BYTES)
        return "invalid send length";

    prepare_operation(true);
    start_state_machine(sm_send);
    for (index = 0; index < length; index++) {
        uint32_t frame = 0x003Fu | ((uint32_t)data[index] << 7) | 0x8000u;
        if (!put_word(sm_send, frame))
            return operation_error("send FIFO timeout");
    }
    /* A zero word is not a valid host frame and marks the end of the batch. */
    if (!put_word(sm_send, 0) || !get_word(sm_send, &completion))
        return operation_error("send completion timeout");
    finish_operation();
    return NULL;
}

const char *transport_read(uint32_t clocks, uint8_t *output, size_t *output_length)
{
    uint32_t words, index;

    if (!ready)
        return "transport is not initialized";
    if (!output || !output_length || !clocks || (clocks & 31u) ||
        clocks > AXSDB_MAX_READ_CLOCKS)
        return "invalid read clock count";

    *output_length = 0;
    words = clocks / 32u;
    prepare_operation(false);
    start_state_machine(sm_read);
    /* The read program's outer loop uses a terminal-count register. */
    if (!put_word(sm_read, words - 1u))
        return operation_error("read FIFO timeout");
    for (index = 0; index < words; index++) {
        uint32_t word;
        if (!get_word(sm_read, &word))
            return operation_error("read completion timeout");
        output[index * 4u] = (uint8_t)word;
        output[index * 4u + 1u] = (uint8_t)(word >> 8);
        output[index * 4u + 2u] = (uint8_t)(word >> 16);
        output[index * 4u + 3u] = (uint8_t)(word >> 24);
    }
    *output_length = clocks / 8u;
    finish_operation();
    return NULL;
}

const char *transport_idle(uint32_t clocks, bool drive_high)
{
    uint32_t completion;

    if (!ready)
        return "transport is not initialized";
    if (!clocks || clocks > AXSDB_MAX_IDLE_CLOCKS)
        return "invalid idle clock count";

    prepare_operation(drive_high);
    start_state_machine(sm_idle);
    if (!put_word(sm_idle, clocks - 1u) || !get_word(sm_idle, &completion))
        return operation_error("idle completion timeout");
    finish_operation();
    return NULL;
}

const char *transport_command(const uint8_t *tx, size_t length, uint32_t clocks, uint8_t *reply)
{
    static uint8_t bits[AXSDB_MAX_READ_BYTES];
    size_t got, total, start = 0u;
    const char *err;

    if (length && (err = transport_send(tx, length)))
        return err;
    if ((err = transport_read(clocks, bits, &got)))
        return err;
    total = got * 8u;
    while (start < total && (bits[start / 8u] >> (start & 7u)) & 1u)
        start++;
    if (start + 10u > total)
        return "target reply timeout";
    *reply = 0u;
    for (unsigned i = 0; i < 8u; i++) {
        size_t at = start + 1u + i;
        *reply |= (uint8_t)(((bits[at / 8u] >> (at & 7u)) & 1u) << i);
    }
    start += 9u;
    return (bits[start / 8u] >> (start & 7u)) & 1u ? NULL : "target reply has a zero stop bit";
}

void transport_set_fast_divider(uint8_t divider)
{
    if (ready && divider)
        pio_sm_set_clkdiv(pio_fast, sm_fast, fast_divider_base * (float)divider);
}

const char *transport_set_pins(uint8_t mask)
{
    if (!ready)
        return "transport is not initialized";
    stop_pio();
    apply_mask(mask);
    return NULL;
}

/* How long a pin takes to rise through the RP2350's own weak pull-up, in loop turns. A wire to a board adds
 * capacitance, a lamp or a driven level, so a pin that touches gives another number than an open one. */
static uint16_t rise_time(uint pin)
{
    uint16_t turns = 0u;
    uint32_t irq = save_and_disable_interrupts();

    gpio_put(pin, false);                   /* only ever pulled low, never driven high */
    gpio_set_dir(pin, GPIO_OUT);
    busy_wait_us_32(2u);
    gpio_set_pulls(pin, true, false);
    gpio_set_dir(pin, GPIO_IN);
    while (!gpio_get(pin) && turns < AXSDB_RISE_MAX)
        turns++;
    restore_interrupts(irq);
    gpio_set_pulls(pin, false, false);
    return turns;
}

void transport_feel_pins(uint16_t rise[AXSDB_FELT_PINS])
{
    static const uint8_t pins[AXSDB_FELT_PINS] = {PIN_CLK, PIN_DATA, PIN_DBG_EN, PIN_PB3, PIN_RST_N};

    if (!ready)
        return;
    transport_set_pins(AXSDB_MASK_PB3);     /* debug off, and the data line without its pull-up */
    for (unsigned i = 0; i < AXSDB_FELT_PINS; i++)
        rise[i] = rise_time(pins[i]);
    transport_set_pins(AXSDB_MASK_PB3);
}

const char *transport_disconnect(void)
{
    if (!ready)
        return "transport is not initialized";
    stop_pio();
    /* RST_N inactive, DBG_EN low, open-drain controls released, LEDs off. */
    apply_mask(AXSDB_MASK_RST_N | AXSDB_MASK_PB3);
    return NULL;
}

void transport_claim_leds(bool claimed)
{
    leds_claimed = claimed;
}

void transport_version(uint8_t *output, size_t *output_length)
{
    output[0] = AXSDB_PROTOCOL_VERSION;
    output[1] = SHELF_FW_MAJOR;
    output[2] = SHELF_FW_MINOR;
    output[3] = SHELF_FW_PATCH;
    output[4] = SHELF_FW_BUILD & 0xFF;
    output[5] = (SHELF_FW_BUILD >> 8) & 0xFF;
    output[6] = SHELF_BOARD_ID;
    *output_length = 7;
}

/* ── High-speed v2 operations ──────────────────────────────────────────── */

const char *transport_exchange(const uint8_t *tx, size_t tx_len,
                               uint8_t expected_replies, uint16_t timeout_clocks,
                               uint8_t *rx, size_t *rx_len)
{
    const char *err;

    if (!ready)
        return "transport is not initialized";
    if (expected_replies != 0xFFu && expected_replies > 16u)
        return "invalid expected reply count";

    start_fast_session();
    err = fast_exchange_active(tx, tx_len, expected_replies, timeout_clocks, rx, rx_len);
    finish_operation();
    return err;
}

const char *transport_batch(const uint8_t *cmds, size_t cmds_len,
                            uint8_t *out, size_t out_cap, size_t *out_len)
{
    size_t pos = 0u, out_pos = 0u;
    const char *err = NULL;

    if (!ready)
        return "transport is not initialized";
    if (!cmds && cmds_len)
        return "invalid batch payload";

    start_fast_session();
    while (pos < cmds_len) {
        uint8_t tx_len, ctrl, exp_rx;
        uint8_t rx[16];
        size_t got = 0u, emit;
        bool check_ack, omit;

        if (pos + 2u > cmds_len) {
            err = "truncated batch header";
            break;
        }
        tx_len = cmds[pos++];
        ctrl = cmds[pos++];
        if (!tx_len || tx_len > AXSDB_MAX_SEND_BYTES || pos + tx_len > cmds_len) {
            err = "invalid batch command length";
            break;
        }
        exp_rx = ctrl & AXSDB_BATCH_COUNT_MASK;
        check_ack = (ctrl & AXSDB_BATCH_CHECK_ACK) != 0u;
        omit = (ctrl & AXSDB_BATCH_OMIT_REPLY) != 0u;
        if (check_ack && exp_rx == 0u) {
            err = "batch check-ack requires at least one reply byte";
            break;
        }

        err = fast_exchange_active(&cmds[pos], tx_len, exp_rx,
                                   AXSDB_REPLY_TIMEOUT_CLKS, rx, &got);
        pos += tx_len;
        if (err)
            break;

        if (check_ack) {
            if (rx[got - 1u] != 0x01u) {
                err = "unexpected batch command ack";
                break;
            }
            emit = omit ? 0u : (got - 1u);
        } else {
            emit = omit ? 0u : got;
        }

        if (out_pos + emit > out_cap) {
            err = "batch response overflow";
            break;
        }
        for (size_t i = 0; i < emit; i++)
            out[out_pos++] = rx[i];
    }
    finish_operation();
    if (!err && out_len)
        *out_len = out_pos;
    return err;
}

const char *transport_read_code(uint16_t addr, uint16_t length, uint8_t *out)
{
    uint8_t saved_pc_h = 0, saved_pc_l = 0, saved_acc = 0, saved_codeconfig = 0;
    const char *err = NULL;

    if (!ready)
        return "transport is not initialized";
    if (!length || length > AXSDB_BIN_MAX_PAYLOAD || (uint32_t)addr + (uint32_t)length > 0x10000u)
        return "invalid code read range";

    start_fast_session();
    err = ax_cmd1(AX_OP_READ_PC_H, &saved_pc_h);
    if (!err)
        err = ax_cmd1(AX_OP_READ_PC_L, &saved_pc_l);
    if (!err)
        err = ax_read_direct(AX_SFR_ACC, &saved_acc);
    if (!err)
        err = ax_read_direct(AX_SFR_CODECONFIG, &saved_codeconfig);
    if (err) {
        finish_operation();
        return err;
    }

    /* Clear XRAML8 (bits 3:0) and invalidate code cache (bit 4) so fresh flash
     * writes are never masked by stale cache lines. */
    err = ax_write_direct(AX_SFR_CODECONFIG, (uint8_t)((saved_codeconfig & 0xF0u) | 0x10u));

    /* On AX8052 silicon, OP_WRITE_PC_L buffers the low byte and OP_WRITE_PC_H
     * commits the 16-bit PC, while debug-injected MOVC A,@A+PC (0x83) reads
     * CODE[PC] directly without needing ACC cleared between bytes. */
    for (uint16_t i = 0; !err && i < length; i++) {
        uint16_t cur = (uint16_t)(addr + i);
        err = ax_cmd2_ack(AX_OP_WRITE_PC_L, (uint8_t)(cur & 0xFFu));
        if (!err)
            err = ax_cmd2_ack(AX_OP_WRITE_PC_H, (uint8_t)(cur >> 8));
        if (!err)
            err = ax_exec1_ack(0x83u);                /* MOVC A, @A+PC */
        if (!err)
            err = ax_exec2_val(0xF5u, AX_SFR_WBTEST, &out[i]);
        if ((i & 31u) == 31u)
            tud_task();
    }

    /* Best-effort register restore even on error. */
    {
        const char *r1 = ax_write_direct(AX_SFR_ACC, saved_acc);
        const char *r2 = ax_cmd2_ack(AX_OP_WRITE_PC_L, saved_pc_l);
        const char *r3 = ax_cmd2_ack(AX_OP_WRITE_PC_H, saved_pc_h);
        const char *r4 = ax_write_direct(AX_SFR_CODECONFIG, saved_codeconfig);
        if (!err)
            err = r1 ? r1 : (r2 ? r2 : (r3 ? r3 : r4));
    }
    finish_operation();
    return err;
}

const char *transport_read_xram(uint16_t addr, uint16_t length, uint8_t *out)
{
    uint8_t dps = 0, dpl_reg, dph_reg, saved_dpl = 0, saved_dph = 0, saved_acc = 0;
    const char *err = NULL;

    if (!ready)
        return "transport is not initialized";
    if (!length || length > AXSDB_BIN_MAX_PAYLOAD || (uint32_t)addr + (uint32_t)length > 0x10000u)
        return "invalid xram read range";

    start_fast_session();
    err = ax_read_direct(AX_SFR_DPS, &dps);
    dpl_reg = (dps & 1u) ? AX_SFR_DPL1 : AX_SFR_DPL;
    dph_reg = (dps & 1u) ? AX_SFR_DPH1 : AX_SFR_DPH;
    if (!err)
        err = ax_read_direct(dpl_reg, &saved_dpl);
    if (!err)
        err = ax_read_direct(dph_reg, &saved_dph);
    if (!err)
        err = ax_read_direct(AX_SFR_ACC, &saved_acc);
    if (err) {
        finish_operation();
        return err;
    }

    err = ax_exec3_ack(0x90u, (uint8_t)(addr >> 8), (uint8_t)(addr & 0xFFu));
    for (uint16_t i = 0; !err && i < length; i++) {
        err = ax_exec1_ack(0xE0u);                        /* MOVX A, @DPTR */
        if (!err)
            err = ax_exec2_val(0xF5u, AX_SFR_WBTEST, &out[i]);
        if (!err && i + 1u < length)
            err = ax_exec1_ack(0xA3u);                    /* INC DPTR */
        if ((i & 31u) == 31u)
            tud_task();
    }

    {
        const char *r1 = ax_write_direct(dpl_reg, saved_dpl);
        const char *r2 = ax_write_direct(dph_reg, saved_dph);
        const char *r3 = ax_write_direct(AX_SFR_ACC, saved_acc);
        if (!err)
            err = r1 ? r1 : (r2 ? r2 : r3);
    }
    finish_operation();
    return err;
}

const char *transport_write_xram(uint16_t addr, const uint8_t *data, uint16_t length)
{
    uint8_t dps = 0, dpl_reg, dph_reg, saved_dpl = 0, saved_dph = 0, saved_acc = 0;
    const char *err = NULL;
    int last_acc = -1;

    if (!ready)
        return "transport is not initialized";
    if (!data || !length || (uint32_t)addr + (uint32_t)length > 0x10000u)
        return "invalid xram write range";

    start_fast_session();
    err = ax_read_direct(AX_SFR_DPS, &dps);
    dpl_reg = (dps & 1u) ? AX_SFR_DPL1 : AX_SFR_DPL;
    dph_reg = (dps & 1u) ? AX_SFR_DPH1 : AX_SFR_DPH;
    if (!err)
        err = ax_read_direct(dpl_reg, &saved_dpl);
    if (!err)
        err = ax_read_direct(dph_reg, &saved_dph);
    if (!err)
        err = ax_read_direct(AX_SFR_ACC, &saved_acc);
    if (err) {
        finish_operation();
        return err;
    }

    err = ax_exec3_ack(0x90u, (uint8_t)(addr >> 8), (uint8_t)(addr & 0xFFu));
    for (uint16_t i = 0; !err && i < length; i++) {
        if (data[i] != last_acc) {
            err = ax_exec2_ack(0x74u, data[i]);           /* MOV A, #imm */
            last_acc = data[i];
        }
        if (!err)
            err = ax_exec1_ack(0xF0u);                    /* MOVX @DPTR, A */
        if (!err && i + 1u < length)
            err = ax_exec1_ack(0xA3u);                    /* INC DPTR */
        if ((i & 31u) == 31u)
            tud_task();
    }

    {
        const char *r1 = ax_write_direct(dpl_reg, saved_dpl);
        const char *r2 = ax_write_direct(dph_reg, saved_dph);
        const char *r3 = ax_write_direct(AX_SFR_ACC, saved_acc);
        if (!err)
            err = r1 ? r1 : (r2 ? r2 : r3);
    }
    finish_operation();
    return err;
}

const char *transport_read_iram(uint8_t addr, uint16_t length, uint8_t *out)
{
    const char *err = NULL;
    uint16_t i = 0u;

    if (!ready)
        return "transport is not initialized";
    if (!length || (uint32_t)addr + (uint32_t)length > 0x100u)
        return "invalid iram read range";

    start_fast_session();
    /* Lower 128 bytes use direct addressing without disturbing R0. */
    while (!err && i < length && (uint16_t)addr + i < 0x80u) {
        err = ax_read_direct((uint8_t)(addr + i), &out[i]);
        i++;
    }

    if (!err && i < length) {
        uint8_t psw = 0, r0_addr, saved_r0 = 0;
        err = ax_read_direct(AX_SFR_PSW, &psw);
        r0_addr = psw & 0x18u;
        if (!err)
            err = ax_read_direct(r0_addr, &saved_r0);
        if (!err) {
            err = ax_exec2_ack(0x78u, (uint8_t)(addr + i)); /* MOV R0, #start */
            for (; !err && i < length; i++) {
                err = ax_exec2_val(0x86u, AX_SFR_WBTEST, &out[i]); /* MOV WBTEST, @R0 */
                if (!err && i + 1u < length)
                    err = ax_exec1_ack(0x08u);                     /* INC R0 */
            }
            {
                const char *r = ax_write_direct(r0_addr, saved_r0);
                if (!err)
                    err = r;
            }
        }
    }
    finish_operation();
    return err;
}

const char *transport_write_iram(uint8_t addr, const uint8_t *data, uint16_t length)
{
    const char *err = NULL;
    uint16_t i = 0u;

    if (!ready)
        return "transport is not initialized";
    if (!data || !length || (uint32_t)addr + (uint32_t)length > 0x100u)
        return "invalid iram write range";

    start_fast_session();
    while (!err && i < length && (uint16_t)addr + i < 0x80u) {
        err = ax_write_direct((uint8_t)(addr + i), data[i]);
        i++;
    }

    if (!err && i < length) {
        uint8_t psw = 0, r0_addr, saved_r0 = 0;
        err = ax_read_direct(AX_SFR_PSW, &psw);
        r0_addr = psw & 0x18u;
        if (!err)
            err = ax_read_direct(r0_addr, &saved_r0);
        if (!err) {
            err = ax_exec2_ack(0x78u, (uint8_t)(addr + i)); /* MOV R0, #start */
            for (; !err && i < length; i++) {
                err = ax_exec2_ack(0x76u, data[i]);          /* MOV @R0, #imm */
                if (!err && i + 1u < length)
                    err = ax_exec1_ack(0x08u);               /* INC R0 */
            }
            {
                const char *r = ax_write_direct(r0_addr, saved_r0);
                if (!err)
                    err = r;
            }
        }
    }
    finish_operation();
    return err;
}

const char *transport_read_sfr(uint8_t addr, uint8_t length, uint8_t *out)
{
    const char *err = NULL;

    if (!ready)
        return "transport is not initialized";
    if (addr < 0x80u || !length || (uint16_t)addr + (uint16_t)length > 0x100u)
        return "invalid sfr read range";

    start_fast_session();
    for (uint8_t i = 0; !err && i < length; i++)
        err = ax_read_direct((uint8_t)(addr + i), &out[i]);
    finish_operation();
    return err;
}

const char *transport_write_sfr(uint8_t addr, const uint8_t *data, uint8_t length)
{
    const char *err = NULL;

    if (!ready)
        return "transport is not initialized";
    if (!data || addr < 0x80u || !length || (uint16_t)addr + (uint16_t)length > 0x100u)
        return "invalid sfr write range";

    start_fast_session();
    for (uint8_t i = 0; !err && i < length; i++)
        err = ax_write_direct((uint8_t)(addr + i), data[i]);
    finish_operation();
    return err;
}

const char *transport_flash_erase_page(uint16_t addr)
{
    const char *err;

    if (!ready)
        return "transport is not initialized";
    if (addr & 0x03FFu)
        return "a flash page address must be 1 KiB aligned";

    start_fast_session();
    err = ax_require_flash_unlocked();
    if (!err)
        err = ax_write_direct(AX_SFR_NVADDR1, (uint8_t)(addr >> 8));
    if (!err)
        err = ax_write_direct(AX_SFR_NVADDR0, (uint8_t)(addr & 0xFFu));
    if (!err)
        err = ax_write_direct(AX_SFR_NVDATA1, 0u);
    if (!err)
        err = ax_write_direct(AX_SFR_NVDATA0, 0u);
    if (!err)
        err = ax_write_direct(AX_SFR_NVSTATUS, AX_NV_CMD_PAGE_ERASE);
    if (!err)
        err = ax_wait_flash();
    finish_operation();
    return err;
}

const char *transport_flash_program(uint16_t addr, const uint8_t *data,
                                    uint16_t length, uint16_t *written_out)
{
    uint8_t saved_codeconfig = 0;
    const char *err = NULL;
    uint16_t written = 0u;
    bool has_data = false;
    int last_ah = -1, last_dh = -1, last_dl = -1;

    if (!ready)
        return "transport is not initialized";
    if ((addr & 1u) || (length & 1u) || (uint32_t)addr + (uint32_t)length > 0x10000u)
        return "flash words require an even address and even byte count";

    for (uint16_t i = 0; i < length; i += 2u) {
        if (data[i] != 0xFFu || data[i + 1u] != 0xFFu) {
            has_data = true;
            break;
        }
    }
    if (!has_data) {
        if (written_out)
            *written_out = 0u;
        return NULL;
    }

    start_fast_session();
    err = ax_require_flash_unlocked();
    if (!err)
        err = ax_read_direct(AX_SFR_CODECONFIG, &saved_codeconfig);
    if (err) {
        finish_operation();
        return err;
    }

    err = ax_write_direct(AX_SFR_CODECONFIG, 0xD0u);
    for (uint16_t offset = 0; !err && offset < length; offset += 2u) {
        uint8_t lo = data[offset];
        uint8_t hi = data[offset + 1u];
        uint16_t current;
        uint8_t ah, al;

        if (lo == 0xFFu && hi == 0xFFu)
            continue;
        current = (uint16_t)(addr + offset);
        ah = (uint8_t)(current >> 8);
        al = (uint8_t)(current & 0xFFu);

        if (ah != last_ah) {
            err = ax_write_direct(AX_SFR_NVADDR1, ah);
            last_ah = ah;
        }
        if (!err)
            err = ax_write_direct(AX_SFR_NVADDR0, al);
        if (!err && hi != last_dh) {
            err = ax_write_direct(AX_SFR_NVDATA1, hi);
            last_dh = hi;
        }
        if (!err && lo != last_dl) {
            err = ax_write_direct(AX_SFR_NVDATA0, lo);
            last_dl = lo;
        }
        if (!err)
            err = ax_write_direct(AX_SFR_NVSTATUS, AX_NV_CMD_WORD_WRITE);
        if (!err)
            err = ax_wait_flash();
        if (!err)
            written++;
        if ((written & 15u) == 0u)
            tud_task();
    }

    {
        const char *r = ax_write_direct(AX_SFR_CODECONFIG, saved_codeconfig);
        if (!err)
            err = r;
    }
    finish_operation();
    if (!err && written_out)
        *written_out = written;
    return err;
}

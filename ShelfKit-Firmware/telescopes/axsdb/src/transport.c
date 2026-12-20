#include "transport.h"

#include "axsdb.pio.h"
#include "board_config.h"
#include "hardware/clocks.h"
#include "hardware/gpio.h"
#include "hardware/pio.h"
#include "libmftypes.h"
#include "pico/stdlib.h"
#include "pico/time.h"
#include "shelfboard.h"
#include "shelfver.h"
#include "tusb.h"

static PIO pio = pio0;
static uint sm_send, sm_read, sm_idle;
static uint offset_send, offset_read, offset_idle;
static pio_sm_config config_send, config_read, config_idle;
static bool ready;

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

static bool put_word(uint sm, uint32_t value)
{
    absolute_time_t deadline = make_timeout_time_ms(AXSDB_PIO_TIMEOUT_MS);

    while (pio_sm_is_tx_fifo_full(pio, sm)) {
        if (time_reached(deadline))
            return false;
        tud_task();
    }
    pio_sm_put(pio, sm, value);
    return true;
}

static bool get_word(uint sm, uint32_t *value)
{
    absolute_time_t deadline = make_timeout_time_ms(AXSDB_PIO_TIMEOUT_MS);

    while (pio_sm_is_rx_fifo_empty(pio, sm)) {
        if (time_reached(deadline))
            return false;
        tud_task();
    }
    *value = pio_sm_get(pio, sm);
    return true;
}

static const char *operation_error(const char *message)
{
    finish_operation();
    return message;
}

const char *transport_init(void)
{
    float divider;

    ready = false;
    init_input(PIN_CLK);
    init_input(PIN_DATA);
    init_input(PIN_DATA_PULL);
    init_input(PIN_PB3);
    init_output(PIN_RST_N, true);
    init_output(PIN_DBG_EN, false);
    init_output(PIN_LED_GREEN, false);
    init_output(PIN_LED_RED, false);
    apply_mask(AXSDB_MASK_RST_N);

    if (!pio_can_add_program(pio, &axsdb_send_program) ||
        !pio_can_add_program(pio, &axsdb_read_program) ||
        !pio_can_add_program(pio, &axsdb_idle_program))
        return "PIO program memory is unavailable";
    offset_send = pio_add_program(pio, &axsdb_send_program);
    offset_read = pio_add_program(pio, &axsdb_read_program);
    offset_idle = pio_add_program(pio, &axsdb_idle_program);

    sm_send = pio_claim_unused_sm(pio, false);
    sm_read = pio_claim_unused_sm(pio, false);
    sm_idle = pio_claim_unused_sm(pio, false);
    if (sm_send == (uint)-1 || sm_read == (uint)-1 || sm_idle == (uint)-1)
        return "PIO state machines are unavailable";

    divider = (float)clock_get_hz(clk_sys) / (float)AXSDB_SM_HZ;
    if (divider < 1.0f)
        return "system clock is too slow for the debug wire";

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

    pio_sm_set_enabled(pio, sm_send, false);
    pio_sm_set_enabled(pio, sm_read, false);
    pio_sm_set_enabled(pio, sm_idle, false);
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

const char *transport_set_pins(uint8_t mask)
{
    if (!ready)
        return "transport is not initialized";
    stop_pio();
    apply_mask(mask);
    return NULL;
}

const char *transport_disconnect(void)
{
    if (!ready)
        return "transport is not initialized";
    stop_pio();
    /* RST_N inactive, DBG_EN low, open-drain controls released, LEDs off. */
    apply_mask(AXSDB_MASK_RST_N);
    return NULL;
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

#include <string.h>
#include "pico/unique_id.h"
#include "tusb.h"

/* TinyUSB's development VID/PID pair; replace both for a distributed product. */
#define USB_VID     0xCAFE
#define USB_PID     0x4014
#define USB_BCD     0x0200

enum { ITF_CDC = 0, ITF_CDC_DATA, ITF_TOTAL };
#define EP_CDC_NOTIF   0x81
#define EP_CDC_OUT     0x02
#define EP_CDC_IN      0x82
#define CONFIG_TOTAL_LEN (TUD_CONFIG_DESC_LEN + TUD_CDC_DESC_LEN)

enum { STR_LANG, STR_MANUF, STR_PRODUCT, STR_SERIAL, STR_CDC };

static const tusb_desc_device_t desc_device = {
    .bLength = sizeof(tusb_desc_device_t),
    .bDescriptorType = TUSB_DESC_DEVICE,
    .bcdUSB = USB_BCD,
    .bDeviceClass = TUSB_CLASS_MISC,
    .bDeviceSubClass = MISC_SUBCLASS_COMMON,
    .bDeviceProtocol = MISC_PROTOCOL_IAD,
    .bMaxPacketSize0 = CFG_TUD_ENDPOINT0_SIZE,
    .idVendor = USB_VID,
    .idProduct = USB_PID,
    .bcdDevice = 0x0100,
    .iManufacturer = STR_MANUF,
    .iProduct = STR_PRODUCT,
    .iSerialNumber = STR_SERIAL,
    .bNumConfigurations = 1,
};

static const uint8_t desc_config[] = {
    TUD_CONFIG_DESCRIPTOR(1, ITF_TOTAL, 0, CONFIG_TOTAL_LEN, 0x00, 250),
    TUD_CDC_DESCRIPTOR(ITF_CDC, STR_CDC, EP_CDC_NOTIF, 8, EP_CDC_OUT, EP_CDC_IN, 64),
};

static const char *const strings[] = {
    [STR_MANUF] = "ShelfKit",
    [STR_PRODUCT] = "ShelfKit AXSDB (RP2350)",
    [STR_CDC] = "AXSDB debug wire bridge",
};

uint8_t const *tud_descriptor_device_cb(void)
{
    return (uint8_t const *)&desc_device;
}

uint8_t const *tud_descriptor_configuration_cb(uint8_t index)
{
    (void)index;
    return desc_config;
}

uint16_t const *tud_descriptor_string_cb(uint8_t index, uint16_t langid)
{
    static uint16_t buf[1 + 48];
    char serial[2 * PICO_UNIQUE_BOARD_ID_SIZE_BYTES + 1];
    const char *s;
    unsigned n, i;

    (void)langid;
    if (index == STR_LANG) {
        buf[1] = 0x0409;
        n = 1;
    } else {
        if (index == STR_SERIAL) {
            pico_get_unique_board_id_string(serial, sizeof(serial));
            s = serial;
        } else if (index < sizeof(strings) / sizeof(strings[0]) && strings[index]) {
            s = strings[index];
        } else {
            return NULL;
        }
        n = (unsigned)strlen(s);
        if (n > 48)
            n = 48;
        for (i = 0; i < n; i++)
            buf[1 + i] = (uint8_t)s[i];
    }
    buf[0] = (uint16_t)((TUSB_DESC_STRING << 8) | (2 * n + 2));
    return buf;
}

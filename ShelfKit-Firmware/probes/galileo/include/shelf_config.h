#ifndef SHELF_CONFIG_H
#define SHELF_CONFIG_H

/* Radio identity of this node. The three bytes on air are
 * {node id low, node id high, network id}; both ends must use the same network id. */
#define SHELF_NODE_ID       0x0001u     /* the hub is always SL_NODE_HUB */
#define SHELF_NET_ID        0x5A

/* 1 = switch the panel supply (U4 on PA5) on at boot and leave it on. It has NOTHING to do
 * with the radio: measured on hardware, PA5 only powers the e-paper panel, and PA2 (U5) is
 * never switched on (it is parked low at boot whatever this says). Leave it 0; the image
 * path powers the panel itself around each image. See Documentation/pa2-pa5-findings.md. */
#define SHELF_POWER_LINES   0

/* 1 (default) = the hub drives its own e-paper panel: the serial image command "D" (banner
 * show=1 bgshow=1) and the panel code in img_rx.c / epd.c. PB5 is both the serial RX and the
 * panel RST, so the picture is collected in the SPI flash and drawn while the host is quiet
 * (img_rx.c, README.md "Showing an image on the hub's own panel"). 0 = no panel: "D" answers
 * ERR cmd, the banner says show=0 bgshow=0 (so the server's hub display stays off), and the
 * panel rail is never switched on. */
#ifndef HUB_DISPLAY
#define HUB_DISPLAY         1
#endif

/* Which panel the hub starts on: 0 = the 2.6" of a Europa board, 1 = the 2.2" of a Callisto
 * board (epd.h EPD_PANEL_*). The host changes it with "E0" / "E1" (the server: Hubs > Panel). */
#ifndef HUB_PANEL
#define HUB_PANEL           0
#endif

/* 1 = reset the panel over SPI: epd_open() clears and sets RST_N, bit 0 of the IL0373's
 * panel setting (PSR, 0x00), which resets every register like the RST pin does. It comes on
 * top of the rail cycle. Because only the RST pin wakes the IL0373 from deep sleep (DSLP
 * 0x07), the hub then never sends DSLP: it ends a refresh with power off (POF 0x02) and cuts
 * the panel rail. */
#ifndef HUB_EPD_SOFT_RESET
#define HUB_EPD_SOFT_RESET  1
#endif

/* The green activity flashes (a tag polled, an image is starting). 1 = on at boot; the host
 * turns them off and on with "G0" / "G1" (the server's Settings > General > Hub LED). The
 * blue boot pulse and the red fatal-error blink are not affected. */
#ifndef SHELF_HUB_LED
#define SHELF_HUB_LED       1
#endif

#endif /* SHELF_CONFIG_H */

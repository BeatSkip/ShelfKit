# Connecting a hub

**Hubs > Add hub** starts with the type of hub. It fills in the usual port, speed, name and pins, which you
can change. The types are in [`hub_types.py`](../../ShelfKit-Server/shelfkit/hub_types.py).

| | USB | On a Raspberry Pi's pins | Over Wi-Fi |
|---|---|---|---|
| **Galileo**, for Europa (2.6") and Callisto (2.2") tags | with a 3.3 V serial adapter | any Pi with a 40-pin header | with an ESP32 as bridge |
| **Juno**, for Ganymede (7.4") tags | plug it in | Pi 4 or 5; an older Pi instead of a Galileo | with an ESP32 as bridge |
| **Voyager**, for Io (4.4" G1) tags | plug it in; never run on a real board | | |

**On a Pi's pins and over Wi-Fi are not tried on real hardware yet.** They are tested with simulated hubs.

## On a Raspberry Pi's pins

3.3 V only: never use the 5 V pins (2 and 4). Take the coin cell out of a board that the Pi powers, and
disconnect its USB adapter.

### Galileo (a Europa board)

| Pad on the board | Header pin | GPIO |
|---|---|---|
| +3V3 | 17 | |
| GND | 39 | |
| RX | 8 | 14 |
| TX | 10 | 15 |
| RST | 29 | 5 |
| PB3 | 31 | 6 |
| DBG ENA | 33 | 13 |
| CLK | 35 | 19 |
| DATA | 37 | 26 |
| DATA, through a 2.2 kΩ resistor | 36 | 16 |

The last four are the debug wire. They are only for writing the firmware from the Pi; RST and PB3 are
used for that too.

- **The serial port:** `sudo raspi-config` > Interface Options > Serial Port: login shell No, hardware Yes.
  Restart the Pi. It is `/dev/serial0`, and `/dev/ttyAMA0` on a Pi 5. The [installer](../../README.md#on-a-raspberry-pi-or-other-linux-computer)
  can do this for you.
- **Unreadable text, or a hub that never answers, on a Pi 3 or older:** `vcgencmd get_throttled` should say
  `0x0`. Otherwise the power supply is too weak: the Pi slows down, and its serial port with it. Use a better supply
  (5.1 V, 2.5 A). Or add `dtoverlay=miniuart-bt` to `/boot/firmware/config.txt` and restart: the hub then gets the
  Pi's steady serial port, and Bluetooth the other one, where it can stop working.
- **The first firmware:** add the hub, then **Overview > Firmware over the Raspberry Pi's pins**.
  **Check the wiring** only looks whether the chip answers. **Write firmware** erases the board and writes
  the bootloader and Galileo together, in one go. A board that still has its original firmware is locked: it is
  erased completely and reset first, which removes the original firmware and the factory calibration for good.
  If the RST wire does not restart it, the page asks you to take the power away for a few seconds, and goes on
  by itself after that. It needs `gcc` and `libc6-dev`, or it takes hours instead of 5 to 8 minutes.
- **Later updates:** the serial bootloader on the **Flash** screen is much faster.

### Juno (a CC2531 stick)

| On the stick | Header pin | GPIO |
|---|---|---|
| debug header pin 2 (3.3 V) | 1 | |
| debug header pin 1 (GND) | 25 | |
| IO 1 (RX) | 24, or **8** on a Pi before the 4 | 8, or **14** |
| IO 2 (TX) | 21, or **10** on a Pi before the 4 | 9, or **15** |

- **Never plug the stick into USB while the Pi powers it.**
- **Before the Pi 4** the header has one serial port, so it is a Galileo or a Juno. Switch the port on
  as for Galileo above; it is `/dev/serial0`. For both hubs, plug Juno into USB.
- **On a Pi 4 or 5** Juno has a serial port of its own, next to a Galileo's. Turn SPI off in `raspi-config`,
  add the line below to the end of `/boot/firmware/config.txt`, and restart. The installer can do this too.

  | Pi | Line | Port |
  |---|---|---|
  | 4 | `dtoverlay=uart4` | `/dev/ttyAMA4` |
  | 5 | `dtoverlay=uart3-pi5` | `/dev/ttyAMA3` |
- The Juno firmware must already be on it: these wires can't write it, a CC Debugger can.

## Over Wi-Fi

A small Wi-Fi board next to the hub passes the hub's serial line on over TCP. ShelfKit has no firmware for
that board. A serial-to-TCP bridge that others made should do, such as
[stream-server for ESPHome](https://github.com/oxan/esphome-stream-server). For an ESP32-C3, a start could be this (not tried):

```yaml
external_components:
  - source: github://oxan/esphome-stream-server

uart:
  id: hub_uart
  tx_pin: GPIO21        # to the hub's RX
  rx_pin: GPIO20        # to the hub's TX
  baud_rate: 115200
  rx_buffer_size: 2048

stream_server:
  uart_id: hub_uart
  port: 6638
  buffer_size: 2048
```

- **Wiring:** the board's TX to the hub's RX, its RX to the hub's TX, GND to GND, and 3.3 V for both. The hub's
  RESET and PB3 stay open.
- **In ShelfKit:** Add hub, the Wi-Fi type of your hub, then the board's address. The port is 6638 unless you changed it.
- **There is no password and no encryption.** Anyone on that network can use the hub. Never open the port to the internet.
- The hub can't be reset or flashed over it, and stays at 115200 baud. A lost connection is made again by itself.
- With **Juno**, keep the two antennas 10 cm or more apart and put your Wi-Fi on channel 1 or 6: both use 2.4 GHz.
- Another bridge works too when it passes on plain bytes. For one that speaks RFC 2217, pick **Another hub** and type
  `rfc2217://address:port`.

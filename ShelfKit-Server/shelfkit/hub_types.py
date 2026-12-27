"""The kinds of hub the Add hub window offers, with what each one needs and its usual settings.

Three ways in (`connect`): "usb" (a serial port), "pi" (the header pins of the Raspberry Pi ShelfKit
runs on) and "wifi" (a small Wi-Fi board, such as an ESP32, that passes the hub's serial line on over
TCP). The pins are those of Documentation/hub/README.md.
"""

from __future__ import annotations

import os
import re

from .serial_link import DEFAULT_BAUD

BRIDGE_PORT = 6638          # the default of ESPHome's stream-server
GALILEO_RESET, GALILEO_BOOT = "5", "6"      # the same wires as the debug wire's RESET_N and PB3

_GALILEO_TAGS = 'Europa (2.6") and Callisto (2.2") tags'
_JUNO_TAGS = 'Ganymede (7.4") tags'
_WIFI = ("The hub's TX, RX and GND go to a small Wi-Fi board that passes them on over the network. ShelfKit "
         "has no firmware for that board yet: use a serial-to-TCP bridge such as ESPHome's stream-server, "
         "set to 115200 baud. The connection has no password or encryption, so use it on your own network "
         "only. Reset and flashing do not work over it. Not tried with a real board yet.")

TYPES = (
    {"id": "galileo-usb", "group": "868 / 915 MHz", "connect": "usb", "board": "Galileo", "name": "Galileo",
     "title": 'Galileo on USB, for 2.6" and 2.2" tags',
     "tags": _GALILEO_TAGS,
     "text": "An 868/915 MHz hub: a Europa label board with the Galileo firmware, on a 3.3 V USB serial adapter. Wire the "
             "adapter's RTS to RESET and DTR to PB3, so that ShelfKit can reset and update the hub."},
    {"id": "galileo-pi", "group": "868 / 915 MHz", "connect": "pi", "board": "Galileo", "name": "Galileo (Pi)",
     "title": "Galileo on the Raspberry Pi's pins, for 2.6\" and 2.2\" tags",
     "tags": _GALILEO_TAGS, "reset": GALILEO_RESET, "boot": GALILEO_BOOT,
     "text": "The same board, wired to the header of the Raspberry Pi ShelfKit runs on. With the debug "
             "wires connected too, the hub's Overview can put the first firmware on it without an adapter.",
     "wires": [["RX", "GPIO14, pin 8"], ["TX", "GPIO15, pin 10"], ["RST", "GPIO5, pin 29"],
               ["PB3", "GPIO6, pin 31"], ["+3V3", "pin 17"], ["GND", "pin 39"],
               ["DBG ENA", "GPIO13, pin 33"], ["CLK", "GPIO19, pin 35"], ["DATA", "GPIO26, pin 37"],
               ["DATA, through 2.2 kΩ", "GPIO16, pin 36"]]},
    {"id": "galileo-wifi", "group": "868 / 915 MHz", "connect": "wifi", "board": "Galileo",
     "name": "Galileo (Wi-Fi)", "title": 'Galileo over Wi-Fi (ESP32), for 2.6" and 2.2" tags',
     "tags": _GALILEO_TAGS, "text": _WIFI},
    {"id": "juno-usb", "group": "2.4 GHz", "connect": "usb", "board": "Juno", "name": "Juno",
     "title": 'Juno USB stick, for 7.4" tags',
     "tags": _JUNO_TAGS,
     "text": "A 2.4 GHz hub: a CC2531 USB stick (the common Zigbee sniffer stick) with the Juno firmware. It needs no "
             "driver and no adapter. The firmware goes on once, with a CC Debugger."},
    {"id": "juno-pi", "group": "2.4 GHz", "connect": "pi", "board": "Juno", "name": "Juno (Pi)",
     "title": "Juno on the Raspberry Pi's pins, for 7.4\" tags",
     "tags": _JUNO_TAGS,
     "text": "The same stick on the header of the Raspberry Pi ShelfKit runs on. On a Pi 4 or 5 it "
             "can sit next to a Galileo; an older Pi has one serial port on its header, so there it is one or the other. Never plug the stick into USB while the Pi's 3.3 V powers it. The "
             "stick must already have the Juno firmware. Not tried with a real board yet.",
     "wires": [["IO 1 (RX)", "GPIO8, pin 24"], ["IO 2 (TX)", "GPIO9, pin 21"],
               ["debug pin 2 (3.3 V)", "pin 1"], ["debug pin 1 (GND)", "pin 25"]]},
    {"id": "juno-wifi", "group": "2.4 GHz", "connect": "wifi", "board": "Juno", "name": "Juno (Wi-Fi)",
     "title": 'Juno over Wi-Fi (ESP32), for 7.4" tags',
     "tags": _JUNO_TAGS,
     "text": _WIFI + " Keep the two antennas 10 cm or more apart: both use 2.4 GHz."},
    {"id": "voyager-usb", "group": "Other", "connect": "usb", "board": "Voyager", "name": "Voyager",
     "title": 'Voyager on USB, for older 4.4" G1 tags',
     "tags": 'Io (4.4") tags, which have no working firmware yet',
     "text": "A Pico 2 with a CC2500 radio. For experiments: this hub has never run on a real board. It shows up as two serial ports, and "
             "only one of them is the hub."},
    {"id": "other", "group": "Other", "connect": "usb", "board": None, "name": "",
     "title": "Another hub, on any serial port", "tags": "depends on the hub",
     "text": "Any board that speaks ShelfKit's hub protocol. You can also type a pyserial address, such as "
             "socket://host:port or rfc2217://host:port."},
)
BY_ID = {t["id"]: t for t in TYPES}
# Juno on a Pi with one serial port on its header: the pins a Galileo would have
JUNO_FIRST_UART = [["IO 1 (RX)", "GPIO14, pin 8"], ["IO 2 (TX)", "GPIO15, pin 10"]]

RE_HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|\[[0-9A-Fa-f:.]{2,45}\]")


def pi_generation(model: str | None) -> int | None:
    """5 for a Pi 5, 500 or Compute Module 5; None when it isn't a Pi or can't be told."""
    match = re.search(r"Raspberry Pi (?:Compute Module )?(\d+)", model or "")
    if not match:
        return None
    return int(match.group(1)[0])           # 400 and 500 are a 4 and a 5


def pi_port(type_id: str, model: str | None) -> tuple[str, str]:
    """(serial port, how to switch it on) for a hub on this Pi's header."""
    generation = pi_generation(model)
    if type_id == "galileo-pi" or generation not in (4, 5):
        # a Pi 5's /dev/serial0 is its separate debug connector, not the header
        return ("/dev/ttyAMA0" if generation == 5 else "/dev/serial0",
                "Run sudo raspi-config, Interface Options, Serial Port: login shell No, hardware Yes. Then restart the Pi.")
    overlay, port = ("uart3-pi5", "/dev/ttyAMA3") if generation == 5 else ("uart4", "/dev/ttyAMA4")
    return port, (f"Add the line dtoverlay={overlay} at the end of /boot/firmware/config.txt, turn SPI off in "
                  "sudo raspi-config, and restart the Pi.")


def bridge_url(host: str, port) -> str:
    """socket://host:port, or ValueError with a message for the user."""
    host = str(host or "").strip()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if not RE_HOST.fullmatch(host):
        raise ValueError("Type the address of the Wi-Fi bridge, such as 192.168.1.50 or hub.local")
    try:
        number = int(BRIDGE_PORT if port in (None, "") else port)
    except (TypeError, ValueError):
        number = 0
    if not 1 <= number <= 65535:
        raise ValueError("The TCP port is a number from 1 to 65535")
    return f"socket://{host}:{number}"


def listing(model: str | None) -> list[dict]:
    """The types for the page, each with its default port, speed and pins on this computer."""
    out = []
    for entry in TYPES:
        item = {"reset": "", "boot": "", "wires": [], **entry, "baud": DEFAULT_BAUD, "port": "",
                "problem": None, "setup": None}
        if entry["connect"] == "wifi":
            item["port"] = str(BRIDGE_PORT)
        elif entry["connect"] == "pi" and not model:
            item["problem"] = "Only when ShelfKit itself runs on a Raspberry Pi."
        elif entry["connect"] == "pi":
            port, how = pi_port(entry["id"], model)
            item["port"] = port
            item["setup"] = None if os.path.exists(port) else f"{port} is not there yet. {how}"
            if entry["id"] == "juno-pi" and port == "/dev/serial0":
                item["wires"] = JUNO_FIRST_UART + entry["wires"][2:]
        out.append(item)
    return out

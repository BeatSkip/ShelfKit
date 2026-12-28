#!/usr/bin/env python3
"""Adding a hub by its type (shelfkit/hub_types.py): USB, a Raspberry Pi's pins, a Wi-Fi bridge.

    python ShelfKit-Server/tests/hub_types_test.py

No hardware. The Wi-Fi bridge is a TCP server on this computer with a hub that answers behind it, the
Pi's pins are a made-up gpiod, and the chip on the debug wire is axsdb_sim.py's.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import axsdb_gpio_test as wire  # noqa: E402 - it also puts the tooling folder on sys.path
import gpio_test  # noqa: E402
from axsdb_tool import image as image_mod, protocol as p  # noqa: E402
from shelfkit import app as app_mod, axsdb_gpio, gpio_config, gpio_lines, hub_types, serial_link, webapp  # noqa: E402
from shelfkit.app import App  # noqa: E402
from shelfkit.serial_link import PortSpec  # noqa: E402
from shelfkit.store import Store  # noqa: E402

FAILED: list[str] = []
PI4, PI5 = "Raspberry Pi 4 Model B Rev 1.4", "Raspberry Pi 5 Model B Rev 1.0"
BANNER = "*** ShelfKit hub, node 0001 net 5a dump=1 batch=1 show=0 board=a1 fastbaud=460800 radio=0 fw=1.2.0-91"


def check(what: str, ok, detail=None) -> None:
    print(("ok    " if ok else "FAIL  ") + what + ("" if ok or detail is None else f"  <<< {detail}"))
    if not ok:
        FAILED.append(what)


def wait_for(ready, timeout: float = 8.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end and not ready():
        time.sleep(0.02)
    return bool(ready())


class Bridge:
    """A serial-to-TCP bridge with a Galileo behind it. `silent`: the network is gone, but nobody
    has told the other side."""

    def __init__(self) -> None:
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.clients: list[socket.socket] = []
        self.got: list[str] = []
        self.silent = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            self.clients.append(client)
            threading.Thread(target=self._serve, args=(client, self.silent), daemon=True).start()

    def _serve(self, client, _was_silent) -> None:
        buf = b""
        try:
            while chunk := client.recv(100):
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    text = line.decode().strip()
                    self.got.append(text)
                    answer = {"P": "PONG", "V": BANNER}.get(text, "OK")
                    if not self.silent:
                        client.sendall(answer.encode() + b"\r\n")
        except OSError:
            pass

    def drop(self) -> None:
        for client in self.clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            client.close()
        self.clients.clear()


class Quiet:
    """A serial port that opens and says nothing."""
    is_open = dtr = rts = False
    baudrate = 115200
    in_waiting = 0

    def open(self):
        self.is_open = True

    def close(self):
        self.is_open = False

    def flush(self):
        pass

    def write(self, data):
        return len(data)

    def read(self, _n=1):
        time.sleep(0.01)
        return b""


def call(base: str, method: str, path: str, body=None):
    request = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def the_list() -> None:
    for model, want in ((PI4, 4), (PI5, 5), ("Raspberry Pi 3 Model B Plus Rev 1.3", 3), ("Raspberry Pi 400 Rev 1.0", 4),
                        ("Raspberry Pi 500 Rev 1.0", 5), ("Raspberry Pi Compute Module 5 Rev 1.0", 5),
                        ("Raspberry Pi Zero 2 W Rev 1.0", None), (None, None)):
        check(f"{model}: {want}", hub_types.pi_generation(model) == want)
    here = {t["id"]: t for t in hub_types.listing(None)}
    check("every type says what it is", all(t["title"] and t["text"] and t["tags"] and t["baud"] == 115200
                                            for t in here.values()))
    check("every default name fits", all(len(t["name"]) <= 24 for t in here.values()))
    check("the Pi's pins need a Pi", here["galileo-pi"]["problem"] and not here["galileo-usb"]["problem"])
    three = {t["id"]: t for t in hub_types.listing("Raspberry Pi 3 Model B Rev 1.2")}
    check("a Pi 3 can have a Galileo or a Juno on its one serial port", not three["juno-pi"]["problem"]
          and three["galileo-pi"]["port"] == three["juno-pi"]["port"] == "/dev/serial0")
    check("with the Juno's wires on that port", dict(three["juno-pi"]["wires"]) == {
        "IO 1 (RX)": "GPIO14, pin 8", "IO 2 (TX)": "GPIO15, pin 10", "debug pin 2 (3.3 V)": "pin 1",
        "debug pin 1 (GND)": "pin 25"} and "raspi-config" in three["juno-pi"]["setup"])
    four, five = ({t["id"]: t for t in hub_types.listing(m)} for m in (PI4, PI5))
    check("a Pi 4's Juno has its own pins", dict(four["juno-pi"]["wires"])["IO 1 (RX)"] == "GPIO8, pin 24")
    check("the serial ports of a Pi 4", (four["galileo-pi"]["port"], four["juno-pi"]["port"])
          == ("/dev/serial0", "/dev/ttyAMA4"))
    check("and of a Pi 5", (five["galileo-pi"]["port"], five["juno-pi"]["port"]) == ("/dev/ttyAMA0", "/dev/ttyAMA3"))
    check("a port that is not there says how to switch it on", "uart4" in (four["juno-pi"]["setup"] or ""))
    pins = wire.gt.GpioPins()
    check("the hub's RESET and BOOT are the debug wire's", (four["galileo-pi"]["reset"], four["galileo-pi"]["boot"])
          == (str(pins.reset), str(pins.pb3)))
    header = {name: f"GPIO{gpio}, pin {wire.gt.HEADER_PIN[gpio]}" for name, gpio in pins.items()}
    wires = dict(four["galileo-pi"]["wires"])
    check("the wiring in the window is the code's", (wires["RST"], wires["PB3"], wires["DBG ENA"], wires["CLK"], wires["DATA"],
                                                     wires["DATA, through 2.2 kΩ"])
          == tuple(header[k] for k in ("reset", "pb3", "dbg_en", "clk", "data", "pull")), wires)


def addresses() -> None:
    check("a bridge address", hub_types.bridge_url(" hub.local ", "") == "socket://hub.local:6638")
    check("IPv6 too", hub_types.bridge_url("fe80::1", 23) == "socket://[fe80::1]:23")
    for host, port in (("", 1), ("a b", 1), ("x/y", 1), ("x?logging=debug", 1), ("ok", 0), ("ok", "x"), ("ok", 70000), ("u@h", 1)):
        try:
            hub_types.bridge_url(host, port)
            check(f"{host!r} port {port!r} is refused", False)
        except ValueError:
            pass


def two_names(tmp: Path) -> None:
    """Linux: /dev/serial/by-id/... is a link to /dev/ttyACM0. They are one port."""
    link = "/dev/serial/by-id/usb-ShelfKit_ShelfKit_Juno__CC2531__JUNO-00124B001CD4A8B5-if00"
    real = os.path.realpath
    with mock.patch.object(serial_link.os.path, "realpath", lambda p, **k: "/dev/ttyACM0" if p == link
                           else p if str(p).startswith("/dev/") else real(p, **k)):
        check("a by-id name and its device are one port",
              serial_link.port_id(link) == serial_link.port_id("/dev/ttyACM0") != serial_link.port_id("/dev/ttyACM1"))
        store = Store(tmp / "names.db")
        store.set_setting(app_mod.HUBS_SETTING, [{"key": "c", "name": "Juno"}])
        store.set_setting("pane.c.port", link)
        app = App([PortSpec("A", "/dev/ttyACM0", guessed=True), PortSpec("B", "")], store=store)
        added = [p for p in app.panes.values() if p.spec.port == link]
        check("a hub's own port is not listed again as a debug port", added and not app.panes["a"].spec.port)
        check("the page gets both names", added and (added[0].state()["port"], added[0].state()["device"])
              == (link, "/dev/ttyACM0"))


def renumbered(tmp: Path) -> None:
    """Linux numbers /dev/ttyACM* afresh at every start: a stored number can be another hub's stick by then."""
    one, two = (f"/dev/serial/by-id/usb-Juno-{n}-if00" for n in "12")
    links = {one: "/dev/ttyACM2", two: "/dev/ttyACM0", "/dev/serial/by-path/usb-1.2": "/dev/ttyACM0",
             "/dev/serial/by-path/usb-1.4": "/dev/ttyACM2"}
    ports = [SimpleNamespace(device=d, vid=1, pid=2, serial_number=s) for d, s in (("/dev/ttyACM0", "2"), ("/dev/ttyACM2", "1"))]
    opened: list[str] = []

    def fake_open(worker) -> None:
        opened.append(worker.spec.port)
        worker.error, worker.ser = None, Quiet()
        worker.ser.is_open = True

    listing = lambda f: [n.rpartition("/")[2] for n in links if n.startswith(str(f) + "/")]  # noqa: E731
    real, isdir, listdir = os.path.realpath, os.path.isdir, os.listdir
    dev = lambda p: str(p).startswith("/dev/")  # noqa: E731
    with (mock.patch.object(os.path, "realpath", lambda p, **k: links.get(p, p) if dev(p) else real(p, **k)),
          mock.patch.object(os.path, "isdir", lambda f: bool(listing(f)) if dev(f) else isdir(f)),
          mock.patch.object(os, "listdir", lambda f=".": listing(f) if dev(f) else listdir(f)),
          mock.patch.object(serial_link.list_ports, "comports", lambda *a, **k: ports),
          mock.patch.object(serial_link.SerialWorker, "open", fake_open),
          mock.patch.object(serial_link.SerialWorker, "close", lambda w: setattr(w, "ser", None))):
        check("a number becomes the board's own name", serial_link.lasting_name("/dev/ttyACM0") == two)
        for port in (one, "/dev/serial0", "COM3", "socket://x:1", "", "/dev/ttyACM9"):
            check(f"{port or 'no port'} keeps its name", serial_link.lasting_name(port) == port)
        ports[0].serial_number = "1"
        check("boards with the same name go by their socket",
              serial_link.lasting_name("/dev/ttyACM0") == "/dev/serial/by-path/usb-1.2")
        ports[0].serial_number = "2"

        store = Store(tmp / "renumbered.db")
        store.set_setting(app_mod.HUBS_SETTING, [{"key": "c", "name": "Hub 2"}, {"key": "d", "name": "Hub 3"}])
        store.set_setting("pane.c.port", "/dev/ttyACM2")
        store.set_setting("pane.d.port", one)
        app = App([PortSpec("A", ""), PortSpec("B", "")], store=store)
        c, d = app.panes["c"], app.panes["d"]
        app.open_pane("c")                   # the number, first
        check("the hub that knows the stick by name goes first", not c.worker.is_open and not opened)
        check("and the other says why", "same device as Hub 3" in c.worker.status, c.worker.status)
        app.open_pane("d")
        app.open_pane("c")
        check("one stick is opened once", opened == [one] and d.worker.is_open and not c.worker.is_open, opened)
        check("what was stored for the refused hub is kept", store.setting("pane.c.port") == "/dev/ttyACM2")
        app.open_pane("c", "/dev/ttyACM0")
        check("on its own stick it opens, stored by name", c.worker.is_open and store.setting("pane.c.port") == two)
        app.open_pane("c", "/dev/ttyACM0")
        check("asked again by number it stays open", opened == [one, two], opened)


def every_interface(tmp: Path) -> None:
    """0.0.0.0 is IPv4 and IPv6, and over IPv6 only this network."""
    near = webapp.on_this_network
    own = "2001:db8:1:2::10"
    for peer, ok in (("::1", True), ("fe80::1%wlan0", True), ("fd00::5", True), ("2001:db8:1:2:aaaa::1", True),
                     ("2001:db8:1:3::1", False), ("2606:4700::1111", False)):
        check(f"{peer} {'gets in' if ok else 'is refused'}", near(peer, own) is ok)
    app = App([PortSpec("A", ""), PortSpec("B", "")], store=Store(tmp / "six.db"))
    server = webapp.serve(app, "0.0.0.0", 0)
    port = server.server_address[1]
    check("the address on the start line is an IPv4 one", app.server_base.count(":") <= 2, app.server_base)
    seen: list[str] = []
    local = webapp.Handler._is_local_admin
    with mock.patch.object(webapp.Handler, "_is_local_admin", lambda h: seen.append(h.client_address[0]) or local(h)):
        for host in ("127.0.0.1", "[::1]") if server.address_family == socket.AF_INET6 else ("127.0.0.1",):
            check(f"{host} answers", call(f"http://{host}:{port}", "GET", "/api/state")[0] == 200)
    if server.address_family == socket.AF_INET6:
        handler = server.RequestHandlerClass
        with mock.patch.object(handler, "handle", lambda h: seen.append(h.client_address[0])):
            for host in ("127.0.0.1", "::1"):
                with socket.create_connection((host, port), 5) as s:
                    s.recv(1)
        check("an IPv4 visitor keeps its IPv4 address (this computer stays this computer)",
              "127.0.0.1" in seen and "::1" in seen and not any("ffff" in a for a in seen), seen)
        with mock.patch.object(webapp, "on_this_network", lambda *a: False):
            with socket.create_connection(("::1", port), 5) as s:
                try:
                    s.sendall(b"GET / HTTP/1.0\r\n\r\n")
                    got = s.recv(10)
                except OSError:
                    got = b""
            check("a refused visitor gets nothing", got == b"", got)
    server.shutdown()
    server.server_close()
    with mock.patch.object(webapp.EveryInterfaceServer, "server_bind", side_effect=OSError("no IPv6")):
        server = webapp.serve(app, "0.0.0.0", 0)
        check("without IPv6 it is IPv4 as before",
              call(f"http://127.0.0.1:{server.server_address[1]}", "GET", "/api/state")[0] == 200)
        server.shutdown()
        server.server_close()


def over_wifi(tmp: Path) -> None:
    bridge = Bridge()
    store = Store(str(tmp / "wifi.db"))
    app = App([PortSpec("A", ""), PortSpec("B", "")], store=store)
    server = webapp.serve(app, "127.0.0.1", 0)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    check("the page gets the types", len(call(base, "GET", "/api/hubs/types")[1]["types"]) == len(hub_types.TYPES))
    code, got = call(base, "POST", "/api/hubs/add", {"type": "nope", "port": "COM1"})
    check("an unknown type is refused", code == 409)
    code, got = call(base, "POST", "/api/hubs/add", {"type": "galileo-pi", "port": "/dev/serial0"})
    check("the Pi's pins are refused elsewhere", code == 409 and "Raspberry Pi" in got["error"], got.get("error"))
    want = {"type": "galileo-wifi", "host": "127.0.0.1", "tcp_port": bridge.port, "label": "Attic"}
    check("a name that is too long adds nothing", call(base, "POST", "/api/hubs/add", {**want, "label": "x" * 25})[0] == 409
          and not app.panes["a"].spec.port)
    code, got = call(base, "POST", "/api/hubs/add", want)
    key = got.get("key")
    check("a hub behind a Wi-Fi bridge is added", code == 200 and not got["warning"], got.get("error"))
    pane = app.panes[key]
    check("with its name and type", (pane.label, pane.type) == ("Attic", "galileo-wifi"))
    check("and it answers", wait_for(lambda: pane.heartbeat.get("state") == "ok"), pane.worker.status)
    check("its banner is read", wait_for(lambda: (app.pane_caps.get(key) or {}).get("board_name") == "Galileo"))
    time.sleep(0.3)
    check("nobody asks it to change its speed: the bridge can't", not [t for t in bridge.got if t.startswith("H")], bridge.got)
    check("the status is no error", pane.worker.status.startswith("open"), pane.worker.status)
    hexfile = tmp / "shelfkit-galileo-x.hex"
    hexfile.write_text(":00000001FF\n", encoding="ascii")
    result = app.flash.start("serial", str(hexfile), pane_key=key)
    check("flashing through it is refused", not result["ok"] and "Wi-Fi" in result["error"], result)

    bridge.drop()
    check("a closed connection is noticed", wait_for(lambda: pane.worker.lost))
    app._heartbeat_due(key)
    check("and made again", wait_for(lambda: pane.worker.is_open and not pane.worker.lost and bridge.clients))
    bridge.silent = True
    pane.heartbeat = {"state": "fail", "at": 0, "ms": None, "why": None}
    count = len(bridge.clients)
    with mock.patch.object(app_mod, "HEARTBEAT_TIMEOUT_S", 0.1):
        app._heartbeat_due(key)
    check("a dead one that reports no error is closed", pane.reconnect and not pane.worker.is_open)
    bridge.silent = False
    app._heartbeat_due(key)
    check("and made again too", wait_for(lambda: len(bridge.clients) > count and pane.heartbeat.get("state") == "ok"),
          pane.heartbeat)
    server.shutdown()
    for each in app.panes.values():
        each.worker.close()
    store.close()

    store = Store(str(tmp / "wifi.db"))
    app = App([PortSpec("A", ""), PortSpec("B", "")], store=store)
    check("the type is kept over a restart", app.panes[key].type == "galileo-wifi")
    app.remove_pane(key)
    store.close()
    store = Store(str(tmp / "wifi.db"))
    app = App([PortSpec("A", ""), PortSpec("B", "")], store=store)
    check("and gone with the hub", app.panes[key].type is None and not app.panes[key].spec.port)
    store.close()


def on_the_pi(tmp: Path) -> None:
    sys.modules.update(gpio_test.fake_v2())
    gpio_lines._ports.clear()
    release = tmp / "Release"
    release.mkdir()
    # a small bootloader and application, with their vectors where the real ones have them
    boot = {0: 0x02, 1: 0xD8, 2: 0x00, **{0xD800 + i: i for i in range(20)}}
    galileo = {0: 0x02, 1: 0x01, 2: 0x23, **{0x03 + i: 0xA0 + i for i in range(40)}}
    app_hex = release / "shelfkit-galileo-latest.hex"
    app_hex.write_text(image_mod.write_intel_hex(galileo), encoding="ascii")
    with mock.patch.object(gpio_lines, "pi_model", lambda: PI4), \
            mock.patch.object(gpio_lines, "find_chip", lambda name=None: "/dev/gpiochip0"), \
            mock.patch.object(serial_link, "_make_serial", lambda spec: setattr(q := Quiet(), "port", spec.port) or q):
        app = App([PortSpec("A", ""), PortSpec("B", "")])
        clash = app.add_hub_of_type({"type": "galileo-pi", "port": "/dev/serial0", "reset": "5", "boot": "5"})
        check("one pin for two wires is refused, and nothing is added", not clash["ok"] and not app.panes["a"].spec.port, clash)
        got = app.add_hub_of_type({"type": "galileo-pi", "port": "/dev/serial0", "reset": "5", "boot": "6",
                                   "label": "Galileo (Pi)"})
        pane = app.panes[got["key"]]
        check("a Galileo on the pins", got["ok"] and not got["warning"], got)
        held = gpio_lines.mapped("/dev/serial0")
        check("holds its RESET and BOOT", held and held.describe().startswith("reset=GPIO5, boot=GPIO6"))
        taken = app.add_hub_of_type({"type": "juno-pi", "port": "/dev/ttyAMA4", "reset": "", "boot": ""})
        check("a Juno next to it needs no pins", taken["ok"] and app.panes[taken["key"]].type == "juno-pi", taken)
        info = axsdb_gpio.info(app)
        check("the debug wire knows its hub, and shares the two wires", info["pane"] == pane.key and not info["problem"], info)
        app.gpio.pins[pane.spec.name] = {"reset": "5:high", "boot": "6"}
        check("not through an inverter", axsdb_gpio.info(app)["pane"] is None and axsdb_gpio.info(app)["problem"])
        app.gpio.pins[pane.spec.name] = {"reset": "5", "boot": "6"}
        app.gpio.pins["x"] = {"reset": "19", "boot": ""}
        check("another hub's pin is still a clash", "GPIO19" in (axsdb_gpio.info(app)["problem"] or ""))
        del app.gpio.pins["x"]

        result = app.flash.start("gpio", str(app_hex), bootloader=True)
        check("without a bootloader file it says so", not result["ok"] and "bootloader" in result["error"], result)
        (release / "shelfkit-ax8052-bootloader-latest.hex").write_text(image_mod.write_intel_hex(boot), encoding="ascii")

        board = wire.new_board()
        during = []

        def transport(pins, chip=None):
            during.append((pane.worker.is_open, gpio_lines.mapped("/dev/serial0"), app.flash.blocks_hub))
            return wire.python_transport(board)

        # the pages the two files touch, so that the simulation stays short
        class Small:
            def __getattr__(self, name):
                return getattr(p, name)

        def fewer(image):
            return sorted({a & ~0x3FF for a, v in image.items() if v != 0xFF})

        client_mod = wire.client_mod
        loader = lambda: (client_mod, SimpleNamespace(parse_intel_hex=image_mod.parse_intel_hex,  # noqa: E731
                                                      dirty_pages=fewer), Small(), None)
        real_run = axsdb_gpio.run

        def run(flasher, file, pane=None):
            return real_run(flasher, file, pane, loader=loader, transport=transport)

        def finish() -> bool:
            return wait_for(lambda: not app.flash.active, 60)

        with mock.patch.object(axsdb_gpio, "run", run):
            result = app.flash.start("gpio", "", check=True)
            check("the wiring check runs without a file", result["ok"] and finish() and app.flash.result == "ok",
                  (result, app.flash.error, app.flash.log[-4:]))
            check("and writes nothing", set(board.target.flash[:0xFC00]) == {0xFF} and not board.target.halted)
            check("the hub's port and pins were free for it", during and during[0][0] is False and during[0][1] is None
                  and during[0][2] is True, during)
            check("and it has them back", pane.worker.is_open and gpio_lines.mapped("/dev/serial0") is not None)
            board.target.silent = True
            app.flash.start("gpio", "", check=True)
            check("a chip that is silent fails the check", finish() and app.flash.result == "failed", app.flash.result)
            check("with the hub's port and pins back", pane.worker.is_open and gpio_lines.mapped("/dev/serial0") is not None)

            board = wire.new_board()
            result = app.flash.start("gpio", str(app_hex), bootloader=True)
            done = finish()
        merged = image_mod.add_bootloader(boot, galileo)
        # reading all pages back is not what this simulation is for: the pages that count are written
        written = all(board.target.flash[a] == v for a, v in merged.items())
        check("bootloader and Galileo are written together", result["ok"] and done and written,
              (result, app.flash.error, app.flash.log[-3:]))
        check("the board starts Galileo at once", bytes(board.target.flash[0xD7FE:0xD800]) == b"\x23\x01"
              and bytes(board.target.flash[:3]) == b"\x02\xD8\x00")
        for each in app.panes.values():
            each.worker.close()
    gpio_lines._ports.clear()
    for bad_boot, bad_app in (({}, galileo), (boot, {0: 1}), (boot, {**galileo, 0xD7FF: 1}), ({**boot, 0x100: 1}, galileo)):
        try:
            image_mod.add_bootloader(bad_boot, bad_app)
            check("a wrong image is refused", False)
        except ValueError:
            pass


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        the_list()
        addresses()
        two_names(Path(folder))
        renumbered(Path(folder))
        every_interface(Path(folder))
        over_wifi(Path(folder))
        on_the_pi(Path(folder))
    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

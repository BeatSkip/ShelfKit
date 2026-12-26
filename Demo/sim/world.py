"""The demo: ShelfKit's own server with simulated hubs, driven by a browser's web worker.

    world = World(base_url)         start everything
    world.request("GET", "/api/state", {}, b"")   -> (status, headers, body)
    world.tick()                    a few times a second
    world.shelf()                   what the simulated tags show

Runs in normal Python too: tests/demo_test.py.
"""

from __future__ import annotations

import io
import sys
import types
from email.message import Message
from pathlib import Path

from . import turns

# threads that never end: tick() does a round of what they do
ENDLESS = ("rx-", "hub-heartbeat", "hub-display", "inkservices-timers", "integrations", "links",
           "webhook", "mqtt")
CHECK_IN_S = 20.0           # instead of a tag's own 5 minutes: nobody waits that long for a demo


def _no_pyserial() -> None:
    """The names serial_link.py and flasher.py take from pyserial."""
    serial, tools, ports = (types.ModuleType(n) for n in
                            ("serial", "serial.tools", "serial.tools.list_ports"))
    serial.SerialException = type("SerialException", (OSError,), {})
    serial.Serial = object
    serial.EIGHTBITS, serial.PARITY_NONE, serial.STOPBITS_ONE = 8, "N", 1
    ports.comports = lambda *_a, **_k: []
    serial.tools, tools.list_ports = tools, ports
    sys.modules.update({"serial": serial, "serial.tools": tools, "serial.tools.list_ports": ports})


class World:
    def __init__(self, base_url: str, db: str | Path, image_dir: Path | None = None) -> None:
        turns.install(ENDLESS)
        _no_pyserial()
        from shelfkit import app as app_mod, serial_link, webapp
        from shelfkit.serial_link import PortSpec
        from shelfkit.store import Store
        from .hub import Hub
        from .tag import Tag

        self._handler = webapp.Handler
        self.tags = [Tag(0xB0CD, "Kitchen", 3.02), Tag(0x4F97, "Desk", 2.91)]
        self.hub = Hub("DEMO1", self.tags)
        serial_link._make_serial = lambda spec: self.hub
        serial_link.port_id = lambda p: (p or "").casefold()
        serial_link.usb_board = lambda _p: None
        app_mod.available_ports = lambda: []

        self.app = app = app_mod.App([PortSpec("Hub 1", "DEMO1")], auto_open=True, store=Store(db))
        pane = next(iter(app.panes.values()))
        self.hub.hears = pane.worker._emit
        turns.before.append(self.hub.hand_over)
        app.server_base = base_url.rstrip("/")
        self.host = app.start_inkservices(image_dir=image_dir)
        app.start_integrations()
        for tag in self.tags:
            app.tags.setdefault(tag.addr, app.store.touch_tag(f"{tag.addr:04X}"))
            app.set_tag(f"{tag.addr:04X}", alias=tag.name)
        turns.sleep(0.5)
        now = turns.monotonic()
        self._next = {t.addr: now + 1 + 4 * i for i, t in enumerate(self.tags)}
        self._last, self._rounds = now, {}

    # ── the clockwork ──────────────────────────────────────────────────────
    def tick(self) -> None:
        turns.turn()
        now = turns.monotonic()
        for tag in self.tags:
            tag.up += now - self._last
            if now >= self._next[tag.addr] and not self.app.sending:
                self.check_in(tag.addr)
        self._last = now
        app = self.app
        self._every(5, "heartbeat", lambda: [app._heartbeat_due(k) for k in app.hub_keys()])
        self._every(5, "hub display", app.hubdisp.tick)
        self._every(15, "app timers", self.host.run_due)
        self._every(1, "outside values", app.integrations.draw_due)

    def _every(self, seconds: float, what: str, call) -> None:
        now = turns.monotonic()
        if now >= self._rounds.setdefault(what, now + seconds):
            self._rounds[what] = now + seconds
            try:
                call()
            except Exception as exc:  # noqa: BLE001 - as in the loops themselves
                turns.errors.append(f"{what}: {type(exc).__name__}: {exc}")
                print(turns.errors[-1])

    def check_in(self, addr: int, tapped: bool = False) -> None:
        tag = self.hub.tags[addr]
        self._next[addr] = turns.monotonic() + CHECK_IN_S
        self.hub.check_in(tag, tapped)
        turns.turn()

    def shelf(self) -> list[dict]:
        now = turns.monotonic()
        return [{"id": f"{t.addr:04X}", "name": (self.app.tag_meta.get(t.addr) or {}).get("alias") or t.name,
                 "w": t.size[0], "h": t.size[1], "drawn": t.drawn, "how": t.how,
                 "volts": t.volts, "next_s": max(0, round(self._next[t.addr] - now))} for t in self.tags]

    def glass(self, addr: int) -> tuple[bytes, bytes]:
        tag = self.hub.tags[addr]
        return tag.bw, tag.red

    # ── the web page's requests ────────────────────────────────────────────
    def request(self, method: str, path: str, headers: dict, body: bytes) -> tuple[int, dict, bytes]:
        """One request through the server's own handler, without a socket."""
        h = self._handler.__new__(self._handler)
        h.app, h.client_address, h.close_connection = self.app, ("127.0.0.1", 0), True
        h.command, h.path, h.request_version = method, path, "HTTP/1.1"
        h.requestline = f"{method} {path} HTTP/1.1"
        h.headers = Message()
        for name, value in {**headers, "Host": "localhost", "Content-Length": str(len(body))}.items():
            h.headers[name] = value
        h.rfile, h.wfile = io.BytesIO(body), io.BytesIO()
        (h.do_POST if method == "POST" else h.do_GET)()
        head, _, out = h.wfile.getvalue().partition(b"\r\n\r\n")
        first, *rest = head.decode("latin-1").split("\r\n")
        return int(first.split()[1]), dict(line.split(": ", 1) for line in rest), out

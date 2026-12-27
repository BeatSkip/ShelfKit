"""The demo: ShelfKit's own server with simulated hubs, driven by a browser's web worker.

    world = World(base_url, files)  start everything; `files` stands in for the repository
    world.request("GET", "/api/state", {}, b"")   -> (status, headers, body)
    world.tick()                    a few times a second
    world.shelf()                   what the simulated tags show
    world.changes()                 the files to keep for the next visit

Runs in normal Python too: tests/demo_test.py.
"""

from __future__ import annotations

import io
import json
import re
import shutil
import sys
import types
from email.message import Message
from pathlib import Path
from urllib.parse import urlparse

from . import turns

# threads that never end: tick() does a round of what they do
ENDLESS = ("rx-", "hub-heartbeat", "hub-display", "inkservices-timers", "integrations", "links",
           "webhook", "mqtt")
CHECK_IN_S = 20.0           # instead of a tag's own 5 minutes: nobody waits that long for a demo
KEYS = "The demo never asks for a key or password. In ShelfKit itself this works with your own."
OUTSIDE = "Not in the demo: it can't reach anything outside this page."
NOT_HERE = (                # POST requests that can't work, or must not be offered here
    (r"/api/(ai/|dev/agent$|templates/ai$)", KEYS),
    (r"/api/dev/(settings|config)", KEYS),
    (r"/api/integrations/", OUTSIDE),
    (r"/api/inkapps/(install|update)", OUTSIDE),
    (r"/api/updates/", OUTSIDE),
    (r"/api/(flash|gpio|hubs/add)", "Not in the demo: there is no USB port or cable here."),
)
SAVED = "tags.json"         # the tags and hubs themselves; the rest is the server's own files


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
    def __init__(self, base_url: str, files: str | Path, standard: bool = True, fetch=None) -> None:
        """Goes on with what changes() gave before, if that is back in `files`. Else it starts with
        the standard setup, or with `standard` off with the same tags and nothing on them."""
        turns.install(ENDLESS)
        _no_pyserial()
        from shelfkit import app as app_mod, serial_link, webapp
        from shelfkit.serial_link import PortSpec
        from shelfkit.store import Store
        from . import release, setup
        from .hub import GALILEO, JUNO, Hub
        from .tag import NEWEST, Tag

        self.files, self.base = Path(files), base_url.rstrip("/")
        self.data = self.files / "ShelfKit-Server" / "data"
        self.apps = self.files / "ShelfKit-Server" / "inkapps"
        self.unpack_apps(self.files)
        app_mod.REPO_ROOT = self.files
        release.write(self.files / "Release", NEWEST)
        self._handler = webapp.Handler
        self._kept: dict = {}           # changes(): path -> (time, size) as last saved

        saved_file = self.data / SAVED
        saved = json.loads(saved_file.read_text()) if saved_file.exists() else None
        if saved:
            self.tags = [Tag.load(t) for t in saved["tags"]]
            ours = []                   # the server knows them
        else:
            ours, strangers = setup.tags()
            self.tags = ours + strangers
        self.real_pace = bool(saved and saved["real_pace"])
        radio = (saved or {}).get("hubs", {})
        self.hubs = {port: Hub(port, self.tags, banner, radio.get(port, first)) for port, banner, first in
                     (("DEMO1", GALILEO, 0), ("DEMO2", GALILEO, 0x10), ("DEMO3", JUNO, 0))}
        serial_link._make_serial = lambda spec: self.hubs[spec.port]
        serial_link.port_id = lambda p: (p or "").casefold()
        serial_link.usb_board = lambda _p: None
        app_mod.available_ports = lambda: []

        self._baseline = self._stamps() if not saved else {}    # what comes with the demo
        if saved:                       # all that is here now was saved before, or came with the demo
            self._kept = self._stamps()
        fresh = standard and not saved
        if fresh:
            turns.past(2 * 86400 + 600)
        store = Store(self.data / "shelfkit.db")
        for tag in ours:                    # before the hubs hear the first one
            store.touch_tag(f"{tag.addr:04X}")
        self.app = app = app_mod.App([PortSpec("Hub 1 (Europe)", "DEMO1"), PortSpec("Hub 2 (US)", "DEMO2"),
                                      PortSpec("Hub 3 (2.4 GHz)", "DEMO3")], auto_open=True, store=store)
        for pane in app.panes.values():
            self.hubs[pane.spec.port].hears = pane.worker._emit
        turns.before[:] = [hub.hand_over for hub in self.hubs.values()]
        app.server_base = self.base
        app.restore_queue()             # as shelfkit-server.py does
        self.host = app.start_inkservices(root=self.apps, image_dir=self.data / "apps")
        self.host.fetch = fetch or setup.forecast
        app.start_integrations()
        for tag in ours:
            app.set_tag(f"{tag.addr:04X}", alias=tag.name)
        turns.sleep(0.5)
        now = turns.monotonic()
        self._next = {t: now + 1 + 2 * i for i, t in enumerate(self.tags)}
        self._last, self._rounds = now, {}
        if fresh:
            setup.seed(self)
        if standard:                    # nobody starts out late
            for tag in self.tags:
                self._check_in(tag)
            self.set_pace(self.real_pace)

    # ── the clockwork ──────────────────────────────────────────────────────
    def tick(self) -> None:
        turns.turn()
        now = turns.monotonic()
        for tag in self.tags:
            tag.up += now - self._last
            if now >= self._next[tag] and not self.app._transfer_running():
                self._check_in(tag)
        self._last = now
        app = self.app
        self._every(5, "heartbeat", lambda: [app._heartbeat_due(k) for k in app.hub_keys()])
        self._every(5, "hub display", app.hubdisp.tick)
        self._every(15, "app timers", self.host.run_due)
        self._every(1, "outside values", app.integrations.draw_due)
        self._every(600, "old readings", self._thin_out)

    def _every(self, seconds: float, what: str, call) -> None:
        now = turns.monotonic()
        if now >= self._rounds.setdefault(what, now + seconds):
            self._rounds[what] = now + seconds
            try:
                call()
            except Exception as exc:  # noqa: BLE001 - as in the loops themselves
                turns.errors.append(f"{what}: {type(exc).__name__}: {exc}")
                print(turns.errors[-1])

    def _thin_out(self) -> None:
        """At the demo's pace a day brings 50,000 readings: after an hour, one per tag and hour stays."""
        db = self.app.store._db
        db.execute("DELETE FROM voltage WHERE at < ? AND id NOT IN (SELECT MIN(id) FROM voltage "
                   "GROUP BY hex_id, CAST(at / 3600 AS INTEGER))", (turns.wall() - 3600,))
        db.execute("DELETE FROM jobs WHERE id <= (SELECT MAX(id) - 1000 FROM jobs) AND ended_at IS NOT NULL")
        db.commit()

    def pass_time(self, seconds: float) -> None:
        """This long, at once."""
        end = turns.monotonic() + seconds
        while turns.monotonic() < end:
            self.tick()
            turns.sleep(0.25)

    def until_idle(self, seconds: float = 300) -> None:
        end = turns.monotonic() + seconds
        while turns.monotonic() < end and any(j["state"] in ("pending", "running") for j in self.app.queue):
            self.pass_time(1)

    # ── the tags ───────────────────────────────────────────────────────────
    def _check_in(self, tag, tapped: bool = False) -> None:
        tag.hurry = 5.0 if tapped else 0.0      # after a tap the tag soon asks once more
        answers = [hub.check_in(tag, tapped) for hub in self.hubs.values() if hub.reaches(tag)]
        tag.answered(any(answers))
        turns.turn()
        self._next[tag] = turns.monotonic() + (tag.hurry or (tag.poll_s if self.real_pace else CHECK_IN_S))

    def tag(self, addr: int):
        return next(t for t in self.tags if t.addr == addr)

    def check_in(self, addr: int, tapped: bool = False) -> None:
        self._check_in(self.tag(addr), tapped)

    def carry(self, addr: int, away: bool) -> None:
        """Out of the hubs' reach, or back."""
        tag = self.tag(addr)
        tag.away = away
        if not away:
            tag.unheard, tag.fallback = 0, False
            self._next[tag] = turns.monotonic() + 1

    def set_pace(self, real: bool) -> None:
        self.real_pace = real
        now = turns.monotonic()
        for n, tag in enumerate(self.tags):
            wait = tag.poll_s if real else CHECK_IN_S
            self._next[tag] = now + 1 + (n + 1) * wait / len(self.tags)

    def link(self, tag) -> str:
        """Writes the link to its own page into a tag's NFC chip."""
        from shelfkit import nfclink
        url = nfclink.tag_url(self.base, f"{tag.addr:04X}")
        data = nfclink.image(url)
        tag.nfc[nfclink.CC_ADDR:nfclink.CC_ADDR + len(data)] = data
        return url

    def _turn(self, tag) -> int:
        """How far to turn the glass, as it is sent, to read it: a quarter turn each."""
        from shelfkit.inkservices.screen import screen_orientation
        hex_id, says, wide = f"{tag.addr:04X}", "", tag.colours == 4
        used = self.app.store.tag_template(hex_id)
        app = self.host.app_of(hex_id)
        if used:
            layout = (self.app.store.template(used["template_id"]) or {}).get("layout", "")
            says = "landscape" if re.search(r'<screen\b[^>]*orientation\s*=\s*"landscape', layout) else "portrait"
        elif app:
            says = screen_orientation(app, self.host._orientation(app))
            own = self.host.settings_of(hex_id).get("screen")
            says = own if own in ("portrait", "landscape") else says
        else:
            says = "landscape" if wide else "portrait"
        turn = 1 if says.startswith("landscape") else 2 if wide else 0
        return (turn + 2 * says.endswith("flipped")) % 4

    def shelf(self) -> list[dict]:
        now = turns.monotonic()
        return [{"id": f"{t.addr:04X}", "name": (self.app.tag_meta.get(t.addr) or {}).get("alias") or t.name,
                 "model": {0x11: "Europa", 0x13: "Ganymede", 0x14: "Callisto"}[t.board], "ours": t.addr in self.app.tags,
                 "w": t.size[0], "h": t.size[1], "colours": t.colours, "drawn": t.drawn, "how": t.how,
                 "turn": self._turn(t), "away": t.away, "locked": t.lock.state == 3,
                 "next_s": max(0, round(self._next[t] - now))} for t in self.tags]

    def glass(self, addr: int) -> tuple[bytes, bytes]:
        tag = self.tag(addr)
        return tag.bw, tag.red

    # ── between visits ─────────────────────────────────────────────────────
    @staticmethod
    def unpack_apps(files: Path) -> None:
        """An app keeps its data in its own folder, so the demo never uses the real ones."""
        from shelfkit.inkservices.host import INKAPPS_DIR
        apps = Path(files) / "ShelfKit-Server" / "inkapps"
        if not apps.exists():
            shutil.copytree(INKAPPS_DIR, apps, ignore=shutil.ignore_patterns("data", "__pycache__", ".git"))

    @staticmethod
    def put_back(files: str | Path, name: str, data: bytes | None) -> None:
        """One file from changes(), before World()."""
        path = Path(files) / name
        if not re.match(r"ShelfKit-Server/(data|inkapps)/", name) or ".." in path.parts:
            raise ValueError(f"{name} is not a file of the demo")
        if data is None:
            path.unlink(missing_ok=True)
            if path.parent.is_dir() and not any(path.parent.iterdir()):
                path.parent.rmdir()         # an app that was removed
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def _stamps(self) -> dict[str, tuple]:
        return {f.relative_to(self.files).as_posix(): (f.stat().st_mtime_ns, f.stat().st_size)
                for folder in (self.data, self.apps) if folder.exists() for f in folder.rglob("*")
                if f.is_file() and "__pycache__" not in f.parts and not f.name.endswith(("-wal", "-shm", "-journal"))}

    def changes(self) -> dict[str, bytes | None]:
        """The files that are new or different since the last time, None for one that is gone. Put them
        back before World() next time. What came with the demo is not in it, so a newer demo's own
        apps are not covered by old ones."""
        from .setup import as_json
        for store in (self.app.store, *self.host._stores.values()):
            store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        saved = self.data / SAVED
        text = as_json(self)
        if not saved.exists() or saved.read_bytes() != text:
            saved.write_bytes(text)
        have, before = self._stamps(), self._kept
        out: dict[str, bytes | None] = {name: (self.files / name).read_bytes() for name, stamp in have.items()
                                        if before.get(name, self._baseline.get(name)) != stamp}
        out.update({name: None for name in {**self._baseline, **before} if name not in have
                    and before.get(name, 0) is not None})
        self._kept = {**have, **{name: None for name, data in out.items() if data is None}}
        return out

    # ── the web page's requests ────────────────────────────────────────────
    def request(self, method: str, path: str, headers: dict, body: bytes) -> tuple[int, dict, bytes]:
        """One request through the server's own handler, without a socket."""
        if method == "POST":
            for pattern, why in NOT_HERE:
                if re.match(pattern, urlparse(path).path):
                    return 400, {"Content-Type": "application/json"}, json.dumps({"ok": False, "error": why}).encode()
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
        answer = dict(line.split(": ", 1) for line in rest)
        policy = answer.get("Content-Security-Policy")
        if policy:                      # the shelf shows a tag's phone page in a frame
            answer["Content-Security-Policy"] = policy.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
        return int(first.split()[1]), answer, out

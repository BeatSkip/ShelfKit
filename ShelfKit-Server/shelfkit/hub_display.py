"""The hub's own e-paper panel: the fleet of connected tags, plus a line of server stats.

The hub's panel is mounted **landscape**, so the frame is laid out 296 wide x 152 tall and
turned by `rotate` degrees into the panel's native 152x296 before it is sent. A hub on a
Callisto board has the 2.2" panel, 212 wide x 104 tall (`panel`, PANELS). The tags take
the panel: a header with the title and the count, then their ids (with the alias when there
is room). The server gets one footer line - CPU, RAM, disk and uptime - next to the time of
the drawing.

A tag counts as connected while its last POLL is younger than `timeout_s` (default 12
minutes), and never less than 2.2 of its own check-in intervals; it drops off the list after
that. A timeout equal to the interval (the old default of 300 s against 300 s idle polls)
made tags flap off and on with every bit of jitter, and every flap is a ~15 s redraw
(power audit P7). The panel is redrawn when the *set* of connected
tags changes - never to update an age - and, with the statistics on, every `stats_interval_s`
so the figures do not go stale. Never more often than once per `min_interval_s`, because a
redraw takes ~25 s and wears the panel, and for that time the server may not send the hub a
single byte (its serial line is also the panel's reset, see probes/galileo/README.md). The hub
keeps answering polls, but a tag that checks in then is told that nothing is waiting: what is
queued for it goes at its next check-in.
A redraw somebody asks for ("Redraw now") may follow after a minute.

Configuration (`App.hubdisp.configure()`, `GET/POST /api/hub-display`, or the
`--hub-display*` options of shelfkit-server.py), persisted in the settings table:

    enabled           bool   draw at all (default False: opt in once the hub is flashed with
                             the serial image command, banner "show=1")
    timeout_s         int    seconds of silence before a tag leaves the list (default 720;
                             at least 2.2x the tag's own interval whatever this says)
    min_interval_s    int    shortest time between two redraws (default 1800)
    title             str    header text (default "ShelfKit hub")
    show_alias        bool   print the tag's alias next to its id (default True)
    stats             bool   the server statistics line in the footer (default True)
    stats_interval_s  int    redraw for fresh statistics this often, 0 = only when the tags
                             change (default 1800)
    panel             str    "2.6" or "2.2": the panel of the hub's board, sent as E<n> before a
                             drawing; "auto" (default) = the one the hub says it has
    rotate            int    90 or 270: which way the landscape frame is turned onto the
                             panel; flip it when the picture is upside down (default 90)

Tags poll every SHELF_POLL_INTERVAL_S (120 s) and stretch that to 10 minutes on a weak
link, so a timeout shorter than the slowest poll interval makes such a tag flap.
"""

from __future__ import annotations

import threading
import time

from . import hubhost

ACTIVE_INTERVALS = 2.2      # a tag stays listed for at least this many of its own intervals
NO_PANEL = "not drawn: the hub firmware has no panel (banner show=0, HUB_DISPLAY 0)"

DEFAULTS = {
    "enabled": False,
    "timeout_s": 720,
    "min_interval_s": 1800,
    "title": "ShelfKit hub",
    "show_alias": True,
    "stats": True,
    "stats_interval_s": 1800,
    "rotate": 90,
    "panel": "auto",
}
SETTING_KEY = "hub_display"
TICK_S = 2.0
FORCED_GAP_S = 60           # shortest time between redraws somebody asked for
RETRY_GAP_S = 300           # after a redraw that failed
LAND_W, LAND_H = 296, 152           # the hub panel as it is mounted
# name -> (the hub's E<n> command, panel= in its banner, landscape size)
PANELS = {"2.6": (0, "152x296", (LAND_W, LAND_H)), "2.2": (1, "104x212", (212, 104))}
STAT_NAMES = {"CPU": "cpu", "RAM": "ram", "DISK": "disk"}


def _clean(options: dict) -> dict:
    """Validated copy of the recognised options; unknown or bad values are dropped."""
    out: dict = {}
    for name, low in (("timeout_s", 1), ("min_interval_s", 1), ("stats_interval_s", 0)):
        if name in options:
            try:
                value = int(options[name])
            except (TypeError, ValueError):
                continue
            if value >= low:
                out[name] = value
    for name in ("enabled", "show_alias", "stats"):
        if name in options:
            out[name] = bool(options[name])
    if "title" in options:
        out["title"] = str(options["title"] or "").strip()[:24] or DEFAULTS["title"]
    if "rotate" in options:
        try:
            value = int(options["rotate"])
        except (TypeError, ValueError):
            value = None
        if value in (90, 270):
            out["rotate"] = value
    if options.get("panel") in ("auto", *PANELS):
        out["panel"] = options["panel"]
    return out


def _uptime_text(seconds: float | None) -> str:
    if seconds is None:
        return ""
    days, rem = divmod(int(seconds), 86400)
    return f"up {days}d" if days else f"up {rem // 3600}h"


def render(ids: list[int], aliases: dict[int, str] | None = None, title: str = "ShelfKit hub",
           show_alias: bool = True, when: datetime | None = None, stats=None,
           uptime_s: float | None = None, host: str | None = None, rotate: int | None = None,
           size: tuple[int, int] = (LAND_W, LAND_H)):
    """The panel frame: `size` landscape, or turned to the panel's native portrait when `rotate`
    is given. `stats` is stats_image.collect()'s rows, or None for no statistics line."""
    from PIL import Image, ImageDraw

    try:
        from .service_image import BLACK, RED, WHITE, _fits, _font, _text, _width
    except ImportError:             # not imported as part of the package
        from service_image import BLACK, RED, WHITE, _fits, _font, _text, _width
    try:
        from .stats_image import WARN_PCT
    except ImportError:
        from stats_image import WARN_PCT

    LAND_W, LAND_H = size
    small_panel = LAND_H < 120
    row_h = 15 if small_panel else 16
    aliases = aliases or {}
    image = Image.new("RGB", (LAND_W, LAND_H), WHITE)
    d = ImageDraw.Draw(image)
    d.fontmode = "1"                # 1-bit glass: no anti-aliasing
    d.rectangle([0, 0, LAND_W - 1, LAND_H - 1], outline=BLACK, width=2)

    # header: title left, tag count right, white on black
    head_h = 18 if small_panel else 21
    mid = 4 + head_h // 2 + (0 if small_panel else 1)
    d.rectangle([4, 4, LAND_W - 5, 4 + head_h], fill=BLACK)
    count = f"{len(ids)} tag{'s' if len(ids) != 1 else ''}"
    head = _font(13 if small_panel else 14)
    count_w = _width(count, head)
    _text(d, (10, mid), _fits(title, head, LAND_W - count_w - 34), font=head, fill=WHITE, anchor="lm")
    _text(d, (LAND_W - 10, mid), count, font=head, fill=WHITE, anchor="rm")

    # the fleet: the whole width between the header and the footer
    top, bottom, right = head_h + (6 if small_panel else 11), LAND_H - 20, LAND_W - 8
    mono, small = _font(14, mono=True), _font(11)
    rows = max(1, (bottom - top) // row_h)
    if not ids:
        _text(d, (10, top + 2), "no tags connected", font=_font(13), fill=RED)
    else:
        id_w = max(_width(c * 4, mono) for c in "0ACD")     # the widest digits of an id
        with_alias = show_alias and any(aliases.get(a) for a in ids)
        # with aliases two wide columns, without them as many id columns as fit
        col_w = (right - 10) // 2 if with_alias else id_w + 16
        cols = max(1, (right - 10 + 16) // col_w) if not with_alias else 2
        if small_panel and with_alias and len(ids) <= rows:
            col_w, cols = right - 10, 1     # few enough for one column: whole aliases
        room = rows * cols
        shown = ids if len(ids) <= room else ids[:room - 1]
        for i, addr in enumerate(shown):
            x = 10 + (i // rows) * col_w
            y = top + (i % rows) * row_h
            _text(d, (x, y), f"{addr:04X}", font=mono, fill=BLACK)
            alias = aliases.get(addr) if with_alias else None
            if alias:
                _text(d, (x + id_w + 6, y + 2), _fits(alias, small, col_w - id_w - 12),
                       font=small, fill=BLACK)
        if len(ids) > len(shown):
            i = len(shown)
            _text(d, (10 + (i // rows) * col_w, top + (i % rows) * row_h + 2),
                   f"+{len(ids) - len(shown)}", font=_font(13), fill=RED)

    # footer: one line of server stats on the left, the time of drawing on the right
    from datetime import datetime
    foot, y = _font(10), LAND_H - 11
    d.line([6, LAND_H - 19, LAND_W - 7, LAND_H - 19], fill=BLACK, width=1)
    stamp = (when or datetime.now()).strftime("%d %b %H:%M")
    _text(d, (LAND_W - 8, y), stamp, font=foot, fill=BLACK, anchor="rm")
    if stats is not None:
        gap = 8
        parts = [(f"{STAT_NAMES.get(name, name.lower())} {text.split()[0] if text else 'n/a'}",
                  pct is not None and pct >= WARN_PCT) for name, pct, text in stats]
        up = _uptime_text(uptime_s)
        if up:
            parts.append((up, False))
        room = LAND_W - 8 - _width(stamp, foot) - 12 - 8
        while parts and sum(_width(t, foot) + gap for t, _ in parts) - gap > room:
            parts.pop()                 # the uptime goes first, then disk, ...
        x = 8
        for text, hot in parts:
            _text(d, (x, y), text, font=foot, fill=RED if hot else BLACK, anchor="lm")
            x += _width(text, foot) + gap
    if rotate in (90, 270):
        image = image.rotate(rotate, expand=True)
    return image


def server_stats() -> tuple[list, float | None, str]:
    """(rows, uptime in seconds, host name) for the statistics column."""
    import platform
    from . import stats_image
    return stats_image.collect(), stats_image._uptime_s(), platform.node()


class HubDisplay:
    def __init__(self, app, options: dict | None = None) -> None:
        self.app = app
        self._lock = threading.Lock()
        self.config = dict(DEFAULTS)
        saved = app.store.settings().get(SETTING_KEY) if app.store is not None else None
        if isinstance(saved, dict):
            self.config.update(_clean(saved))
        if options:
            self.configure(**options)
        self.shown: list[int] | None = None     # ids on the glass; None = never drawn
        self.last_push = 0.0
        self.last_drawn = 0.0                   # when the glass last changed (statistics age)
        self.last_result: str | None = None
        self.last_at: float | None = None
        self._force = False
        self._failed = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # ── configuration ─────────────────────────────────────────────────────
    def configure(self, refresh: bool = False, **options) -> dict:
        with self._lock:
            panel = self.config["panel"]
            self.config.update(_clean(options))
            if self.config["panel"] != panel:
                self._force = True      # what is on the glass was drawn for the other one
            if refresh:
                self._force = True
            config = dict(self.config)
        self._wake.set()
        if self.app.store is not None:
            self.app.store.set_setting(SETTING_KEY, config)
        wake = getattr(self.app, "wake_pollers", None)
        if wake is not None:
            wake()
        return config

    def info(self) -> dict:
        with self._lock:
            return {**self.config,
                    "shown": None if self.shown is None else [f"{a:04X}" for a in self.shown],
                    "last_result": self.last_result,
                    "last_at": self.last_at}

    # ── the loop ──────────────────────────────────────────────────────────
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="hub-display", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.wait(TICK_S):
            if not self.config["enabled"]:
                self._wake.wait()           # nothing to look at until configure() or stop()
                self._wake.clear()
                continue
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - a display problem must never kill the server
                self._result(f"error: {type(exc).__name__}: {exc}")

    def active_ids(self, now: float | None = None) -> list[int]:
        now = time.time() if now is None else now
        timeout = self.config["timeout_s"]
        default_poll = getattr(self.app, "POLL_DEFAULT_S", 300)
        with self.app.lock:
            def limit(addr: int) -> float:
                own = (self.app.tag_meta.get(addr) or {}).get("poll_s") or default_poll
                return max(timeout, ACTIVE_INTERVALS * own)
            return sorted(a for a, seen in self.app.tag_seen.items() if now - seen <= limit(a))

    def _result(self, text: str) -> None:
        with self._lock:
            self.last_result = text
            self.last_at = time.time()
        wake = getattr(self.app, "wake_pollers", None)
        if wake is not None:
            wake()

    def tick(self) -> bool:
        """One look at the fleet; draws when it changed. True if a frame was sent."""
        with self._lock:
            config, force, shown = dict(self.config), self._force, self.shown
        if not config["enabled"]:
            return False
        now = time.time()
        ids = self.active_ids(now)
        stale = (config["stats"] and config["stats_interval_s"] > 0
                 and now - self.last_drawn >= config["stats_interval_s"])
        if not force and not stale and (ids == shown or (shown is None and not ids
                                                          and not config["stats"])):
            return False
        gap = config["min_interval_s"]
        if force:                       # "Redraw now": only as long as the panel needs a rest
            gap = min(gap, FORCED_GAP_S)
        elif self._failed:              # try again sooner than the next regular redraw
            gap = min(gap, RETRY_GAP_S)
        if now - self.last_push < gap:
            return False
        app = self.app
        key = app.display_key()
        if app.hub_capabilities(key=key).get("show") is False:
            # a hub built without its panel (HUB_DISPLAY 0, banner show=0): leave it alone
            # instead of pinging it and dropping every pre-arm once a minute
            if self.last_result != NO_PANEL:
                self._result(NO_PANEL)
                app.note(key, f"# hub display: {NO_PANEL}")
            return False
        with app.lock:      # claim the hub: nothing else may talk to it while it refreshes
            if (app.sending or app.dump.get("active") or app.display_busy
                    or any(job["state"] == "running" for job in app.queue)):
                return False
            app.display_busy = True
        ok = False
        try:
            panel, why = app.set_hub_panel(key, config["panel"])
            with app.lock:
                aliases = {a: (m.get("alias") or "") for a, m in app.tag_meta.items()}
            self.last_push = time.time()
            if panel is not None:
                stats, uptime, host = server_stats() if config["stats"] else (None, None, None)
                frame = render(ids, aliases, config["title"], config["show_alias"], stats=stats,
                               uptime_s=uptime, host=host, rotate=config["rotate"],
                               size=PANELS[panel][2])
                from . import png2epd
                bw, red = png2epd.to_planes(frame.convert("RGBA"), False)
                ok, why = app.show_on_hub(bw, red)
        finally:
            with app.lock:
                app.display_busy = False
            app._rearm_pending()    # pre-arms sent while the display owned the hub were dropped
        with self._lock:
            self._force = False
            self._failed = not ok
            if ok:
                self.shown = ids
                self.last_drawn = time.time()
        self._result(f"drawn {len(ids)} tag(s)" if ok else f"not drawn: {why}")
        app.note(key, f"# hub display: {self.last_result}")
        return ok

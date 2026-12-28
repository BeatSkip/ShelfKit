"""What an app author imports: InkApp and the TagContext its callbacks receive.

    from shelfkit.inkservices import InkApp

    app = InkApp("hello", title="Hello")
    app.config_field("greeting", label="Greeting", default="Hello")

    @app.render
    def draw(tag, canvas):
        canvas.text((6, 6), tag.config["greeting"], size=18)

    @app.button("Press me")
    def press(tag):
        tag.data["n"] = tag.data.get("n", 0) + 1

    @app.every(minutes=30)
    def update(tag):
        tag.data["wx"] = tag.fetch_json("https://api.example/forecast", {"q": "x"})

The app never talks to the server directly: everything arrives in the TagContext
and everything it changes goes back through it. That is what lets the host move
apps into their own process later without changing app code.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal

from .. import series, server_status
from ..displays import DisplayPreset

if TYPE_CHECKING:
    import sqlite3

LOG_KEEP = 200
# portrait 152x296, landscape 296x152; "-flipped" turns the picture upside down on the
# glass, for a tag mounted the other way up. The app always draws it upright.
ORIENTATIONS = ("portrait", "landscape", "portrait-flipped", "landscape-flipped")
MIN_TIMER_MINUTES = 1          # a timer redraws and may push: never faster than this
FETCH_LIMIT = 2_000_000        # bytes an app may fetch in one call


def http_json(url: str, params: dict | None = None, timeout: float = 10.0):
    """GET a JSON document. What tag.fetch_json does unless the host gives another
    fetcher (tests do). No cookies, no credentials, a generic User-Agent."""
    import urllib.parse
    import urllib.request

    if not url.startswith(("https://", "http://")):
        raise ValueError(f"fetch_json wants an http(s) URL, not {url!r}")
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "ShelfKit-InkServices",
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310 - http(s) checked above
        body = res.read(FETCH_LIMIT + 1)
    if len(body) > FETCH_LIMIT:
        raise ValueError(f"{url} sent more than {FETCH_LIMIT} bytes")
    return json.loads(body.decode("utf-8"))


def slug(label: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    return s or "action"


@dataclass
class Control:
    id: str
    kind: Literal["button", "text"]
    label: str
    placeholder: str
    fn: Callable

    def as_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "label": self.label,
                "placeholder": self.placeholder}


@dataclass
class Timer:
    id: str
    minutes: float
    fn: Callable

    def as_dict(self) -> dict:
        return {"id": self.id, "minutes": self.minutes}


SENSOR_TYPES = ("number", "text", "yesno")
SENSOR_TEXT_MAX = 255           # what Home Assistant takes


@dataclass
class Sensor:
    id: str
    label: str
    type: str
    unit: str
    fn: Callable

    def read(self, tag):
        """What the app says now: a number, a text or True/False; None = unknown."""
        value = self.fn(tag)
        if value is None:
            return None
        if self.type == "yesno":
            return bool(value)
        if self.type == "text":
            return str(value)[:SENSOR_TEXT_MAX]
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"sensor {self.id!r}: {value!r} is not a number")
        return int(number) if number.is_integer() else number

    def as_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "type": self.type, "unit": self.unit}


FIELD_TYPES = ("text", "time", "date", "number", "choice", "toggle")
_ON, _OFF = ("true", "1", "yes", "on"), ("false", "0", "no", "off")


@dataclass
class ConfigField:
    key: str
    label: str
    default: str | bool = ""
    type: str = "text"
    options: list = field(default_factory=list)     # choice: [[value, label], ...]
    min: float | None = None                        # number
    max: float | None = None
    step: float | None = None
    help: str = ""
    keep: int = 0                                   # number: how many past values to remember
    every: int = 60                                 # ... and the minutes between them

    def clean(self, value) -> str | bool:
        """The value as it is stored, or ValueError saying what is wrong with it."""
        if self.type == "toggle":
            text = str(value).strip().lower()
            if text in _ON + _OFF:
                return text in _ON
            raise ValueError(f"{self.label}: {value!r} is not on or off")
        text = str(value)
        if self.type == "text":
            return text
        text = text.strip()
        if self.type == "time":
            m = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
            if not m or int(m[1]) > 23 or int(m[2]) > 59:
                raise ValueError(f"{self.label}: {text!r} is not a time such as 20:00")
            return f"{int(m[1]):02d}:{m[2]}"
        if self.type == "date":
            try:
                return date.fromisoformat(text).isoformat()
            except ValueError:
                raise ValueError(f"{self.label}: {text!r} is not a date such as 2026-12-31") from None
        if self.type == "number":
            text = text.replace(",", ".")
            try:
                number = float(text)
            except ValueError:
                number = math.nan
            if not math.isfinite(number):
                raise ValueError(f"{self.label}: {text!r} is not a number")
            if self.min is not None and number < self.min:
                raise ValueError(f"{self.label}: {text} is less than {self.min}")
            if self.max is not None and number > self.max:
                raise ValueError(f"{self.label}: {text} is more than {self.max}")
            if self.step:
                steps = (number - (self.min or 0)) / self.step
                if abs(steps - round(steps)) > 1e-6:
                    raise ValueError(f"{self.label}: {text} is not in steps of {self.step}")
            return text
        if text not in [v for v, _ in self.options]:
            raise ValueError(f"{self.label}: {text!r} is not one of {', '.join(v for v, _ in self.options)}")
        return text

    def as_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "default": self.default, "type": self.type,
                "options": self.options, "min": self.min, "max": self.max, "step": self.step,
                "help": self.help, "keep": self.keep, "every": self.every}


@dataclass
class TagContext:
    """One tag, as an app callback sees it.

    data   - this tag's working data; change it in place, the host saves it
    shared - data shared by every tag running the app, saved the same way
    config - the user's settings for this tag (field defaults filled in)
    db     - the app's own SQLite database for its own tables (None in the
             render CLI); commit what you write
    now    - the time to draw for (the host's clock, so tests can pick one)

    Tags the owner linked into a set are one view: config and data are the set's, a callback runs
    once for all of them, and every tag is drawn by itself, with these to tell which part it is:
    screen_index  - 0 on the first tag (and on a tag on its own), 1 on the next
    screen_number - the same counted from 1; screen_count - how many there are
    screens       - the display of each, in order, to work out what fits on the ones before
    """
    hex_id: str                             # in a set: the first tag's, on every tag of it
    alias: str | None
    notes: str | None
    config: dict
    data: dict
    shared: dict
    db: sqlite3.Connection | None
    battery: float | None
    display: DisplayPreset
    now: datetime = field(default_factory=datetime.now)
    logs: list = field(default_factory=list)
    fetch: Callable | None = None           # (url, params, timeout) -> JSON; host-supplied
    tokens: Callable | None = None          # name -> str | None; Settings > AI services
    vars: dict = field(default_factory=dict)   # the app's variables (Develop > Settings)
    secrets: Callable | None = None         # name -> str | None; the app's secrets, then API tokens
    events: dict | None = None              # the app's declared events: id -> label (None: not checked)
    emitted: list = field(default_factory=list)     # [(event id, details)], picked up by the host
    status: Callable | None = None          # () -> what server() returns; host-supplied
    screen_index: int = 0
    set_displays: list = field(default_factory=list)    # of a set's tags; empty for a tag on its own

    @property
    def screens(self) -> list[DisplayPreset]:
        return self.set_displays or [self.display]

    @property
    def screen_count(self) -> int:
        return len(self.screens)

    @property
    def screen_number(self) -> int:
        return self.screen_index + 1

    def keep(self, name: str, value, points: int = 24, every: int = 60) -> None:
        """Remember a value for a chart: the last `points` ones, `every` minutes apart. For timers,
        buttons and texts. Call it as often as you like; within one step the newest counts, and
        a step without a call has the value from before it.
            @app.every(minutes=30)
            def update(tag): tag.keep("temp", tag.fetch_json(URL)["temp"])
            @app.data
            def data(tag): return {"temps": tag.history("temp")}     # <chart values="data.temps"/>"""
        points, every = series.check(points, every)
        self.data.setdefault(HISTORY, {})[name] = {
            "keep": points, "every": every,
            "points": series.add((self.data.get(HISTORY, {}).get(name) or {}).get("points"), value,
                                 self.now.timestamp(), points, every)}

    def history(self, name: str) -> list:
        """The values kept under this name, oldest first, None for the time before the first. Also
        those of a setting made with config_field(..., keep=24)."""
        kept = (self.data.get(HISTORY) or {}).get(name)
        if not kept:
            return []
        return series.read(kept["points"], self.now.timestamp(), kept["keep"], kept["every"])

    def history_times(self, name: str) -> list[str]:
        """Labels for a chart of history(name): an hour, weekday or date here and there."""
        kept = (self.data.get(HISTORY) or {}).get(name)
        return series.times(self.now.timestamp(), kept["keep"], kept["every"]) if kept else []

    def log(self, msg: str) -> None:
        """A line in the app's log (Apps tab), stamped with the tag's id by the host."""
        self.logs.append([time.time(), str(msg)])
        del self.logs[:-LOG_KEEP]

    def emit(self, event: str, **details) -> None:
        """Tell the smart home that something happened: an event declared with app.event().
        details are a few extra values (text, numbers, yes/no) an automation can use. For
        buttons, texts, taps and timers; in @app.data or @app.render it does nothing, because
        those run on every redraw. Nobody hears it unless the owner shares the app
        (Settings > Smart home), and it is not kept for later."""
        if self.events is not None and event not in self.events:
            raise ValueError(f"event {event!r} is not declared: add app.event({event!r}, \"...\")")
        for name, value in details.items():
            if name == "event_type" or not isinstance(value, (str, int, float, bool, type(None))):
                raise ValueError(f"emit({event!r}): {name} has to be a text, a number or yes/no")
        self.emitted.append((event, details))
        self.log(f"event {event}" + "".join(f" {k}={v}" for k, v in details.items()))

    def fetch_json(self, url: str, params: dict | None = None, timeout: float = 10.0):
        """GET a JSON web API. Use it from @app.every or a button, never from
        @app.data or @app.render: those run on every redraw. Raises on failure; the
        host logs it and keeps the old screen."""
        return (self.fetch or http_json)(url, params, timeout)

    def server(self) -> dict:
        """The whole ShelfKit system, read by the server itself: no network, address or key, so it
        may be used anywhere, @app.data included. A figure that is not known is None.

            name, system          the computer the ShelfKit server runs on, and its system or board
            version, uptime_s     ShelfKit's version, and how long the server has been running
            computer_uptime_s     how long that computer has been on
            cpu_percent           average of the last 15 minutes; cpu_temp_c (None on Windows)
            memory_percent, memory_used_gb, memory_total_gb, disk_percent, disk_used_gb, disk_total_gb
            queue_waiting         pictures and commands that wait for a tag's check-in
            tags_total, tags_online
            hubs                  every hub: [{name, model, radio, firmware, connected, tags (how many),
                                  problem}]
            tags                  every tag on every hub: [{id, name, model, hub, state
                                  ("online"|"late"|"silent"), seen_minutes, battery_percent,
                                  battery_volts, temp_c, firmware, app (its id), problem}]
            attention             the tags with a problem, such as "battery low" or "no check-in"
            apps                  the installed apps: [{id, title, tags (how many show it: 0 = not
                                  running), problem}]

        problem is None when all is well, else a few words. Most figures change all the time and a
        changed screen costs battery: round them (days, tens of percents) and use a slow timer."""
        return self.status() if self.status else dict(server_status.EMPTY)

    def token(self, name: str) -> str | None:
        """An API token the owner saved under Settings > AI services > API tokens
        (a weather service's key, say), so it never has to be written in app.py.
        None when there is no token by that name."""
        return self.tokens(name) if self.tokens else None

    def var(self, name: str, default: str | None = None) -> str | None:
        """A variable of the app, set in Develop > Settings (the same for every tag):
        a city, a URL, a threshold. Always a string; default when it is not set."""
        return self.vars.get(name, default)

    def secret(self, name: str) -> str | None:
        """A secret of the app (an API key, a password), set in Develop > Settings and never
        written in the app's files. Falls back to the global API token of the same name
        (Settings > AI services). None when neither exists."""
        if self.secrets:
            return self.secrets(name)
        return self.token(name)


HISTORY = "_history"         # in tag.data: what tag.keep() and settings with keep= remember
PAGE_LIMIT = 60          # blocks on a phone page


def page_blocks(items) -> list[dict]:
    """What @app.page returns, checked and made uniform: [{kind, text, value?, url?}].

        "a paragraph"                          kind text
        ("Label", "value")                     kind fact (a row of a small table)
        {"heading": "This week"}               kind heading
        {"note": "small, grey"}                kind note
        {"link": "Forecast", "url": "https://..."}   kind link (http and https only)
    """
    if items is None:
        return []
    if isinstance(items, (str, tuple, dict)):
        items = [items]
    out = []
    for item in list(items)[:PAGE_LIMIT]:
        if isinstance(item, str):
            out.append({"kind": "text", "text": item})
        elif isinstance(item, tuple) and len(item) == 2:
            out.append({"kind": "fact", "text": str(item[0]), "value": str(item[1])})
        elif isinstance(item, dict) and "heading" in item:
            out.append({"kind": "heading", "text": str(item["heading"])})
        elif isinstance(item, dict) and "note" in item:
            out.append({"kind": "note", "text": str(item["note"])})
        elif isinstance(item, dict) and "link" in item:
            url = str(item.get("url") or "")
            if not re.match(r"https?://", url):
                raise ValueError(f"page link {item['link']!r}: the url must start with http:// or https://")
            out.append({"kind": "link", "text": str(item["link"]), "url": url})
        else:
            raise ValueError(f"@app.page: cannot show {item!r} (use a string, a (label, value) pair, "
                             "or a dict with heading, note or link)")
    return out


_DIR_FILES_CACHE: dict[str, tuple[int, frozenset[str]]] = {}
_SETTLED_NS = 3_000_000_000     # two changes this close together can leave the folder the same mtime


def _folder_files(folder: Path) -> frozenset[str]:
    """Names of files directly inside `folder`, cached by directory mtime_ns."""
    key = str(folder)
    try:
        mtime = os.stat(key).st_mtime_ns
    except OSError:
        _DIR_FILES_CACHE.pop(key, None)
        return frozenset()
    hit = _DIR_FILES_CACHE.get(key)
    if hit is not None and hit[0] == mtime:
        return hit[1]
    try:
        names = frozenset(e.name for e in os.scandir(key) if e.is_file())
    except OSError:
        names = frozenset()
    if time.time_ns() - mtime > _SETTLED_NS:
        if len(_DIR_FILES_CACHE) > 128:
            _DIR_FILES_CACHE.clear()
        _DIR_FILES_CACHE[key] = (mtime, names)
    return names


def clear_layout_cache() -> None:
    _DIR_FILES_CACHE.clear()


def panel_layout(layout: str, key: str) -> str:
    """The name of the layout for one kind of panel: layout.xml -> layout.104x212-bwr.xml."""
    stem, dot, ext = layout.rpartition(".")
    return f"{stem}.{key}.{ext}" if dot else f"{layout}.{key}"


def pick_layout(layout: str, display: DisplayPreset | None, have: Callable[[str], bool]) -> str:
    """The layout file a display is drawn from: its own, if there is one, else `layout`."""
    names = [panel_layout(layout, key) for key in display.layout_keys] if display is not None else []
    return next((name for name in names if have(name)), layout)


class InkApp:
    """An app. Its screen comes from one of two places:

    layout="layout.xml"  an InkLayout file in the app's folder (Documentation/InkLayout.md),
                         filled with what @app.data returns (default: tag.data). It is drawn on
                         every panel. A file with the panel in its name is used instead on tags
                         that have it: layout.104x212-bwr.xml (size, short side first, and
                         colours), layout.104x212.xml (any colours) or layout.bwry.xml (any size)
    @app.render          a Python function drawing on a Canvas; wins over a layout

    icon="pill" picks the app's icon on the Apps tab from InkLayout's pixel icons
    (the same ones <icon name="..."> draws); without one the tab shows its initial.
    """

    def __init__(self, app_id: str, title: str = "", description: str = "",
                 layout: str | None = None, icon: str | None = None,
                 phone_screen: bool = True, orientation: str | None = None,
                 spreads: bool = False) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", app_id):
            raise ValueError(f"app id {app_id!r}: use lower-case letters, digits, - and _")
        if orientation is not None and orientation not in ORIENTATIONS:
            raise ValueError(f"orientation {orientation!r}: use one of {', '.join(ORIENTATIONS)}")
        # how the screen sits on the tag; None = what layout.xml says, else portrait. The
        # owner can change it on the Apps page, which wins over this.
        self.orientation = orientation
        # it divides its content over a set of tags (tag.screen_index); else each shows the same
        self.spreads = bool(spreads)
        self.id = app_id
        self.title = title or app_id
        self.description = description
        self.layout = layout
        self.icon = icon or None
        self.folder = None                      # set by the loader: the app's own folder
        self.render_fn: Callable | None = None
        self.data_fn: Callable | None = None
        self.on_open_fn: Callable | None = None
        self.on_tap_fn: Callable | None = None
        self.page_fn: Callable | None = None
        self.phone_screen = bool(phone_screen)  # the phone page shows the tag's screen at the top
        self.controls: list[Control] = []
        self.config_fields: list[ConfigField] = []
        self.timers: list[Timer] = []
        self.sensors: list[Sensor] = []
        self.events: dict[str, str] = {}        # id -> label

    # ── declarations ───────────────────────────────────────────────────────
    def config_field(self, key: str, label: str = "", default: str | bool = "", type: str = "text",  # noqa: A002
                     options=None, min: float | None = None, max: float | None = None,  # noqa: A002
                     step: float | None = None, help: str = "",  # noqa: A002
                     keep: int = 0, every: int = 60) -> None:
        """A per-tag setting the user fills in on the Apps tab. type picks the input and
        what may be saved:
            "text"    anything
            "time"    "20:00"
            "date"    "2026-12-31"
            "number"  "7" or "52.09"; min, max and step limit it
            "choice"  one of options: ["a", "b"] or [("c", "Celsius"), ("f", "Fahrenheit")]
            "toggle"  a switch
        tag.config[key] is a string (call int() or float() on a number), except a toggle,
        which is True or False. A setting left empty is the default. help is a line under it.
        keep=24, every=60 on a number remembers its last 24 values, an hour apart, for a chart:
        tag.history(key). Useful when the setting follows a sensor (its Link button)."""
        if any(f.key == key for f in self.config_fields):
            raise ValueError(f"config field {key!r} declared twice")
        if type not in FIELD_TYPES:
            raise ValueError(f"config field {key!r}: type is one of {', '.join(FIELD_TYPES)}")
        choices = [[str(o[0]), str(o[1])] if isinstance(o, (tuple, list)) else [str(o), str(o)]
                   for o in options or []]
        if type == "choice" and not choices:
            raise ValueError(f"config field {key!r}: a choice needs options=[...]")
        if keep and type != "number":
            raise ValueError(f"config field {key!r}: only a number can keep its last values")
        made = ConfigField(key, label or key, default, type, choices, min, max, step, help,
                           *(series.check(keep, every) if keep else (0, 60)))
        if type == "toggle":
            made.default = made.clean(default) if default != "" else False
        elif type != "text" and default != "":
            made.default = made.clean(default)
        self.config_fields.append(made)

    def config_defaults(self) -> dict:
        return {f.key: f.default for f in self.config_fields}

    def check_config(self, config: dict) -> dict:
        """The settings as they are stored: each checked against its type, empty ones left
        out (they are the default). ValueError names the first that does not fit."""
        fields = {f.key: f for f in self.config_fields}
        out = {}
        for key, value in config.items():
            if value is None or value == "":
                continue
            out[key] = fields[key].clean(value) if key in fields else value
        return out

    def read_config(self, stored: dict) -> dict:
        """Stored settings with the defaults filled in. A toggle is always True or False,
        also when an older version of the app stored something else under its name."""
        out = {**self.config_defaults(), **stored}
        for f in self.config_fields:
            if f.type == "toggle":
                try:
                    out[f.key] = f.clean(out[f.key])
                except ValueError:
                    out[f.key] = f.default
        return out

    def render(self, fn: Callable) -> Callable:
        """@app.render: fn(tag, canvas) draws the tag's screen."""
        self.render_fn = fn
        return fn

    def data(self, fn: Callable) -> Callable:
        """@app.data: fn(tag) -> dict, what the layout sees as `data`. Read-only: it
        runs on every redraw, so change nothing here (that is what actions are for)."""
        self.data_fn = fn
        return fn

    def layout_path(self, display: DisplayPreset | None = None):
        """The layout file, for this display if it has its own; None when the app draws in Python."""
        if not self.layout or self.folder is None:
            return None
        folder = self.folder if isinstance(self.folder, Path) else Path(self.folder)
        if display is None:
            return folder / self.layout
        files = _folder_files(folder)
        return folder / pick_layout(self.layout, display, files.__contains__)

    def page(self, fn: Callable) -> Callable:
        """@app.page: fn(tag) returns extra content for the phone page (what an NFC tap
        opens), shown under the tag's screen and above the buttons. Return a list of:
            "a paragraph"                          plain text
            ("Label", "value")                     a row of a small table of facts
            {"heading": "This week"}               a heading
            {"note": "small, grey text"}
            {"link": "Forecast", "url": "https://..."}
        It runs on every page view, so it only reads (tag.data, tag.var...); never fetch.
        The page has no scripts and no HTML of the app's own: this is all it can add.
        InkApp(..., phone_screen=False) leaves the tag's screen off the page."""
        self.page_fn = fn
        return fn

    def on_open(self, fn: Callable) -> Callable:
        """@app.on_open: fn(tag) runs when a phone opens the tag's page (the link an NFC
        tap gives it). Needs the phone to reach the server's web address."""
        self.on_open_fn = fn
        return fn

    def on_tap(self, fn: Callable) -> Callable:
        """@app.on_tap: fn(tag) runs when the tag itself reports an NFC tap over the radio:
        any phone or NFC reader held to it, whether or not a page opens. It comes through the
        hub, so it works without the phone page or the web address, as long as the server
        runs. Only the app on that tag hears it. The screen is redrawn after, and the tag
        picks it up at its follow-up poll a few seconds later. A phone that also opens the
        page runs on_open as well, so an app with both should not count a tap twice."""
        self.on_tap_fn = fn
        return fn

    def every(self, minutes: float = 0, hours: float = 0, days: float = 0):
        """@app.every(minutes=30), @app.every(hours=2), @app.every(days=1): fn(tag) runs every
        so often for each tag the app runs on, and once when it is put on a tag. The screen is redrawn afterwards and sent
        only if it changed, so a timer that changes nothing costs the tag nothing.
        Draw no clock on the screen unless it is the point: it changes every time."""
        minutes = minutes + hours * 60 + days * 1440
        if minutes < MIN_TIMER_MINUTES:
            raise ValueError(f"@app.every: at least {MIN_TIMER_MINUTES} minute")

        def deco(fn: Callable) -> Callable:
            tid = getattr(fn, "__name__", "timer")
            if any(t.id == tid for t in self.timers):
                tid = f"{tid}-{len(self.timers) + 1}"
            self.timers.append(Timer(tid, float(minutes), fn))
            return fn
        return deco

    def _add(self, kind, label: str, action_id: str | None, placeholder: str = ""):
        cid = action_id or slug(label)

        def deco(fn: Callable) -> Callable:
            if self.action(cid) is not None:
                raise ValueError(f"action {cid!r} declared twice in app {self.id!r}")
            self.controls.append(Control(cid, kind, label, placeholder, fn))
            return fn
        return deco

    def button(self, label: str, id: str | None = None):  # noqa: A002 - reads well for authors
        """@app.button("Took my pill"): fn(tag) runs when the button is pressed."""
        return self._add("button", label, id)

    def text_input(self, label: str, placeholder: str = "", id: str | None = None):  # noqa: A002
        """@app.text_input("Message"): fn(tag, text) runs when text is sent."""
        return self._add("text", label, id, placeholder)

    # ── the smart home (Home Assistant, Gladys) ────────────────────────────
    @staticmethod
    def _name(what: str, name: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", name):
            raise ValueError(f"{what} id {name!r}: use lower-case letters, digits and _, a letter first")
        return name

    def sensor(self, label: str, unit: str = "", type: str = "number", id: str | None = None):  # noqa: A002
        """@app.sensor("Pills left", unit="pills"): fn(tag) returns a value the smart home can
        see and use. type is "number", "text" or "yesno"; None means unknown. Like @app.data
        it only reads: it runs again after every action, timer and redraw, and once a minute.
        Only seen when the owner shares the app (Settings > Smart home)."""
        if type not in SENSOR_TYPES:
            raise ValueError(f"sensor {label!r}: type is one of {', '.join(SENSOR_TYPES)}")
        sid = self._name("sensor", id or slug(label).replace("-", "_"))

        def deco(fn: Callable) -> Callable:
            if any(s.id == sid for s in self.sensors):
                raise ValueError(f"sensor {sid!r} declared twice in app {self.id!r}")
            self.sensors.append(Sensor(sid, label, type, unit, fn))
            return fn
        return deco

    def event(self, id: str, label: str = "") -> None:  # noqa: A002
        """app.event("pill_taken", "Pill taken"): something that can start an automation.
        Say that it happened with tag.emit("pill_taken")."""
        if self._name("event", id) in self.events:
            raise ValueError(f"event {id!r} declared twice in app {self.id!r}")
        self.events[id] = label or id.replace("_", " ").capitalize()

    # ── lookups ────────────────────────────────────────────────────────────
    def action(self, action_id: str) -> Control | None:
        return next((c for c in self.controls if c.id == action_id), None)

    def describe(self) -> dict:
        return {"id": self.id, "title": self.title, "description": self.description,
                "icon": self.icon,
                "controls": [c.as_dict() for c in self.controls],
                "config_fields": [f.as_dict() for f in self.config_fields],
                "has_render": self.render_fn is not None or bool(self.layout),
                "layout": self.layout if self.render_fn is None else None,
                "has_on_open": self.on_open_fn is not None,
                "has_on_tap": self.on_tap_fn is not None,
                "orientation": self.orientation, "spreads": self.spreads,
                "has_page": self.page_fn is not None,
                "sensors": [s.as_dict() for s in self.sensors],
                "events": [{"id": i, "label": label} for i, label in self.events.items()],
                "timers": [t.as_dict() for t in self.timers]}

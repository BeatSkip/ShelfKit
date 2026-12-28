"""AppHost: runs the apps for the server.

It owns three things:

* **bindings** - which app owns which tag's screen (main store, `app_bindings`),
* **one AppStore per app** - the app's own database, `inkapps/<id>/data/app.db`,
* **the path to the panel** - render the app's screen, and queue it for the tag
  unless it is identical to what was queued last (every push costs tag battery).

App code only ever sees a TagContext and a Canvas. Every call into an app is
wrapped: an exception becomes an error result plus a line in that app's log, and
nothing is pushed. One lock per app serialises its callbacks, since the phone page
and the admin UI can call at the same moment.

The host is given its collaborators instead of reaching for the App:

    enqueue(kind, addr, label, **params) -> dict     App.enqueue
    tag_info(hex_id) -> {"alias", "notes", "battery", "display"}
    fetch(url, params, timeout) -> JSON           what tag.fetch_json uses (default: HTTP)
    clock() -> datetime                           the time apps draw for (tests pick one)

Timers (@app.every) run on a scheduler thread (start_scheduler). They run once when an
app is put on a tag. After a server start the first pass only learns them, so a
restart does not set off a burst of fetches: each runs one interval later. A timer
that fails waits its full interval too, so there is no retry loop against a dead web
API. Timer runs are logged only when they push or fail.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import threading
import time
import traceback
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .. import displays, series, server_status

if TYPE_CHECKING:
    from PIL import Image
from .appstore import AppStore, app_db_path
from .loader import INKAPPS_DIR, LoadedApp, load_app, load_apps
from .screen import AppError, LayoutError, draw_screen, screen_orientation
from . import appsettings
from .sdk import HISTORY, ORIENTATIONS, InkApp, TagContext, clear_layout_cache, http_json, page_blocks, pick_layout

LOG_LINES = 200
_DAY_WORDS = re.compile(r"\|\s*(?:days|ago|relative)\b")
DISABLED_KEY = "inkapps.disabled"     # main store settings: {app_id: {title, description, icon, at}}
INSTALLED_KEY = "inkapps.installed"   # {app_id: unix time first seen}
ORIENT_KEY = "inkapps.orientation"     # {app_id: orientation the owner picked on the Apps page}
SETS_KEY = "inkapps.sets"             # {app_id: [{"key": "set:1a2b3c", "tags": [hex, ...]}]}
SET_MAX = 8
SOURCES_KEY = "inkapps.sources"       # {app_id: where it was installed from} (install.py)
LAYOUT_KEY = "inkapps.layout"         # the Apps grid: order and groups (see set_layout)
DEFAULT_IMAGE_DIR = Path(__file__).resolve().parents[2] / "data" / "apps"

__all__ = ["AppError", "AppHost", "LayoutError"]


class AppHost:
    def __init__(self, store, enqueue: Callable[..., dict], tag_info: Callable[[str], dict],
                 root: Path = INKAPPS_DIR, image_dir: Path = DEFAULT_IMAGE_DIR,
                 fetch: Callable | None = None, clock: Callable[[], datetime] = datetime.now
                 ) -> None:
        self.store = store
        self.enqueue = enqueue
        self.tag_info = tag_info
        self.fetch = fetch or http_json
        self.clock = clock
        self.status: Callable[[], dict] | None = None         # the whole system, for tag.server()
        self.machine = server_status.Machine()
        self._due: dict[tuple[str, str, str], float] = {}     # (app, tag, timer) -> when
        self._slots: dict[str, tuple] = {}                    # tag -> where its histories were last seen
        # for the smart home; both are called on the thread that ran the app and return at once
        self.on_emit: Callable = lambda hex_id, app_id, event, details: None
        self.on_change: Callable = lambda hex_id: None
        self._readings: dict[tuple[str, str], tuple[float, dict]] = {}   # (app, tag) -> (when, values)
        self._sensor_errors: dict[tuple[str, str, str], str] = {}
        self._scheduler: threading.Thread | None = None
        self._stop = threading.Event()
        self.root = Path(root)
        self.image_dir = Path(image_dir)
        self._lock = threading.RLock()
        self._app_locks: dict[str, threading.RLock] = {}
        self._stores: dict[str, AppStore] = {}
        self._logs: dict[str, deque] = {}
        self.loaded: dict[str, LoadedApp] = {}
        self.reload()

    # ── apps ───────────────────────────────────────────────────────────────
    def reload(self) -> dict[str, LoadedApp]:
        """Import every app afresh (picks up edits). Stores stay open. Disabled apps
        are listed but not imported."""
        clear_layout_cache()
        loaded = load_apps(self.root, disabled=self._disabled())
        with self._lock:
            self.loaded = loaded
            self._readings.clear()
            self._sensor_errors.clear()
        self._note_installed(loaded)
        for item in loaded.values():
            if item.error:
                self._log(item.id, f"load failed: {item.error}")
        return loaded

    def apps(self, bindings: list[dict] | None = None) -> list[dict]:
        bound: dict[str, list[str]] = {}
        for b in (self.store.app_bindings() if bindings is None else bindings):
            bound.setdefault(b["app_id"], []).append(b["hex_id"])
        all_settings = self.store.settings()
        off = all_settings.get(DISABLED_KEY) or {}
        installed = all_settings.get(INSTALLED_KEY) or {}
        sources = all_settings.get(SOURCES_KEY) or {}
        orientations = all_settings.get(ORIENT_KEY) or {}
        sets_all = all_settings.get(SETS_KEY) or {}
        presets = [displays.preset(d["id"]) for d in displays.app_sizes()]
        out = []
        for item in self.loaded.values():
            entry = (item.app.describe() if item.app else
                     {"id": item.id, "title": item.id, "description": "", "icon": None,
                      "controls": [], "config_fields": [], "has_render": False,
                      "has_on_open": False, "has_on_tap": False, "timers": []})
            if item.disabled:                    # not imported: what it was when disabled
                entry.update({k: v for k, v in (off.get(item.id) or {}).items()
                              if k in ("title", "description", "icon")})
            item_tags = bound.get(item.id, [])
            item_orient = orientations.get(item.id)
            raw_sets = sets_all.get(item.id) or []
            entry.update(error=item.error, tags=item_tags,
                         sets=[live for s in raw_sets
                               if len(live := [t for t in s["tags"] if t in item_tags]) > 1],
                         disabled=item.disabled, installed_at=installed.get(item.id),
                         source={k: v for k, v in sources[item.id].items() if k != "files"}
                         if item.id in sources else None,
                         orientation_set=item_orient,
                         orientation_app=(screen_orientation(item.app) if item.app else "portrait"),
                         screen_orientation=(screen_orientation(item.app, item_orient)
                                             if item.app else "portrait"),
                         screens=self._screens(item.app, item_orient or "", presets) if item.app else [])
            out.append(entry)
        return out

    def _screens(self, app: InkApp, chosen_orient: str | None = None, presets=None) -> list[dict]:
        """Per panel: how the app sits on it and which layout file it is drawn from.
        chosen_orient: the owner's choice, "" for none; None = look it up."""
        out = []
        orient = (self._orientations().get(app.id) if chosen_orient is None else chosen_orient) or app.orientation
        if presets is None:
            presets = [displays.preset(d["id"]) for d in displays.app_sizes()]
        for p in presets:
            path = app.layout_path(p) if app.render_fn is None else None
            out.append({"display": p.id, "layout": path.name if path else None,
                        "own": bool(path and path.name != app.layout),
                        "orientation": screen_orientation(app, orient, p, layout_path=path)})
        return out

    # ── the screen's orientation, per app ─────────────────────────────────────
    def _orientations(self) -> dict:
        return self.store.setting(ORIENT_KEY, {}) or {}

    def set_orientation(self, app_id: str, orientation: str | None) -> dict:
        """The owner's orientation for an app ("" or None: back to what the app says), then
        every tag running it is redrawn; a changed screen goes out at its next check-in."""
        if app_id not in self.loaded:
            return {"ok": False, "error": f"no app {app_id!r}"}
        if orientation and orientation not in ORIENTATIONS:
            return {"ok": False, "error": f"orientation is one of {', '.join(ORIENTATIONS)}"}
        chosen = dict(self._orientations())
        if orientation:
            chosen[app_id] = orientation
        else:
            chosen.pop(app_id, None)
        self.store.set_setting(ORIENT_KEY, chosen)
        pushed, errors = 0, []
        for b in self.store.app_bindings():
            if b["app_id"] == app_id:
                r = self.refresh(b["hex_id"])
                pushed += bool(r.get("pushed"))
                if not r.get("ok"):
                    errors.append(f"{b['hex_id']}: {r.get('error')}")
        item = self.loaded[app_id]
        now = screen_orientation(item.app, orientation) if item.app else "portrait"
        self._log(app_id, f"orientation {now}" + (" (the owner's choice)" if orientation else ""))
        return {"ok": not errors, "orientation": now, "pushed": pushed,
                "error": "; ".join(errors) or None}

    def _orientation(self, app: InkApp) -> str | None:
        return self._orientations().get(app.id) or app.orientation

    # ── the Apps tab's own state: disabled apps, install dates, the grid ──────
    def _disabled(self) -> dict:
        return self.store.setting(DISABLED_KEY, {}) or {}

    def _note_installed(self, loaded: dict[str, LoadedApp]) -> None:
        """Remember when each app was first seen: its folder's creation time (on
        Windows; the last metadata change elsewhere), so a new server learns the
        real dates of apps that were already there."""
        seen = dict(self.store.setting(INSTALLED_KEY, {}) or {})
        new = {}
        for item in loaded.values():
            if item.id not in seen:
                try:
                    st = item.path.stat()
                    new[item.id] = getattr(st, "st_birthtime", None) or st.st_ctime
                except OSError:
                    new[item.id] = time.time()
        if new:
            seen.update(new)
            self.store.set_setting(INSTALLED_KEY, seen)

    def disable(self, app_id: str) -> dict:
        """Stop the app on every tag and stop importing it. Its folder, settings and
        stored data stay, so enable() brings it back as it was."""
        item = self.loaded.get(app_id)
        if item is None:
            return {"ok": False, "error": f"no app {app_id!r}"}
        if item.disabled:
            return {"ok": True, "stopped": []}
        stopped = [b["hex_id"] for b in self.store.app_bindings() if b["app_id"] == app_id]
        for hex_id in stopped:
            self.unbind(hex_id, redraw=False)
        snap = {"title": item.app.title if item.app else app_id,
                "description": item.app.description if item.app else "",
                "icon": item.app.icon if item.app else None, "at": time.time()}
        off = dict(self._disabled())
        off[app_id] = snap
        self.store.set_setting(DISABLED_KEY, off)
        with self._lock:
            self.loaded = {**self.loaded, app_id: LoadedApp(app_id, item.path, None, None, True)}
        self._log(app_id, "disabled" + (f", stopped on {', '.join(stopped)}" if stopped else ""))
        return {"ok": True, "stopped": stopped}

    def enable(self, app_id: str) -> dict:
        off = dict(self._disabled())
        item = self.loaded.get(app_id)
        if item is None and app_id not in off:
            return {"ok": False, "error": f"no app {app_id!r}"}
        off.pop(app_id, None)
        self.store.set_setting(DISABLED_KEY, off)
        if item is None:
            self.reload()
        else:
            fresh = load_app(item.path)
            with self._lock:
                self.loaded = {**self.loaded, app_id: fresh}
            if fresh.error:
                self._log(app_id, f"load failed: {fresh.error}")
        self._log(app_id, "enabled")
        loaded = self.loaded.get(app_id)
        return {"ok": True, "error": loaded.error if loaded else None}

    def layout(self) -> list:
        return self.store.setting(LAYOUT_KEY, []) or []

    def set_layout(self, layout) -> dict:
        """The Apps grid: its order and groups, as
        ["app_id", {"id": "g1", "name": "Daily", "apps": ["pill", ...]}, ...].
        Ids the server does not know are kept: an app may be back after a reload."""
        if not isinstance(layout, list) or len(layout) > 500:
            return {"ok": False, "error": "layout is a list of app ids and groups"}
        clean, seen = [], set()

        def app_id(x) -> str | None:
            x = str(x)
            if not x or len(x) > 64 or x in seen:
                return None
            seen.add(x)
            return x

        for entry in layout:
            if isinstance(entry, dict):
                apps = [a for a in map(app_id, entry.get("apps") or []) if a]
                if apps:
                    clean.append({"id": str(entry.get("id") or "")[:32] or f"g{len(clean)}",
                                  "name": str(entry.get("name") or "Group").strip()[:40] or "Group",
                                  "apps": apps})
            elif isinstance(entry, str):
                a = app_id(entry)
                if a:
                    clean.append(a)
        self.store.set_setting(LAYOUT_KEY, clean)
        return {"ok": True, "layout": clean}

    def create(self, spec: dict, dry_run: bool = False) -> dict:
        """The New app wizard: write inkapps/<id>/ and load it. With dry_run, only
        return the files it would write (the wizard's review step)."""
        from . import scaffold
        try:
            files = scaffold.files(spec)
        except scaffold.SpecError as exc:
            return {"ok": False, "error": str(exc)}
        app_id = scaffold.check(spec)["id"]
        folder = self.root / app_id
        if folder.exists() or app_id in self.loaded:
            return {"ok": False, "error": f"inkapps/{app_id}/ already exists"}
        if dry_run:
            return {"ok": True, "id": app_id, "files": files}
        folder.mkdir(parents=True)
        for name, text in files.items():
            (folder / name).write_text(text, encoding="utf-8", newline="\n")
        installed = dict(self.store.setting(INSTALLED_KEY, {}) or {})
        installed[app_id] = time.time()
        self.store.set_setting(INSTALLED_KEY, installed)
        fresh = load_app(folder)
        with self._lock:
            self.loaded = {**self.loaded, app_id: fresh}
        self._log(app_id, "created" + (f"; load failed: {fresh.error}" if fresh.error else ""))
        return {"ok": True, "id": app_id, "files": files, "error": fresh.error}

    def _app(self, app_id: str) -> InkApp:
        item = self.loaded.get(app_id)
        if item is None:
            raise AppError(f"no app {app_id!r} in {self.root}")
        if item.disabled:
            raise AppError(f"app {app_id!r} is disabled")
        if item.app is None:
            raise AppError(f"app {app_id!r} did not load: {item.error}")
        return item.app

    def store_of(self, app_id: str) -> AppStore:
        """The app's own database, opened on first use."""
        with self._lock:
            st = self._stores.get(app_id)
            if st is None:
                item = self.loaded.get(app_id)
                folder = item.path if item else self.root / app_id
                st = self._stores[app_id] = AppStore(app_db_path(folder), app_id)
            return st

    def app_data(self, app_id: str) -> dict:
        """What the app has stored, for the Apps tab: per tag its settings (defaults
        filled in) and data, the shared document, and its own tables with row counts."""
        item = self.loaded.get(app_id)
        if item is None:                       # never create a folder for a stray id
            return {"ok": False, "error": f"no app {app_id!r} in {self.root}"}
        path = app_db_path(item.path)
        bound = {b["hex_id"]: b for b in self.store.app_bindings() if b["app_id"] == app_id}
        with self._lock:
            opened = app_id in self._stores
        if not opened and not path.exists() and not bound:     # looking writes nothing
            return {"ok": True, "app": app_id, "path": str(path), "size": 0, "shared": {},
                    "tags": [], "tables": []}
        st = self.store_of(app_id)
        dump = st.dump()
        defaults = item.app.config_defaults() if item.app else {}
        homes = {t: s["key"] for s in self._sets(app_id) for t in s["tags"] if t in bound}
        hexes = sorted(h for h in set(dump["config"]) | set(dump["state"]) | set(bound)
                       if h and not h.startswith("set:"))
        tags = [{"hex_id": hx, "bound": hx in bound,
                 "config": {**defaults, **dump["config"].get(homes.get(hx, hx), {})},
                 "state": dump["state"].get(homes.get(hx, hx), {}),
                 "updated": dump["updated"].get(homes.get(hx, hx)),
                 "last_push_at": (bound.get(hx) or {}).get("last_push_at")}
                for hx in hexes]
        size = sum(p.stat().st_size for p in st.path.parent.glob(st.path.name + "*")
                   if p.is_file())
        return {"ok": True, "app": app_id, "path": str(st.path), "size": size,
                "shared": dump["state"].get("", {}), "tags": tags, "tables": dump["tables"]}

    def _app_lock(self, app_id: str) -> threading.RLock:
        with self._lock:
            return self._app_locks.setdefault(app_id, threading.RLock())

    def close(self) -> None:
        self.stop_scheduler()
        with self._lock:
            for st in self._stores.values():
                st.close()
            self._stores.clear()

    # ── log ────────────────────────────────────────────────────────────────
    def _log(self, app_id: str, line: str) -> None:
        with self._lock:
            self._logs.setdefault(app_id, deque(maxlen=LOG_LINES)).append([time.time(), line])

    def log(self, app_id: str) -> list[list]:
        with self._lock:
            return [list(x) for x in self._logs.get(app_id, ())]

    def _failed(self, app_id: str, hex_id: str, what: str, exc: BaseException) -> dict:
        tail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)[-2:])
        self._log(app_id, f"[{hex_id}] {what} failed: {type(exc).__name__}: {exc}\n{tail.strip()}")
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # ── sets: several tags as one view ─────────────────────────────────────
    # A set has settings and data of its own, kept in the app's store under its key, so a tag can
    # leave it, also the first one, and the rest goes on. A tag that leaves takes a copy along.
    def _sets(self, app_id: str) -> list[dict]:
        return (self.store.setting(SETS_KEY, {}) or {}).get(app_id, [])

    def _save_sets(self, app_id: str, sets: list[dict]) -> None:
        every = {k: v for k, v in (self.store.setting(SETS_KEY, {}) or {}).items() if k != app_id}
        if sets:
            every[app_id] = sets
        self.store.set_setting(SETS_KEY, every)

    def _bound_to(self, app_id: str) -> set[str]:
        return {b["hex_id"] for b in self.store.app_bindings() if b["app_id"] == app_id}

    def _set_of(self, app_id: str, hex_id: str) -> tuple[str, list[str]]:
        """(where its settings and data are, the tags it is one view with, in order)."""
        for s in self._sets(app_id):
            if hex_id in s["tags"]:
                bound = self._bound_to(app_id)
                if hex_id in bound:
                    return s["key"], [t for t in s["tags"] if t in bound]
        return hex_id, [hex_id]

    @staticmethod
    def _copy(st: AppStore, source: str, target: str) -> None:
        if source != target:
            st.set_config(target, st.config(source))
            st.set_state(target, st.state(source))

    def set_sets(self, app_id: str, wanted: list) -> dict:
        """All sets of an app: [[hex, hex, ...], ...], each in the order of its screens. A new set
        starts with the settings and data of its first tag. Then what changed is redrawn."""
        try:
            self._app(app_id)
        except AppError as exc:
            return {"ok": False, "error": str(exc)}
        bound, seen = self._bound_to(app_id), set()
        if not isinstance(wanted, list) or not all(isinstance(tags, list) for tags in wanted):
            return {"ok": False, "error": "sets is a list of lists of tags"}
        wanted = [[str(t).upper() for t in tags] for tags in wanted]
        for tags in wanted:
            if not 2 <= len(tags) <= SET_MAX:
                return {"ok": False, "error": f"a set has 2 to {SET_MAX} tags"}
            for t in tags:
                if t not in bound:
                    return {"ok": False, "error": f"tag {t} does not run this app"}
                if t in seen:
                    return {"ok": False, "error": f"tag {t} can be in a set once"}
                seen.add(t)
        with self._app_lock(app_id):
            st, old = self.store_of(app_id), self._sets(app_id)
            was = {t: (s["key"], s["tags"]) for s in old for t in s["tags"]}
            new, used = [], set()
            for tags in wanted:             # a set that only gains, loses or moves tags stays that set
                same = max((s for s in old if s["key"] not in used),
                           key=lambda s: (len(set(s["tags"]) & set(tags)), tags[0] in s["tags"]), default=None)
                if same and set(same["tags"]) & set(tags):
                    key = same["key"]
                else:
                    key = f"set:{uuid.uuid4().hex[:6]}"
                    self._copy(st, was.get(tags[0], (tags[0],))[0], key)
                used.add(key)
                new.append({"key": key, "tags": tags})
            now = {t: (s["key"], s["tags"]) for s in new for t in s["tags"]}
            for t, (key, _) in was.items():
                if t not in now:
                    self._copy(st, key, t)
            for s in old:
                if s["key"] not in used:
                    st.forget_tag(s["key"])
            self._save_sets(app_id, new)
        changed = sorted(t for t in was.keys() | now.keys() if was.get(t) != now.get(t) and t in bound)
        for t in changed:
            self._forget_due(t)
        self._log(app_id, "sets: " + ("; ".join(" + ".join(s["tags"]) for s in new) or "none"))
        return self._redraw(app_id, changed)

    def _redraw(self, app_id: str, hexes: list[str]) -> dict:
        """refresh() for these tags, once per set."""
        done, pushed, errors = set(), False, []
        for t in hexes:
            if t not in done:
                done.update(self._set_of(app_id, t)[1])
                self._stale(app_id, t)
                r = self.refresh(t)
                pushed = pushed or bool(r.get("pushed"))
                if not r.get("ok"):
                    errors.append(r.get("error") or "")
        return {"ok": not errors, "pushed": pushed, "skipped": None if pushed else "identical",
                "error": "; ".join(errors) or None}

    def _leave_set(self, app_id: str, hex_id: str, copy: bool = True) -> list[str]:
        """The tag is no longer in a set; returns the tags that stay. A set of one is no set."""
        with self._app_lock(app_id):
            sets = self._sets(app_id)
            mine = next((s for s in sets if hex_id in s["tags"]), None)
            if mine is None:
                return []
            rest = [t for t in mine["tags"] if t != hex_id]
            if app_id in self.loaded:            # else its folder is gone, and the data with it
                st = self.store_of(app_id)
                if copy:
                    self._copy(st, mine["key"], hex_id)
                if len(rest) == 1:
                    self._copy(st, mine["key"], rest[0])
                    st.forget_tag(mine["key"])
            self._save_sets(app_id, [s if s is not mine else {**s, "tags": rest} for s in sets
                                     if s is not mine or len(rest) > 1])
        for t in rest:
            self._forget_due(t)
        return rest

    def tidy_sets(self) -> None:
        """A tag can lose its app elsewhere (it got a template): then the rest of its set goes on."""
        for app_id, sets in list((self.store.setting(SETS_KEY, {}) or {}).items()):
            bound = self._bound_to(app_id)
            for t in [t for s in sets for t in s["tags"] if t not in bound]:
                rest = [x for x in self._leave_set(app_id, t) if x in bound]
                if rest:
                    self._redraw(app_id, rest)

    # ── bindings ───────────────────────────────────────────────────────────
    def bind(self, hex_id: str, app_id: str, config: dict | None = None) -> dict:
        """Give the tag's screen to the app, save its settings, push its first screen."""
        hex_id = hex_id.upper()
        try:
            app = self._app(app_id)
            config = app.check_config(config) if config is not None else None
        except (AppError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        before = self.store.app_binding(hex_id)
        if before and before["app_id"] != app_id:
            self.unbind(hex_id)
        if config is not None:
            self._put_config(app_id, self._set_of(app_id, hex_id)[0], config)
        self.store.bind_app(hex_id, app_id)
        self._log(app_id, f"[{hex_id}] bound")
        self._forget_due(hex_id)
        self._run_timers(hex_id)                 # fresh data before the first screen
        return self.refresh(hex_id, force=True)

    def unbind(self, hex_id: str, redraw: bool = True) -> dict:
        """The tag no longer runs an app. Its data stays in the app's store. The tags it was in a
        set with are redrawn, unless they are about to be stopped too (redraw=False)."""
        hex_id = hex_id.upper()
        binding = self.store.app_binding(hex_id)
        rest = self._leave_set(binding["app_id"], hex_id) if binding else []
        self.store.unbind_app(hex_id)
        self._forget_due(hex_id)
        if binding:
            self._log(binding["app_id"], f"[{hex_id}] unbound")
        if rest and redraw:
            self._redraw(binding["app_id"], rest)
        return {"ok": True}

    def set_config(self, hex_id: str, config: dict) -> dict:
        hex_id = hex_id.upper()
        binding = self.store.app_binding(hex_id)
        if binding is None:
            return {"ok": False, "error": f"tag {hex_id} runs no app"}
        try:
            config = self._app(binding["app_id"]).check_config(config)
        except (AppError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        home, members = self._set_of(binding["app_id"], hex_id)
        # what follows a value elsewhere is not the form's to change: it may be an old page
        now = self.store_of(binding["app_id"]).config(home)
        for link in self.store.links():
            if link["hex_id"] in members and link["template_id"] == f"app:{binding['app_id']}":
                config.pop(link["name"], None)
                if link["name"] in now:
                    config[link["name"]] = now[link["name"]]
        self._put_config(binding["app_id"], home, config)
        self._stale(binding["app_id"], hex_id)
        return self.refresh(hex_id)

    def change_config(self, hex_id: str, changes: dict) -> bool:
        """Some settings of the tag's app, the others as they are: True when one changed.
        Doesn't redraw. AppError or ValueError when a value doesn't fit."""
        hex_id = hex_id.upper()
        app_id = self._bound(hex_id)
        app = self._app(app_id)
        unknown = sorted(set(changes) - {f.key for f in app.config_fields})
        if unknown:
            raise ValueError(f"{app.title} has no setting {', '.join(unknown)}")
        with self._app_lock(app_id):
            st, home = self.store_of(app_id), self._set_of(app_id, hex_id)[0]
            old = st.config(home)
            # only the new ones are checked: an old one may be from before a rule
            kept = {k: v for k, v in old.items() if k not in changes}
            new = {**kept, **app.check_config(changes)}
            if app.read_config(new) == app.read_config(old):
                return False
            self._put_config(app_id, home, new)
        self._stale(app_id, hex_id)
        return True

    def _put_config(self, app_id: str, home: str, config: dict) -> None:
        """Store settings; one declared with keep= also remembers its new value."""
        app, st = self._app(app_id), self.store_of(app_id)
        with self._app_lock(app_id):
            old = st.config(home)
            st.set_config(home, config)
            changed = [f for f in app.config_fields if f.keep and config.get(f.key) not in (None, "")
                       and config[f.key] != old.get(f.key)]
            if not changed:
                return
            state, now = st.state(home), self.clock().timestamp()
            for f in changed:
                try:
                    value = float(config[f.key])
                except (TypeError, ValueError):
                    continue
                kept = state.setdefault(HISTORY, {})
                kept[f.key] = {"keep": f.keep, "every": f.every, "points": series.add(
                    (kept.get(f.key) or {}).get("points"), value, now, f.keep, f.every)}
            st.set_state(home, state)

    def moved_on(self) -> list[str]:
        """Tags whose histories are a step behind: time went by, also when no new value came in."""
        out, now = [], self.clock().timestamp()
        for b in self.store.app_bindings():
            app_id, hex_id = b["app_id"], b["hex_id"]
            if self.app_of(hex_id) is None:
                continue
            kept = self.store_of(app_id).state(self._set_of(app_id, hex_id)[0]).get(HISTORY) or {}
            slots = tuple(sorted((name, series.slot(now, k["every"])) for name, k in kept.items()))
            if self._reads_today(hex_id):
                slots += (("day", series.slot(now, 1440)),)
            if slots and slots != self._slots.get(hex_id):
                self._slots[hex_id] = slots
                out.append(hex_id)
        return out

    def _reads_today(self, hex_id: str) -> bool:
        """The layout says how long ago or how far off a date is, so it is drawn again every day."""
        app = self.app_of(hex_id)
        path = app.layout_path(displays.preset((self.tag_info(hex_id) or {}).get("display"))) \
            if app and app.render_fn is None else None
        try:
            return path is not None and bool(_DAY_WORDS.search(path.read_text(encoding="utf-8")))
        except OSError:
            return False

    # ── what the smart home sees ───────────────────────────────────────────
    READ_S = 60.0           # a sensor may follow the clock, so look again this often

    def _stale(self, app_id: str, hex_id: str) -> None:
        """Its sensors may say something else now."""
        members = self._set_of(app_id, hex_id)[1]
        with self._lock:
            for t in members:
                old = self._readings.get((app_id, t))
                if old:
                    self._readings[(app_id, t)] = (float("-inf"), old[1])
        for t in members:
            self.on_change(t)

    def app_of(self, hex_id: str) -> InkApp | None:
        """The app on this tag, when it is loaded and enabled."""
        binding = self.store.app_binding(hex_id.upper())
        item = self.loaded.get(binding["app_id"]) if binding else None
        return item.app if item and not item.disabled else None

    def settings_of(self, hex_id: str) -> dict:
        app = self.app_of(hex_id)
        return app.read_config(self.store_of(app.id).config(self._set_of(app.id, hex_id.upper())[0])) if app else {}

    def readings(self, hex_id: str) -> dict:
        """{sensor id: value} of the tag's app. Never waits long: while the app is busy (a slow
        download, say) it gives what it knew."""
        app = self.app_of(hex_id)
        if app is None or not app.sensors:
            return {}
        key = (app.id, hex_id)
        with self._lock:
            at, known = self._readings.get(key, (float("-inf"), {}))
        now = time.monotonic()
        if now - at < self.READ_S:
            return known
        lock = self._app_lock(app.id)
        if not lock.acquire(timeout=0.2):
            return known
        try:
            tag, values = self._context(app, hex_id), {}
            for sensor in app.sensors:
                error = ""
                try:
                    values[sensor.id] = sensor.read(tag)
                except Exception as exc:  # noqa: BLE001 - app code
                    values[sensor.id], error = None, f"{type(exc).__name__}: {exc}"
                spot = (app.id, hex_id, sensor.id)
                if error and self._sensor_errors.get(spot) != error:     # not every minute
                    self._log(app.id, f"[{hex_id}] sensor {sensor.id!r} failed: {error}")
                self._sensor_errors[spot] = error
            self._flush_logs(app.id, tag)
            with self._lock:
                self._readings[key] = (now, values)
            return values
        finally:
            lock.release()

    def rename_tag(self, old_hex: str, new_hex: str) -> None:
        """The tag got a new id: every app's data for it follows (the binding itself
        is moved by Store.rename_tag)."""
        for app_id, sets in list((self.store.setting(SETS_KEY, {}) or {}).items()):
            if any(old_hex in s["tags"] for s in sets):
                self._save_sets(app_id, [{**s, "tags": list(dict.fromkeys(
                    new_hex if t == old_hex else t for t in s["tags"]))} for s in sets])
        for st in self._existing_stores():
            st.rename_tag(old_hex, new_hex)

    def forget_tags(self, hex_ids) -> None:
        for app_id in list(self.store.setting(SETS_KEY, {}) or {}):
            rest = {t for hex_id in hex_ids for t in self._leave_set(app_id, hex_id, copy=False)}
            self._redraw(app_id, sorted(rest & self._bound_to(app_id)))
        for st in self._existing_stores():
            for hex_id in hex_ids:
                st.forget_tag(hex_id)

    def _existing_stores(self) -> list[AppStore]:
        """The stores of apps that have stored something: an app that never stored
        anything has nothing to rename or forget, and gets no database for it."""
        with self._lock:
            opened = set(self._stores)
        return [self.store_of(app_id) for app_id, item in self.loaded.items()
                if app_id in opened or app_db_path(item.path).exists()]

    # ── drawing ────────────────────────────────────────────────────────────
    def _peek_store(self, app_id: str) -> tuple[AppStore, bool]:
        """(store, throwaway). An app that has stored nothing gets an empty in-memory
        store, so looking at it (a preview) writes no file; close a throwaway after use."""
        with self._lock:
            opened = self._stores.get(app_id)
        if opened is not None:
            return opened, False
        item = self.loaded.get(app_id)
        if app_db_path(item.path if item else self.root / app_id).exists():
            return self.store_of(app_id), False
        return AppStore(":memory:", app_id), True

    def _context(self, app: InkApp, hex_id: str, st: AppStore | None = None) -> TagContext:
        def details(of: str) -> dict:
            try:
                return self.tag_info(of) or {}
            except Exception:  # noqa: BLE001 - the tag's details are a nicety
                return {}

        info = details(hex_id)
        home, members = self._set_of(app.id, hex_id)
        first = info if members[0] == hex_id else details(members[0])
        st = st or self.store_of(app.id)
        return TagContext(
            hex_id=members[0], alias=first.get("alias"), notes=first.get("notes"),
            screen_index=members.index(hex_id),
            set_displays=[displays.preset(details(t).get("display")) for t in members] if len(members) > 1 else [],
            config=app.read_config(st.config(home)),
            data=st.state(home), shared=st.state(""), db=st.sql,
            battery=info.get("battery"), display=displays.preset(info.get("display")),
            now=self.clock(), fetch=self.fetch, status=self.status, tokens=self._token,
            vars=appsettings.variables(self.store, app.id),
            events=app.events,
            secrets=lambda name, _app=app.id: appsettings.secret(self.store, _app, name) or self._token(name),
        )

    def _token(self, name: str) -> str | None:
        from .. import ai
        return ai.token_value(self.store, name)

    def check_sizes(self, app: InkApp, tag: TagContext, unsaved: dict[str, str] | None = None) -> list[dict]:
        """The tag's screen on every panel there is: [{display, layout, own, orientation, png,
        size, error, cut}].
        cut: the layout's warnings (text cut, a colour it has not). Nothing is sent, and a layout's warnings are not logged."""
        out, was = [], tag.display
        tag.screen_index, tag.set_displays = 0, []      # as a tag on its own
        try:
            for screen in self._screens(app):
                tag.display = displays.preset(screen["display"])
                row = {**screen, "png": None, "size": None, "error": None, "cut": []}
                if screen["layout"]:
                    name = pick_layout(app.layout, tag.display, lambda n: n in (unsaved or {})
                                       or (Path(app.folder) / n).is_file())
                    row.update(layout=name, own=name != app.layout)
                try:
                    image, result = draw_screen(app, tag, self._orientation(app), unsaved)
                    row["png"] = base64.b64encode(self._png(image)).decode("ascii")
                    row["size"] = list(image.size)
                    row["cut"] = [f"{d['at']}: {d['msg']}" for d in result.diagnostics
                                  if d["level"] == "warn"] if result is not None else []
                except AppError as exc:
                    row["error"] = str(exc)
                except Exception as exc:  # noqa: BLE001 - app code
                    row["error"] = f"{type(exc).__name__}: {exc}"
                out.append(row)
        finally:
            tag.display = was
        return out

    def sizes(self, app_id: str, hex_id: str = "0000") -> list[dict]:
        """check_sizes() with a tag's data, for the Apps screen."""
        app = self._app(app_id)
        with self._app_lock(app_id):
            st, throwaway = self._peek_store(app_id)
            try:
                tag = self._context(app, hex_id.upper(), st)
                out = self.check_sizes(app, tag)
                tag.logs.clear()                # each line would be there once per size
                return out
            finally:
                if throwaway:
                    st.close()

    @staticmethod
    def _who(tag: TagContext) -> str:
        return tag.hex_id + (f" screen {tag.screen_number}" if tag.screen_count > 1 else "")

    def _draw(self, app: InkApp, tag: TagContext):
        """(image, layout result or None); layout warnings go to the app's log."""
        try:
            image, result = draw_screen(app, tag, self._orientation(app))
        except LayoutError as exc:
            for d in exc.result.diagnostics:
                self._log(app.id, f"[{self._who(tag)}] layout {d['level']}: {d['at']}: {d['msg']}")
            raise
        if result is not None:
            for d in result.diagnostics:
                if d["level"] != "info":
                    self._log(app.id, f"[{self._who(tag)}] layout {d['level']}: {d['at']}: {d['msg']}")
        return image, result

    def page_blocks(self, app: InkApp, tag: TagContext) -> list[dict]:
        """@app.page for one tag; a failure is logged and shown as a note, not a broken page."""
        if app.page_fn is None:
            return []
        try:
            return page_blocks(app.page_fn(tag))
        except Exception as exc:  # noqa: BLE001 - app code
            err = self._failed(app.id, tag.hex_id, "page", exc)["error"]
            return [{"kind": "note", "text": f"Part of this page failed to load ({err})."}]

    def phone_blocks(self, app: InkApp, hex_id: str) -> list[dict]:
        """The phone page's own content for a real tag (phone.py)."""
        if app.page_fn is None:
            return []
        with self._app_lock(app.id):
            tag = self._context(app, hex_id)
            try:
                return self.page_blocks(app, tag)
            finally:
                self._flush_logs(app.id, tag)

    def _flush_logs(self, app_id: str, tag: TagContext) -> None:
        if tag.emitted:                          # _call() takes them out first
            tag.emitted.clear()
            tag.log("tag.emit() does nothing while drawing or reading: use it in a button, tap or timer")
        for _, line in tag.logs:
            self._log(app_id, f"[{self._who(tag)}] {line}")
        tag.logs.clear()

    @staticmethod
    def _png(image: Image.Image) -> bytes:
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()

    def _render(self, app_id: str, hex_id: str, display: str | None = None):
        """Draw the app's screen for a tag without pushing: (image, layout result).
        display: as if the tag had this screen."""
        app = self._app(app_id)
        with self._app_lock(app_id):
            st, throwaway = self._peek_store(app_id)
            tag = self._context(app, hex_id.upper(), st)
            if display:
                tag.display = displays.preset(display)
                if tag.set_displays:
                    tag.set_displays[tag.screen_index] = tag.display
            try:
                return self._draw(app, tag)
            except AppError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise AppError(self._failed(app_id, tag.hex_id, "render", exc)["error"]) from exc
            finally:
                self._flush_logs(app_id, tag)
                if throwaway:
                    st.close()

    def preview_png(self, app_id: str, hex_id: str = "0000", display: str | None = None) -> bytes:
        """What the app would show on this tag, without binding or pushing anything."""
        return self._png(self._render(app_id, hex_id, display)[0])

    def _bound(self, hex_id: str) -> str:
        binding = self.store.app_binding(hex_id.upper())
        if binding is None:
            raise AppError(f"tag {hex_id.upper()} runs no app")
        return binding["app_id"]

    def render_png(self, hex_id: str) -> bytes:
        """The bound app's current screen for this tag."""
        return self.preview_png(self._bound(hex_id), hex_id)

    def layout_result(self, hex_id: str, app_id: str | None = None):
        """The InkLayout result (diagnostics, boxes) of the tag's screen; None for an
        app that draws in Python."""
        return self._render(app_id or self._bound(hex_id), hex_id)[1]

    def refresh(self, hex_id: str, force: bool = False) -> dict:
        """Draw the tag's screen and queue it, unless it equals what was queued last. The other tags
        of its set are drawn too. force: send this tag's picture also when it is the same."""
        hex_id = hex_id.upper()
        binding = self.store.app_binding(hex_id)
        members = self._set_of(binding["app_id"], hex_id)[1] if binding else [hex_id]
        results = [self._refresh_one(t, force and t == hex_id) for t in members]
        if len(results) == 1:
            return results[0]
        errors = [f"{t}: {r.get('error')}" for t, r in zip(members, results) if not r.get("ok")]
        pushed = any(r.get("pushed") for r in results)
        return {"ok": not errors, "pushed": pushed, "skipped": None if pushed else "identical",
                **({"error": "; ".join(errors)} if errors else {})}

    def _refresh_one(self, hex_id: str, force: bool) -> dict:
        from .. import preview

        binding = self.store.app_binding(hex_id)
        if binding is None:
            return {"ok": False, "error": f"tag {hex_id} runs no app"}
        app_id = binding["app_id"]
        try:
            app = self._app(app_id)
        except AppError as exc:
            return {"ok": False, "error": str(exc)}

        with self._app_lock(app_id):
            tag = self._context(app, hex_id)
            try:
                image, _ = self._draw(app, tag)
            except AppError as exc:
                return {"ok": False, "error": str(exc)}
            except Exception as exc:  # noqa: BLE001 - app code
                return self._failed(app_id, hex_id, "render", exc)
            finally:
                self._flush_logs(app_id, tag)

            if (self._orientation(app) or "").endswith("-flipped"):
                image = image.rotate(180)        # the tag hangs the other way up
            image = preview.turn_for_panel(image, tag.display)
            bw, red = preview.render_planes(image, "stretch", "threshold", tag.display)
            digest = hashlib.sha1(bw + red).hexdigest()
            if not force and digest == binding.get("last_hash"):
                return {"ok": True, "pushed": False, "skipped": "identical"}

            self.image_dir.mkdir(parents=True, exist_ok=True)
            path = self.image_dir / f"{hex_id}.png"
            image.save(path, format="PNG")
            queued = self.enqueue("image", int(hex_id, 16), f"app {app_id}",
                                  path=str(path), fit="stretch", dither="threshold",
                                  source="app")
            if not queued.get("ok"):
                return {"ok": False, "error": queued.get("error") or "could not queue the image"}
            self.store.set_app_pushed(hex_id, digest, time.time())
        return {"ok": True, "pushed": True, "skipped": None}

    # ── callbacks ──────────────────────────────────────────────────────────
    def _call(self, hex_id: str, what: str, pick: Callable[[InkApp], Callable | None],
              *args, quiet: bool = False, refresh: bool = True) -> dict:
        hex_id = hex_id.upper()
        binding = self.store.app_binding(hex_id)
        if binding is None:
            return {"ok": False, "error": f"tag {hex_id} runs no app"}
        app_id = binding["app_id"]
        try:
            app = self._app(app_id)
        except AppError as exc:
            return {"ok": False, "error": str(exc)}
        fn = pick(app)
        if fn is None:
            return {"ok": False, "error": f"app {app_id!r} has no {what}"}

        with self._app_lock(app_id):
            home, members = self._set_of(app_id, hex_id)
            tag = self._context(app, members[0])     # any tag of a set speaks for all of it
            failure = None
            try:
                fn(tag, *args)
            except Exception as exc:  # noqa: BLE001 - app code
                failure = self._failed(app_id, hex_id, what, exc)
            finally:
                # saved even after an exception: losing a half-made change is worse
                st = self.store_of(app_id)
                st.set_state(home, tag.data)
                st.set_state("", tag.shared)
                happened = list(tag.emitted)
                tag.emitted.clear()
                self._flush_logs(app_id, tag)
        self._stale(app_id, hex_id)
        for event, details in happened:
            self.on_emit(members[0], app_id, event, details)
        if failure:
            return failure
        if not refresh:
            return {"ok": True, "pushed": False, "skipped": None}
        result = self.refresh(hex_id)
        if not (quiet and result.get("ok") and not result.get("pushed")):
            outcome = ("screen queued" if result.get("pushed") else
                       "screen unchanged" if result.get("ok") else result.get("error"))
            self._log(app_id, f"[{hex_id}] {what}: {outcome}")
        return result

    def run_action(self, hex_id: str, action_id: str, value: str | None = None,
                   refresh: bool = True) -> dict:
        """A button press or a text sent from the tag's page. Without refresh the caller
        sees to the new picture."""
        def pick(app):
            control = app.action(action_id)
            return control.fn if control else None

        binding = self.store.app_binding(hex_id.upper())
        if binding is not None:
            try:
                control = self._app(binding["app_id"]).action(action_id)
            except AppError:
                control = None
            if control is not None and control.kind == "text":
                return self._call(hex_id, f"action {action_id!r}", pick, str(value or ""),
                                  refresh=refresh)
        return self._call(hex_id, f"action {action_id!r}", pick, refresh=refresh)

    def opened(self, hex_id: str) -> dict:
        """A phone opened the tag's page (an NFC tap). Runs @app.on_open if there is one."""
        binding = self.store.app_binding(hex_id.upper())
        if binding is not None:
            try:
                if self._app(binding["app_id"]).on_open_fn is None:
                    return {"ok": True, "pushed": False, "skipped": "no on_open"}
            except AppError as exc:
                return {"ok": False, "error": str(exc)}
        return self._call(hex_id, "on_open", lambda app: app.on_open_fn)

    def tapped(self, hex_id: str) -> dict:
        """The tag reported an NFC tap over the radio (the hub heard it, no web page
        involved). Runs @app.on_tap of the app bound to this tag, and of no other app."""
        binding = self.store.app_binding(hex_id.upper())
        if binding is None:
            return {"ok": True, "pushed": False, "skipped": "no app"}
        try:
            if self._app(binding["app_id"]).on_tap_fn is None:
                return {"ok": True, "pushed": False, "skipped": "no on_tap"}
        except AppError as exc:
            return {"ok": False, "error": str(exc)}
        return self._call(hex_id, "on_tap", lambda app: app.on_tap_fn)

    def simulate_tap(self, hex_id: str) -> dict:
        """Simulate NFC tap: what a phone's tap runs, @app.on_tap (the tag's own report)
        then @app.on_open (the page it opens)."""
        tap = self.tapped(hex_id)
        if not tap.get("ok"):
            return tap
        page = self.opened(hex_id)
        if page.get("skipped") == "no on_open" and tap.get("skipped") is None:
            return tap
        if tap.get("pushed") and page.get("ok"):
            page = dict(page, pushed=True)
        return page

    # ── timers ─────────────────────────────────────────────────────────────
    def _forget_due(self, hex_id: str) -> None:
        with self._lock:
            for key in [k for k in self._due if k[1] == hex_id]:
                del self._due[key]

    def _timers_of(self, hex_id: str):
        """(app_id, [Timer]) for the tag's app; (None, []) for a tag without one."""
        binding = self.store.app_binding(hex_id)
        if binding is None:
            return None, []
        item = self.loaded.get(binding["app_id"])
        if item is None or item.app is None:
            return binding["app_id"], []
        return binding["app_id"], list(item.app.timers)

    def _run_timers(self, hex_id: str) -> None:
        """Every timer of the tag's app, now, without redrawing (the caller does)."""
        _, timers = self._timers_of(hex_id)
        for timer in timers:
            self._call(hex_id, f"timer {timer.id}", lambda app, fn=timer.fn: fn,
                       quiet=True, refresh=False)

    def update_now(self, hex_id: str) -> dict:
        """The Apps tab's Refresh now: run the app's timers (fresh data), redraw, and
        send the screen if it changed."""
        hex_id = hex_id.upper()
        self._run_timers(hex_id)
        return self.refresh(hex_id)

    def run_due(self, now: float | None = None) -> int:
        """Run every due timer for every bound tag; returns how many ran. `now` is a
        monotonic time. A timer seen for the first time is only scheduled."""
        now = time.monotonic() if now is None else now
        ran = 0
        live = set()
        self.tidy_sets()
        for b in self.store.app_bindings():
            app_id, timers = self._timers_of(b["hex_id"])
            if self._set_of(app_id, b["hex_id"])[1][0] != b["hex_id"]:
                continue                                     # once per set, for its first tag
            for timer in timers:
                key = (app_id, b["hex_id"], timer.id)
                live.add(key)
                with self._lock:
                    due = self._due.get(key)
                    if due is None or now < due:
                        if due is None:
                            self._due[key] = now + timer.minutes * 60
                        continue
                    self._due[key] = now + timer.minutes * 60    # also when it fails
                if self._stop.is_set() and self._scheduler is not None:
                    return ran                                   # shutting down
                self._call(b["hex_id"], f"timer {timer.id}", lambda app, fn=timer.fn: fn,
                           quiet=True)
                ran += 1
        with self._lock:
            for key in [k for k in self._due if k not in live]:
                del self._due[key]
        return ran

    def start_scheduler(self, interval: float = 15.0) -> None:
        """Check the timers every `interval` seconds, on a daemon thread."""
        if self._scheduler is not None and self._scheduler.is_alive():
            return
        self._stop.clear()

        def loop() -> None:
            while not self._stop.wait(interval):
                try:
                    self.machine.sample()
                    self.run_due()
                except Exception as exc:  # noqa: BLE001 - the scheduler must keep going
                    self._log("_host", f"scheduler: {type(exc).__name__}: {exc}")

        self._scheduler = threading.Thread(target=loop, name="inkservices-timers", daemon=True)
        self._scheduler.start()

    def stop_scheduler(self, wait: float = 5.0) -> None:
        self._stop.set()
        thread, self._scheduler = self._scheduler, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(wait)

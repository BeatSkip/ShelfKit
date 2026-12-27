"""The Develop screen's server side: an app's files, checkpoints, a virtual tag, and
an AI agent that proposes changes.

    GET  /api/dev/files?app=              the app's own text files, editable
    POST /api/dev/save     {app, files: {name: text}, note?}   checkpoint, write, reload
    GET  /api/dev/checkpoints?app=        saved versions of the app's files
    GET  /api/dev/settings?app=          variables, secrets (masked), API token names, per-tag fields
    POST /api/dev/settings {app, kind: var|secret, name, value?, remove?}
    POST /api/dev/delete   {app, file}    checkpoint, remove one file (never app.py), reload
    POST /api/dev/revert   {app, id}      back to a checkpoint (after saving one of now)
    POST /api/dev/virtual  {app, do, action?, value?, now?, config?, display?}
                           do: draw | open | action | timers | config | reset
                           -> {png (base64), ms, diagnostics, data, config, error,
                               phone (the phone page's HTML, if the app has one), display, size}
    POST /api/dev/sizes    {app, now?, files?}   the virtual tag's screen on every display, with the
                                                 editor's unsaved layouts: as /api/inkapps/sizes
    POST /api/dev/agent    {app, prompt, provider?, context?, images?}  -> {job}
    GET  /api/dev/agent?job=              the job: steps so far, the proposal, a question
    POST /api/dev/agent/apply   {job, secrets?}  checkpoint, write the files, apply the settings
                                (secrets: values the owner typed for the ones the AI asked for)
    POST /api/dev/agent/reject  {job}
    GET  /api/dev/agent/history?app=      the conversation so far (for a page reload)
    POST /api/dev/agent/forget  {app}     start the conversation again

The virtual tag (FFF0) runs the app's own callbacks in the server, like a real tag,
but it is never bound and nothing is ever pushed. Its data and settings live in the
app's database under FFF0, its shared document under "FFF0:shared", so trying things
never touches the real tags' data (the app's own SQL tables are shared, though).

The agent only proposes. Its proposal is checked without running any of it: app.py
is compiled (not imported) and a new layout.xml is rendered with the virtual tag's
data. Python the AI wrote runs only after the owner presses Accept.
"""

from __future__ import annotations

import ast
import base64
import difflib
import importlib.util
import inspect
import io
import json
import re
import shutil
import threading
import time
import uuid
from datetime import datetime
from http import HTTPStatus
from pathlib import Path

from .. import ai, displays, inklayout, server_status
from ..ai import refs as airefs
from ..inklayout import sprites
from . import appsettings, devconfig, phone
from . import sdk as sdk_module
from .screen import AppError, tag_view
from .host import SET_MAX
from .sdk import pick_layout

VIRTUAL = "FFF0"
VIRTUAL_SHARED = "FFF0:shared"
EDITABLE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,60}\.(py|xml|md|json|txt|toml|sprite)$")
MAX_FILE = 256_000
CHECKPOINTS_KEEP = 40
HISTORY_KEEP = 12            # messages of the agent conversation kept per app


# ── files and checkpoints ─────────────────────────────────────────────────────
def _folder(host, app_id: str) -> Path:
    if app_id not in {a["id"] for a in host.apps()}:
        raise AppError(f"no app {app_id!r}")
    item = host.loaded.get(app_id)
    return item.path if item else host.root / app_id


def files(host, app_id: str) -> dict:
    folder = _folder(host, app_id)
    out = []
    for f in sorted(folder.iterdir(), key=lambda f: (f.name != "app.py", f.name != "layout.xml", f.name)):
        if f.is_file() and EDITABLE.match(f.name) and f.stat().st_size <= MAX_FILE:
            out.append({"name": f.name, "text": f.read_text(encoding="utf-8", errors="replace")})
    return {"folder": str(folder), "files": out}


def _checkpoint_root(folder: Path) -> Path:
    return folder / "data" / "checkpoints"


def checkpoint(host, app_id: str, note: str, label: str = "") -> dict:
    """Copy the app's editable files aside. Returns the checkpoint's meta."""
    folder = _folder(host, app_id)
    root = _checkpoint_root(folder)
    cid = time.strftime("%Y%m%d-%H%M%S") + f"-{uuid.uuid4().hex[:4]}"
    target = root / cid
    target.mkdir(parents=True)
    names = []
    for f in folder.iterdir():
        if f.is_file() and EDITABLE.match(f.name):
            shutil.copy2(f, target / f.name)
            names.append(f.name)
    meta = {"id": cid, "note": note[:200], "label": label[:40], "at": time.time(), "files": sorted(names)}
    (target / "checkpoint.json").write_text(json.dumps(meta), encoding="utf-8")
    old = sorted(p for p in root.iterdir() if p.is_dir())
    for stale in old[:-CHECKPOINTS_KEEP]:
        shutil.rmtree(stale, ignore_errors=True)
    return meta


def checkpoints(host, app_id: str) -> list[dict]:
    root = _checkpoint_root(_folder(host, app_id))
    out = []
    if root.is_dir():
        for d in sorted((p for p in root.iterdir() if p.is_dir()), reverse=True):
            try:
                out.append(json.loads((d / "checkpoint.json").read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    return out


def _check_files(new: dict) -> dict[str, str]:
    if not isinstance(new, dict) or not new:
        raise AppError("no files to save")
    clean = {}
    for name, text in new.items():
        if not isinstance(name, str) or not EDITABLE.match(name):
            raise AppError(f"{name!r} is not a file name the Develop screen may write")
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_FILE:
            raise AppError(f"{name} is too large or not text")
        clean[name] = text
    return clean


def save(host, app_id: str, new: dict, note: str = "edited by hand", label: str = "") -> dict:
    """Checkpoint, write the files, reload every app. {ok, checkpoint, error (load error)}."""
    clean = _check_files(new)
    folder = _folder(host, app_id)
    meta = checkpoint(host, app_id, f"before: {note}", label)
    for name, text in clean.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
    host.reload()
    item = host.loaded.get(app_id)
    return {"ok": True, "checkpoint": meta, "error": item.error if item else None}


def delete(host, app_id: str, name: str) -> dict:
    """Checkpoint, remove one file, reload every app. app.py stays: the app is nothing without it."""
    name = str(name or "")
    if not EDITABLE.match(name):
        raise AppError(f"{name!r} is not a file of the app")
    if name == "app.py":
        raise AppError("app.py is the app itself; it cannot be deleted here")
    folder = _folder(host, app_id)
    target = folder / name
    if not target.is_file():
        raise AppError(f"there is no {name}")
    meta = checkpoint(host, app_id, f"before deleting {name}", "")
    target.unlink()
    host.reload()
    item = host.loaded.get(app_id)
    return {"ok": True, "checkpoint": meta, "error": item.error if item else None}


def revert(host, app_id: str, cid: str) -> dict:
    if not re.fullmatch(r"[0-9a-f-]{10,40}", cid or ""):
        raise AppError("no such checkpoint")
    folder = _folder(host, app_id)
    source = _checkpoint_root(folder) / cid
    if not (source / "checkpoint.json").is_file():
        raise AppError("no such checkpoint")
    meta = json.loads((source / "checkpoint.json").read_text(encoding="utf-8"))
    names = [n for n in meta.get("files", []) if n != "checkpoint.json" and EDITABLE.match(n)
             and (source / n).is_file()]                   # never the checkpoint's own record
    restored = {n: (source / n).read_text(encoding="utf-8") for n in names}
    if "app.py" not in restored:
        raise AppError("that checkpoint has no app.py")
    clean = _check_files(restored)
    now = checkpoint(host, app_id, f"before: revert to {meta.get('label') or cid}")
    for name, text in clean.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
    for f in folder.iterdir():                              # files added since go (they are in `now`)
        if f.is_file() and EDITABLE.match(f.name) and f.name not in clean:
            f.unlink()
    host.reload()
    item = host.loaded.get(app_id)
    return {"ok": True, "checkpoint": now, "error": item.error if item else None}


# ── the virtual tag ───────────────────────────────────────────────────────────
def _pretend(now: str | None) -> datetime | None:
    if not now:
        return None
    try:
        return datetime.fromisoformat(str(now))
    except ValueError as exc:
        raise AppError("the pretend time must look like 2026-11-16T21:10") from exc


def virtual(host, app_id: str, do: str = "draw", action: str | None = None,
            value: str | None = None, now: str | None = None, config: dict | None = None,
            display: str | None = None, screens: int = 1) -> dict:
    """Run something for the virtual tag, then draw it. Never binds, never pushes. display: the
    screen it has now; its data and settings are the same on each. screens: as the first of a set
    of so many tags; the pictures of the others are in "set"."""
    app = host._app(app_id)
    when = _pretend(now)
    error = None
    with host._app_lock(app_id):
        st = host.store_of(app_id)
        if do == "reset":
            st.set_state(VIRTUAL, {})
            st.set_state(VIRTUAL_SHARED, {})
            st.set_config(VIRTUAL, {})
        elif do == "config":
            fields = {f.key for f in app.config_fields}
            try:
                st.set_config(VIRTUAL, app.check_config({k: v for k, v in (config or {}).items()
                                                         if k in fields}))
            except ValueError as exc:
                raise AppError(str(exc)) from exc
        tag = host._context(app, VIRTUAL, st)
        tag.shared = st.state(VIRTUAL_SHARED)
        tag.display = displays.preset(display)
        if screens > 1:
            tag.set_displays = [tag.display] * screens
        if when is not None:
            tag.now = when
        calls = []
        if do == "open":
            calls = [(what, fn, ()) for what, fn in (("on_tap", app.on_tap_fn),
                                                     ("on_open", app.on_open_fn)) if fn]
            if not calls:
                raise AppError("this app does nothing on an NFC tap "
                               "(no @app.on_tap or @app.on_open)")
        elif do == "action":
            control = app.action(action or "")
            if control is None:
                raise AppError(f"no phone-page control {action!r}")
            calls = [(f"action {control.id!r}", control.fn,
                      (str(value or ""),) if control.kind == "text" else ())]
        elif do == "timers":
            calls = [(f"timer {t.id}", t.fn, ()) for t in app.timers]
        try:
            for what, fn, args in calls:
                try:
                    fn(tag, *args)
                except Exception as exc:  # noqa: BLE001 - app code
                    error = host._failed(app_id, VIRTUAL, what, exc)["error"]
                    break
        finally:
            st.set_state(VIRTUAL, tag.data)
            st.set_state(VIRTUAL_SHARED, tag.shared)
            tag.emitted.clear()                  # in the log is enough: nothing leaves the virtual tag
        started = time.perf_counter()
        png, diagnostics, size = None, [], None
        try:
            image, result = host._draw(app, tag)
            png = base64.b64encode(host._png(image)).decode("ascii")
            size = list(image.size)
            diagnostics = result.diagnostics if result is not None else []
        except AppError as exc:
            error = error or str(exc)
            diagnostics = getattr(getattr(exc, "result", None), "diagnostics", [])
        except Exception as exc:  # noqa: BLE001 - app code
            error = error or host._failed(app_id, VIRTUAL, "render", exc)["error"]
        finally:
            host._flush_logs(app_id, tag)
        ms = round((time.perf_counter() - started) * 1000)
        others = []
        for tag.screen_index in range(1, tag.screen_count):
            try:
                others.append({"png": base64.b64encode(host._png(host._draw(app, tag)[0])).decode("ascii")})
            except AppError as exc:
                others.append({"png": None, "error": str(exc)})
            except Exception as exc:  # noqa: BLE001 - app code
                others.append({"png": None, "error": host._failed(app_id, VIRTUAL, "render", exc)["error"]})
            finally:
                host._flush_logs(app_id, tag)
        tag.screen_index = 0
        data = app.data_fn(tag) if (app.data_fn is not None and png) else tag.data
    if calls and not error:
        what = (calls[0][0] if len(calls) == 1 else "NFC tap" if do == "open" else "timers")
        host._log(app_id, f"[{VIRTUAL}] {what} (virtual tag)")
    phone_page = None
    if app.controls or app.on_open_fn is not None or app.page_fn is not None:   # it has a phone page
        if do in ("action", "open"):
            message, kind = (error, "err") if error else ("Done. On a real tag the screen follows "
                                                        "at its next check-in.", "ok")
        else:
            message, kind = "", ""
        with host._app_lock(app_id):
            ptag = host._context(app, VIRTUAL, host.store_of(app_id))
            ptag.shared = host.store_of(app_id).state(VIRTUAL_SHARED)
            ptag.display = tag.display
            if when is not None:
                ptag.now = when
            try:
                blocks = host.page_blocks(app, ptag)
            finally:
                host._flush_logs(app_id, ptag)
        phone_page = phone.preview_page(app, "data:image/png;base64," + png if png else "", message, kind, blocks)
    return {"phone": phone_page, "ok": error is None, "error": error, "png": png, "ms": ms, "diagnostics": diagnostics,
            "data": _jsonable(data), "state": _jsonable(tag.data), "config": tag.config,
            "tag": _jsonable(tag_view(tag)), "set": others,
            "now": tag.now.isoformat(timespec="minutes"), "display": tag.display.id, "size": size}


def sizes(host, app_id: str, now: str | None = None, files: dict | None = None) -> list[dict]:
    """The virtual tag's screen on every display (AppHost.check_sizes). files: unsaved layouts and
    sprites, from the editor."""
    app = host._app(app_id)
    when = _pretend(now)
    unsaved = {str(k): str(v) for k, v in (files or {}).items() if str(k).endswith((".xml", ".sprite"))}
    with host._app_lock(app_id):
        st = host.store_of(app_id)
        tag = host._context(app, VIRTUAL, st)
        tag.shared = st.state(VIRTUAL_SHARED)
        if when is not None:
            tag.now = when
        out = host.check_sizes(app, tag, unsaved)
        tag.logs.clear()
    return out


def _screens(value) -> int:
    try:
        return min(SET_MAX, max(1, int(value or 1)))
    except (TypeError, ValueError):
        return 1


def _jsonable(value):
    return json.loads(json.dumps(value, default=str))


def _virtual_view(host, app_id: str, var_preview: dict | None = None, display: str | None = None):
    """(layout data, tag view, shared, now, display) the virtual tag's screen is drawn from;
    var_preview: variables as a proposal would set them (None = remove)."""
    app = host._app(app_id)
    with host._app_lock(app_id):
        st = host.store_of(app_id)
        tag = host._context(app, VIRTUAL, st)
        tag.shared = st.state(VIRTUAL_SHARED)
        tag.display = displays.preset(display)
        for k, v in (var_preview or {}).items():
            if v is None:
                tag.vars.pop(k, None)
            else:
                tag.vars[k] = str(v)
        try:
            data = app.data_fn(tag) if app.data_fn is not None else tag.data
        except Exception:  # noqa: BLE001 - app code; the draft is still worth a look
            data = tag.data
    return data, tag_view(tag), tag.shared, tag.now, tag.display.id


# ── the agent ─────────────────────────────────────────────────────────────────
_JOBS: dict[str, dict] = {}
_HISTORY: dict[str, list[dict]] = {}
_IMAGES: dict[str, list[dict]] = {}     # the conversation's newest reference pictures (ai/refs.py)
_LOCK = threading.Lock()

RULES = """You build and change apps for ShelfKit: small Python programs that own the screen of
an e-paper shelf tag and answer the tag's NFC link with a phone page. You work on ONE app, in
its folder inkapps/<id>/. The owner sees your proposal drawn on a virtual tag and accepts or
rejects it; nothing you write runs before they accept.

THE SHELFKIT SYSTEM (what the owner's words mean)
- The ShelfKit server is a Python program on the owner's own computer (a PC or a Raspberry Pi). It
  has the web page the owner is looking at, runs every app, and keeps their data. Your app runs
  inside it.
- Hubs are small radio boards on that computer (Galileo, Juno). Each talks to the tags near it.
- Tags are the e-paper labels (Europa, Callisto, Ganymede are models). A tag only shows a picture
  the server made and reports its battery. It runs no app and has no API, processor load or disk.
- So "the server", "the system", "uptime", "processor", "RAM" and "disk" mean the ShelfKit server and
  the computer it runs on; "the tags" means all tags on all hubs, not only the one with the app; and
  "for the Ganymede boards" says which screen to design for, not where the data comes from.
- tag.server() gives all of that: the computer, every hub, every tag and what is wrong with it, and
  the apps (the SDK lists its fields). It needs no address, key or network. Never ask the owner for an
  API or JSON of ShelfKit, its hubs or its tags.
- Ask only when the request really has two meanings. If you doubt which computer or server is meant,
  the question is "Do you mean the ShelfKit server and the computer it runs on?", with "Yes, the
  ShelfKit server" as the first answer. Never suppose another system the owner did not name.

REFERENCES
- The owner can give pictures and links. Take from them what the request is about: how a screen
  should look, an API's documentation, facts. Rebuild a look with InkLayout or a .sprite; you
  cannot save a reference picture as a file.

THE HARDWARE
- E-paper tags in several sizes. One app runs on all of them:
@@DISPLAYS@@
  The virtual tag has one of these sizes at a time ("what the owner is looking at" says which).
- Portrait by default (InkApp(..., orientation="landscape") turns the longest side across; the owner can also pick portrait, landscape or either upside down on the
  Apps page, which wins and redraws; always draw upright, the host turns it over); only the colours listed (no grey:
  use the dot/hatch patterns InkLayout offers). Text is drawn 1-bit.
- A coin-cell battery. Every screen change costs battery and takes ~15 s with a flash, and it
  only reaches the glass at the tag's next check-in (up to ~5 minutes; seconds after an NFC tap).
  So: never draw a clock or seconds, and only change what is on screen when something the owner
  cares about changed. The host never re-sends an identical picture.

HOW AN APP RUNS (the host, shelfkit/inkservices/host.py)
- app.py is imported when the server starts or reloads apps. It must define, at module level,
  app = InkApp("<id>", title=..., layout="layout.xml", ...) where <id> is the folder name.
  Importing must be quick and have no side effects: no network, no threads, no sleep.
- The screen: InkApp(layout="layout.xml") renders that InkLayout file with what @app.data
  returns (a dict; default tag.data). @app.data and @app.render run on EVERY redraw, so they
  only read and compute; they never fetch. (@app.render draws with Python on a Canvas instead
  of a layout; prefer a layout.)
- Panels: layout.xml is drawn on every one. A file with the panel in its name is used instead on
  tags that have it, in portrait and landscape: layout.104x212-bwr.xml (size, short side first, and
  colours), layout.104x212.xml (that size, any colours), layout.bwry.xml (those colours, any size).
  Make one only for a panel where layout.xml does not work: the small screen cuts it, or a large one
  stays mostly empty. @app.data is shared by all of them. If you change what the data holds, change
  every layout that shows it. In Python drawing use canvas.width and canvas.height, never fixed numbers.
- Colours: use only those the panel has. In a layout for several panels write the choices, best
  first: color="yellow/red" is yellow where it exists and red elsewhere; if="tag.colors.yellow"
  shows a part only where there is yellow. In Python: "yellow" in canvas.colors.
- Sets: the owner can link tags that run the app into one view, where the next tag goes on with what
  doesn't fit on the first. They share tag.data and tag.config, and a tap, button or timer runs once
  for all of them; each is drawn by itself. An app that divides its content says
  InkApp(..., spreads=True) and uses, in @app.data or @app.render, tag.screen_index (0 on the first,
  and on a tag on its own), tag.screen_count, and tag.screens (each one's display: width, height,
  colors). In a layout: tag.screen_number (from 1) and tag.screen_count. Say on a tag that there is
  more on the next one, and keep content from moving between tags without need: each move is a
  picture and costs battery. Add this only when asked, or when there is a list that can be long.
- tag.keep("temp", value, points=24, every=60) in a timer or button remembers the last 24 values, an hour
  apart; tag.history("temp") in @app.data gives them for <chart values="data.temps"/>, and tag.history_times("temp") its labels. A number setting
  with config_field(..., keep=24, every=60) does the same: tag.history(key). Each step can cost a picture.
- tag.data: this tag's state (a dict, JSON-serialisable values only), saved by the host after
  every callback. tag.shared: one dict shared by every tag running the app. tag.config: the
  owner's settings for this tag: strings, except a toggle (True or False). Declare them with
  app.config_field(key, label=, default=, type="text|time|date|number|choice|toggle") and pick
  the type that fits: the owner gets the matching input and bad values are refused. tag.now: the time to draw for (the owner may pretend another time).
  tag.log(msg): a line in the app's log. tag.db: the app's own SQLite connection.
- The phone page (what a phone opens when it taps the tag) is built by the host from:
  @app.page (fn(tag) -> a list of "text", ("Label", "value") facts, {"heading": ...},
  {"note": ...}, {"link": "...", "url": "https://..."}; shown under the tag's screen; it runs
  on every view, so it only reads), then @app.button("Label") and @app.text_input("Label",
  placeholder=) as big buttons and fields, then the app's description. There is no HTML,
  CSS or script to write. InkApp(..., phone_screen=False) hides the screen on the page.
  @app.on_tap runs when the tag reports an NFC tap itself, over the radio through the hub:
  any phone held to it, whether or not a page opens, and it works when the web address is
  down. @app.on_open runs when a phone opens the tag's page. A real tap usually runs both,
  so put what a tap does in on_tap (or guard against counting it twice). After a button, a
  text input, on_tap or on_open the screen is redrawn and sent if it changed.
- The smart home (Home Assistant, Gladys), when the owner shares the app: buttons, text inputs
  and per-tag settings appear there by themselves. Offer more only where it is useful:
  @app.sensor("Pills left", unit="pills", type="number|text|yesno") (fn(tag) -> a value or
  None; it only reads, like @app.data), and app.event("pill_taken", "Pill taken") with
  tag.emit("pill_taken", slot="am") in a button, tap or timer when it happens. Ids are
  lower-case letters, digits and _.
@@NETWORK@@
- App settings (Develop > Settings, the same for every tag): tag.var("name", "default") for
  plain values (a city, a URL, a threshold; always strings) and tag.secret("name") for keys
  and passwords (it falls back to the global API token of that name; None when missing, so
  handle None). Never write a key or a password into a file. You can add, change and remove
  them in "settings" (below). Per-tag settings are app.config_field(...) and tag.config.
- Imports: the Python standard library and shelfkit.inkservices only.
@@FILES@@
- Pictures: use a built-in <icon> when one fits (the InkLayout reference lists them). For
  anything else write a small .sprite file (pixel art as text: # black, r red, w white,
  . see-through, ; comments; 8 to 24 px a side) and show it with
  <image src="name.sprite" scale="2"/>. The owner may also drop .png files in the folder.

GOOD HABITS
- Text must fit its box: fit="shrink", lines= and | default:"-" in the layout.
- Keep the layout's names in step with what @app.data returns; when you add a value to the
  layout, return it from @app.data.
- Make small, complete changes that do what was asked; keep the owner's code and comments.

ANSWER with one JSON object and nothing else:
{
  "summary": "one sentence: what you changed, or what you need to know",
  "plan": ["short step", ...],
  "files": {"layout.xml": "<the complete new file>", "app.py": "<the complete new file>"},
  @@SETTINGS_FIELD@@
  "question": "only if you cannot go on without the owner's choice, else null; two short sentences at most",
  "answers": ["2-4 answers the owner can click, up to 8 words each", ...],
  "suggestions": ["2-3 next requests the owner might make, up to 8 words each", ...]
}
"files" holds only the files you change, each complete (never a diff or an excerpt). If you
ask a question, leave "files" empty. "settings" (leave it out if nothing changes): a variable
set to a string adds or changes it, null removes it. A secret set to "" asks the owner to type
its value when they accept; set a secret's value only when the owner wrote it in their request
(never invent one); null removes it. Every tag.secret/tag.var name your code reads must exist
or be in "settings".@@SEARCH@@ Write plain, short English."""


def _rules(cfg: dict) -> str:
    """RULES with the owner's permissions (Settings › Develop) filled in."""
    types = " ".join("." + t for t in cfg["file_types"])
    if "py" in cfg["file_types"]:
        files = (f"- Files you may write: {types} files in the app folder (plain names, no folders).")
    else:
        files = (f"- Files you may write: only {types} files in the app folder (plain names, no "
                 "folders). The owner does not allow Python changes: never write app.py or any .py "
                 "file; if a request needs new code, say so in \"question\".")
    if cfg["allow_network"]:
        network = ("- Fresh data: @app.every(minutes=N) runs for every tag on a schedule (N >= 15 unless asked);\n"
                   "  tag.fetch_json(url, params) is the only network access; put results in tag.data.")
    else:
        network = ("- Fresh data: @app.every(minutes=N) runs for every tag on a schedule (N >= 15 unless asked).\n"
                   "  The owner does not allow network access: never call tag.fetch_json or any other\n"
                   "  network code; work with the data the owner types in and what the app stores.")
    settings_field = ('"settings": {"vars": {"city": "Utrecht", "old_name": null},\n'
                      '               "secrets": {"weather_key": "", "unused_key": null}},')
    panels = "\n".join(f"  - {p['label']} ({p['panel_key']}): {p['size_key'].replace('x', ' x ')} pixels, {', '.join(p['colors'])}"
                       for p in displays.app_sizes())
    out = RULES.replace("@@DISPLAYS@@", panels).replace("@@NETWORK@@", network).replace("@@FILES@@", files)
    out = out.replace("@@SETTINGS_FIELD@@", settings_field)
    if not cfg["allow_settings"]:
        out += ("\n\nThe owner does not allow you to change the app's settings: leave \"settings\" "
                "out and only read names that already exist (they are listed with the app).")
    search = ("\nYou can search the web (the web_search tool) for API documentation, endpoints and facts "
              "you are not sure of. Search only when it helps; then answer with the JSON as usual."
              if cfg.get("web_search") else "")
    return out.replace("@@SEARCH@@", search)

REFERENCE_APPS = ("pill", "weather", "hello")     # working apps shown to the AI as examples
REFERENCE_MAX = 16000                             # characters of example code


def _sdk_reference() -> str:
    return inspect.getsource(sdk_module)


def _reference_apps(host, app_id: str) -> str:
    """Up to two of the bundled apps, whole, as worked examples."""
    out, used = [], 0
    for ref in REFERENCE_APPS:
        if ref == app_id or len(out) >= 2:
            continue
        folder = host.root / ref
        parts = []
        for name in ("app.py", "layout.xml"):
            f = folder / name
            if f.is_file():
                parts.append(f"--- inkapps/{ref}/{name} ---\n{f.read_text(encoding='utf-8')}")
        text = "\n".join(parts)
        if not text or used + len(text) > REFERENCE_MAX:
            continue
        out.append(text)
        used += len(text)
    return "\n\n".join(out)


def prompt_part(host, part: str, app_id: str = "", cfg: dict | None = None) -> str:
    """One built-in skill file, as the agent gets it (Settings › Develop shows them)."""
    from ..inklayout import skill
    cfg = cfg or devconfig.DEFAULTS
    if part == "rules":
        return _rules({**devconfig.DEFAULTS, **cfg})
    if part == "sdk":
        return _sdk_reference()
    if part == "inklayout":
        return skill.skill_markdown(None, "portrait")
    if part == "examples":
        return _reference_apps(host, app_id)
    raise AppError(f"no built-in skill file {part!r}")


def _system_prompt(host, app_id: str, cfg: dict | None = None) -> str:
    cfg = cfg or devconfig.get(None)
    on = cfg["parts"]
    out = [prompt_part(host, "rules", app_id, cfg)]
    if on.get("sdk", True):
        out.append("=== SDK source (shelfkit/inkservices/sdk.py) ===\n" + prompt_part(host, "sdk"))
    if on.get("inklayout", True):
        out.append("=== InkLayout reference ===\n" + prompt_part(host, "inklayout"))
    refs = prompt_part(host, "examples", app_id) if on.get("examples", True) else ""
    if refs:
        out.append(f"=== Working apps to learn from (not the app you change) ===\n{refs}")
    for s in cfg["skills"]:
        if s.get("enabled") and s.get("text", "").strip():
            out.append(f"=== The owner's skill file: {s['name']} (follow it) ===\n{s['text'].strip()}")
    return "\n\n".join(out)


def prompt_size(host, cfg: dict) -> dict:
    """{chars, parts: {id: chars}} of the system prompt these settings give."""
    sizes = {p: len(prompt_part(host, p, "", cfg)) for p, _, _ in devconfig.PARTS}
    total = sizes["rules"] + sum(n for p, n in sizes.items() if p != "rules" and cfg["parts"].get(p, True))
    total += sum(len(s.get("text", "")) for s in cfg["skills"] if s.get("enabled"))
    return {"chars": total, "parts": sizes}


def _context_text(host, store, app_id: str, ctx: dict) -> str:
    parts = [f"=== the app you work on: inkapps/{app_id}/ ==="]
    for f in files(host, app_id)["files"]:
        parts.append(f"=== {f['name']} ===\n{f['text']}")
    item = host.loaded.get(app_id)
    if item and item.error:
        parts.append(f"=== the app does not load right now ===\n{item.error}")
    try:
        data, tagv, shared, now, _ = _virtual_view(host, app_id, display=ctx.get("display"))
        parts.append("=== the virtual tag's layout data (what @app.data returns now) ===\n"
                     + json.dumps(_jsonable(data), indent=1)[:6000])
        parts.append(f"=== the virtual tag ===\n{json.dumps(_jsonable(tagv))[:1500]}\nnow: "
                     f"{now.isoformat(timespec='minutes')}")
    except AppError as exc:
        parts.append(f"=== the virtual tag could not draw ===\n{exc}")
    if host.status is not None:
        parts.append("=== the owner's ShelfKit right now (tag.server() has the details) ===\n"
                     + server_status.summary(host.status()))
    tokens = [t["name"] for t in ai.tokens_public(store)] if store is not None else []
    mine = appsettings.public(store, app_id) if store is not None else {"vars": [], "secrets": []}
    parts.append("=== the app's settings (Develop > Settings) ===\nvariables (tag.var): "
                 + (json.dumps({v["name"]: v["value"] for v in mine["vars"]})[:2000] if mine["vars"] else "none")
                 + "\nsecrets (tag.secret; names only): "
                 + (", ".join(x["name"] for x in mine["secrets"]) or "none")
                 + "\nglobal API tokens (tag.secret or tag.token; names only): "
                 + (", ".join(tokens) or "none"))
    log = host.log(app_id)[-30:]
    if log:
        parts.append("=== the app's recent log ===\n" + "\n".join(line for _, line in log))
    if ctx:
        parts.append("=== what the owner is looking at ===\n" + json.dumps(ctx)[:2000])
    return "\n\n".join(parts)


def _clip(text, most: int) -> str:
    """At most this long, cut between words and with a sign that it was."""
    text = str(text).strip()
    return text if len(text) <= most else text[:most - 1].rsplit(None, 1)[0].rstrip(" ,;:.") + "\u2026"


def _step(job, title, detail="", state="done", **extra):
    job["steps"].append({"title": title, "detail": detail, "state": state, **extra})


def start_agent(host, store, app_id: str, prompt: str, provider: str | None = None,
                ctx: dict | None = None, images: list | None = None) -> dict:
    prompt = str(prompt or "").strip()
    if not prompt:
        raise AppError("say what to build or change")
    _folder(host, app_id)
    who = ai.describe(store, provider)
    if who.get("error"):
        raise AppError(who["error"])
    try:
        pictures = airefs.check_images(images)
    except airefs.RefError as exc:
        raise AppError(str(exc)) from None
    with _LOCK:                              # a follow-up still sees the pictures it is about
        if pictures:
            _IMAGES[app_id] = pictures
        pictures = _IMAGES.get(app_id, [])
    job = {"id": uuid.uuid4().hex[:12], "app": app_id, "prompt": prompt[:4000], "status": "running",
           "steps": [], "started": time.time(), "who": who, "proposal": None, "question": None,
           "answers": [], "suggestions": [], "summary": "", "error": None, "preview": None,
           "display": displays.preset((ctx or {}).get("display")).id, "previews": {},
           "_images": pictures}
    with _LOCK:
        _JOBS[job["id"]] = job
        for old in [k for k, v in _JOBS.items() if time.time() - v["started"] > 6 * 3600]:
            del _JOBS[old]
    threading.Thread(target=_run_agent, args=(host, store, job, provider, ctx or {}),
                     name=f"agent-{job['id']}", daemon=True).start()
    return job


def _asked(job, reply):
    u = reply["usage"]
    job["steps"][-1].update(state="done", detail=f"{reply['model']} · {reply['seconds']} s"
                            + (f" · {u.get('output')} tokens out" if u.get("output") else "")
                            + (f" · {u.get('cached')} read from cache" if u.get("cached") else ""))
    found = reply.get("searches") or []
    if found:
        _step(job, f"Searched the web ({len(found)})", "; ".join(f"\u201c{q}\u201d" for q in found)[:400])


def _run_agent(host, store, job: dict, provider: str | None, ctx: dict) -> None:
    app_id = job["app"]
    try:
        cfg = devconfig.get(store)
        cfg["web_search"] = ai.search_on(store, provider)     # this service's own switch
        job["_cfg"] = cfg
        current = {f["name"]: f["text"] for f in files(host, app_id)["files"]}
        system = _system_prompt(host, app_id, cfg)
        on = cfg["parts"]
        refs = [r for r in REFERENCE_APPS if r != app_id and (host.root / r / "app.py").is_file()][:2]
        read = [n for n, k in (("the SDK", "sdk"), ("the InkLayout reference", "inklayout")) if on.get(k, True)]
        mine = [s["name"] for s in cfg["skills"] if s.get("enabled") and s.get("text", "").strip()]
        _step(job, f"Read {', '.join(current)}" + (f", {' and '.join(read)}" if read else ""),
              f"{len(current)} files" + (f"; examples: {', '.join(refs)}" if refs and on.get("examples", True) else "")
              + (f"; your skill files: {', '.join(mine)}" if mine else ""))
        # what was picked when the owner pressed Send: a later pick is for the next request
        ask_kw = {"provider": job["who"].get("provider") or provider, "model": job["who"].get("model"),
                  "web_search": {"max": cfg["web_search_max"], "domains": cfg["web_domains"]},
                  "effort": job["who"].get("effort") or cfg["effort"]}
        history = list(_HISTORY.get(app_id, []))
        user = f"{_context_text(host, store, app_id, ctx)}\n\n=== the owner asks ===\n{job['prompt']}"
        urls = airefs.links_of(job["prompt"], [m["content"] for m in history if m["role"] == "user"])
        if urls:
            _step(job, f"Reading {len(urls)} link" + ("s" if len(urls) > 1 else ""), state="running")
        material, pictures, pages = airefs.read(urls, job.pop("_images"))
        if urls:
            bad = [f"{p['url']}: {p['error']}" for p in pages if p["error"]]
            job["steps"][-1].update(state="error" if bad else "done",
                                    detail="; ".join(bad or [p["title"] or p["url"] for p in pages])[:400])
        if material:
            user = f"{material}\n\n{user}"
        messages = history + [{"role": "user", "content": airefs.content(user, pictures)}]
        _step(job, f"Asking {job['who']['label']}", job["who"]["model"], state="running")
        reply = ai.ask(store, system, messages, json_mode=True, **ask_kw)
        _asked(job, reply)
        answer = ai.parse_json(reply["text"])
        plan = [_clip(s, 300) for s in (answer.get("plan") or [])][:8]
        if plan:
            _step(job, "Plan", "; ".join(plan))

        # the AI's own errors go back to it, a couple of times, before the owner sees them
        rounds = 0
        while True:
            proposed = answer.get("files") or {}
            sett = answer.get("settings") if isinstance(answer.get("settings"), dict) else {}
            var_preview = sett.get("vars") if isinstance(sett.get("vars"), dict) else None
            problems = _propose(host, job, current, proposed, var_preview) if proposed else []
            if not problems or rounds >= cfg["repair_rounds"]:
                break
            rounds += 1
            job["proposal"] = None
            job["preview"] = None
            for s in job["steps"]:            # the earlier proposal is no longer the one to accept
                if s.get("change"):
                    s.update(change=False, title="Proposed a change (with errors)", state="error",
                             detail="sent back to the AI to fix")
            _step(job, f"Fixing its own errors (round {rounds})", "; ".join(problems)[:400], state="running")
            messages = messages + [
                {"role": "assistant", "content": reply["text"][:30000]},
                {"role": "user", "content": "Your change was checked (not run) and has these problems:\n- "
                 + "\n- ".join(problems) + "\nAnswer again with the same JSON, with the complete "
                 "corrected files."}]
            reply = ai.ask(store, system, messages, json_mode=True, **ask_kw)
            _asked(job, reply)
            answer = ai.parse_json(reply["text"])

        merged = {**current, **((job["proposal"] or {}).get("files") or {})}
        notes = _settings_proposal(host, store, job, answer, merged)
        if notes:
            _step(job, "Note", "; ".join(notes)[:400])
        with _LOCK:   # the conversation keeps the ask (without the bulky context) and the answer
            hist = _HISTORY.setdefault(app_id, [])
            said = reply["text"][:20000]
            for v in job.get("_secret_values", {}).values():
                said = said.replace(v, "(secret)")
            asked = job["prompt"]
            for v in job.get("_secret_values", {}).values():
                asked = asked.replace(v, "(secret)")
            hist += [{"role": "user", "content": asked}, {"role": "assistant", "content": said}]
            del hist[:-HISTORY_KEEP]
        job["summary"] = _clip(answer.get("summary") or "", 1000)
        job["suggestions"] = [_clip(s, 240) for s in (answer.get("suggestions") or [])][:3]
        if answer.get("question"):
            job["question"] = _clip(answer["question"], 1500)
            job["answers"] = [_clip(a, 240) for a in (answer.get("answers") or [])][:4]
            _step(job, job["question"], "needs your input", state="question")
        job["status"] = "question" if job["question"] else ("proposed" if job["proposal"] else "done")
    except (ai.AIError, AppError) as exc:
        job["error"] = str(exc)
        job["status"] = "error"
        for s in job["steps"]:
            if s["state"] == "running":
                s["state"] = "error"
        _step(job, "Stopped", str(exc), state="error")
    except Exception as exc:  # noqa: BLE001 - never leave a job spinning
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["status"] = "error"
        _step(job, "Stopped", job["error"], state="error")
    job["seconds"] = round(time.time() - job["started"])


# everything an app may use on `app`: InkApp's methods and the attributes __init__ sets
_INKAPP_NAMES = set(dir(sdk_module.InkApp)) | set(re.findall(r"self\.(\w+)\s*[:=]",
                                                              inspect.getsource(sdk_module.InkApp)))


def _contract(app_id: str, source: str, all_files: dict) -> list[str]:
    """What the loader and host need from app.py, read from its syntax tree (never run)."""
    try:
        tree = ast.parse(source, "app.py")
    except SyntaxError as exc:
        return [f"syntax error in app.py line {exc.lineno}: {exc.msg}"]
    problems = []
    made = None
    for node in tree.body:
        if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "app" for t in node.targets)
                and isinstance(node.value, ast.Call) and getattr(node.value.func, "id", None) == "InkApp"):
            made = node.value
    if made is None:
        problems.append('app.py must define  app = InkApp("%s", ...)  at module level' % app_id)
    else:
        first = made.args[0] if made.args else None
        if not (isinstance(first, ast.Constant) and first.value == app_id):
            problems.append(f'app.py line {made.lineno}: the app id must be "{app_id}" (the folder name)')
        for kw in made.keywords:
            if kw.arg == "layout" and isinstance(kw.value, ast.Constant) and kw.value.value not in all_files:
                problems.append(f"app.py line {made.lineno}: layout={kw.value.value!r} but there is no such file")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "app" \
                and node.attr not in _INKAPP_NAMES:
            problems.append(f"app.py line {node.lineno}: InkApp has no {node.attr!r}")
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            for name in names:
                top = name.split(".")[0]
                if top and top != "shelfkit" and importlib.util.find_spec(top) is None:
                    problems.append(f"app.py line {node.lineno}: there is no module {top!r} on this server")
    return problems[:8]


def _reads(sources: dict) -> dict:
    """{"secret": {names}, "var": {names}, "var_nodefault": {names}} the code reads."""
    found = {"secret": set(), "var": set(), "var_nodefault": set()}
    for name, text in sources.items():
        if not name.endswith(".py"):
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("secret", "token", "var") and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                key = "var" if node.func.attr == "var" else "secret"
                found[key].add(node.args[0].value)
                if key == "var" and len(node.args) < 2 and not node.keywords:
                    found["var_nodefault"].add(node.args[0].value)
    return found


def _settings_proposal(host, store, job: dict, answer: dict, sources: dict) -> list[str]:
    """Turn the answer's "settings" into a change the owner accepts with the files; secrets the
    code reads but nobody has are added as ones to ask for. Returns notes for the check step."""
    raw = answer.get("settings") if isinstance(answer.get("settings"), dict) else {}
    cfg = job.get("_cfg") or devconfig.get(None)
    if not cfg["allow_settings"]:
        if raw:
            _step(job, "Left out a settings change", "Settings › Develop does not allow the agent to "
                  "change app settings", state="error")
        reads = _reads(sources)
        mine = appsettings.public(store, job["app"]) if store is not None else {"vars": [], "secrets": []}
        have = {x["name"] for x in mine["secrets"]} | {t["name"] for t in ai.tokens_public(store)} \
            if store is not None else set()
        job["_secret_values"] = {}
        return [f'the code reads the secret "{n}", which is not set: add it in Develop › Settings'
                for n in sorted(reads["secret"] - have)]
    mine = appsettings.public(store, job["app"]) if store is not None else {"vars": [], "secrets": []}
    old_vars = {v["name"]: v["value"] for v in mine["vars"]}
    old_secrets = {x["name"] for x in mine["secrets"]}
    tokens = {t["name"] for t in ai.tokens_public(store)} if store is not None else set()
    vars_out, secrets_out, values, notes = [], [], {}, []
    for name, value in list((raw.get("vars") or {}).items())[:30]:
        name = str(name)
        if not appsettings.NAME.fullmatch(name):
            notes.append(f"ignored the variable name {name!r}")
            continue
        if value is None:
            if name in old_vars:
                vars_out.append({"name": name, "old": old_vars[name], "new": None})
        elif str(value) != old_vars.get(name):
            vars_out.append({"name": name, "old": old_vars.get(name), "new": str(value)[:appsettings.MAX_VALUE]})
    for name, value in list((raw.get("secrets") or {}).items())[:30]:
        name = str(name)
        if not appsettings.NAME.fullmatch(name):
            notes.append(f"ignored the secret name {name!r}")
            continue
        if value is None:
            if name in old_secrets:
                secrets_out.append({"name": name, "action": "remove"})
        elif str(value):
            secrets_out.append({"name": name, "action": "set", "exists": name in old_secrets})
            values[name] = str(value)[:appsettings.MAX_VALUE]
        elif name not in old_secrets:
            secrets_out.append({"name": name, "action": "ask", "token": name in tokens})
    reads = _reads(sources)
    named = {x["name"] for x in secrets_out}
    for name in sorted(reads["secret"] - old_secrets - tokens - named):
        secrets_out.append({"name": name, "action": "ask", "token": False, "why": "the code reads it"})
    gone_vars = {v["name"] for v in vars_out if v["new"] is None}
    have_vars = (set(old_vars) | {v["name"] for v in vars_out}) - gone_vars
    for name in sorted(reads["var_nodefault"] - have_vars):
        notes.append(f'tag.var("{name}") has no default and no such variable is set (it reads None)')
    job["_secret_values"] = values
    if vars_out or secrets_out:
        if not job["proposal"]:
            job["proposal"] = {"files": {}, "stats": [], "before": {}}
            _step(job, "Proposed a settings change", "not saved until you accept", change=True, files="settings")
        job["proposal"]["settings"] = {"vars": vars_out, "secrets": secrets_out}
        parts = [f"{v['name']} = {v['new']!r}" if v["new"] is not None else f"remove {v['name']}" for v in vars_out]
        parts += [f"{x['action']} secret {x['name']}" for x in secrets_out]
        _step(job, "Settings", "; ".join(parts)[:400])
    return notes


def _propose(host, job: dict, current: dict, proposed: dict, var_preview: dict | None = None) -> list[str]:
    """Check a proposal without running it and keep it on the job. Returns the problems that
    should go back to the AI (errors only; layout warnings are the owner's call)."""
    cfg = job.get("_cfg") or devconfig.get(None)
    allowed = devconfig.editable(cfg)
    refused = [k for k in proposed if isinstance(k, str) and EDITABLE.match(k) and not allowed.match(k)]
    if refused:
        proposed = {k: v for k, v in proposed.items() if k not in refused}
        _step(job, "Left out files you do not allow", ", ".join(refused)
              + " (Settings › Develop › what a proposal may change)", state="error")
    try:
        clean = _check_files({k: v for k, v in proposed.items() if v != current.get(k)}) if proposed else {}
    except AppError as exc:
        _step(job, "The proposal was not usable", str(exc), state="error")
        return [str(exc)]
    refusal = [f"you may not write {k}: the owner only allows {', '.join('.' + t for t in cfg['file_types'])} files"
               for k in refused]
    if not clean:
        return refusal
    stats = []
    for name, text in clean.items():
        old = current.get(name, "").splitlines()
        new = text.splitlines()
        added = removed = 0
        for line in difflib.ndiff(old, new):
            added += line.startswith("+ ")
            removed += line.startswith("- ")
        stats.append({"name": name, "added": added, "removed": removed, "new": name not in current})
    job["proposal"] = {"files": clean, "stats": stats, "before": {k: current.get(k, "") for k in clean}}
    _step(job, "Proposed a change", "not saved until you accept", change=True,
          files=" · ".join(f"{s['name']} +{s['added']} −{s['removed']}" for s in stats))

    merged = {**current, **clean}
    problems, checks = list(refusal), []
    if not cfg["allow_network"]:
        net = [n for n, t in clean.items() if n.endswith(".py") and re.search(r"\bfetch_json\b|\burllib\b|\bsocket\b|\bhttp\.client\b", t)]
        if net:
            problems.append(f"{', '.join(net)} uses the network, which the owner does not allow; remove it")
            job["proposal"]["blocked"] = "it uses the network, which Settings › Develop does not allow"
    if "app.py" in clean or any(n.endswith(".xml") for n in clean):
        contract = _contract(job["app"], merged.get("app.py", ""), merged)
        problems += contract
        checks.append("app.py checked: " + ("ok (it runs only after you accept)" if not contract
                                            else "; ".join(contract)))
    for name in [n for n in clean if n.endswith(".py") and n != "app.py"]:
        try:
            compile(clean[name], name, "exec")
        except SyntaxError as exc:
            problems.append(f"syntax error in {name} line {exc.lineno}: {exc.msg}")
    if any(n.endswith(".xml") for n in clean):
        try:
            _draw_proposal(host, job, clean, merged, var_preview, checks, problems)
        except AppError as exc:
            checks.append(f"layout not drawn: {exc}")
    job["proposal"]["broken"] = bool(problems)
    if checks:
        _step(job, "Checked without running it", "; ".join(checks), state="error" if problems else "done")
    return problems


def _draw_proposal(host, job: dict, clean: dict, merged: dict, var_preview: dict | None,
                   checks: list[str], problems: list[str]) -> None:
    """Draw the proposed layouts on each display that uses them. job["previews"]: a picture per
    display; job["preview"] the one of the display the owner looks at."""
    app = host._app(job["app"])
    main = app.layout if app.render_fn is None else None
    looking = displays.preset(job.get("display")).id
    orientation = host._orientation(app)
    base = orientation.split("-")[0] if orientation else None
    note = " (drawn with the data the saved app.py returns)" if "app.py" in clean else ""
    job["previews"], shown = {}, []
    for p in displays.app_sizes():
        used = pick_layout(main, displays.preset(p["id"]), merged.__contains__) if main else None
        if used not in clean:                   # this display keeps what it has
            continue
        shown.append((p["id"], p["label"], used))
    if not shown:                               # a layout the app's own code picks
        name = next(n for n in clean if n.endswith(".xml"))
        shown = [(looking, displays.preset(looking).label, name)]
    for display, label, name in shown:
        data, tagv, shared, now, display = _virtual_view(host, job["app"], var_preview, display)
        result = inklayout.render(clean[name], data, tag=tagv, display=display, now=now, shared=shared,
                                  orientation=base, assets=sprites.Assets(getattr(app, "folder", None), clean))
        buf = io.BytesIO()
        result.image.save(buf, format="PNG")
        job["previews"][display] = base64.b64encode(buf.getvalue()).decode("ascii")
        errors = [d for d in result.diagnostics if d["level"] == "error"]
        warnings = [d for d in result.diagnostics if d["level"] == "warn"]
        checks.append(f"{name} drawn at {label}: {len(errors)} errors, {len(warnings)} warnings{note}")
        problems += [p for p in (f"{name} at {d['at']}: {d['msg']}" for d in errors[:6]) if p not in problems]
        if display == looking or "diagnostics" not in job["proposal"]:
            job["preview"] = job["previews"][display]
            job["proposal"]["diagnostics"] = result.diagnostics


def job_view(job_id: str) -> dict:
    job = _JOBS.get(job_id or "")
    if job is None:
        raise AppError("no such agent job (the server may have restarted)")
    view = {k: v for k, v in job.items() if k != "proposal" and not k.startswith("_")}
    if job["proposal"]:
        p = job["proposal"]
        view["proposal"] = {"stats": p["stats"], "files": p["files"], "before": p["before"],
                            "broken": p.get("broken", False), "diagnostics": p.get("diagnostics", []),
                            "settings": p.get("settings")}
    return view


def apply(host, job_id: str, secrets: dict | None = None) -> dict:
    job = _JOBS.get(job_id or "")
    if job is None or not job["proposal"]:
        raise AppError("nothing to accept")
    if job.get("applied"):
        raise AppError("already accepted")
    p = job["proposal"]
    if p.get("blocked"):
        raise AppError(f"this change cannot be accepted: {p['blocked']}")
    if p["files"]:
        result = save(host, job["app"], p["files"], note=f"the AI's change for \"{job['prompt'][:120]}\"",
                      label="AI")
    else:
        result = {"ok": True, "checkpoint": None, "error": None}
    missing = []
    sett = p.get("settings") or {}
    for v in sett.get("vars", []):
        appsettings.save(host.store, job["app"], "var", v["name"], v["new"], remove=v["new"] is None)
    typed = {str(k): str(v) for k, v in (secrets or {}).items() if v}
    for x in sett.get("secrets", []):
        if x["action"] == "remove":
            appsettings.save(host.store, job["app"], "secret", x["name"], remove=True)
        else:
            value = typed.get(x["name"]) or job.get("_secret_values", {}).get(x["name"])
            if value:
                appsettings.save(host.store, job["app"], "secret", x["name"], value)
            elif not x.get("token"):
                missing.append(x["name"])
    job.pop("_secret_values", None)
    result["missing_secrets"] = missing
    job["applied"] = True
    job["status"] = "accepted"
    with _LOCK:
        _HISTORY.setdefault(job["app"], []).append(
            {"role": "user", "content": "(I accepted that change; the files and settings are now as you proposed.)"})
        _HISTORY.setdefault(job["app"], []).append({"role": "assistant", "content": '{"summary": "Noted."}'})
    return result


def reject(job_id: str) -> dict:
    job = _JOBS.get(job_id or "")
    if job is None:
        raise AppError("no such agent job")
    job["status"] = "rejected"
    with _LOCK:
        _HISTORY.setdefault(job["app"], []).append(
            {"role": "user", "content": "(I rejected that change; the files are unchanged.)"})
        _HISTORY.setdefault(job["app"], []).append({"role": "assistant", "content": '{"summary": "Noted."}'})
    return {"ok": True}


def history(app_id: str) -> list[dict]:
    jobs = sorted((j for j in _JOBS.values() if j["app"] == app_id), key=lambda j: j["started"])
    return [{"id": j["id"], "prompt": j["prompt"], "status": j["status"], "summary": j["summary"]}
            for j in jobs[-20:]]


def forget(app_id: str) -> None:
    with _LOCK:
        _HISTORY.pop(app_id, None)
        _IMAGES.pop(app_id, None)


def _config_view(host, store, cfg: dict) -> dict:
    """Settings › Develop: the settings, the prompt size and which service searches."""
    acc = ai.public(store)
    return {**devconfig.public(store), "size": prompt_size(host, cfg), "ai": ai.describe(store),
            "services": [{"id": p["id"], "label": p["label"], "search": p["search"],
                          "web_search": p["web_search"], "ready": p["ready"] and p["enabled"]}
                         for p in acc["providers"]]}


# ── HTTP ──────────────────────────────────────────────────────────────────────
def handle_get(handler, path: str, query: dict) -> bool:
    if not path.startswith("/api/dev/"):
        return False
    host = getattr(handler.app, "inkhost", None)
    if host is None:
        handler._error("InkServices is off (the server runs without a store)", HTTPStatus.SERVICE_UNAVAILABLE)
        return True
    q = {k: (v or [""])[0] for k, v in query.items()}
    try:
        if path == "/api/dev/files":
            handler._json(files(host, q.get("app", "")))
        elif path == "/api/dev/checkpoints":
            handler._json({"checkpoints": checkpoints(host, q.get("app", ""))})
        elif path == "/api/dev/agent":
            handler._json(job_view(q.get("job", "")))
        elif path == "/api/dev/settings":
            app_id = q.get("app", "")
            app = host._app(app_id)
            handler._json({**appsettings.public(handler.app.store, app_id),
                           "tokens": [t["name"] for t in ai.tokens_public(handler.app.store)],
                           "fields": [f.as_dict() for f in app.config_fields]})
        elif path == "/api/dev/config":
            cfg = devconfig.get(handler.app.store)
            handler._json(_config_view(host, handler.app.store, cfg))
        elif path == "/api/dev/config/part":
            cfg = devconfig.get(handler.app.store)
            handler._json({"id": q.get("id", ""), "text": prompt_part(host, q.get("id", ""), "", cfg)})
        elif path == "/api/dev/agent/history":
            handler._json({"jobs": history(q.get("app", "")),
                           "ai": ai.describe(handler.app.store)})
        else:
            handler._error(f"no such path {path}", HTTPStatus.NOT_FOUND)
    except AppError as exc:
        handler._error(str(exc), HTTPStatus.NOT_FOUND)
    return True


def handle_post(handler, path: str, body: dict) -> bool:
    if not path.startswith("/api/dev/"):
        return False
    host = getattr(handler.app, "inkhost", None)
    if host is None:
        handler._error("InkServices is off (the server runs without a store)", HTTPStatus.SERVICE_UNAVAILABLE)
        return True
    app_id = str(body.get("app") or "")
    try:
        if path == "/api/dev/save":
            handler._json(save(host, app_id, body.get("files") or {}, str(body.get("note") or "edited by hand")))
        elif path == "/api/dev/settings":
            _folder(host, app_id)
            handler._json(appsettings.save(handler.app.store, app_id, str(body.get("kind") or ""),
                                           str(body.get("name") or ""), body.get("value"),
                                           bool(body.get("remove"))))
        elif path == "/api/dev/delete":
            handler._json(delete(host, app_id, str(body.get("file") or "")))
        elif path == "/api/dev/revert":
            handler._json(revert(host, app_id, str(body.get("id") or "")))
        elif path == "/api/dev/virtual":
            handler._json(virtual(host, app_id, str(body.get("do") or "draw"), body.get("action"),
                                  body.get("value"), body.get("now"), body.get("config"),
                                  body.get("display"), _screens(body.get("screens"))))
        elif path == "/api/dev/sizes":
            handler._json({"sizes": sizes(host, app_id, body.get("now"), body.get("files"))})
        elif path == "/api/dev/agent":
            job = start_agent(host, handler.app.store, app_id, body.get("prompt"),
                              body.get("provider") or None, body.get("context") or {},
                              body.get("images"))
            handler._json({"job": job["id"]})
        elif path == "/api/dev/agent/apply":
            handler._json(apply(host, str(body.get("job") or ""), body.get("secrets") or {}))
        elif path == "/api/dev/agent/reject":
            handler._json(reject(str(body.get("job") or "")))
        elif path in ("/api/dev/config", "/api/dev/config/skill"):
            try:
                if path == "/api/dev/config":
                    devconfig.update(handler.app.store, body.get("set") or {})
                else:
                    devconfig.skill(handler.app.store, body.get("name"), body.get("text"),
                                    body.get("enabled"), bool(body.get("remove")), body.get("rename"))
            except devconfig.ConfigError as exc:
                raise AppError(str(exc)) from None
            cfg = devconfig.get(handler.app.store)
            handler._json(_config_view(host, handler.app.store, cfg))
        elif path == "/api/dev/agent/forget":
            forget(app_id)
            handler._json({"ok": True})
        else:
            handler._error(f"no such path {path}", HTTPStatus.NOT_FOUND)
    except AppError as exc:
        handler._error(str(exc))
    return True

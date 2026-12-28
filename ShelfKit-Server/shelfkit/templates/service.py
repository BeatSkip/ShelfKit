"""TemplateService: templates, the values each tag has for them, and the way to the panel.

A template is an InkLayout document plus a list of variables (variables.py). It is made for one
display, and can have a layout of its own for others. The layout reads a variable as
`data.<name>`. A tag that shows a template keeps its own values:

    {name: {"value": ..., "source": "manual", "at": unix time}}

A number can also remember its last values ("keep": 24, "every": 60 minutes). The layout reads
those as `data.<name>_history`, for a <chart>; they are stored with the value, as "history".

A variable without a value of its own shows the template's default, so changing a default
reaches every tag that never set it. `source` says who set the value. Everything that sets
values (the Fleet popout today, integrations later) goes through set_values() or apply().

A tag can have a schedule: another template or app by day and time (schedule.py). The values of
what is not shown now wait in the store.

Saving a template never sends anything: each tag remembers the revision its picture was
drawn from, and update() redraws those that are behind. A picture the tag already shows, or
that is on its way to it, is not queued again: every push costs battery.

The service is given its collaborators instead of reaching for the App:

    enqueue(kind, addr, label, **params) -> dict     App.enqueue
    tag_info(hex_id) -> {"alias", "notes", "battery", "display"}
    showing(hex_id) -> the file name of the picture on the tag or queued for it, or None
    show_app(hex_id, app_id) -> {"ok", "error"}      give a tag to an app, for a schedule
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

from .. import displays, series
from . import schedule
# used by the web API, the AI, the smart home side and the tests under this module's name
from .variables import (HISTORY, MAX_VARIABLES, TYPES, WORKED_OUT, TemplateError, check_value,  # noqa: F401
                        check_variables, daily, data_of, layout_data, variable_problems, variables_read)

IMAGE_DIR = Path(__file__).resolve().parents[2] / "data" / "templates"
APP = "app:"                     # in a schedule: "app:<id>" shows an app
MAX_PICTURES, MAX_PICTURE_BYTES = 12, 300_000
_PICTURE = re.compile(r"[a-z0-9_-]{1,40}\.png")


def usable_displays() -> list[dict]:
    """The panels that can be sent pictures."""
    return [d for d in displays.presets() if d["encoding"] in ("bwr", "bwry")]


class TemplateService:
    def __init__(self, store, enqueue: Callable[..., dict], tag_info: Callable[[str], dict],
                 showing: Callable[[str], str | None], image_dir: Path = IMAGE_DIR,
                 show_app: Callable[[str, str], dict] | None = None,
                 apps: Callable[[], dict[str, str]] = dict, clock=datetime.now) -> None:
        self.store = store
        self.enqueue = enqueue
        self.tag_info = tag_info
        self.showing = showing
        self.image_dir = Path(image_dir)
        self.show_app, self.apps, self.clock = show_app, apps, clock
        self._lock = threading.RLock()       # one change of templates or values at a time
        self._slots: dict[str, tuple] = {}   # tag -> which part of its histories, and day, it was drawn in
        self._failed: dict[str, str] = {}    # tag -> why its schedule could not do its last step

    # ── looking ────────────────────────────────────────────────────────────
    def get(self, template_id) -> dict:
        found = self.store.template(str(template_id or ""))
        if found is None:
            raise TemplateError("that template does not exist any more")
        return found

    def listing(self) -> dict:
        """Everything the page needs: the templates with their tags, each tag's values, and
        which tags run an app (applying a template stops it)."""
        templates = {t["id"]: {**t, "pictures": sorted(t["pictures"]), "tags": [], "stale": []}
                     for t in self.store.templates()}
        tags = {}
        for row in self.store.tag_templates():
            t = templates.get(row["template_id"])
            if t is None:
                continue
            stale = row["rev"] != t["rev"]
            t["tags"].append(row["hex_id"])
            if stale:
                t["stale"].append(row["hex_id"])
            tags[row["hex_id"]] = {"template": t["id"], "values": row["values"], "stale": stale}
        now, plans = self.clock(), {}
        for hex_id, plan in self.store.schedules().items():
            after = schedule.upcoming(plan["steps"], now)
            plans[hex_id] = {"steps": plan["steps"], "next": after[0].isoformat() if after else None,
                             "error": self._failed.get(hex_id)}
        return {"templates": list(templates.values()), "tags": tags, "displays": usable_displays(),
                "app_names": self.apps(), "schedules": plans, "kept": self.store.kept_values(),
                "apps": {b["hex_id"]: b["app_id"] for b in self.store.app_bindings()}}

    def _info(self, hex_id: str | None) -> dict:
        return (self.tag_info(hex_id) or {}) if hex_id else {}

    @staticmethod
    def _layouts(t: dict) -> dict[str, str]:
        """{display: layout}, the one the template was made for first."""
        return {t["display"]: t["layout"], **(t.get("layouts") or {})}

    def picture(self, template_id, name: str) -> bytes:
        found = self.get(template_id)["pictures"].get(str(name))
        if found is None:
            raise TemplateError("the template has no such picture")
        return base64.b64decode(found)

    def _draw(self, t: dict, values: dict, hex_id: str | None = None, sample: bool = False,
              display: str | None = None):
        from .. import inklayout
        from ..inklayout import sprites

        display = display or t["display"]
        info = self._info(hex_id)
        tag = {"hex_id": hex_id or "0000", "id": hex_id or "0000",
               "alias": info.get("alias") or hex_id or "0000", "notes": info.get("notes") or "",
               "battery": info.get("battery"), "display": display}
        files = {name: base64.b64decode(data) for name, data in (t.get("pictures") or {}).items()}
        return inklayout.render(self._layouts(t)[display], layout_data(t["variables"], values, time.time(), sample),
                                tag=tag, display=display, assets=sprites.Assets(files=files))

    def preview(self, draft: dict, values: dict | None = None, hex_id: str | None = None):
        """(layout result, problems) of a template that may be unsaved. `values` are plain
        {name: value}, on top of what the tag has for this template."""
        t = {"display": self._display(draft.get("display")), "layout": str(draft.get("layout") or ""),
             "layouts": self._others(draft), "variables": check_variables(draft.get("variables") or []),
             "pictures": self._pictures(draft)}
        stored = {}
        row = self.store.tag_template(hex_id) if hex_id else None
        if row and row["template_id"] == draft.get("id"):
            stored = dict(row["values"])
        elif hex_id and draft.get("id"):
            stored = dict(self._waiting(hex_id, draft["id"]))
        stored = self._merge(t, stored, values or {}, "preview")
        result = self._draw(t, stored, hex_id, sample=True)
        # the renderer's own words for a missing variable would say the same thing twice
        drawn = [d for d in result.diagnostics if not d["msg"].startswith("no data at data.")]
        return result, drawn + variable_problems([*self._layouts(t).values()], t["variables"])

    # ── saving ─────────────────────────────────────────────────────────────
    @staticmethod
    def _display(display) -> str:
        if display not in {d["id"] for d in usable_displays()}:
            raise TemplateError("pick the tag size the template is for")
        return display

    def _others(self, draft: dict) -> dict[str, str]:
        """The layouts for other panels."""
        raw = draft.get("layouts") or {}
        if not isinstance(raw, dict):
            raise TemplateError("layouts is an object of display: layout")
        return {self._display(d): str(layout or "") for d, layout in raw.items() if d != draft.get("display")}

    def _pictures(self, draft: dict) -> dict[str, str]:
        """{name.png: base64}. A picture the template already has can be given as `true`, or as
        its name in a list: the page does not carry them around."""
        raw = draft.get("pictures") or {}
        raw = {n: True for n in raw} if isinstance(raw, list) else raw
        if not isinstance(raw, dict) or len(raw) > MAX_PICTURES:
            raise TemplateError(f"a template has at most {MAX_PICTURES} pictures")
        have = (self.store.template(str(draft["id"])) or {}).get("pictures", {}) if draft.get("id") else {}
        out = {}
        for name, data in raw.items():
            if data is True:
                if name in have:
                    out[name] = have[name]
                continue
            if not _PICTURE.fullmatch(str(name)):
                raise TemplateError(f"{str(name)[:60]!r}: a picture's name has small letters, digits, - and _, and ends in .png")
            from PIL import Image
            from ..inklayout import sprites

            try:
                blob = base64.b64decode(str(data).split(",")[-1], validate=True)
                with Image.open(io.BytesIO(blob)) as img:
                    fine = img.format == "PNG" and max(img.size) <= sprites.MAX_SIDE
                    img.load()
            except (binascii.Error, ValueError, OSError, SyntaxError, Image.DecompressionBombError):
                fine = False
            if not fine or len(blob) > MAX_PICTURE_BYTES:
                raise TemplateError(f"{name} is not a PNG of at most {sprites.MAX_SIDE} pixels a side and "
                                    f"{MAX_PICTURE_BYTES // 1000} KB")
            out[name] = base64.b64encode(blob).decode("ascii")
        return out

    def save(self, draft: dict) -> dict:
        """Create or change a template. With an id, `rev` must be the one the caller edited,
        so two open pages do not overwrite each other. Sends nothing to any tag."""
        name = str(draft.get("name") or "").strip()[:60]
        if not name:
            raise TemplateError("give the template a name")
        variables = check_variables(draft.get("variables") or [])
        layout = str(draft.get("layout") or "")
        with self._lock:
            old = self.get(draft["id"]) if draft.get("id") else None
            if old and draft.get("rev") != old["rev"]:
                raise TemplateError("this template was changed somewhere else: reload it first")
            now = time.time()
            t = {"id": old["id"] if old else uuid.uuid4().hex[:12], "name": name,
                 "display": old["display"] if old else self._display(draft.get("display")),
                 "layout": layout, "variables": variables, "rev": 1, "pictures": self._pictures(draft),
                 "created_at": old["created_at"] if old else now, "updated_at": now}
            t["layouts"] = self._others({**draft, "display": t["display"]})
            for display in self._layouts(t):
                errors = [d for d in self._draw(t, {}, sample=True, display=display).diagnostics if d["level"] == "error"]
                if errors:
                    where = f" for {displays.preset(display).name}" if t["layouts"] else ""
                    raise TemplateError(f"the layout{where} has an error: {errors[0]['msg']}")
            if old:
                same = all(old[k] == t[k] for k in ("layout", "layouts", "variables", "pictures"))
                t["rev"] = old["rev"] + (0 if same else 1)
            self.store.put_template(t)
            return t

    def delete(self, template_id) -> list[str]:
        """Forget the template. Its tags keep the picture they show. -> those tags"""
        with self._lock:
            t = self.get(template_id)
            tags = [r["hex_id"] for r in self.store.tag_templates() if r["template_id"] == t["id"]]
            for hex_id, plan in self.store.schedules().items():
                left = [s for s in plan["steps"] if s["show"] != t["id"]]
                if len(left) < len(plan["steps"]):
                    self.store.set_schedule(hex_id, left)
                    if left and plan["applied"]:
                        self.store.schedule_applied(hex_id, plan["applied"])
            self.store.delete_template(t["id"])
            return tags

    # ── tags ───────────────────────────────────────────────────────────────
    @staticmethod
    def _merge(t: dict, stored: dict, values: dict, source: str) -> dict:
        """The stored values with `values` on top. None drops a value: back to the default."""
        by_name = {v["name"]: v for v in t["variables"]}
        out = dict(stored)
        for name, value in values.items():
            var = by_name.get(name)
            if var is None:
                raise TemplateError(f"this template has no variable {name!r}")
            if value is None:
                out.pop(name, None)
                continue
            value = check_value(var, value)
            if name in out and out[name]["value"] == value and out[name]["source"] == source:
                continue                             # nothing new: keep when it was set
            now, before = time.time(), out.get(name) or {}
            out[name] = {"value": value, "source": source, "at": now}
            if var.get("keep") and value != "":
                out[name]["history"] = series.add(before.get("history"), value, now, var["keep"], var["every"])
        return out

    def _put(self, hex_id: str, t: dict, values: dict, force: bool = False,
             only_over: str = "") -> dict:
        """Draw the tag's label, queue it unless the tag has it, and remember all of it.
        `force` sends the same picture again; `only_over` only replaces a picture whose file
        name starts with it."""
        display = self._info(hex_id).get("display") or displays.DEFAULT_PRESET
        if display not in self._layouts(t):
            return {"ok": False, "error": f"{t['name']} has no layout for this tag size yet: add the size in the template"}
        self._slots[hex_id] = self._slots_of(t, values, display)
        result = self._draw(t, values, hex_id, display=display)
        errors = [d for d in result.diagnostics if d["level"] == "error"]
        if errors:
            return {"ok": False, "error": f"the layout has an error: {errors[0]['msg']}"}
        from .. import preview

        image = preview.turn_for_panel(result.image.convert("RGB"), displays.preset(display))
        digest = hashlib.sha1(repr((display, image.size)).encode()
                              + image.tobytes()).hexdigest()[:12]
        path = self.image_dir / f"template-{hex_id}-{digest}.png"
        showing = self.showing(hex_id)
        if only_over and not (showing or "").startswith(only_over):
            return {"ok": True, "pushed": False}
        pushed = force or showing != path.name
        if pushed:
            self.image_dir.mkdir(parents=True, exist_ok=True)
            image.save(path, format="PNG")
            # source "app": the owner of the screen. A newer picture replaces one still
            # waiting, also when that came from the app the tag had before.
            queued = self.enqueue("image", int(hex_id, 16), f"template {t['name']}", path=str(path),
                                  fit="stretch", dither="threshold", source="app")
            if not queued.get("ok"):
                return {"ok": False, "error": queued.get("error") or "could not queue the picture"}
            self._tidy(hex_id)
        self.store.set_tag_template(hex_id, t["id"], values, t["rev"])
        return {"ok": True, "pushed": pushed}

    def _tidy(self, hex_id: str, keep: int = 3) -> None:
        """The queue holds its own copy of a picture, so only the newest files are kept."""
        files = sorted(self.image_dir.glob(f"template-{hex_id}-*.png"),
                       key=lambda f: f.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            old.unlink(missing_ok=True)

    def apply(self, hexes: list[str], template_id, values: dict, source: str = "manual") -> dict:
        """Show a template on these tags with these values on top of what each already has
        for it. -> {tag: {ok, pushed} or {ok: False, error}}"""
        with self._lock:
            t = self.get(template_id)
            self._merge(t, {}, values, source)       # a bad value stops it before any tag changes
            out = {}
            for hex_id in hexes:
                row = self.store.tag_template(hex_id)
                stored = row["values"] if row and row["template_id"] == t["id"] else self._waiting(hex_id, t["id"])
                out[hex_id] = self._put(hex_id, t, self._merge(t, stored, values, source))
            return out

    def set_values(self, hexes: list[str], values: dict, source: str = "manual") -> dict:
        """Set variables on tags that already show a template: the way in for integrations.
        Values that change nothing cost nothing. Same answer as apply()."""
        with self._lock:
            out = {}
            for hex_id in hexes:
                row = self.store.tag_template(hex_id)
                if row is None:
                    out[hex_id] = {"ok": False, "error": f"tag {hex_id} shows no template"}
                    continue
                try:
                    t = self.get(row["template_id"])
                    out[hex_id] = self._put(hex_id, t, self._merge(t, row["values"], values, source))
                except TemplateError as exc:
                    out[hex_id] = {"ok": False, "error": str(exc)}
            return out

    # ── for integrations: store now, draw when the pacer says so ──────────────
    def store_values(self, hex_id: str, values: dict, source: str, template_id: str | None = None) -> bool:
        """Remember values without drawing them. -> whether one is different from before.
        `template_id`: for that template, also when the tag's schedule shows another now."""
        with self._lock:
            row = self.store.tag_template(hex_id)
            if template_id and (row is None or row["template_id"] != template_id):
                kept = self._waiting(hex_id, template_id)
                self.store.set_kept(hex_id, template_id, self._merge(self.get(template_id), kept, values, source))
                return False
            if row is None:
                raise TemplateError(f"tag {hex_id} shows no template")
            t = self.get(row["template_id"])
            now = time.time()
            before = data_of(t["variables"], row["values"], now)
            merged = self._merge(t, row["values"], values, source)
            if merged != row["values"]:
                self.store.set_tag_template(hex_id, t["id"], merged, row["rev"])
            return data_of(t["variables"], merged, now) != before

    def redraw(self, hex_id: str, force: bool = False, only_over: str = "") -> dict:
        """Send the picture for the stored values, unless the tag has it (or `force`)."""
        with self._lock:
            row = self.store.tag_template(hex_id)
            if row is None:
                return {"ok": False, "error": f"tag {hex_id} shows no template"}
            try:
                return self._put(hex_id, self.get(row["template_id"]), row["values"], force, only_over)
            except TemplateError as exc:
                return {"ok": False, "error": str(exc)}

    def _slots_of(self, t: dict, values: dict, display: str) -> tuple:
        """The time slots this tag's histories are in now, and the day when its layout looks at the
        date ("in 3 days"); () when time changes nothing."""
        layout, now = self._layouts(t).get(display, ""), time.time()
        read = variables_read(layout)
        slots = tuple(series.slot(now, v["every"]) for v in t["variables"]
                      if v.get("keep") and v["name"] + HISTORY in read
                      and (values.get(v["name"]) or {}).get("history"))
        return slots + ((f"day {series.slot(now, 1440)}",) if daily(layout, t["variables"]) else ())

    def moved_on(self) -> list[str]:
        """Tags whose chart is a step behind, or whose "in 3 days" is from yesterday: time went by,
        also when no new value came in. Only those that still show their template, not a picture the owner put over it."""
        with self._lock:
            templates = {t["id"]: t for t in self.store.templates()
                         if any(v.get("keep") for v in t["variables"])
                         or any(daily(layout, t["variables"]) for layout in self._layouts(t).values())}
            out = []
            for row in self.store.tag_templates() if templates else []:
                hex_id, t = row["hex_id"], templates.get(row["template_id"])
                slots = self._slots_of(t, row["values"], self._info(hex_id).get("display")
                                       or displays.DEFAULT_PRESET) if t else ()
                if slots and slots != self._slots.get(hex_id) \
                        and (self.showing(hex_id) or "").startswith(f"template-{hex_id}-"):
                    self._slots[hex_id] = slots
                    out.append(hex_id)
            return out

    def update(self, template_id) -> dict:
        """Redraw the tags whose picture is from an older version of the template."""
        with self._lock:
            t = self.get(template_id)
            return {r["hex_id"]: self._put(r["hex_id"], t, r["values"])
                    for r in self.store.tag_templates()
                    if r["template_id"] == t["id"] and r["rev"] != t["rev"]}

    def release(self, hex_id: str) -> None:
        """The tag keeps its picture, but no template owns its screen any more."""
        with self._lock:
            self.store.clear_tag_template(hex_id)

    # ── schedules ──────────────────────────────────────────────────────────
    def _waiting(self, hex_id: str, template_id: str) -> dict:
        """A tag's values for a template in its schedule that it does not show now."""
        return self.store.kept_values().get(hex_id, {}).get(template_id, {})

    def set_schedule(self, hexes: list[str], steps) -> dict:
        """The same schedule for these tags; no steps: none. The step that counts now is done at
        once. -> {tag: {ok, error}}"""
        steps = schedule.check(steps or [])
        with self._lock:
            for show in {s["show"] for s in steps}:
                if show.startswith(APP):
                    if show[len(APP):] not in self.apps():
                        raise TemplateError(f"the app {show[len(APP):]} is not loaded")
                    continue
                t = self.get(show)
                for hex_id in hexes:
                    if (self._info(hex_id).get("display") or displays.DEFAULT_PRESET) not in self._layouts(t):
                        raise TemplateError(f"{t['name']} has no layout for the size of tag {hex_id}")
            for hex_id in hexes:
                self._failed.pop(hex_id, None)
                self.store.set_schedule(hex_id, steps)
            self.run_schedules(hexes)
            return {h: {"ok": h not in self._failed, "error": self._failed.get(h)} for h in hexes}

    def run_schedules(self, only: list[str] | None = None) -> list[tuple[str, str]]:
        """Do the steps whose time has come. Called every minute. -> [(tag, what went wrong)], each
        problem once; the step is tried again every minute until it works or the next one comes."""
        news = []
        for hex_id, plan in self.store.schedules().items():
            if only is not None and hex_id not in only:
                continue
            with self._lock:
                now = schedule.current(plan["steps"], self.clock())
                if now is None or now[0].isoformat() == plan["applied"]:
                    continue
                show = now[1]["show"]
                try:
                    if not show.startswith(APP):
                        done = self.apply([hex_id], show, {})[hex_id]
                    elif (self.store.app_binding(hex_id) or {}).get("app_id") == show[len(APP):]:
                        done = {"ok": True}
                    elif self.show_app is None:
                        done = {"ok": False, "error": "apps are off"}
                    else:
                        done = self.show_app(hex_id, show[len(APP):])
                except TemplateError as exc:
                    done = {"ok": False, "error": str(exc)}
                if done.get("ok"):
                    self.store.schedule_applied(hex_id, now[0].isoformat())
                    self._failed.pop(hex_id, None)
                elif self._failed.get(hex_id) != done.get("error"):
                    self._failed[hex_id] = str(done.get("error") or "it did not work")
                    news.append((hex_id, self._failed[hex_id]))
        return news

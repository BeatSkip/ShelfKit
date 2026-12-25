"""TemplateService: templates, the values each tag has for them, and the way to the panel.

A template is an InkLayout document for one display plus a list of variables. The layout
reads a variable as `data.<name>`. A tag that shows a template keeps its own values:

    {name: {"value": ..., "source": "manual", "at": unix time}}

A variable without a value of its own shows the template's default, so changing a default
reaches every tag that never set it. `source` says who set the value. Everything that sets
values (the Fleet popout today, integrations later) goes through set_values() or apply().

Saving a template never sends anything: each tag remembers the revision its picture was
drawn from, and update() redraws those that are behind. A picture the tag already shows, or
that is on its way to it, is not queued again: every push costs battery.

The service is given its collaborators instead of reaching for the App:

    enqueue(kind, addr, label, **params) -> dict     App.enqueue
    tag_info(hex_id) -> {"alias", "notes", "battery", "display"}
    showing(hex_id) -> the file name of the picture on the tag or queued for it, or None
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Callable

from .. import displays, inklayout

TYPES = ("text", "number", "date", "bool", "choice")
IMAGE_DIR = Path(__file__).resolve().parents[2] / "data" / "templates"
MAX_VARIABLES = 40
MAX_TEXT = 500
_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
# the places a layout reads data from: {{ ... }}, and the attributes that take a bare path
_READS = re.compile(r"""\{\{(.*?)\}\}|\b(?:if|each|values|labels|mark)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.S)
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_PATH = re.compile(r"(?<![\w.])data\.([A-Za-z_]\w*)")


class TemplateError(Exception):
    """Something to show the owner."""


def usable_displays() -> list[dict]:
    """The panels that can be sent pictures."""
    return [d for d in displays.presets() if d["encoding"] in ("bwr", "bwry")]


# ── variables ─────────────────────────────────────────────────────────────────
def check_value(var: dict, value):
    """`value` as this variable stores it; TemplateError when it does not fit. An empty
    text, number, date or choice is a blank, which a layout can test with if=."""
    kind, label = var["type"], var["label"]
    if kind == "bool":
        if isinstance(value, bool):
            return value
        word = str("" if value is None else value).strip().lower()
        if word in ("1", "true", "yes", "on"):
            return True
        if word in ("", "0", "false", "no", "off"):
            return False
        raise TemplateError(f"{label} is yes or no")
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        raise TemplateError(f"{label} is a single value, not a list")
    if kind == "number":
        if isinstance(value, str):
            value = value.strip()
        if value == "":
            return ""
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise TemplateError(f"{label} is a number, such as 12 or 2.50") from None
        if not math.isfinite(number):
            raise TemplateError(f"{label} is a number, such as 12 or 2.50")
        return int(number) if number.is_integer() else number
    text = str(value)
    if len(text) > MAX_TEXT:
        raise TemplateError(f"{label} is at most {MAX_TEXT} characters")
    if kind == "date" and text:
        try:
            return date.fromisoformat(text.strip()).isoformat()
        except ValueError:
            raise TemplateError(f"{label} is a date such as 2026-12-31") from None
    if kind == "choice" and text and text not in var["options"]:
        raise TemplateError(f"{label} is one of: {', '.join(var['options'])}")
    return text


def check_variables(raw) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > MAX_VARIABLES:
        raise TemplateError(f"variables is a list of at most {MAX_VARIABLES}")
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise TemplateError("each variable has a name, a label and a type")
        name = str(item.get("name") or "").strip()
        if not _NAME.fullmatch(name):
            raise TemplateError(f"{name or 'a variable'!r}: a variable name starts with a small letter "
                                "and has small letters, digits and _ only")
        if name in seen:
            raise TemplateError(f"there are two variables called {name}")
        seen.add(name)
        kind = str(item.get("type") or "text")
        if kind not in TYPES:
            raise TemplateError(f"{name}: the type is one of {', '.join(TYPES)}")
        var = {"name": name, "type": kind, "options": [],
               "label": str(item.get("label") or "").strip()[:60] or name.replace("_", " ").capitalize()}
        if kind == "choice":
            raw_options = item.get("options")
            options = [str(o).strip()[:80] for o in raw_options] if isinstance(raw_options, list) else []
            var["options"] = list(dict.fromkeys(o for o in options if o))[:50]
            if not var["options"]:
                raise TemplateError(f"{var['label']} needs at least one option to choose from")
        var["default"] = check_value(var, item.get("default"))
        out.append(var)
    return out


def variables_read(layout: str) -> set[str]:
    """The variable names a layout reads."""
    found = set()
    for match in _READS.finditer(layout):
        expr = next((g for g in match.groups() if g is not None), "")
        found |= set(_PATH.findall(_QUOTED.sub("''", expr)))
    return found


def variable_problems(layout: str, variables: list[dict]) -> list[dict]:
    """What the renderer cannot see: names on only one side, as layout diagnostics."""
    have, read = {v["name"] for v in variables}, variables_read(layout)
    return ([{"level": "warn", "at": "variables", "msg": f"the layout reads data.{n}, but there is no "
              f"variable {n}: it stays empty"} for n in sorted(read - have)]
            + [{"level": "warn", "at": "variables", "msg": f"the layout never uses the variable {n}"}
               for n in sorted(have - read)])


def data_of(variables: list[dict], values: dict) -> dict:
    """What the layout gets as `data`. `values` are the tag's stored ones; one that no longer
    fits (the variable's type or options changed) falls back to the default."""
    data = {}
    for var in variables:
        data[var["name"]] = var["default"]
        if var["name"] in values:
            try:
                data[var["name"]] = check_value(var, values[var["name"]]["value"])
            except TemplateError:
                pass
    return data


class TemplateService:
    def __init__(self, store, enqueue: Callable[..., dict], tag_info: Callable[[str], dict],
                 showing: Callable[[str], str | None], image_dir: Path = IMAGE_DIR) -> None:
        self.store = store
        self.enqueue = enqueue
        self.tag_info = tag_info
        self.showing = showing
        self.image_dir = Path(image_dir)
        self._lock = threading.RLock()       # one change of templates or values at a time

    # ── looking ────────────────────────────────────────────────────────────
    def get(self, template_id) -> dict:
        found = self.store.template(str(template_id or ""))
        if found is None:
            raise TemplateError("that template does not exist any more")
        return found

    def listing(self) -> dict:
        """Everything the page needs: the templates with their tags, each tag's values, and
        which tags run an app (applying a template stops it)."""
        templates = {t["id"]: {**t, "tags": [], "stale": []} for t in self.store.templates()}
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
        return {"templates": list(templates.values()), "tags": tags, "displays": usable_displays(),
                "apps": {b["hex_id"]: b["app_id"] for b in self.store.app_bindings()}}

    def _info(self, hex_id: str | None) -> dict:
        return (self.tag_info(hex_id) or {}) if hex_id else {}

    def _draw(self, t: dict, values: dict, hex_id: str | None = None):
        info = self._info(hex_id)
        tag = {"hex_id": hex_id or "0000", "id": hex_id or "0000",
               "alias": info.get("alias") or hex_id or "0000", "notes": info.get("notes") or "",
               "battery": info.get("battery"), "display": t["display"]}
        return inklayout.render(t["layout"], data_of(t["variables"], values), tag=tag,
                                display=t["display"])

    def preview(self, draft: dict, values: dict | None = None, hex_id: str | None = None):
        """(layout result, problems) of a template that may be unsaved. `values` are plain
        {name: value}, on top of what the tag has for this template."""
        t = {"display": self._display(draft.get("display")), "layout": str(draft.get("layout") or ""),
             "variables": check_variables(draft.get("variables") or [])}
        stored = {}
        row = self.store.tag_template(hex_id) if hex_id else None
        if row and row["template_id"] == draft.get("id"):
            stored = dict(row["values"])
        stored = self._merge(t, stored, values or {}, "preview")
        result = self._draw(t, stored, hex_id)
        # the renderer's own words for a missing variable would say the same thing twice
        drawn = [d for d in result.diagnostics if not d["msg"].startswith("no data at data.")]
        return result, drawn + variable_problems(t["layout"], t["variables"])

    # ── saving ─────────────────────────────────────────────────────────────
    @staticmethod
    def _display(display) -> str:
        if display not in {d["id"] for d in usable_displays()}:
            raise TemplateError("pick the tag size the template is for")
        return display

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
                 "layout": layout, "variables": variables, "rev": 1,
                 "created_at": old["created_at"] if old else now, "updated_at": now}
            errors = [d for d in self._draw(t, {}).diagnostics if d["level"] == "error"]
            if errors:
                raise TemplateError(f"the layout has an error: {errors[0]['msg']}")
            if old:
                same = old["layout"] == layout and old["variables"] == variables
                t["rev"] = old["rev"] + (0 if same else 1)
            self.store.put_template(t)
            return t

    def delete(self, template_id) -> list[str]:
        """Forget the template. Its tags keep the picture they show. -> those tags"""
        with self._lock:
            t = self.get(template_id)
            tags = [r["hex_id"] for r in self.store.tag_templates() if r["template_id"] == t["id"]]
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
            out[name] = {"value": value, "source": source, "at": time.time()}
        return out

    def _put(self, hex_id: str, t: dict, values: dict, force: bool = False,
             only_over: str = "") -> dict:
        """Draw the tag's label, queue it unless the tag has it, and remember all of it.
        `force` sends the same picture again; `only_over` only replaces a picture whose file
        name starts with it."""
        if (self._info(hex_id).get("display") or displays.DEFAULT_PRESET) != t["display"]:
            return {"ok": False, "error": f"{t['name']} is made for another tag size"}
        result = self._draw(t, values, hex_id)
        errors = [d for d in result.diagnostics if d["level"] == "error"]
        if errors:
            return {"ok": False, "error": f"the layout has an error: {errors[0]['msg']}"}
        from .. import preview

        image = preview.turn_for_panel(result.image.convert("RGB"), displays.preset(t["display"]))
        digest = hashlib.sha1(repr((t["display"], image.size)).encode()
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
                stored = row["values"] if row and row["template_id"] == t["id"] else {}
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
    def store_values(self, hex_id: str, values: dict, source: str) -> bool:
        """Remember values without drawing them. -> whether one is different from before."""
        with self._lock:
            row = self.store.tag_template(hex_id)
            if row is None:
                raise TemplateError(f"tag {hex_id} shows no template")
            t = self.get(row["template_id"])
            before = data_of(t["variables"], row["values"])
            merged = self._merge(t, row["values"], values, source)
            if merged != row["values"]:
                self.store.set_tag_template(hex_id, t["id"], merged, row["rev"])
            return data_of(t["variables"], merged) != before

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

"""InkLayout: parse a <screen> document, lay it out on whole pixels, draw it 1-bit.

See Documentation/InkLayout.md for the language. The pipeline:

    parse    XML -> elements; DOCTYPE/entities refused, sizes capped
    expand   data binding: {{ }}, if=, <repeat>; unknown elements/attributes reported
    measure  natural sizes (text measured exactly as it will be drawn)
    arrange  every node gets an integer rectangle; fill/%/px/auto resolved
    draw     backgrounds, patterns, borders, text, icons, bars - each clipped to
             its parent, so nothing can land outside the box it was given

Every problem becomes a diagnostic (level error/warn/info, the element's path and
a sentence that says what to change); the renderer itself never raises on bad
input. `ok` is False only when there is an error.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache

from PIL import Image, ImageDraw

from .. import displays
from ..service_image import font as _load_font
from . import icons, qr, sprites, widgets
from .expr import MISSING, ExprError, as_text, evaluate, interpolate

MAX_SOURCE = 64 * 1024
MAX_NODES = 3000

# Font sizes that are drawn without anti-aliasing. To be narrowed per font once
# each size has been checked on a panel (InkLayout.md §6).
ALLOWED_SIZES = (10, 11, 12, 13, 14, 16, 18, 20, 22, 24, 28, 32, 36, 40, 48, 56, 64, 72, 96)
MIN_SHRINK = 10
FONTS = ("sans", "mono")
PATTERNS = ("checker", "dots", "hatch")

COMMON = {"w", "h", "bg", "border", "radius", "padding", "if", "id"}
ATTRS = {
    "screen": COMMON | {"display", "orientation", "gap", "align", "justify"},
    "col": COMMON | {"gap", "align", "justify"},
    "row": COMMON | {"gap", "align", "justify"},
    "grid": COMMON | {"cols", "gap", "cell-h"},
    "stack": COMMON | {"align"},
    "text": COMMON | {"size", "font", "bold", "color", "align", "fit", "lines"},
    "icon": COMMON | {"name", "size", "color"},
    "image": COMMON | {"src", "scale", "color", "fit", "dither"},
    "qr": COMMON | {"value", "color"},
    "chart": COMMON | {"type", "values", "labels", "min", "max", "color", "mark", "axis", "width",
                       "size", "style", "ink", "track", "fill", "points", "grid", "goal", "red-from",
                       "red-below"},
    "bar": COMMON | {"value", "min", "max", "color", "red-from", "red-below", "style", "track", "ink", "dir",
                     "segments", "label"},
    "gauge": COMMON | {"type", "value", "min", "max", "color", "red-from", "red-below", "width", "label",
                       "axis", "size", "style", "track", "ink", "segments", "caption", "icon"},
    "line": COMMON | {"color", "width", "dash"},
    "spacer": {"w", "h", "if", "id"},
    "repeat": {"each", "as", "if"},
}
CONTAINERS = {"screen", "col", "row", "grid", "stack"}
ELEMENTS = sorted(ATTRS)


@dataclass
class Node:
    tag: str
    attrs: dict
    path: str
    children: list = field(default_factory=list)
    text: str = ""
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    axis: str = "col"            # the parent's direction (decides which way a <line> runs)
    shown: list = field(default_factory=list)   # text: the lines actually drawn
    size: int = 0                # text: the size actually used
    ink_y: int | None = None     # text: set when one line is placed by its ink (tight box)
    series: tuple = ((), ())     # chart: (values, labels) as read from the data


@dataclass
class LayoutResult:
    image: Image.Image
    diagnostics: list
    layout: list                 # [{"path","tag","x","y","w","h",(text,size,lines)}]
    boxes: str                   # the layout as an indented text picture
    display: str

    @property
    def ok(self) -> bool:
        return not any(d["level"] == "error" for d in self.diagnostics)


class _Ctx:
    def __init__(self, preset: displays.DisplayPreset, data_ctx: dict,
                 assets: "sprites.Assets | None" = None) -> None:
        self.preset = preset
        self.data = data_ctx
        self.diags: list[dict] = []
        self.nodes = 0
        self.assets = assets
        self._sprites: dict[str, object] = {}
        self._measure_cache: dict[tuple[int, int, str], tuple[int, int]] = {}
        self._diag_seen: set[tuple[str, str]] = set()

    def sprite(self, node: Node):
        """The node's <image src> in the display's colours, or None (with an error)."""
        src = (node.attrs.get("src") or "").strip()
        if src not in self._sprites:
            try:
                self._sprites[src] = sprites.load(self.assets, src, dict(self.preset.colors))
            except sprites.SpriteError as exc:
                self._sprites[src] = None
                self.diag("error", node.path, str(exc))
        return self._sprites[src]

    def diag(self, level: str, at: str, msg: str) -> None:
        key = (at, msg)
        if key not in self._diag_seen:
            self._diag_seen.add(key)
            self.diags.append({"level": level, "at": at, "msg": msg})

    # ── attribute helpers ──────────────────────────────────────────────────
    def colour(self, node: Node, attr: str, default=None):
        value = (node.attrs.get(attr) or "").strip()
        if not value:
            return default
        if value in ("none", "transparent"):
            return None
        rgb = self.named(node, attr, value)
        if rgb is None:
            self.diag("error", node.path,
                      f"{attr}=\"{value}\": this display shows only "
                      f"{', '.join(self.preset.colors)}. For a grey look use a pattern: "
                      f"{', '.join(PATTERNS)} (e.g. bg=\"checker\").")
            return default
        return tuple(rgb)

    def named(self, node: Node, attr: str, value: str):
        """A colour by name, or "yellow/red": the first this display has. One it lacks is drawn in
        its stand-in, with a warning. None: no such colour."""
        name, asked = displays.pick_colour(self.preset.colors, value)
        if name is not None and not asked:
            self.diag("warn", node.path, f"{attr}=\"{value}\": this display has no {value.split('/')[0]}, "
                      f"so it is drawn in {name}. Write what you want there instead, e.g. "
                      f"\"{value.split('/')[0]}/{name}\".")
        return self.preset.colors.get(name)

    def fill_spec(self, node: Node, attr: str = "bg"):
        """bg: a colour, a pattern ('checker', 'hatch red') or None."""
        value = (node.attrs.get(attr) or "").strip()
        parts = value.split()
        if parts and parts[0] in PATTERNS:
            ink = self.named(node, attr, parts[1]) if len(parts) > 1 else \
                self.preset.colors.get("black")
            if ink is None:
                self.diag("error", node.path, f"{attr}=\"{value}\": unknown pattern colour; "
                          f"use one of {', '.join(self.preset.colors)}")
                return None
            return ("pattern", parts[0], tuple(ink))
        rgb = self.colour(node, attr)
        return ("solid", tuple(rgb)) if rgb else None

    def integer(self, node: Node, attr: str, default: int, lo: int = 0, hi: int = 10000) -> int:
        raw = node.attrs.get(attr)
        if raw is None or str(raw).strip() == "":
            return default
        try:
            value = int(float(str(raw).strip()))
        except ValueError:
            self.diag("error", node.path, f"{attr}=\"{raw}\" must be a whole number")
            return default
        if value < lo or value > hi:
            self.diag("warn", node.path, f"{attr}={value} is outside {lo}..{hi}; clamped")
        return max(lo, min(hi, value))

    def number(self, node: Node, attr: str, default: float) -> float:
        raw = node.attrs.get(attr)
        try:
            return float(raw) if raw not in (None, "") else default
        except (TypeError, ValueError):
            hint = f'; write {attr}="{{{{ {raw} }}}}" to use a value' if str(raw).startswith("data.") else ""
            self.diag("error", node.path, f"{attr}=\"{raw}\" must be a number{hint}")
            return default

    def padding(self, node: Node) -> tuple[int, int, int, int]:
        raw = str(node.attrs.get("padding", "") or "").split()
        try:
            vals = [max(0, int(float(v))) for v in raw]
        except ValueError:
            self.diag("error", node.path, f"padding=\"{node.attrs.get('padding')}\": "
                      "use 1, 2 or 4 whole numbers (all / vertical horizontal / top right bottom left)")
            vals = []
        if not vals:
            return (0, 0, 0, 0)
        if len(vals) == 1:
            return (vals[0],) * 4
        if len(vals) == 2:
            return (vals[0], vals[1], vals[0], vals[1])
        if len(vals) == 4:
            return tuple(vals)
        self.diag("error", node.path, "padding takes 1, 2 or 4 numbers")
        return (0, 0, 0, 0)

    def border(self, node: Node):
        raw = str(node.attrs.get("border", "") or "").split()
        if not raw or raw[0] in ("0", "none"):
            return 0, None
        try:
            width = max(0, int(raw[0]))
        except ValueError:
            self.diag("error", node.path, "border is \"<width> <colour>\", e.g. border=\"1 black\"")
            return 0, None
        colour = raw[1] if len(raw) > 1 else "black"
        rgb = self.named(node, "border", colour)
        if rgb is None:
            self.diag("error", node.path, f"border colour {colour!r}: use one of "
                      f"{', '.join(self.preset.colors)}")
            return 0, None
        return width, tuple(rgb)

    def size_spec(self, node: Node, attr: str):
        """('px', n) | ('pct', f) | ('fill', weight) | ('auto', None)"""
        raw = str(node.attrs.get(attr, "") or "").strip()
        if raw in ("", "auto"):
            return ("auto", None)
        if raw == "fill":
            return ("fill", 1.0)
        if raw.isdecimal():
            return ("px", int(raw))
        m = _RE_FILL.fullmatch(raw)
        if m:
            return ("fill", float(m.group(1) or 1))
        m = _RE_PCT.fullmatch(raw)
        if m:
            return ("pct", float(m.group(1)) / 100.0)
        self.diag("error", node.path, f"{attr}=\"{raw}\": use a number of pixels, a percentage "
                  "(50%), fill, fill:2 or auto")
        return ("auto", None)


# ── parse + expand ─────────────────────────────────────────────────────────
_RE_DOCTYPE = re.compile(r"<!(DOCTYPE|ENTITY)", re.I)
_RE_FILL = re.compile(r"fill(?::(\d+(?:\.\d+)?))?")
_RE_PCT = re.compile(r"(\d+(?:\.\d+)?)%")


@lru_cache(maxsize=64)
def _parse_xml(source: str):
    return ET.fromstring(source)


def _parse(source: str, ctx: _Ctx):
    if len(source) > MAX_SOURCE:
        ctx.diag("error", "screen", f"the layout is {len(source)} bytes; the limit is {MAX_SOURCE}")
        return None
    if "<!" in source and _RE_DOCTYPE.search(source):
        ctx.diag("error", "screen", "<!DOCTYPE> and <!ENTITY> are not allowed in a layout")
        return None
    try:
        root = _parse_xml(source)
    except ET.ParseError as exc:
        ctx.diag("error", "screen", f"the XML is not well-formed: {exc}. Check that every "
                 "element is closed (<text>..</text> or <spacer/>) and & is written &amp;")
        return None
    if root.tag != "screen":
        ctx.diag("error", root.tag, f"the document must start with <screen>, not <{root.tag}>")
        return None
    return root


def _series(raw, scope: dict, ctx: _Ctx, path: str, attr: str) -> list:
    """A chart's list: a data path (data.temps), {{ data.temps }}, or numbers "3, 5, 2"."""
    if raw is None or not raw.strip():
        return []
    raw = raw.strip()
    if re.fullmatch(r"[-+0-9.,\s]+", raw):
        try:
            return [float(v) for v in raw.replace(",", " ").split()]
        except ValueError:
            pass
    try:
        value = interpolate(raw, scope) if "{{" in raw else evaluate(raw, scope)
    except ExprError as exc:
        ctx.diag("error", path, f"{attr}=\"{raw}\": {exc}")
        return []
    if value is MISSING or value is None:
        ctx.diag("warn", path, f"{attr}=\"{raw}\": no such data; nothing drawn")
        return []
    if isinstance(value, dict):
        ctx.diag("error", path, f"{attr}=\"{raw}\" is a dict; give a list, e.g. [12, 15, 9]")
        return []
    if isinstance(value, str):
        value = value.replace(",", " ").split()
    if not isinstance(value, (list, tuple)):
        ctx.diag("error", path, f"{attr}=\"{raw}\" must be a list")
        return []
    return list(value)


def _expand(el, ctx: _Ctx, scope: dict, path: str, counters: dict) -> list[Node]:
    tag = el.tag
    if tag not in ATTRS:
        ctx.diag("error", f"{path}/{tag}", f"<{tag}> is not an InkLayout element; use one of "
                 + ", ".join(f"<{e}>" for e in ELEMENTS))
        return []

    cond = el.attrib.get("if")
    if cond is not None:
        try:
            missing: list[str] = []
            value = interpolate(cond, scope, missing) if "{{" in cond else \
                evaluate(cond, scope, missing)
        except ExprError as exc:
            ctx.diag("error", f"{path}/{tag}", f"if=\"{cond}\": {exc}")
            return []
        if not value or value is MISSING:
            return []

    if tag == "repeat":
        each = el.attrib.get("each", "")
        name = el.attrib.get("as", "item")
        try:
            items = interpolate(each, scope) if "{{" in each else evaluate(each, scope)
        except ExprError as exc:
            ctx.diag("error", f"{path}/repeat", f"each=\"{each}\": {exc}")
            return []
        if items is MISSING:
            ctx.diag("warn", f"{path}/repeat", f"each=\"{each}\": no such data; nothing repeated")
            return []
        if isinstance(items, int) and not isinstance(items, bool):
            items = list(range(1, items + 1))
        if not isinstance(items, (list, tuple)):
            ctx.diag("error", f"{path}/repeat", f"each=\"{each}\" must be a list or a count")
            return []
        out = []
        for i, item in enumerate(items):
            inner = dict(scope)
            inner[name] = item
            inner["loop"] = {"index": i + 1, "first": i == 0, "last": i == len(items) - 1}
            for child in el:
                out.extend(_expand(child, ctx, inner, path, counters))
        return out

    ctx.nodes += 1
    if ctx.nodes > MAX_NODES:
        if ctx.nodes == MAX_NODES + 1:
            ctx.diag("error", path, f"more than {MAX_NODES} elements; the rest is left out")
        return []

    counters[tag] = counters.get(tag, 0) + 1
    my_path = f"{path}/{tag}[{counters[tag]}]" if path else tag
    attrs = {}
    for key, raw in el.attrib.items():
        if key not in ATTRS[tag]:
            ctx.diag("warn", my_path, f"<{tag}> has no attribute {key!r}; it is ignored. "
                     f"<{tag}> takes: {', '.join(sorted(ATTRS[tag] - {'if', 'id'}))}")
            continue
        if key == "if":
            continue
        try:
            missing = []
            value = interpolate(raw, scope, missing)
            for m in missing:
                ctx.diag("warn", my_path, f"{key}: no data at {m}")
            attrs[key] = as_text(value)
        except ExprError as exc:
            ctx.diag("error", my_path, f"{key}=\"{raw}\": {exc}")
    node = Node(tag, attrs, my_path)

    if tag == "chart":
        node.series = (_series(el.attrib.get("values"), scope, ctx, my_path, "values"),
                       _series(el.attrib.get("labels"), scope, ctx, my_path, "labels"))

    if tag == "text":
        raw = "".join(el.itertext())
        try:
            missing = []
            node.text = " ".join(as_text(interpolate(raw, scope, missing)).split())
            for m in missing:
                ctx.diag("warn", my_path, f"no data at {m}: shown as empty. Give it a default "
                         "with | default:\"-\" or hide it with if=")
        except ExprError as exc:
            ctx.diag("error", my_path, f"{raw.strip()!r}: {exc}")
        if len(el):
            ctx.diag("warn", my_path, "<text> holds only text; the elements inside it are ignored")
        return [node]

    if (el.text or "").strip() and tag not in CONTAINERS:
        ctx.diag("warn", my_path, f"<{tag}> shows no text; put words in a <text>")
    child_counters: dict = {}
    for child in el:
        if (child.tail or "").strip():
            ctx.diag("warn", my_path, "loose text between elements is ignored; use <text>")
        node.children.extend(_expand(child, ctx, scope, my_path, child_counters))
    if (el.text or "").strip() and tag in CONTAINERS:
        ctx.diag("warn", my_path, "loose text inside a container is ignored; use <text>")
    if node.children and tag not in CONTAINERS:
        ctx.diag("warn", my_path, f"<{tag}> cannot hold elements; they are ignored")
        node.children = []
    return [node]


# ── text ───────────────────────────────────────────────────────────────────
def _snap(size: int) -> int:
    return min(ALLOWED_SIZES, key=lambda s: (abs(s - size), -s))


def _font(node: Node, ctx: _Ctx, size: int):
    family = node.attrs.get("font", "sans") or "sans"
    if family not in FONTS:
        ctx.diag("warn", node.path, f"font {family!r} is not available; use {' or '.join(FONTS)}")
        family = "sans"
    bold = (node.attrs.get("bold", "") or "").lower() in ("true", "1", "yes", "bold")
    return _load_font(size, mono=family == "mono", bold=bold)


@lru_cache(maxsize=4096)
def _ink(f, text: str) -> tuple[int, int]:
    """(left, right) of the ink when drawn 1-bit: the size it really takes."""
    if not text:
        return 0, 0
    try:
        box = f.getbbox(text, mode="1")
    except TypeError:
        box = f.getbbox(text)
    return int(min(0, box[0])), int(box[2])


def _width(f, text: str) -> int:
    left, right = _ink(f, text)
    return right - left


@lru_cache(maxsize=4096)
def _ink_v(f, text: str) -> tuple[int, int]:
    """(top, bottom) of the ink below the drawing origin, drawn 1-bit."""
    try:
        box = f.getbbox(text, mode="1")
    except TypeError:
        box = f.getbbox(text)
    return int(box[1]), int(box[3])


@lru_cache(maxsize=128)
def _line_h(f) -> int:
    try:
        ascent, descent = f.getmetrics()
        return int(ascent + descent)
    except AttributeError:
        return int(f.getbbox("Ag")[3]) + 2


def _wrap(f, text: str, width: int, max_lines: int) -> tuple[list[str], bool]:
    """Greedy word wrap; (lines, cut). A word wider than the line is broken."""
    words, lines, cur = text.split(), [], ""
    i = 0
    while i < len(words):
        word = words[i]
        cand = f"{cur} {word}".strip()
        if _width(f, cand) <= width:
            cur, i = cand, i + 1
            continue
        if not cur:                      # one word wider than the line: break it
            k = len(word)
            while k > 1 and _width(f, word[:k]) > width:
                k -= 1
            cur, words[i] = word[:k], word[k:]
        lines.append(cur)
        cur = ""
        if len(lines) == max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
        i = len(words)
    cut = i < len(words) or (len(lines) == max_lines and " ".join(lines) != " ".join(text.split()))
    return lines, cut


def _ellipsis(f, line: str, width: int) -> str:
    while line and _width(f, line + "…") > width:
        line = line[:-1].rstrip()
    return line + "…" if line else ("…" if _width(f, "…") <= width else "")


def _layout_text(node: Node, ctx: _Ctx, width: int, height: int | None, report: bool):
    """Choose size and lines for this width; returns (font, lines, cut, needed_px)."""
    asked = ctx.integer(node, "size", 14, 6, 200)
    size = _snap(asked)
    if report and size != asked:
        ctx.diag("info", node.path, f"size {asked} is not one of the sharp sizes; used {size}. "
                 f"Sharp sizes: {', '.join(map(str, ALLOWED_SIZES))}")
    fit = node.attrs.get("fit", "ellipsis") or "ellipsis"
    if fit not in ("ellipsis", "shrink", "wrap"):
        if report:
            ctx.diag("warn", node.path, f"fit=\"{fit}\": use ellipsis, shrink or wrap")
        fit = "ellipsis"
    default_lines = 99 if fit == "wrap" else 1
    max_lines = ctx.integer(node, "lines", default_lines, 1, 99)
    width = max(1, width)

    candidates = [size]
    if fit == "shrink":
        candidates += [s for s in reversed(ALLOWED_SIZES) if MIN_SHRINK <= s < size]
    chosen = None
    for s in candidates:
        f = _font(node, ctx, s)
        lh = _line_h(f)
        room = max_lines if height is None else max(1, min(max_lines, height // max(1, lh)))
        lines, cut = _wrap(f, node.text, width, room)
        chosen = (f, s, lines, cut)
        if not cut:
            break
    f, s, lines, cut = chosen
    if report and s != size and not cut:
        ctx.diag("info", node.path, f"shrink: size {size} did not fit, used {s}")
    needed = _width(f, node.text)
    if cut and lines:
        lines[-1] = _ellipsis(f, lines[-1], width)
    node.size = s
    return f, lines, cut, needed


# ── measure ────────────────────────────────────────────────────────────────
def _pad(ctx, node):
    t, r, b, left = ctx.padding(node)
    bw, _ = ctx.border(node)
    return t + bw, r + bw, b + bw, left + bw


def _measure(node: Node, ctx: _Ctx, max_w: int) -> tuple[int, int]:
    """Natural (w, h) of a node that may be at most max_w wide."""
    cache_key = (id(node), max_w, node.axis)
    cached = ctx._measure_cache.get(cache_key)
    if cached is not None:
        return cached
    kind_w, val_w = ctx.size_spec(node, "w")
    kind_h, val_h = ctx.size_spec(node, "h")
    if kind_w == "px":
        max_w = min(max_w, val_w)
    elif kind_w == "pct":
        max_w = int(max_w * val_w)
    t, r, b, left = _pad(ctx, node)
    inner = max(0, max_w - left - r)
    tag = node.tag

    if tag == "text":
        f, lines, _, _ = _layout_text(node, ctx, inner, None, report=False)
        w = max((_width(f, ln) for ln in lines), default=0)
        w, h = w, len(lines) * _line_h(f)
    elif tag == "icon":
        s = _icon_size(node, ctx)
        w, h = s, s
    elif tag == "image":
        spr = ctx.sprite(node)
        k = ctx.integer(node, "scale", 1, 1, 8)
        w, h = (spr.width * k, spr.height * k) if spr is not None else (0, 0)
        if w and _image_fit(node, ctx) and (kind_w != "auto" or w > inner):
            w, h = inner, round(h * inner / w)           # as wide as its box, in proportion
    elif tag == "qr":
        code = qr.matrix(node.attrs.get("value") or "")
        side = len(code or ()) + 2 * qr.QUIET
        w = h = side * max(1, (inner if kind_w != "auto" else min(inner, side * 2)) // side)
    elif tag == "chart":
        w, h = min(inner, 120), CHART_H
    elif tag == "gauge":
        w = inner if node.attrs.get("w") else min(inner, 80)
        h = widgets.gauge_height(node, ctx, w)
    elif tag == "bar":
        w, h = min(inner, 40), widgets.BAR_H.get((node.attrs.get("style") or "").strip(), 8)
        if (node.attrs.get("dir") or "").strip() == "up":
            w, h = max(h, 14), 60
    elif tag == "line":
        lw = ctx.integer(node, "width", 1, 1, 20)
        w, h = (lw, 0) if node.axis == "row" else (0, lw)
    elif tag == "spacer":
        w, h = 0, 0
    elif tag in ("col", "screen"):
        gap = ctx.integer(node, "gap", 0)
        sizes = []
        for c in node.children:
            c.axis = "col"
            sizes.append(_measure(c, ctx, inner))
        w = max((s[0] for s in sizes), default=0)
        h = sum(s[1] for s in sizes) + gap * max(0, len(sizes) - 1)
    elif tag == "row":
        gap = ctx.integer(node, "gap", 0)
        sizes = []
        for c in node.children:
            c.axis = "row"
            sizes.append(_measure(c, ctx, inner))
        w = sum(s[0] for s in sizes) + gap * max(0, len(sizes) - 1)
        h = max((s[1] for s in sizes), default=0)
    elif tag == "grid":
        cols, gap = ctx.integer(node, "cols", 2, 1, 64), ctx.integer(node, "gap", 0)
        cell_w = max(1, (inner - gap * (cols - 1)) // cols)
        cell_h = ctx.integer(node, "cell-h", 0) or max(
            (_measure(c, ctx, cell_w)[1] for c in node.children), default=0)
        rows = math.ceil(len(node.children) / cols)
        w, h = inner, rows * cell_h + gap * max(0, rows - 1)
    elif tag == "stack":
        sizes = [_measure(c, ctx, inner) for c in node.children]
        w = max((s[0] for s in sizes), default=0)
        h = max((s[1] for s in sizes), default=0)
    else:
        w, h = 0, 0

    w, h = w + left + r, h + t + b
    if kind_w == "px":
        w = val_w
    if kind_h == "px":
        h = val_h
    out = (min(w, max_w) if kind_w != "px" else w, h)
    ctx._measure_cache[cache_key] = out
    return out


def _icon_size(node: Node, ctx: _Ctx) -> int:
    grid = icons.base(node.attrs.get("name", ""))
    s = ctx.integer(node, "size", grid, 1, 480)
    if s % grid:
        snapped = max(grid, round(s / grid) * grid)
        ctx.diag("info", node.path, f"{node.attrs.get('name')} is drawn at multiples of {grid} px "
                 f"to stay sharp; size {s} became {snapped}")
        s = snapped
    return s


# ── arrange ────────────────────────────────────────────────────────────────
def _split(total: int, weights: list[float]) -> list[int]:
    """Share total px by weight in whole pixels; the remainder goes to the last share."""
    if not weights:
        return []
    whole = sum(weights)
    out = [int(total * w / whole) for w in weights]
    out[-1] += total - sum(out)
    return out


def _arrange(node: Node, ctx: _Ctx, x: int, y: int, w: int, h: int) -> None:
    node.x, node.y, node.w, node.h = int(x), int(y), max(0, int(w)), max(0, int(h))
    t, r, b, left = _pad(ctx, node)
    ix, iy = node.x + left, node.y + t
    iw, ih = max(0, node.w - left - r), max(0, node.h - t - b)
    tag = node.tag

    if tag == "text":
        f, lines, cut, needed = _layout_text(node, ctx, iw, ih, report=True)
        lh = _line_h(f)
        fit_lines = max(0, ih // lh) if lh else 0
        node.ink_y = None
        if fit_lines == 0 and lines:
            # A full line (ascent + descent) does not fit, but the glyphs themselves
            # may: digits and capitals have no descender. Place the one line by its
            # ink, centred, rather than dropping it (a 2 px border on a 15 px cell).
            top, bottom = _ink_v(f, lines[0])
            if bottom - top <= ih:
                node.ink_y = (ih - (bottom - top)) // 2 - top
                fit_lines = 1
        if len(lines) > fit_lines:
            if fit_lines == 0:
                ctx.diag("warn", node.path, f"text {node.text[:30]!r} has no room: the box is "
                         f"{ih} px high and one line needs {lh} px")
            lines = lines[:fit_lines]
            if lines:
                lines[-1] = _ellipsis(f, lines[-1], iw)
            cut = True
        node.shown = lines
        if cut and node.text:
            shown = " ".join(lines)
            ctx.diag("warn", node.path,
                     f"text {node.text[:40]!r} was cut to {shown[:40]!r} (needs {needed} px, the "
                     f"box is {iw} px wide{'' if len(lines) <= 1 else f' x {len(lines)} lines'}). "
                     "Use fit=\"shrink\", lines=\"2\", a smaller size or a wider box.")
        return

    if tag in ("col", "screen", "row"):
        _arrange_flex(node, ctx, ix, iy, iw, ih, tag == "row")
    elif tag == "grid":
        cols, gap = ctx.integer(node, "cols", 2, 1, 64), ctx.integer(node, "gap", 0)
        cell_w = (iw - gap * (cols - 1)) // cols
        if cell_w < 1:
            ctx.diag("warn", node.path, f"{cols} columns with gap {gap} do not fit in {iw} px")
            cell_w = 1
        cell_h = ctx.integer(node, "cell-h", 0) or max(
            (_measure(c, ctx, cell_w)[1] for c in node.children), default=0)
        rows = math.ceil(len(node.children) / cols) if node.children else 0
        needed = rows * cell_h + gap * max(0, rows - 1)
        if needed > ih:
            ctx.diag("warn", node.path, f"{rows} rows need {needed} px, the grid has {ih} px; "
                     "the last rows are cut. Lower cell-h or the gap, or give the grid more room.")
        for i, c in enumerate(node.children):
            c.axis = "col"
            row, col = divmod(i, cols)
            _arrange(c, ctx, ix + col * (cell_w + gap), iy + row * (cell_h + gap), cell_w, cell_h)
    elif tag == "stack":
        align = node.attrs.get("align", "stretch") or "stretch"
        for c in node.children:
            if align == "stretch":
                _arrange(c, ctx, ix, iy, iw, ih)
                continue
            cw, ch = _measure(c, ctx, iw)
            cw, ch = min(cw, iw), min(ch, ih)
            ax = ix if "left" in align else ix + iw - cw if "right" in align else ix + (iw - cw) // 2
            ay = iy if "top" in align else iy + ih - ch if "bottom" in align else iy + (ih - ch) // 2
            _arrange(c, ctx, ax, ay, cw, ch)


def _arrange_flex(node: Node, ctx: _Ctx, ix, iy, iw, ih, is_row: bool) -> None:
    kids = node.children
    if not kids:
        return
    gap = ctx.integer(node, "gap", 0)
    main_total, cross_total = (iw, ih) if is_row else (ih, iw)
    align = node.attrs.get("align", "center" if is_row else "stretch") or "stretch"
    justify = node.attrs.get("justify", "start") or "start"
    if align not in ("start", "center", "end", "stretch"):
        ctx.diag("warn", node.path, f"align=\"{align}\": use start, center, end or stretch")
        align = "stretch"
    if justify not in ("start", "center", "end", "between"):
        ctx.diag("warn", node.path, f"justify=\"{justify}\": use start, center, end or between")
        justify = "start"

    main_attr, cross_attr = ("w", "h") if is_row else ("h", "w")
    cross: list[int] = []
    main: list[int | None] = []
    weights: dict[int, float] = {}
    autos: list[int] = []
    for i, c in enumerate(kids):
        c.axis = "row" if is_row else "col"
        kind, val = ctx.size_spec(c, cross_attr)
        if kind == "px":
            cs = val
        elif kind == "pct":
            cs = int(cross_total * val)
        elif kind == "fill" or (kind == "auto" and align == "stretch" and c.tag != "icon"):
            cs = cross_total
        else:
            nat = _measure(c, ctx, iw if not is_row else iw)
            cs = nat[1] if is_row else nat[0]
        cs = min(cs, cross_total) if kind != "px" else cs
        cross.append(cs)

        kind, val = ctx.size_spec(c, main_attr)
        if kind == "px":
            main.append(val)
        elif kind == "pct":
            main.append(int(main_total * val))
        elif kind == "fill":
            main.append(None)
            weights[i] = val
        else:
            if is_row:
                main.append(_measure(c, ctx, iw)[0])
            else:
                main.append(_measure(c, ctx, cs)[1])
            autos.append(i)

    fixed = sum(m for m in main if m is not None) + gap * (len(kids) - 1)
    rest = main_total - fixed
    if rest < 0 and is_row and autos:
        # too wide: auto children give up width in proportion (their text is then cut)
        over = -rest
        shrinkable = sum(main[i] for i in autos) or 1
        for i in autos:
            take = min(main[i], math.ceil(over * main[i] / shrinkable))
            main[i] -= take
        fixed = sum(m for m in main if m is not None) + gap * (len(kids) - 1)
        rest = main_total - fixed
    if rest < 0:
        ctx.diag("warn", node.path,
                 f"the content needs {fixed} px {'across' if is_row else 'down'} but the "
                 f"{node.tag} has {main_total} px; what does not fit is cut. Use smaller "
                 "sizes, fewer elements, or h=\"fill\" on the flexible ones.")
    if weights:
        shares = _split(max(0, rest), list(weights.values()))
        for i, s in zip(weights, shares):
            main[i] = s
        rest = 0

    lead, extra_gap = 0, 0
    if rest > 0:
        if justify == "center":
            lead = rest // 2
        elif justify == "end":
            lead = rest
        elif justify == "between" and len(kids) > 1:
            extra_gap = rest // (len(kids) - 1)
            lead = 0
    pos = lead
    for i, c in enumerate(kids):
        m, cs = max(0, main[i]), cross[i]
        if align == "center":
            off = (cross_total - cs) // 2
        elif align == "end":
            off = cross_total - cs
        else:
            off = 0
        if justify == "between" and i == len(kids) - 1 and len(kids) > 1 and rest > 0:
            pos = main_total - m          # the last one sits exactly on the end
        if is_row:
            _arrange(c, ctx, ix + pos, iy + off, m, cs)
        else:
            _arrange(c, ctx, ix + off, iy + pos, cs, m)
        pos += m + gap + extra_gap


# ── draw ───────────────────────────────────────────────────────────────────
# Prebuilt 1-bit pattern masks, periodic in 12x12 (LCM of 2, 3, 4), sized to cover
# any panel up to 800x480 with a single crop + paste.
_PAT_PERIOD = 12
_PAT_TILE_W = 816   # >= 800 + 12, multiple of 12 and 8
_PAT_TILE_H = 492   # >= 480 + 12, multiple of 12
_PAT_MASKS: dict[str, Image.Image] = {}


def _pattern_mask(kind: str, x0: int, y0: int, w: int, h: int) -> Image.Image:
    base = _PAT_MASKS.get(kind)
    if base is None:
        # Build 12 rows of _PAT_TILE_W pixels packed MSB-first into 1-bit image
        row_bytes = _PAT_TILE_W // 8
        period_rows = []
        for y in range(_PAT_PERIOD):
            row = bytearray(row_bytes)
            for x in range(_PAT_TILE_W):
                if ((kind == "checker" and (x + y) % 2 == 0)
                        or (kind == "dots" and x % 3 == 0 and y % 3 == 0)
                        or (kind == "hatch" and (x + y) % 4 == 0)):
                    row[x >> 3] |= 0x80 >> (x & 7)
            period_rows.append(bytes(row))
        raw = b"".join(period_rows[y % _PAT_PERIOD] for y in range(_PAT_TILE_H))
        base = Image.frombytes("1", (_PAT_TILE_W, _PAT_TILE_H), raw)
        _PAT_MASKS[kind] = base
    ox, oy = x0 % _PAT_PERIOD, y0 % _PAT_PERIOD
    if ox + w <= _PAT_TILE_W and oy + h <= _PAT_TILE_H:
        return base.crop((ox, oy, ox + w, oy + h))
    # Fallback for unusually large virtual canvases (>800x480)
    out = Image.new("1", (w, h), 0)
    ty = 0
    while ty < h:
        sh = min(h - ty, _PAT_TILE_H - ((y0 + ty) % _PAT_PERIOD))
        sy = (y0 + ty) % _PAT_PERIOD
        tx = 0
        while tx < w:
            sw = min(w - tx, _PAT_TILE_W - ((x0 + tx) % _PAT_PERIOD))
            sx = (x0 + tx) % _PAT_PERIOD
            out.paste(base.crop((sx, sy, sx + sw, sy + sh)), (tx, ty))
            tx += sw
        ty += sh
    return out


def _fill(img: Image.Image, ox: int, oy: int, rect, spec) -> None:
    x0, y0, x1, y1 = rect
    if spec is None or x1 <= x0 or y1 <= y0:
        return
    if spec[0] == "solid":
        draw = ImageDraw.Draw(img)
        draw.rectangle([x0 - ox, y0 - oy, x1 - ox - 1, y1 - oy - 1], fill=spec[1])
        return
    _, kind, ink = spec
    # Clamp to img bounds so we never build a mask larger than the visible region
    vx0, vy0 = max(x0, ox), max(y0, oy)
    vx1, vy1 = min(x1, ox + img.width), min(y1, oy + img.height)
    if vx1 <= vx0 or vy1 <= vy0:
        return
    mask = _pattern_mask(kind, vx0, vy0, vx1 - vx0, vy1 - vy0)
    img.paste(ink, (vx0 - ox, vy0 - oy, vx1 - ox, vy1 - oy), mask)


def _clip(img: Image.Image, ox: int, oy: int, rect):
    """The part of img under rect (absolute coords), clamped to img: (sub, sx, sy) or None."""
    x0, y0, x1, y1 = rect
    lx0, ly0 = max(0, x0 - ox), max(0, y0 - oy)
    lx1, ly1 = min(img.width, x1 - ox), min(img.height, y1 - oy)
    if lx1 <= lx0 or ly1 <= ly0:
        return None
    return img.crop((lx0, ly0, lx1, ly1)), ox + lx0, oy + ly0


def _draw(node: Node, ctx: _Ctx, img: Image.Image, ox: int, oy: int) -> None:
    tag = node.tag
    if tag == "spacer":
        return
    x0, y0, x1, y1 = node.x, node.y, node.x + node.w, node.y + node.h
    if x1 <= ox or y1 <= oy or x0 >= ox + img.width or y0 >= oy + img.height or x1 <= x0 or y1 <= y0:
        return

    in_bounds = (x0 >= ox and y0 >= oy and x1 <= ox + img.width and y1 <= oy + img.height)
    rect = (x0, y0, x1, y1)
    # Containers only draw their own bg/border strictly inside rect, so when rect fits
    # inside img we can paint directly on img and avoid crop+paste copies.
    # Not with a border thicker than the box: PIL would draw that outside it.
    bw, bcol = ctx.border(node)
    direct = in_bounds and tag in CONTAINERS and 2 * bw <= min(node.w, node.h)
    if direct:
        sub, sx, sy = img, ox, oy
    else:
        piece = _clip(img, ox, oy, rect)
        if piece is None:
            return
        sub, sx, sy = piece

    radius = ctx.integer(node, "radius", 0, 0, 100)
    spec = ctx.fill_spec(node) if tag != "screen" else None
    if (spec and radius and spec[0] == "solid") or (bw and node.w > 0 and node.h > 0):
        draw = ImageDraw.Draw(sub)
        draw.fontmode = "1"
    else:
        draw = None
    if spec and radius and spec[0] == "solid":
        draw.rounded_rectangle([x0 - sx, y0 - sy, x1 - sx - 1, y1 - sy - 1], radius=radius, fill=spec[1])
    elif spec:
        _fill(sub, sx, sy, rect, spec)
    if bw and node.w > 0 and node.h > 0:
        box = [x0 - sx, y0 - sy, x1 - sx - 1, y1 - sy - 1]
        if radius:
            draw.rounded_rectangle(box, radius=radius, outline=bcol, width=bw)
        else:
            draw.rectangle(box, outline=bcol, width=bw)

    t, r, b, left = _pad(ctx, node)
    inner = (x0 + left, y0 + t, x1 - r, y1 - b)
    if tag == "text":
        _draw_text(node, ctx, sub, sx, sy, inner)
    elif tag == "icon":
        _draw_icon(node, ctx, sub, sx, sy, inner)
    elif tag == "image":
        _draw_image(node, ctx, sub, sx, sy, inner)
    elif tag == "qr":
        _draw_qr(node, ctx, sub, sx, sy, inner)
    elif tag == "chart":
        _draw_chart(node, ctx, sub, sx, sy, inner)
    elif tag == "gauge":
        widgets.gauge(node, ctx, sub, sx, sy, inner)
    elif tag == "bar":
        widgets.bar(node, ctx, sub, sx, sy, inner)
    elif tag == "line":
        _draw_line(node, ctx, sub, sx, sy, inner)
    elif node.children:
        ix0, iy0, ix1, iy1 = inner
        if ix1 > ix0 and iy1 > iy0:
            kids_fit = all(
                c.x >= ix0 and c.y >= iy0 and c.x + c.w <= ix1 and c.y + c.h <= iy1
                for c in node.children
            )
            if kids_fit and ix0 >= sx and iy0 >= sy and ix1 <= sx + sub.width and iy1 <= sy + sub.height:
                for c in node.children:
                    _draw(c, ctx, sub, sx, sy)
            else:
                part = _clip(sub, sx, sy, inner)
                if part is not None:
                    psub, px, py = part
                    for c in node.children:
                        _draw(c, ctx, psub, px, py)
                    sub.paste(psub, (px - sx, py - sy))
    if not direct:
        img.paste(sub, (sx - ox, sy - oy))


def _draw_text(node, ctx, img, ox, oy, inner) -> None:
    if not node.shown:
        return
    f = _font(node, ctx, node.size)
    colour = ctx.colour(node, "color", tuple(ctx.preset.colors.get("black", (0, 0, 0))))
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"
    align = node.attrs.get("align", "left") or "left"
    x0, y0, x1, _ = inner
    lh = _line_h(f)
    for i, line in enumerate(node.shown):
        left, right = _ink(f, line)
        width = right - left
        if align == "center":
            x = x0 + (x1 - x0 - width) // 2
        elif align == "right":
            x = x1 - width
        else:
            x = x0
        y = y0 + node.ink_y if node.ink_y is not None else y0 + i * lh
        draw.text((x - left - ox, y - oy), line, font=f, fill=colour)


@lru_cache(maxsize=256)
def _icon_masks(name: str, size: int) -> tuple[tuple[str, Image.Image], ...]:
    """Cached 1-bit masks per ink character for an icon at `size`."""
    rows = icons.ICONS[name]
    base_sz = len(rows)
    k = max(1, size // base_sz)
    out_sz = base_sz * k
    present = {ch for row in rows for ch in row if ch != "."}
    out = []
    for ch in ("#", "r", "w"):
        if ch not in present:
            continue
        m = Image.new("1", (base_sz, base_sz), 0)
        px = m.load()
        for y, row in enumerate(rows):
            for x, c in enumerate(row):
                if c == ch:
                    px[x, y] = 1
        if k > 1:
            m = m.resize((out_sz, out_sz), Image.NEAREST)
        out.append((ch, m))
    return tuple(out)


def _draw_icon(node, ctx, img, ox, oy, inner) -> None:
    name = node.attrs.get("name", "")
    if name not in icons.ICONS:
        ctx.diag("warn", node.path, f"no icon {name!r}; icons: {', '.join(icons.names())}")
        return
    s = _icon_size(node, ctx)
    black = tuple(ctx.preset.colors.get("black", (0, 0, 0)))
    chosen = ctx.colour(node, "color", None)
    inks = {"#": chosen or black,
            "r": chosen or tuple(ctx.preset.colors.get("red", black)),
            "w": tuple(ctx.preset.colors.get("white", (255, 255, 255)))}
    x0, y0, x1, y1 = inner
    x0 += max(0, (x1 - x0 - s) // 2) - ox
    y0 += max(0, (y1 - y0 - s) // 2) - oy
    for ink, mask in _icon_masks(name, s):
        img.paste(inks[ink], (x0, y0, x0 + mask.width, y0 + mask.height), mask)


def _image_fit(node, ctx) -> str:
    fit = (node.attrs.get("fit") or "").strip().lower()
    if fit in ("", "contain", "cover"):
        return fit
    ctx.diag("error", node.path, f"fit=\"{fit}\" on an <image>: use contain (all of it) or cover (fill the box)")
    return ""


def _draw_image(node, ctx, img, ox, oy, inner) -> None:
    spr = ctx.sprite(node)
    if spr is None:
        return
    k = ctx.integer(node, "scale", 1, 1, 8)
    fit = _image_fit(node, ctx)
    if fit:
        size = (inner[2] - inner[0], inner[3] - inner[1])
        if min(size) < 1:
            return
        spr = sprites.fitted(ctx.assets, node.attrs["src"].strip(), dict(ctx.preset.colors), size, fit,
                             (node.attrs.get("dither") or "").lower() in ("true", "1", "yes"))
    elif k > 1:
        spr = spr.resize((spr.width * k, spr.height * k), Image.NEAREST)
    colour = ctx.colour(node, "color", None)
    if colour is not None:              # every pixel that is not white takes this colour
        white = tuple(ctx.preset.colors.get("white", (255, 255, 255)))
        spr = spr.copy()                # never recolour the cached one
        px = spr.load()
        for y in range(spr.height):
            for x in range(spr.width):
                r, g, b, a = px[x, y]
                if a and (r, g, b) != white:
                    px[x, y] = (*colour, 255)
    x0, y0, x1, y1 = inner
    if spr.width > x1 - x0 or spr.height > y1 - y0:
        ctx.diag("warn", node.path, f"the picture is {spr.width}x{spr.height} but has only "
                 f"{x1 - x0}x{y1 - y0}: it is cut. Use a smaller scale or give it more room")
    x0 += max(0, (x1 - x0 - spr.width) // 2)
    y0 += max(0, (y1 - y0 - spr.height) // 2)
    img.paste(spr.convert("RGB"), (x0 - ox, y0 - oy), spr.split()[3])


def _draw_qr(node, ctx, img, ox, oy, inner) -> None:
    """A QR code as large as whole pixels allow, on its own white square."""
    value = (node.attrs.get("value") or "").strip()
    if not value:
        return                                           # nothing to say yet: leave the place empty
    code = qr.matrix(value)
    if code is None:
        ctx.diag("error", node.path, "the text is too long for a QR code: at most 271 characters")
        return
    x0, y0, x1, y1 = inner
    side = len(code) + 2 * qr.QUIET
    k = min(x1 - x0, y1 - y0) // side
    if k < 1:
        ctx.diag("error", node.path, f"the QR code needs at least {side * 2}x{side * 2} px and has {x1 - x0}x{y1 - y0}")
        return
    if k < 2:
        ctx.diag("warn", node.path, f"the QR code is too small for most phones: give it {side * 2}x{side * 2} px, "
                 "or a shorter text")
    x0 += (x1 - x0 - side * k) // 2 - ox
    y0 += (y1 - y0 - side * k) // 2 - oy
    draw = ImageDraw.Draw(img)
    draw.rectangle((x0, y0, x0 + side * k - 1, y0 + side * k - 1), fill=tuple(ctx.preset.colors.get("white", (255,) * 3)))
    colour = ctx.colour(node, "color", tuple(ctx.preset.colors.get("black", (0, 0, 0))))
    if colour is None:                          # color="none": white on white
        return
    n = len(code)
    qr_mask = Image.new("1", (n, n), 0)
    qpx = qr_mask.load()
    for y, row in enumerate(code):
        for x, dark in enumerate(row):
            if dark:
                qpx[x, y] = 1
    if k > 1:
        qr_mask = qr_mask.resize((n * k, n * k), Image.NEAREST)
    qx, qy = x0 + qr.QUIET * k, y0 + qr.QUIET * k
    img.paste(colour, (qx, qy, qx + n * k, qy + n * k), qr_mask)


CHART_H = 60
CHART_TYPES = ("line", "bar", "area", "dots")


def _num_text(v: float) -> str:
    return str(int(round(v))) if abs(v - round(v)) < 1e-9 or abs(v) >= 100 else f"{v:.1f}"


def _draw_chart(node, ctx, img, ox, oy, inner) -> None:
    """A line, bar, area or dot chart of `values`, scaled to its box. The model names the
    data; the engine does every coordinate, the axis and the labels."""
    kind = (node.attrs.get("type") or "line").strip().lower()
    if kind not in CHART_TYPES:
        ctx.diag("error", node.path, f"type=\"{kind}\": use one of {', '.join(CHART_TYPES)}")
        return
    raw, labels = node.series
    values: list = []
    bad = 0
    for v in raw:
        if v is None or v == "":
            values.append(None)               # a gap: the line breaks there
            continue
        try:
            values.append(float(v))
        except (TypeError, ValueError):
            values.append(None)
            bad += 1
    if bad:
        ctx.diag("warn", node.path, f"{bad} of the values are not numbers; they are left out")
    nums = [v for v in values if v is not None]
    if not nums:
        if node.attrs.get("values"):
            ctx.diag("warn", node.path, "no values to draw")
        else:
            ctx.diag("error", node.path, "a <chart> needs values=, e.g. values=\"data.temps\"")
        return
    black = tuple(ctx.preset.colors.get("black", (0, 0, 0)))
    red = tuple(ctx.preset.colors.get("red", black))
    ink = ctx.colour(node, "ink", black) or black
    colour = ctx.colour(node, "color", ink) or ink
    style = (node.attrs.get("style") or "").strip().lower()
    allowed = ("round", "lollipop") if kind == "bar" else ("smooth", "steps") if kind != "dots" else ()
    if style and style != "plain" and style not in allowed:
        ctx.diag("error", node.path, f"style=\"{style}\" on a {kind} chart: use {', '.join(('plain', *allowed))}")
        return
    points = (node.attrs.get("points") or "none").strip().lower()
    if points not in ("none", "all", "last", "value"):
        ctx.diag("error", node.path, f"points=\"{points}\": use none, all, last or value (the last one with its number)")
        return
    under, track = ctx.fill_spec(node, "fill"), ctx.fill_spec(node, "track")
    fine = style in allowed or kind != "bar" and bool(under or points != "none")
    axis = (node.attrs.get("axis") or "line").strip().lower()
    if axis not in ("none", "line", "full"):
        ctx.diag("warn", node.path, f"axis=\"{axis}\": use none, line or full")
        axis = "line"
    lw = ctx.integer(node, "width", 1, 1, 4)
    size = min(ALLOWED_SIZES, key=lambda s: abs(s - ctx.integer(node, "size", 10, 8, 24)))
    f = _load_font(size)
    lo = ctx.number(node, "min", min(nums) if kind == "line" or kind == "dots" else min(0.0, min(nums)))
    hi = ctx.number(node, "max", max(nums) if kind != "bar" else max(0.0, max(nums)))
    goal = ctx.number(node, "goal", lo) if node.attrs.get("goal") else None
    if goal is not None:                                 # the goal is always in view
        lo = lo if node.attrs.get("min") else min(lo, goal)
        hi = hi if node.attrs.get("max") else max(hi, goal)
    if hi <= lo:
        hi = lo + 1.0
    n = len(values)
    mark = ctx.integer(node, "mark", 0, 0, 10000)        # 1-based: this point in red

    x0, y0, x1, y1 = inner
    draw = ImageDraw.Draw(img)
    text_h = _line_h(f)
    left = 0
    if axis == "full":
        top_t, low_t = _num_text(hi), _num_text(lo)
        left = max(_width(f, top_t), _width(f, low_t)) + 3
    bottom = text_h + 3 if labels else 0
    pad = 0 if kind == "bar" else 2          # room for the dots and the red mark at the edges
    if fine and kind != "bar":
        pad = max(2, lw + (2 if points != "none" else 0))
    last = max(i for i, v in enumerate(values) if v is not None)
    tip, tip_font = "", None
    if points == "value":
        tip, tip_font = _num_text(values[last]), _load_font(size, bold=True)
    lift = round(widgets.ball_width((x1 - x0 - left) / n) / 2) if style == "lollipop" else 0
    px0, px1 = x0 + left + pad, x1 - 1 - pad - (_width(tip_font, tip) + 3 if tip and kind != "bar" else 0)
    py0 = y0 + (text_h // 2 if axis == "full" else pad)
    if tip:
        up, down = _ink_v(tip_font, tip)
        py0 = max(py0, y0 + (down - up + 3 + lift if kind == "bar" else (down - up) // 2 + 1))
    py1 = y1 - 1 - bottom
    if px1 - px0 < 4 or py1 - py0 < 4:
        ctx.diag("warn", node.path, f"the chart has only {x1 - x0}x{y1 - y0} px; give it more room")
        return

    def ypos(v: float) -> int:
        v = max(lo, min(hi, v))
        return py1 - round((v - lo) / (hi - lo) * (py1 - py0))

    if kind == "bar":
        slot = (px1 - px0 + 1) / n
        if slot < 1:
            ctx.diag("warn", node.path, f"{n} bars in {px1 - px0 + 1} px: fewer values, or a wider box")
            return
        gap = 1 if slot >= 3 else 0
        centres = [px0 + i * slot + slot / 2 for i in range(n)]
    else:
        centres = ([px0 + i * (px1 - px0) / (n - 1) for i in range(n)] if n > 1
                   else [(px0 + px1) / 2])
    base_v = 0.0 if lo < 0 < hi else lo
    base_y = ypos(base_v)

    def at(x, y):
        return round(x) - ox, y - oy

    lines = ctx.integer(node, "grid", 0, 0, 20)
    for i in range(lines):                               # dotted, from the top down to the base
        y = py0 + round(i * (py1 - py0) / lines)
        draw.point([(x - ox, y - oy) for x in range(px0, px1 + 1) if x % 3 == 0], fill=ink)
    if fine:
        ys = [None if v is None else ypos(v) for v in values]
        look = widgets.ChartLook(style, colour, red, ink, track, under, lw, points,
                                 [v is not None and (_is_alarm(node, ctx, v) or mark == i + 1)
                                  for i, v in enumerate(values)], last)
        pen = widgets.Pen(img, ox, oy, (x0, y0, x1, py1 + 1 + (0 if kind == "bar" else pad)))
        if kind == "bar":
            widgets.chart_bars(pen, look, px0, slot, ys, base_y, py0)
        else:
            widgets.chart_line(pen, look, kind, centres, ys, base_y)
    elif kind == "bar":
        bw = max(1, int(slot) - gap)
        for i, v in enumerate(values):
            if v is None:
                continue
            xa = round(px0 + i * slot)
            top, bot = sorted((ypos(v), base_y))
            if top == bot:
                bot += 1
            fill = red if mark == i + 1 or _is_alarm(node, ctx, v) else colour
            draw.rectangle([xa - ox, top - oy, xa + bw - 1 - ox, bot - oy], fill=fill)
    else:
        runs, run = [], []
        for x, v in zip(centres, values):
            if v is None:
                if run:
                    runs.append(run)
                run = []
            else:
                run.append((x, ypos(v)))
        if run:
            runs.append(run)
        for run in runs:
            pts = [at(x, y) for x, y in run]
            if kind == "area" and len(pts) > 1:
                draw.polygon(pts + [at(run[-1][0], base_y), at(run[0][0], base_y)], fill=colour)
            if kind in ("line", "area") and len(pts) > 1:
                draw.line(pts, fill=colour, width=lw, joint="curve" if lw > 1 else None)
            if kind == "dots" or len(pts) == 1:
                for x, y in pts:
                    draw.rectangle([x - 1, y - 1, x + 1, y + 1], fill=colour)
        for i, v in enumerate(values):                   # alarms, only when red-from/red-below is given
            if v is not None and _is_alarm(node, ctx, v):
                x, y = at(centres[i], ypos(v))
                draw.rectangle([x - 1, y - 1, x + 1, y + 1], fill=red)
        if 0 < mark <= n and values[mark - 1] is not None:
            x, y = at(centres[mark - 1], ypos(values[mark - 1]))
            draw.rectangle([x - 2, y - 2, x + 2, y + 2], fill=red)

    if goal is not None:
        y = ypos(goal) - oy
        for x in range(px0, px1 + 1, 6):
            draw.line([(x - ox, y), (min(x + 3, px1) - ox, y)], fill=ink)
    if tip:                                              # the last value, beside its point or over its bar
        (tl, tr), (tt, tb) = _ink(tip_font, tip), _ink_v(tip_font, tip)
        x, y = centres[last], ypos(values[last])
        if kind == "bar":
            tx, ty = min(x1 - (tr - tl), max(x0, round(x - (tr - tl) / 2))), max(y0, min(y, base_y) - 2 - lift - (tb - tt))
        else:
            tx, ty = round(x) + pad + 2, max(y0, min(py1 - (tb - tt), y - (tb - tt) // 2))
        draw.fontmode = "1"
        draw.text((tx - tl - ox, ty - tt - oy), tip, font=tip_font,
                  fill=red if _is_alarm(node, ctx, values[last]) else ink)
    if axis != "none":
        draw.line([(px0 - ox, base_y - oy), (px1 - ox, base_y - oy)], fill=ink)
    if axis == "full":
        draw.line([(px0 - 1 - ox, py0 - oy), (px0 - 1 - ox, py1 - oy)], fill=ink)
        for t, y in ((_num_text(hi), py0), (_num_text(lo), py1)):
            tl, tr = _ink(f, t)
            tt, tb = _ink_v(f, t)
            ty = max(y0, min(y1 - (tb - tt), y - (tb - tt) // 2)) - tt
            draw.text((px0 - 3 - (tr - tl) - tl - ox, ty - oy), t, font=f, fill=ink)
    if labels:
        right_edge = -10_000
        ly = y1 - text_h
        skipped = 0
        for i, label in enumerate(labels[:n]):
            t = as_text(label)
            if not t:
                continue
            tl, tr = _ink(f, t)
            tx = round(centres[i] - (tr - tl) / 2)
            tx = max(x0, min(x1 - (tr - tl), tx))
            if tx <= right_edge + 2:
                skipped += 1
                continue
            draw.text((tx - tl - ox, ly - oy), t, font=f, fill=ink)
            right_edge = tx + (tr - tl)
        if skipped:
            ctx.diag("info", node.path, f"{skipped} labels did not fit and were left out; "
                     "shorter labels, or fewer of them")


def _is_alarm(node, ctx, value: float) -> bool:
    """At or over red-from=, or under red-below=."""
    return value >= ctx.number(node, "red-from", math.inf) or value < ctx.number(node, "red-below", -math.inf)


def _alarm_colour(node, ctx, value: float, default):
    """color=, or red when the value is an alarm."""
    if node.attrs.get("value") not in (None, "") and _is_alarm(node, ctx, value):
        return tuple(ctx.preset.colors.get("red", default))
    return ctx.colour(node, "color", default) or default


def _gauge_scale(node, ctx):
    """(font, height) of the two numbers under a half gauge."""
    size = min(ALLOWED_SIZES, key=lambda s: abs(s - ctx.integer(node, "size", 10, 8, 32)))
    f = _load_font(size)
    return f, _line_h(f) + 1


def _draw_line(node, ctx, img, ox, oy, inner) -> None:
    colour = ctx.colour(node, "color", tuple(ctx.preset.colors.get("black", (0, 0, 0))))
    lw = ctx.integer(node, "width", 1, 1, 20)
    dash = ctx.integer(node, "dash", 0, 0, 50)
    if colour is None:
        colour = (255, 255, 255)
    x0, y0, x1, y1 = inner
    draw = ImageDraw.Draw(img)
    if node.axis == "row":                      # vertical rule between items of a row
        if y1 <= y0:
            return
        x = x0 + max(0, (x1 - x0 - lw) // 2)
        if not dash:
            draw.rectangle([x - ox, y0 - oy, x + lw - 1 - ox, y1 - 1 - oy], fill=colour)
            return
        step = dash * 2
        for y in range(y0, y1, step):
            ye = min(y + dash, y1) - 1
            draw.rectangle([x - ox, y - oy, x + lw - 1 - ox, ye - oy], fill=colour)
    else:
        if x1 <= x0:
            return
        y = y0 + max(0, (y1 - y0 - lw) // 2)
        if not dash:
            draw.rectangle([x0 - ox, y - oy, x1 - 1 - ox, y + lw - 1 - oy], fill=colour)
            return
        step = dash * 2
        for x in range(x0, x1, step):
            xe = min(x + dash, x1) - 1
            draw.rectangle([x - ox, y - oy, xe - ox, y + lw - 1 - oy], fill=colour)


# ── reporting ──────────────────────────────────────────────────────────────
def _collect(node: Node, out: list, lines: list, depth: int = 0) -> None:
    entry = {"path": node.path, "tag": node.tag, "x": node.x, "y": node.y,
             "w": node.w, "h": node.h}
    desc = f"{'  ' * depth}{node.tag} {node.w}x{node.h} @{node.x},{node.y}"
    if node.tag == "text":
        shown = " / ".join(node.shown)
        entry.update(text=shown, size=node.size, lines=len(node.shown))
        bold = " bold" if (node.attrs.get("bold") or "").lower() in ("true", "1", "yes") else ""
        desc += f" '{shown}' ({node.attrs.get('font', 'sans')} {node.size}{bold})"
    elif node.tag == "icon":
        desc += f" {node.attrs.get('name')}"
    elif node.tag == "image":
        desc += f" {node.attrs.get('src')}"
    elif node.tag in ("gauge", "bar"):
        desc += f" {node.attrs.get('value') or 'empty'}"
    elif node.tag == "chart":
        desc += f" {node.attrs.get('type') or 'line'}, {len(node.series[0])} values"
    if node.attrs.get("bg"):
        desc += f" bg={node.attrs['bg']}"
    out.append(entry)
    lines.append(desc)
    for c in node.children:
        _collect(c, out, lines, depth + 1)


# ── entry point ────────────────────────────────────────────────────────────
def render(source: str, data: dict | None = None, *, tag: dict | None = None,
           display: str | None = None, now: datetime | None = None,
           shared: dict | None = None, orientation: str | None = None,
           assets: "sprites.Assets | None" = None) -> LayoutResult:
    """Render a <screen> document. Never raises on bad input: see .diagnostics.
    `orientation` (portrait/landscape), when given, wins over <screen orientation=>.
    `assets` is where <image src> files are found (the app's folder)."""
    scope = {"data": data if data is not None else {}, "tag": dict(tag or {}),
             "shared": shared or {}, "now": now or datetime.now()}
    preset = displays.preset(display)
    ctx = _Ctx(preset, scope, assets)
    root = _parse(source or "", ctx)

    if root is not None and display is None and root.attrib.get("display"):
        wanted = root.attrib["display"]
        if displays.preset(wanted).id != wanted:
            ctx.diag("warn", "screen", f"display {wanted!r} is unknown; using {preset.id}. "
                     f"Displays: {', '.join(p['id'] for p in displays.presets())}")
        preset = ctx.preset = displays.preset(wanted)
    scope["tag"]["colors"] = {c: c in preset.colors for c in ("black", "white", "red", "yellow")}

    width, height = preset.width, preset.height
    orientation = orientation or (root.attrib.get("orientation", "portrait")
                                  if root is not None else "portrait")
    if orientation not in ("portrait", "landscape"):
        ctx.diag("warn", "screen", f"orientation=\"{orientation}\": use portrait or landscape")
        orientation = "portrait"
    if orientation == "landscape":
        width, height = max(width, height), min(width, height)
    else:
        width, height = min(width, height), max(width, height)

    white = tuple(preset.colors.get("white", (255, 255, 255)))
    image = Image.new("RGB", (width, height), white)
    layout: list = []
    lines: list = []
    if root is not None:
        nodes = _expand(root, ctx, scope, "", {})
        if nodes:
            screen = nodes[0]
            screen.path = "screen"
            _fix_paths(screen)
            bg = ctx.fill_spec(screen)
            _fill(image, 0, 0, (0, 0, width, height), bg)
            _measure(screen, ctx, width)
            _arrange(screen, ctx, 0, 0, width, height)
            _draw(screen, ctx, image, 0, 0)
            _collect(screen, layout, lines)
    return LayoutResult(image=image, diagnostics=ctx.diags, layout=layout,
                        boxes="\n".join(lines), display=preset.id)


def _fix_paths(node: Node) -> None:
    """Paths are 'screen/col[1]/text[2]' from the root down."""
    counters: dict = {}
    for c in node.children:
        counters[c.tag] = counters.get(c.tag, 0) + 1
        c.path = f"{node.path}/{c.tag}[{counters[c.tag]}]"
        _fix_paths(c)

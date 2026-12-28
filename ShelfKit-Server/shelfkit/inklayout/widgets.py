"""The looks of <gauge>, <bar> and the smooth parts of <chart>.

The panel has no grey, so a shape is drawn four times as large and then every pixel is made ink or
nothing: round things get even edges instead of the bumps a plain 1-bit circle has.

Colours: `color` is the filled part (red past red-from= / under red-below=), `track` the part that is
not filled (a colour, a pattern, or none), `ink` everything else: outlines, ticks and words.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw

from . import engine as E
from . import icons

BAR_H = {"round": 12, "segments": 12, "steps": 24, "battery": 16, "knob": 14, "ticks": 12}    # natural heights
SS = 4                              # how much larger a shape is drawn first
_THRESH_128 = [0] * 128 + [255] * 128
GAUGE_TYPES = {"half": (180, 180), "arc": (135, 270), "ring": (270, 360)}    # start, sweep in degrees
GAUGE_STYLES = ("solid", "round", "segments", "ticks", "dots", "needle")
BAR_STYLES = ("solid", "round", "segments", "steps", "battery", "knob", "ticks")


class Pen:
    """Paints shapes on a part of the picture, in whole panel pixels."""

    def __init__(self, img, ox: int, oy: int, rect) -> None:
        self.img, self.ox, self.oy = img, ox, oy
        self.x0, self.y0 = rect[0], rect[1]
        self.w, self.h = max(1, rect[2] - rect[0]), max(1, rect[3] - rect[1])

    def _clamp_box(self, bounds) -> tuple[int, int, int, int] | None:
        """Clamp floating panel-coordinate bounds (bx0, by0, bx1, by1) to integer panel pixels."""
        ix0 = max(self.x0, math.floor(bounds[0]) - 1)
        iy0 = max(self.y0, math.floor(bounds[1]) - 1)
        ix1 = min(self.x0 + self.w, math.ceil(bounds[2]) + 1)
        iy1 = min(self.y0 + self.h, math.ceil(bounds[3]) + 1)
        if ix1 <= ix0 or iy1 <= iy0:
            return None
        return ix0, iy0, ix1, iy1

    def mask(self, draw_it) -> Image.Image:
        """draw_it(draw, at): `at` turns panel coordinates into those of the large drawing."""
        big = Image.new("L", (self.w * SS, self.h * SS))
        d = ImageDraw.Draw(big)
        x0, y0 = self.x0, self.y0
        draw_it(d, lambda x, y: ((x - x0) * SS, (y - y0) * SS))
        return big.resize((self.w, self.h), Image.BOX).point(_THRESH_128)

    def paint_box(self, draw_it, spec, bounds) -> None:
        """Draw and paint a shape strictly inside `bounds` (panel coords) without allocating a
        full-widget 4x canvas. Exact integer-aligned 4x4 BOX blocks produce identical pixels."""
        if spec is None:
            return
        box = self._clamp_box(bounds)
        if box is None:
            return
        ix0, iy0, ix1, iy1 = box
        bw, bh = ix1 - ix0, iy1 - iy0
        big = Image.new("L", (bw * SS, bh * SS))
        d = ImageDraw.Draw(big)
        draw_it(d, lambda x, y: ((x - ix0) * SS, (y - iy0) * SS))
        m = big.resize((bw, bh), Image.BOX).point(_THRESH_128)
        self.paint(m, spec, (ix0 - self.x0, iy0 - self.y0))

    def paint(self, mask, spec, offset: tuple[int, int] = (0, 0)) -> None:
        """spec: ("solid", colour) or ("pattern", name, colour), as _Ctx.fill_spec() gives it."""
        if spec is None or mask is None:
            return
        dx, dy = offset
        wx = self.x0 + dx - self.ox
        wy = self.y0 + dy - self.oy
        mw, mh = mask.size
        if spec[0] == "solid":
            self.img.paste(spec[1], (wx, wy, wx + mw, wy + mh), mask)
            return
        pat = E._pattern_mask(spec[1], self.x0 + dx, self.y0 + dy, mw, mh).convert("L")
        self.img.paste(spec[2], (wx, wy, wx + mw, wy + mh), ImageChops.darker(mask, pat))


def _choice(node, ctx, attr: str, allowed, default: str) -> str:
    value = (node.attrs.get(attr) or default).strip().lower()
    if value in allowed:
        return value
    ctx.diag("error", node.path, f"{attr}=\"{value}\": use one of {', '.join(allowed)}")
    return ""


def inks(node, ctx, value: float) -> tuple:
    """(fill, track, ink, paper): the first two as fill specs."""
    black = tuple(ctx.preset.colors.get("black", (0, 0, 0)))
    white = tuple(ctx.preset.colors.get("white", (255, 255, 255)))
    ink = ctx.colour(node, "ink", black) or black
    colour = E._alarm_colour(node, ctx, value, ink)
    return ("solid", colour), ctx.fill_spec(node, "track"), ink, (black if ink == white else white)


def _limits(node, ctx, lo: float, hi: float) -> list[tuple[float, float]]:
    """The red stretches of the scale, as fractions."""
    out, span = [], hi - lo
    if span <= 0:
        return out
    if node.attrs.get("red-below"):
        out.append((0.0, (ctx.number(node, "red-below", lo) - lo) / span))
    if node.attrs.get("red-from"):
        out.append(((ctx.number(node, "red-from", hi) - lo) / span, 1.0))
    return [(max(0.0, a), min(1.0, b)) for a, b in out if min(1.0, b) > max(0.0, a)]


# ── words inside a widget ────────────────────────────────────────────────────
def _words(pen: Pen, text: str, font, cx: float, top: int, colour, over=None, over_colour=None) -> None:
    """One line centred on cx with its ink starting at `top`. `over`: a mask where it is drawn in
    another colour, so words stay readable where the filled part runs under them."""
    left, right = E._ink(font, text)
    up, _ = E._ink_v(font, text)
    layer = Image.new("1", (pen.w, pen.h))
    d = ImageDraw.Draw(layer)
    d.fontmode = "1"
    d.text((round(cx - (right - left) / 2) - left - pen.x0, top - up - pen.y0), text, font=font, fill=1)
    layer = layer.convert("L")
    if over is None:
        pen.paint(layer, ("solid", colour))
        return
    pen.paint(ImageChops.subtract(layer, over), ("solid", colour))
    pen.paint(ImageChops.multiply(layer, over), ("solid", over_colour))


def _size(font, text: str) -> tuple[int, int]:
    up, down = E._ink_v(font, text)
    return E._width(font, text), down - up


def _icon(pen: Pen, name: str, size: int, cx: float, top: int, colour) -> None:
    x0 = round(cx - size / 2) - pen.ox
    pts = [(x0 + x, top + y - pen.oy) for x, y, ink in icons.pixels(name, size) if ink != "w"]
    ImageDraw.Draw(pen.img).point(pts, fill=colour)


# ── gauges ───────────────────────────────────────────────────────────────────
def _gauge_parts(node):
    kind = (node.attrs.get("type") or "half").strip().lower()
    style = (node.attrs.get("style") or "round").strip().lower()
    scale = kind != "ring" and (node.attrs.get("axis") or "").strip() == "full"
    return kind if kind in GAUGE_TYPES else "half", style, scale


def _reach(kind: str, style: str, r: float, thick: float) -> float:
    """How far a dial of radius r goes below its centre."""
    if kind == "ring":
        return r
    if kind == "arc":
        return r * math.sin(math.radians(45)) + (thick / 2 if style == "round" else 1)
    return thick / 2 if style == "round" else r * 0.09 if style == "needle" else 0


def _thick(node, ctx, style: str, r: float) -> int:
    share = {"solid": 0.25, "round": 0.17, "segments": 0.22, "ticks": 0.2, "dots": 0.15, "needle": 0.14}
    return ctx.integer(node, "width", max(4, round(r * share.get(style, 0.2))), 2, max(2, int(r) - 6))


def _under(node, ctx, kind: str, style: str, r: float) -> int:
    """The label's height when it stands under the dial instead of in it."""
    if style != "needle" or kind == "ring" or not (node.attrs.get("label") or "").strip():
        return 0
    font = E._load_font(_snap(r * (0.42 if kind == "half" else 0.34)), bold=True)
    return _size(font, "0")[1] + max(3, round(r * 0.1)) if kind == "half" else 0


def _snap(size: float) -> int:
    return min(E.ALLOWED_SIZES, key=lambda s: abs(s - size))


def gauge_height(node, ctx, w: int) -> int:
    """The height of a gauge this wide."""
    kind, style, scale = _gauge_parts(node)
    r = w / 2
    h = r + _reach(kind, style, r, _thick(node, ctx, style, r))
    return math.ceil(h) + max(E._gauge_scale(node, ctx)[1] if scale else 0, _under(node, ctx, kind, style, r))


def gauge(node, ctx, img, ox: int, oy: int, inner) -> None:
    kind = _choice(node, ctx, "type", tuple(GAUGE_TYPES), "half")
    style = _choice(node, ctx, "style", GAUGE_STYLES, "round")
    if not kind or not style:
        return
    lo, hi = ctx.number(node, "min", 0.0), ctx.number(node, "max", 100.0)
    value = ctx.number(node, "value", lo)
    empty = node.attrs.get("value") in (None, "")
    frac = 0.0 if hi <= lo or empty else max(0.0, min(1.0, (value - lo) / (hi - lo)))
    fill, track, ink, _ = inks(node, ctx, value)
    red = tuple(ctx.preset.colors.get("red", ink))
    _, _, scale = _gauge_parts(node)
    scale_font, scale_h = E._gauge_scale(node, ctx) if scale else (None, 0)
    x0, y0, x1, y1 = inner
    w, h = x1 - x0, y1 - y0

    r = w / 2                                  # the largest dial that fits the box
    while r > 8:
        thick = _thick(node, ctx, style, r)
        low = _reach(kind, style, r, thick)
        below = max(scale_h, _under(node, ctx, kind, style, r))
        if r + low + below <= h + 1:
            break
        r -= 0.5
    if r < 12:
        ctx.diag("warn", node.path, f"the gauge has only {w}x{h} px; give it more room")
        return
    pen = Pen(img, ox, oy, (x0, y0, x1, y1))
    cx, cy = (x0 + x1) / 2, y0 + max(0.0, (h - r - low - below) / 2) + r
    start, sweep = GAUGE_TYPES[kind]
    angle = lambda f: math.radians(start + sweep * f)                                      # noqa: E731
    at = lambda f, rad: (cx + math.cos(angle(f)) * rad, cy + math.sin(angle(f)) * rad)     # noqa: E731
    line = 1 if r < 45 else 1.5 if r < 80 else 2.5 if r < 160 else 3.5

    def band_pts(outer: float, inside: float, a: float, b: float):
        steps = max(2, int(abs(b - a) * sweep / 2))
        path = [a + (b - a) * i / steps for i in range(steps + 1)]
        return [at(f, outer) for f in path] + [at(f, inside) for f in reversed(path)]

    def band(outer: float, inside: float, a: float, b: float):
        """A stretch of a ring, as a mask."""
        if b <= a:
            return None
        pts = band_pts(outer, inside, a, b)
        return pen.mask(lambda d, p: d.polygon([p(*q) for q in pts], fill=255))

    def paint_band(outer: float, inside: float, a: float, b: float, spec) -> None:
        if b <= a or spec is None:
            return
        pts = band_pts(outer, inside, a, b)
        xs = [q[0] for q in pts]
        ys = [q[1] for q in pts]
        pen.paint_box(lambda d, p: d.polygon([p(*q) for q in pts], fill=255), spec,
                      (min(xs), min(ys), max(xs), max(ys)))

    def dot(f: float, rad: float, size: float):
        def go(d, p):
            x, y = at(f, rad)
            d.ellipse((*p(x - size, y - size), *p(x + size, y + size)), fill=255)
        return go

    def paint_dot(f: float, rad: float, size: float, spec) -> None:
        x, y = at(f, rad)
        pen.paint_box(lambda d, p: d.ellipse((*p(x - size, y - size), *p(x + size, y + size)), fill=255),
                      spec, (x - size, y - size, x + size, y + size))

    def both(*parts):
        out = None
        for part in parts:
            if part is not None:
                out = part if out is None else ImageChops.lighter(out, part)
        return out

    zones = _limits(node, ctx, lo, hi)
    zone_w = max(2, round(r * 0.045)) if zones and style != "solid" else 0
    outer = r - 0.25 - (zone_w + max(1.5, r * 0.02) if zone_w else 0)
    for a, b in zones if zone_w else ():
        paint_band(r - 0.25, r - zone_w - 0.25, a, b, ("solid", red))
    inside = outer - thick
    middle = outer - thick / 2

    if style == "solid":
        whole = band(outer, inside, 0, 1)
        if track:
            pen.paint(whole, track)
        pen.paint(band(outer, inside, 0, frac), fill)
        core = band(outer - line, inside + line, 0, 1)
        ends = [] if kind == "ring" else [band(outer, inside, *e) for e in
                                          ((0, line / (r * math.radians(sweep))), (1 - line / (r * math.radians(sweep)), 1))]
        pen.paint(both(ImageChops.subtract(whole, core), *ends), ("solid", ink))
    elif style == "round":
        half = thick / 2
        if track:                              # a full band, with an even outline when it is a pattern
            pen.paint(both(band(outer, inside, 0, 1), *([] if kind == "ring" else
                                                         [pen.mask(dot(0, middle, half)), pen.mask(dot(1, middle, half))])), track)
        else:                                  # a thin line under a thick one
            t = max(0.6, line * 0.75)
            pen.paint(both(band(middle + t, middle - t, 0, 1), *([] if kind == "ring" else
                                                                  [pen.mask(dot(1, middle, max(1.6, thick * 0.22)))])), ("solid", ink))
        if frac > 0:
            pen.paint(both(band(outer, inside, 0, frac), pen.mask(dot(0, middle, half)),
                           pen.mask(dot(frac, middle, half))), fill)
        elif not empty:
            paint_dot(0, middle, half, fill)
    elif style in ("segments", "ticks", "dots"):
        n = ctx.integer(node, "segments", {"segments": 10, "ticks": 31, "dots": 15}[style] if kind != "ring"
                        else {"segments": 12, "ticks": 48, "dots": 20}[style], 2, 120)
        lit = 0 if frac <= 0 else max(1, round(frac * n))
        length = r * math.radians(sweep)
        for i in range(n):
            on = i < lit
            if style == "segments":
                gap = max(2.0, r * 0.05) / length / 2
                a, b = i / n + (gap if i or kind == "ring" else 0), (i + 1) / n - (gap if i < n - 1 or kind == "ring" else 0)
                if on:
                    paint_band(outer, inside, a, b, fill)
                elif track:
                    paint_band(outer, inside, a, b, track)
                else:
                    cell = band(outer, inside, a, b)
                    edge = max(1.0, line * 0.8)
                    slim = edge / length * outer / middle
                    pen.paint(ImageChops.subtract(cell, band(outer - edge, inside + edge, a + slim, b - slim)), ("solid", ink))
                continue
            f = i / n if kind == "ring" else i / (n - 1)
            if style == "dots":
                size = thick / 2 if on else max(0.9, thick * 0.2)
                paint_dot(f, middle, size, fill if on else (track or ("solid", ink)))
            else:
                wide = max(1.2, length / n * 0.42) if on else max(0.9, length / n * 0.16)
                here = f if kind == "ring" else min(1 - wide / 2 / length, max(wide / 2 / length, f))
                a, b = here - wide / 2 / length, here + wide / 2 / length
                paint_band(outer, inside if on else outer - thick * 0.45, a, b,
                           fill if on else (track or ("solid", ink)))
    else:                                      # needle
        n = ctx.integer(node, "segments", 10, 2, 60)
        length = r * math.radians(sweep)
        t = max(1.0, line)
        paint_band(outer, outer - t, 0, 1, ("solid", ink))
        for i in range(n + (0 if kind == "ring" else 1)):
            big = i % (n // 2 or 1) == 0
            wide = (t * 1.5 if big else t * 0.9) / length
            f = min(1 - wide / 2, max(wide / 2, i / n)) if kind != "ring" else i / n
            paint_band(outer, outer - thick * (1.15 if big else 0.7), f - wide / 2, f + wide / 2, ("solid", ink))
        if not empty:
            tip, a = at(frac, outer - thick * 1.35), angle(frac)
            base = max(1.6, r * 0.055)
            side, tail = (-math.sin(a) * base, math.cos(a) * base), (math.cos(a) * r * 0.12, math.sin(a) * r * 0.12)
            hpts = [tip, (cx + side[0], cy + side[1]), (cx - tail[0], cy - tail[1]), (cx - side[0], cy - side[1])]
            pen.paint_box(lambda d, p: d.polygon([p(*q) for q in hpts], fill=255), fill,
                          (min(q[0] for q in hpts), min(q[1] for q in hpts),
                           max(q[0] for q in hpts), max(q[1] for q in hpts)))
        hub = max(2.5, r * 0.09)
        pen.paint_box(lambda d, p: d.ellipse((*p(cx - hub, cy - hub), *p(cx + hub, cy + hub)), fill=255),
                      ("solid", ink), (cx - hub, cy - hub, cx + hub, cy + hub))

    _gauge_words(node, ctx, pen, kind, style, ink, cx, cy, r, inside)
    if scale:
        mid = middle if style != "needle" else outer - thick / 2
        for text, f in ((E._num_text(lo), 0), (E._num_text(hi), 1)):
            wide = E._width(scale_font, text)
            x = at(f, mid)[0]
            top = round(cy + low) + 2
            _words(pen, text, scale_font, max(x0 + wide / 2, min(x1 - wide / 2, x)), top, ink)


def _gauge_words(node, ctx, pen, kind, style, ink, cx, cy, r, inside) -> None:
    """The label with an icon above it and a caption under it, as large as fits."""
    label = " ".join((node.attrs.get("label") or "").split())
    caption = " ".join((node.attrs.get("caption") or "").split())
    icon = (node.attrs.get("icon") or "").strip()
    if icon and icon not in icons.ICONS:
        ctx.diag("warn", node.path, f"no icon {icon!r}; icons: {', '.join(icons.names())}")
        icon = ""
    if style == "needle":
        if label and kind != "ring":
            font = E._load_font(_snap(r * (0.42 if kind == "half" else 0.34)), bold=True)
            wide, high = _size(font, label)
            top = cy + r * 0.09 + max(3, r * 0.1) if kind == "half" else cy + r * 0.72 - high / 2
            _words(pen, label, font, cx, round(min(top, pen.y0 + pen.h - high)), ink)
        elif label or caption or icon:
            ctx.diag("warn", node.path, "a ring with a needle has no room for words: put them in a <text>")
        if icon:
            size = max(12, int(r * 0.35) // 12 * 12)
            _icon(pen, icon, size, cx, round(cy - r * 0.32 - size / 2), ink)
        if caption:
            ctx.diag("info", node.path, "a gauge with a needle shows no caption: put it in a <text>")
        return
    if not (label or caption or icon):
        return
    free = inside - 2
    small = E._load_font(max(10, _snap(r * 0.17))) if caption else None
    cap_w, cap_h = _size(small, caption) if caption else (0, 0)
    icon_px = 0
    if icon:
        base = icons.base(icon)
        icon_px = max(base, int(r * (0.42 if label else 0.9)) // base * base)
    chosen = None
    for px in reversed(E.ALLOWED_SIZES) if label else (0,):
        font = E._load_font(px, bold=True) if label else None
        wide, high = _size(font, label) if label else (0, 0)
        gap = max(2, round(r * 0.06))
        parts = [p for p in ((icon_px, icon_px), (wide, high), (cap_w, cap_h)) if p[1]]
        total = sum(p[1] for p in parts) + gap * (len(parts) - 1)
        base_y = cy + (free * 0.1 if kind == "arc" else 0)
        top = cy - total if kind == "half" else base_y - total / 2
        y, fits = top, True
        for pw, ph in parts:                   # every corner has to stay inside the circle
            fits = fits and max(math.hypot(pw / 2, y - cy), math.hypot(pw / 2, y + ph - cy)) <= free
            y += ph + gap
        chosen = (font, high, gap, top)
        if fits:
            break
    else:
        ctx.diag("warn", node.path, f"the words {label or caption!r} do not fit inside; make them shorter, or put "
                 "them in a <text> under the gauge")
    font, high, gap, y = chosen
    y = round(y)
    if icon_px:
        _icon(pen, icon, icon_px, cx, y, ink)
        y += icon_px + gap
    if label:
        _words(pen, label, font, cx, y, ink)
        y += high + gap
    if caption:
        _words(pen, caption, small, cx, y, ink)


# ── bars ─────────────────────────────────────────────────────────────────────
def bar(node, ctx, img, ox: int, oy: int, inner) -> None:
    style = _choice(node, ctx, "style", BAR_STYLES, "solid")
    x0, y0, x1, y1 = inner
    if not style or x1 <= x0 or y1 <= y0:
        return
    lo, hi = ctx.number(node, "min", 0.0), ctx.number(node, "max", 1.0)
    value = ctx.number(node, "value", 0.0)
    frac = 0.0 if hi <= lo else max(0.0, min(1.0, (value - lo) / (hi - lo)))
    fill, track, ink, paper = inks(node, ctx, value)
    red = tuple(ctx.preset.colors.get("red", ink))
    up = _choice(node, ctx, "dir", ("right", "up"), "right") == "up"
    pen = Pen(img, ox, oy, inner)
    w, h = x1 - x0, y1 - y0
    long, short = (h, w) if up else (w, h)
    filled = None

    def block(a: float, b: float, c: float = 0.0, e: float | None = None, radius: float = 0.0, line: float = 0):
        """A box from a to b along the bar and from c to e across it; line: only its outline."""
        e = short if e is None else e

        def go(d, p):
            box = (x0 + c, y1 - b, x0 + e, y1 - a) if up else (x0 + a, y0 + c, x0 + b, y0 + e)
            corner = [*p(box[0], box[1]), *(v - 1 for v in p(box[2], box[3]))]
            if corner[2] <= corner[0] or corner[3] <= corner[1]:
                return
            rad = min(radius, (box[2] - box[0]) / 2, (box[3] - box[1]) / 2) * SS
            d.rounded_rectangle(corner, radius=rad, fill=255)
            if line:
                inn = [corner[0] + line * SS, corner[1] + line * SS, corner[2] - line * SS, corner[3] - line * SS]
                if inn[2] > inn[0] and inn[3] > inn[1]:
                    d.rounded_rectangle(inn, radius=max(0, rad - line * SS), fill=0)
        return pen.mask(go)

    def paint_block(spec, a: float, b: float, c: float = 0.0, e: float | None = None,
                    radius: float = 0.0, line: float = 0) -> None:
        if spec is None:
            return
        e = short if e is None else e
        box = (x0 + c, y1 - b, x0 + e, y1 - a) if up else (x0 + a, y0 + c, x0 + b, y0 + e)

        def go(d, p):
            corner = [*p(box[0], box[1]), *(v - 1 for v in p(box[2], box[3]))]
            if corner[2] <= corner[0] or corner[3] <= corner[1]:
                return
            rad = min(radius, (box[2] - box[0]) / 2, (box[3] - box[1]) / 2) * SS
            d.rounded_rectangle(corner, radius=rad, fill=255)
            if line:
                inn = [corner[0] + line * SS, corner[1] + line * SS, corner[2] - line * SS, corner[3] - line * SS]
                if inn[2] > inn[0] and inn[3] > inn[1]:
                    d.rounded_rectangle(inn, radius=max(0, rad - line * SS), fill=0)
        pen.paint_box(go, spec, box)

    line = 1 if short < 26 else 2
    if style == "solid":
        if track:
            paint_block(track, 0, long)
        if frac > 0:
            filled = block(0, round(long * frac))
            pen.paint(filled, fill)
    elif style == "round":
        gap = line + (1 if short < 16 else 2)
        rad = short / 2
        if track:
            paint_block(track, 0, long, radius=rad)
        paint_block(("solid", ink), 0, long, radius=rad, line=line)
        if frac > 0:
            least = short - 2 * gap
            filled = block(gap, gap + max(least, (long - 2 * gap) * frac), gap, short - gap, radius=rad)
            pen.paint(filled, fill)
    elif style in ("segments", "battery"):
        a, b, c, e = 0.0, float(long), 0.0, float(short)
        n = ctx.integer(node, "segments", 10 if style == "segments" else 4, 1, 100)
        if style == "battery":
            nub = max(2, round(short * 0.16))
            paint_block(("solid", ink), long - nub - line, long, short * 0.28, short * 0.72, radius=nub * 0.6)
            paint_block(("solid", ink), 0, long - nub, radius=max(2, short * 0.18), line=line)
            gap = line + (1 if short < 16 else 2)
            a, b, c, e = gap, long - nub - gap, gap, short - gap
        gap = 1 if (b - a) / n < 7 else 2 if short < 40 else 3
        cell = (b - a - gap * (n - 1)) / n
        if cell < 1:
            ctx.diag("warn", node.path, f"{n} segments in {long} px: use fewer, or a longer bar")
            return
        lit = 0 if frac <= 0 else max(1, round(frac * n))
        rad = max(1.0, min(3.0, short * 0.12))
        for i in range(n):
            s = round(a + i * (cell + gap))
            t = round(a + i * (cell + gap) + cell)
            if i < lit:
                paint_block(fill, s, t, c, e, radius=rad)
            elif style == "segments":
                paint_block(track or ("solid", ink), s, t, c, e, radius=rad, line=0 if track else 1)
    elif style == "steps":
        n = ctx.integer(node, "segments", 5, 2, 40)
        gap = max(1, round(long / n * 0.22))
        cell = (long - gap * (n - 1)) / n
        lit = 0 if frac <= 0 else max(1, round(frac * n))
        for i in range(n):
            high = short * (0.25 + 0.75 * i / (n - 1))
            s, t = round(i * (cell + gap)), round(i * (cell + gap) + cell)
            c, e = (0, high) if up else (short - high, short)
            on = i < lit
            paint_block(fill if on else (track or ("solid", ink)), s, t, c, e,
                        radius=min(3.0, cell * 0.2), line=0 if on or track else 1)
    elif style == "knob":
        rad, thin = short / 2, max(1.0, short * 0.09)
        mid = short / 2
        pos = rad + (long - short) * frac
        paint_block(track or ("solid", ink), rad / 2, long - rad / 2, mid - thin, mid + thin, radius=thin)
        paint_block(fill, rad / 2, pos, mid - thin * 2, mid + thin * 2, radius=thin * 2)
        for a, b in _limits(node, ctx, lo, hi):
            paint_block(("solid", red), rad / 2 + (long - rad) * a, rad / 2 + (long - rad) * b, mid + rad * 0.62, short)
        paint_block(fill, pos - rad, pos + rad, radius=rad)
        hole = rad * 0.45
        paint_block(("solid", paper), pos - hole, pos + hole, mid - hole, mid + hole, radius=hole)
    else:                                      # ticks: a ruler, filled up to the value
        n = ctx.integer(node, "segments", 20, 2, 200)
        step = (long - 1) / n
        for i in range(n + 1):
            s = round(i * step)
            on = i / n <= frac + 1e-9 and frac > 0
            big = i % 5 == 0
            high = short * (1 if big else 0.72) if on else short * (0.55 if big else 0.3)
            thick = max(2, round(step * 0.4)) if on and step >= 4 else 1
            paint_block(fill if on else (track or ("solid", ink)),
                        min(s, long - thick), min(s, long - thick) + thick, short - high, short)

    words = " ".join((node.attrs.get("label") or "").split())
    if not words:
        return
    if style not in ("solid", "round"):
        ctx.diag("info", node.path, f"a {style} bar has no room for a label: put it in a <text>")
        return
    for px in reversed(E.ALLOWED_SIZES):
        font = E._load_font(px, bold=True)
        wide, high = _size(font, words)
        if wide <= w - 6 and high <= h - 4 - 2 * line:
            break
    else:
        ctx.diag("warn", node.path, f"the label {words!r} does not fit in the bar; make the bar higher or the label shorter")
        return
    dark = sum(fill[1]) < 500
    _words(pen, words, font, (x0 + x1) / 2, round((y0 + y1 - high) / 2), ink, filled, paper if dark else ink)


# ── curves for charts ────────────────────────────────────────────────────────
def smooth(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """A curve through the points that never goes higher or lower than they do (Fritsch-Carlson)."""
    n = len(points)
    if n < 3:
        return points
    dx = [points[i + 1][0] - points[i][0] for i in range(n - 1)]
    slope = [(points[i + 1][1] - points[i][1]) / dx[i] if dx[i] else 0.0 for i in range(n - 1)]
    m = [slope[0]] + [0.0 if slope[i - 1] * slope[i] <= 0 else (slope[i - 1] + slope[i]) / 2
                      for i in range(1, n - 1)] + [slope[-1]]
    for i in range(n - 1):
        if slope[i] == 0:
            m[i] = m[i + 1] = 0.0
            continue
        a, b = m[i] / slope[i], m[i + 1] / slope[i]
        if (s := a * a + b * b) > 9:
            t = 3 / math.sqrt(s)
            m[i], m[i + 1] = t * a * slope[i], t * b * slope[i]
    out = []
    for i in range(n - 1):
        steps = max(1, int(dx[i]))
        for k in range(steps):
            t = k / steps
            t2, t3 = t * t, t * t * t
            out.append((points[i][0] + dx[i] * t,
                        (2 * t3 - 3 * t2 + 1) * points[i][1] + (t3 - 2 * t2 + t) * dx[i] * m[i]
                        + (3 * t2 - 2 * t3) * points[i + 1][1] + (t3 - t2) * dx[i] * m[i + 1]))
    return out + [points[-1]]


def stairs(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out = []
    for i, (x, y) in enumerate(points):
        if i:
            out.append((x, points[i - 1][1]))
        out.append((x, y))
    return out


@dataclass
class ChartLook:
    style: str
    colour: tuple
    red: tuple
    ink: tuple
    track: tuple | None
    fill: tuple | None
    width: int
    points: str
    alarm: list                 # per value: draw it red
    last: int

    @property
    def paper(self) -> tuple:
        """What lies under the chart: white, or black when it is drawn in white."""
        return (0, 0, 0) if sum(self.ink) > 600 else (255, 255, 255)


def ball_width(slot: float) -> float:
    return min(slot * 0.9, max(3.0, slot * 0.5), 14.0)


def chart_bars(pen: Pen, look: ChartLook, x0: float, slot: float, ys: list, base: int, top: int) -> None:
    """Bars with round tops, or a stick with a ball on it."""
    wide = max(1.0, slot * (0.62 if slot >= 6 else 0.8)) if look.style == "round" else ball_width(slot)

    def paint_column(spec, i: int, a: float, b: float, w: float) -> None:
        if spec is None:
            return
        x, up = round(x0 + i * slot + (slot - w) / 2), a < b
        r = w / 2
        lo, hi = min(a, b), max(a, b)
        if hi - lo < 1:
            lo = hi - 1

        def go(d, p):
            d.rounded_rectangle((*p(x, lo), *(v - 1 for v in p(x + w, hi))), radius=min(r, hi - lo) * SS,
                                fill=255, corners=(up, up, not up, not up))
        pen.paint_box(go, spec, (x, lo, x + w, hi))

    for i, y in enumerate(ys):
        colour = look.red if look.alarm[i] else look.colour
        if look.style == "round":
            w = max(1, round(wide))
            if look.track:
                paint_column(look.track, i, top, base, w)
            if y is not None:
                paint_column(("solid", colour), i, y, base, w)
        elif y is not None:
            cx, ball = x0 + i * slot + slot / 2, wide / 2
            stick = max(0.5, wide * 0.12)
            mid = min(max(y, pen.y0 + ball), pen.y0 + pen.h - ball)
            pen.paint_box(
                lambda d, p: (d.rectangle((*p(cx - stick, min(mid, base)), *p(cx + stick, max(mid, base))), fill=255),
                              d.ellipse((*p(cx - ball, mid - ball), *p(cx + ball, mid + ball)), fill=255)),
                ("solid", colour),
                (cx - ball, min(mid - ball, base), cx + ball, max(mid + ball, base)),
            )


def chart_line(pen: Pen, look: ChartLook, kind: str, xs: list, ys: list, base: int) -> None:
    runs, run = [], []
    for x, y in zip(xs, ys):
        if y is None:
            runs, run = runs + [run] if run else runs, []
        else:
            run.append((x + 0.5, y + 0.5))
    runs = runs + [run] if run else runs
    fill = look.fill or (("solid", look.colour) if kind == "area" else None)
    half = max(0.7, look.width / 2)

    def paint_ball(x: float, y: float, r: float, spec) -> None:
        pen.paint_box(lambda d, p: d.ellipse((*p(x - r, y - r), *p(x + r, y + r)), fill=255),
                      spec, (x - r, y - r, x + r, y + r))

    for run in runs:
        path = smooth(run) if look.style == "smooth" else stairs(run) if look.style == "steps" else run
        if fill and len(path) > 1:
            poly = path + [(path[-1][0], base + 0.5), (path[0][0], base + 0.5)]
            pen.paint_box(lambda d, p: d.polygon([p(*q) for q in poly], fill=255), fill,
                          (min(q[0] for q in poly), min(q[1] for q in poly),
                           max(q[0] for q in poly), max(q[1] for q in poly)))
        if kind != "dots" and len(path) > 1:
            def stroke(d, p):
                d.line([p(*q) for q in path], fill=255, width=max(1, round(half * 2 * SS)), joint="curve")
                for q in path:
                    x, y = p(*q)
                    d.ellipse((x - half * SS, y - half * SS, x + half * SS, y + half * SS), fill=255)
            pad = half + 1.0
            pen.paint_box(stroke, ("solid", look.colour),
                          (min(q[0] for q in path) - pad, min(q[1] for q in path) - pad,
                           max(q[0] for q in path) + pad, max(q[1] for q in path) + pad))
        elif kind == "dots" or len(run) == 1:
            for q in run:
                paint_ball(*q, max(1.5, look.width + 0.5), ("solid", look.colour))
    white = look.paper
    for i, y in enumerate(ys):
        if y is None or not (look.alarm[i] or look.points == "all" or look.points in ("last", "value") and i == look.last):
            continue
        r = half + (2.4 if i == look.last or look.alarm[i] else 1.6)
        colour = look.red if look.alarm[i] else look.colour
        paint_ball(xs[i] + 0.5, y + 0.5, r + 1, ("solid", white))
        paint_ball(xs[i] + 0.5, y + 0.5, r, ("solid", colour))
        if r >= 2.8 and not look.alarm[i]:
            paint_ball(xs[i] + 0.5, y + 0.5, r - 1.6, ("solid", white))

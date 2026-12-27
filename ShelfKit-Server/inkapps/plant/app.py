"""plant - a plant that shows when it wants water, one tag per plant.

The name is on the pot. The plant stands when it has had water, droops from two thirds of the
time, and hangs when it is overdue. Tap the tag with your phone after watering: that is all.

Days are counted from 06:00, so the picture changes once a day and never at night, and when
somebody taps. With "Count the days" off the tag shows the date instead, and gets only the few
pictures in which the plant itself changes.
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, time, timedelta

from shelfkit.inkservices import BLACK as K
from shelfkit.inkservices import RED as R
from shelfkit.inkservices import WHITE as W
from shelfkit.inkservices import InkApp
from shelfkit.service_image import font

app = InkApp("plant", title="Plant", icon="leaf", orientation="portrait",
             description="A plant that droops when it wants water. Tap the tag after watering.")
app.config_field("name", label="Name", help="Empty: the name of the tag")
app.config_field("kind", label="Kind of plant", type="choice", default="leafy",
                 options=[("leafy", "Leafy"), ("cactus", "Cactus"), ("snake", "Snake plant"), ("fern", "Fern"),
                          ("flower", "Flower")])
app.config_field("days", label="Water every (days)", type="number", default="7", min=1, max=120, step=1)
app.config_field("winter_days", label="In winter (days)", type="number", min=1, max=240, step=1,
                 help="November to February. Empty: the same all year")
app.config_field("count", label="Count the days", type="toggle", default=True,
                 help="A new picture every morning. Off: the tag shows the date, and lasts longer")
app.event("watered", "Plant watered")

KEEP = 60                       # waterings remembered
MORNING = timedelta(hours=6)    # a new day starts here
AGAIN = timedelta(minutes=2)    # a tap this soon after Undo is the one that opened the page
YELLOW = (255, 255, 0)


# ── when it had water, and what that means ──────────────────────────────────
def _now(tag) -> datetime:
    now = tag.now
    return now.astimezone().replace(tzinfo=None) if now.tzinfo else now


def _times(tag) -> list[datetime]:
    """In the order they were written down, which is not always the order of the dates."""
    out = []
    for raw in tag.data.get("watered", []):
        try:
            out.append(datetime.fromisoformat(raw))
        except (TypeError, ValueError):
            pass
    return out


def _number(raw) -> int:
    try:
        return max(0, int(float(str(raw).replace(",", "."))))
    except (ValueError, OverflowError):
        return 0


def _state(tag) -> dict:
    today = (_now(tag) - MORNING).date()
    every = _number(tag.config.get("days")) or 7
    if today.month in (11, 12, 1, 2):
        every = _number(tag.config.get("winter_days")) or every
    last = max(_times(tag), default=None)
    ago = max(0, (today - last.date()).days) if last else None
    if ago is None:
        state = "new"
    else:
        state = "dry" if ago >= every else "thirsty" if ago * 3 >= every * 2 else "fresh"
    return {"state": state, "ago": ago, "every": every, "last": last.date() if last else None}


def _day(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b}"


def _ago(n: int) -> str:
    return "Today" if n == 0 else "Yesterday" if n == 1 else f"{n} days ago"


def _words(s: dict, count: bool) -> tuple[str, str]:
    if s["last"] is None:
        return "Hello!", "Tap after watering"
    if s["state"] == "dry":
        return "Water me!", f"{s['ago']} day{'s' * (s['ago'] != 1)}, {_day(s['last'])}" if count else f"Watered {_day(s['last'])}"
    if count:
        return _ago(s["ago"]), f"Watered {_day(s['last'])}"
    return _day(s["last"]), "Last watered"


# ── drawing ─────────────────────────────────────────────────────────────────
class Pen:
    """The plant stands in a box cx ± half, with the top of the pot at y; k is the line scale."""

    def __init__(self, draw, k: float, half: float) -> None:
        self.d, self.k, self.half = draw, k, half

    def leaf(self, x, y, angle, length, width, col=K, vein=True, slits=False) -> None:
        """A drop shape from its stalk at x,y, pointing at angle (radians, 0 = right, up is negative)."""
        cos, sin, pts = math.cos(angle), math.sin(angle), []
        for side in (1, -1):
            for i in range(21)[::side]:
                t = i / 20
                q = side * width * math.sin(math.pi * t ** 0.75) * (1 - 0.25 * t)
                pts.append((x + cos * length * t - sin * q, y + sin * length * t + cos * q))
        self.d.polygon(pts, fill=col, outline=W)
        if vein:
            self.d.line([(x + cos * length * .12, y + sin * length * .12), (x + cos * length * .85, y + sin * length * .85)],
                        fill=W, width=max(1, round(self.k * .8)))
        for t in (.35, .58) if slits else ():
            for side in (1, -1):
                a, bx, by = angle + side * .95, x + cos * length * t, y + sin * length * t
                self.d.line([(bx + math.cos(a) * width * .35, by + math.sin(a) * width * .35),
                             (bx + math.cos(a) * width * 1.3, by + math.sin(a) * width * 1.3)],
                            fill=W, width=max(1, round(self.k * 1.3)))

    def curve(self, p0, p1, p2, width, col=K) -> list:
        pts = [tuple((1 - t) ** 2 * a + 2 * t * (1 - t) * b + t * t * c for a, b, c in zip(p0, p1, p2))
               for t in (i / 16 for i in range(17))]
        self.d.line(pts, fill=col, width=max(1, round(width)), joint="curve")
        return pts

    def ball(self, x, y, r, col) -> None:
        self.d.ellipse((x - r, y - r, x + r, y + r), fill=col)

    def drop(self, x, y, r, full) -> None:
        pts = [(x, y - r * 1.5)] + [(x + r * math.cos(math.radians(a)), y + r * math.sin(math.radians(a)))
                                    for a in range(-25, 206, 15)]
        self.d.polygon(pts, fill=K if full else W, outline=K)


# each: (pen, middle, the soil's y, height there is, droop 0 (stands) to 1 (hangs))
def _leafy(p: Pen, cx, y, h, droop) -> None:
    for a, tall, size in ((-78, .62, 1), (78, .62, 1), (-48, .86, 1.05), (50, .82, 1.05), (-14, 1.0, 1.1), (20, .70, .8)):
        lean, long = math.radians(a), h * .62 * tall
        up = (cx + math.sin(lean) * long * .75, y - math.cos(lean) * long - h * .05)
        hang = (cx + math.copysign(h * (.16 + .30 * abs(a) / 78), a), y - h * .34 * tall + h * .12 * abs(a) / 78)
        x, ey = (u * (1 - droop) + v * droop for u, v in zip(up, hang))
        reach = p.half - 3 - (h * .34 * size * (1 - droop * .55) if abs(a) > 40 else h * .2)
        x = cx + max(-reach, min(reach, x - cx))
        p.curve((cx + a * .04 * p.k, y), (cx + (x - cx) * .35, y - long * (.8 - .12 * droop)), (x, ey), 1.6 * p.k)
        up_angle, down = math.radians(-90 + a * .95), math.radians(90 - math.copysign(18, a))
        angle = up_angle + (down - up_angle if a > 0 else down - 2 * math.pi - up_angle) * droop
        p.leaf(x, ey, angle, h * .34 * size, h * .125 * size * (1 - .35 * droop), slits=True)


def _cactus(p: Pen, cx, y, h, droop) -> None:
    w, top, up = h * .17 * (1 - .25 * droop), y - h * .86 * (1 - .12 * droop), droop < .6
    for side, y0, tall in ((-1, y - h * .34, .26), (1, y - h * .46, .22)):
        x, aw = cx + side * h * .30, h * .075
        p.d.rounded_rectangle((min(cx, x - aw), y0 - aw, max(cx, x + aw), y0 + aw), aw, fill=K)
        ends = (y0 - h * tall, y0 + aw) if up else (y0 - aw, y0 + h * tall * .8)
        p.d.rounded_rectangle((x - aw, ends[0], x + aw, ends[1]), aw, fill=K)
    p.d.rounded_rectangle((cx - w, top, cx + w, y + 2), w, fill=K)
    for q in (-.5, 0, .5):
        p.d.line([(cx + w * q, top + w * .7), (cx + w * q, y - 3 * p.k)], fill=W, width=1)
    if droop < .3:
        for a in range(0, 360, 60):
            p.ball(cx + math.cos(math.radians(a)) * 4 * p.k, top + math.sin(math.radians(a)) * 3 * p.k, 3 * p.k, R)


def _snake(p: Pen, cx, y, h, droop) -> None:
    for a, tall in ((-30, .72), (30, .68), (-17, .9), (18, .86), (0, 1.0)):
        lean = a * (1 + 1.4 * droop) + (0 if a else 12 * droop)
        p.leaf(cx + a * .28 * p.k, y + 2, math.radians(-90 + lean * .8), h * .95 * tall * (1 - .12 * droop), h * .062)


def _fern(p: Pen, cx, y, h, droop) -> None:
    for a, tall in ((-82, .74), (82, .74), (-56, .92), (57, .9), (-29, 1.0), (30, .98), (2, .94)):
        side, out = (1 if a > 0 else -1), abs(a) / 82
        reach = min(p.half - 9 * p.k, h * (.16 + .62 * out)) * (1 - .15 * droop)
        peak = y - h * tall * (1.12 - .42 * out) * (1 - .30 * droop)
        end = (cx + side * reach, y - h * tall * (.80 - .52 * out) * (1 - droop) + h * .10 * droop * out)
        pts = p.curve((cx + side * 2 * p.k * out, y), (cx + side * reach * .45, peak), end, 1.1 * p.k)
        for i in range(3, 17):
            (x0, y0), (x1, y1) = pts[i - 1], pts[i]
            along, size = math.atan2(y1 - y0, x1 - x0), h * .105 * (1.12 - i / 17)
            for turn in (1, -1):
                p.leaf(x1, y1, along + turn * (1.05 - .35 * droop), size, size * .26, vein=False)


def _flower(p: Pen, cx, y, h, droop) -> None:
    for a, tall, size in ((-34, .70, .82), (36, .76, .88), (-3, .96, 1.0)):
        side, long, r = (1 if a > 0 else -1), h * tall * .84, h * .062 * size
        up = (cx + math.sin(math.radians(a)) * long * .8, y - math.cos(math.radians(a)) * long)
        hang = (cx + side * h * (.20 + .24 * abs(a) / 36), y - h * tall * .40)
        x, ey = (u * (1 - droop) + v * droop for u, v in zip(up, hang))
        top = y - long * (1.0 - .05 * droop)
        p.curve((cx + a * .06 * p.k, y), (cx + (x - cx) * (.3 + .3 * droop), top), (x, ey), 1.8 * p.k)
        if droop == 1:                   # the head hangs shut, and has lost its colour
            p.leaf(x, ey - r, math.radians(90 - side * 10), r * 4.2, r * 1.2)
            continue
        petals = 7 if droop < .3 else 5
        for i in range(petals):
            angle = 2 * math.pi * i / petals - math.pi / 2
            p.leaf(x + math.cos(angle) * r * .5, ey + math.sin(angle) * r * .5, angle, r * 2.1, r * .85, col=R, vein=False)
        p.ball(x, ey, r * .95, W)
        p.ball(x, ey, r * .6, K)
    for a, tall in ((-62, .40), (60, .44), (-30, .34), (28, .36)):
        p.leaf(cx + a * .1 * p.k, y + 1, math.radians(-90 + a * (1 + .5 * droop)), h * tall, h * .075 * (1 - .3 * droop))


KINDS = {"leafy": _leafy, "cactus": _cactus, "snake": _snake, "fern": _fern, "flower": _flower}


def _size(d, text: str, size: int, bold: bool) -> tuple[int, int]:
    box = d.textbbox((0, 0), text, font=font(size, bold=bold))
    return box[2] - box[0], box[3] - box[1]


def _cut(d, text: str, size: int, bold: bool, wide: float) -> str:
    if _size(d, text, size, bold)[0] <= wide:
        return text
    while text and _size(d, text + "…", size, bold)[0] > wide:
        text = text[:-1].rstrip()
    return text + "…"


def _fit(d, text: str, size: float, wide: float, bold: bool):
    """(text, font, its ink's box), smaller when it does not fit."""
    size = round(size)
    while size > 9 and _size(d, text, size, bold)[0] > wide:
        size -= 1
    text, f = _cut(d, text, size, bold, wide), font(size, bold=bold)
    return text, f, d.textbbox((0, 0), text, font=f)


def _splits(words: list[str], lines: int):
    """Every way to put the words on that many lines."""
    if lines == 1:
        yield [" ".join(words)]
        return
    for i in range(1, len(words) - lines + 2):
        for rest in _splits(words[i:], lines - 1):
            yield [" ".join(words[:i]), *rest]


def _name(d, cx, top, wide, high, name: str, size: float) -> None:
    """The name on the pot: as large as fits, on up to three lines, one line when that is as good."""
    words = name.split()[:8] or ["?"]
    best = None
    for lines in range(1, min(3, len(words)) + 1):
        for split in _splits(words, lines):
            s = round(size)
            while s > 8 and (s * 1.08 * lines > high or max(_size(d, x, s, True)[0] for x in split) > wide):
                s -= 1
            fits = max(_size(d, x, s, True)[0] for x in split) <= wide
            if best is None or (fits, s) > (best[0], best[1] + (1 if best[0] else 0)):
                best = (fits, s, split)
    _, s, split = best
    f, step = font(s, bold=True), s * 1.08
    y = top + (high - step * len(split)) / 2 + step / 2
    for line in split:
        line = _cut(d, line, s, True, wide)
        d.text((round(cx - _size(d, line, s, True)[0] / 2), round(y)), line, font=f, fill=W, anchor="lm")
        y += step


def _pot(p: Pen, cx, y, w, h, name: str, size: float) -> None:
    rim = h * .24
    p.d.polygon([(cx - w * .44, y + rim), (cx + w * .44, y + rim), (cx + w * .33, y + h), (cx - w * .33, y + h)], fill=K)
    p.d.rectangle((cx - w * .5, y, cx + w * .5, y + rim - 2 * p.k), fill=K)
    _name(p.d, cx, y + rim, w * .71, (h - rim) * .94, name, size)


@app.render
def draw(tag, canvas) -> None:
    s, d, w, h = _state(tag), canvas.draw, canvas.width, canvas.height
    count = bool(tag.config.get("count"))
    name = str(tag.config.get("name") or "").strip() or tag.alias or "My plant"
    kind = str(tag.config.get("kind"))
    droop = {"thirsty": .5, "dry": 1}.get(s["state"], 0)
    wide = w > h
    # the plant in the upper three quarters, or on the left; the words take the rest
    pw = min(w * .5, h * .9) if wide else w
    k = (h / 190) if wide else w / 152
    cx, top, pot = pw / 2, h * (.62 if wide else .445), h * (.29 if wide else .235)
    pen = Pen(d, k, pw / 2)
    KINDS.get(kind, _leafy)(pen, cx, top + 1, top - h * .03, droop)
    ground = round(top + pot)
    if s["state"] == "dry" and kind in ("leafy", "flower", "fern"):
        for x, angle, size in ((cx - pw * .36, 2.8, 1), (cx + pw * .40, .25, .9)):
            pen.leaf(x - math.cos(angle) * pw * .06, ground - pw * .030, angle, pw * .13 * size, pw * .042, col=R)
    _pot(pen, cx, top, pw * .80, pot, name, 20 * k)
    d.line([(pw * .04, ground), (pw * .96, ground)], fill=K, width=max(1, round(1.5 * k)))

    big, small = _words(s, count)
    box = (round(pw + 4 * k), 0, w, h) if wide else (0, round(ground + h * .032 - 2 * k), w, h)
    back = R if s["state"] == "dry" else YELLOW if s["state"] == "thirsty" and "yellow" in canvas.colors else None
    if back:
        d.rectangle(box, fill=back)
    ink = W if back == R else K
    mid, room, high = (box[0] + box[2]) / 2, (box[2] - box[0]) * .94, box[3] - box[1]
    drops = count and s["state"] in ("fresh", "thirsty")
    size, n = 24 * k * (1.1 if wide else 1), min(s["every"], 7)
    r = min(4.6 * k, room / (n * 3.1))
    lines = [_fit(d, big, size, room, True), _fit(d, small, max(12, size * .56), room, False)]
    gaps = 9 * k, 11 * k                 # under the large line, and above the drops
    tall = sum(b[3] - b[1] for _, _, b in lines) + gaps[0] + (gaps[1] + r * 2.5 if drops else 0)
    y = box[1] + (high - tall) / 2
    for text, f, b in lines:
        d.text((round(mid - (b[2] - b[0]) / 2 - b[0]), round(y - b[1])), text, font=f, fill=ink)
        y += b[3] - b[1] + gaps[0]
    if drops:                            # how much of the time is left
        left = math.ceil((s["every"] - s["ago"]) / s["every"] * n)
        for i in range(n):
            pen.drop(mid + (i - (n - 1) / 2) * r * 3.1, y - gaps[0] + gaps[1] + r * 1.5, r, i < left)


# ── what a tap and the phone do ─────────────────────────────────────────────
def _write(tag, when: datetime) -> None:
    times = _times(tag)
    if any(t.date() == when.date() for t in times):
        tag.log(f"already watered on {_day(when.date())}")
        return
    before = max(times, default=None)
    tag.data["watered"] = [t.isoformat(timespec="minutes") for t in [*times, when]][-KEEP:]
    tag.data.pop("undone", None)
    tag.log(f"watered {_day(when.date())}")
    if before is None or when > before:
        tag.emit("watered", days_since=(when.date() - before.date()).days if before else None)


@app.on_tap          # the tag's own report: works without the phone page
@app.on_open         # and a phone that opens the page (older firmware); once a day either way
def tapped(tag) -> None:
    try:
        soon = _now(tag) - datetime.fromisoformat(tag.data.get("undone", "")) < AGAIN
    except (TypeError, ValueError):
        soon = False
    if not soon:
        _write(tag, _now(tag))


@app.button("Watered")
def watered(tag) -> None:
    _write(tag, _now(tag))


@app.button("Undo")
def undo(tag) -> None:
    """Takes back what was written down last."""
    times = tag.data.get("watered", [])
    if times:
        tag.log(f"removed {times[-1]}")
    tag.data["watered"] = times[:-1]
    tag.data["undone"] = _now(tag).isoformat()


WEEK = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def read_day(text: str, today: date) -> date:
    """The day somebody means: yesterday, 3 days ago, Monday, 25 Dec, 25-12, 2026-12-25."""
    t = text.strip().lower()
    try:
        if t in ("today", "yesterday"):
            return today - timedelta(days=t == "yesterday")
        if m := re.fullmatch(r"(\d{1,3})( days?( ago)?)?", t):
            return today - timedelta(days=int(m[1]))
        if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", t):
            return date(*map(int, t.split("-")))
        if t[:3] in WEEK and t.isalpha():
            return today - timedelta(days=(today.weekday() - WEEK.index(t[:3]) - 1) % 7 + 1)
        t = re.sub(r"^(%s)[a-z]*,? " % "|".join(WEEK), "", t)
        m = re.fullmatch(r"(\d{1,2})[ ./-]+(\d{1,2}|[a-z]{3,9})\.?", t)
        first = m or re.fullmatch(r"([a-z]{3,9}) (\d{1,2})", t)
        day, month = (m[1], m[2]) if m else (first[2], first[1])
        month = int(month) if month.isdigit() else MONTHS.index(month[:3]) + 1
        found = date(today.year, month, int(day))
        return found if found <= today else date(today.year - 1, month, int(day))
    except (ValueError, TypeError, OverflowError):
        raise ValueError(f"{text!r} is not a day such as yesterday, Monday or 25 Dec") from None


@app.text_input("I watered it on", placeholder="yesterday, Monday or 25 Dec", id="on")
def watered_on(tag, text: str) -> None:
    now = _now(tag)
    day = read_day(text, now.date())
    if day > now.date():
        raise ValueError(f"{_day(day)} is still to come")
    _write(tag, min(now, datetime.combine(day, time(12))))


@app.page
def page(tag) -> list:
    s = _state(tag)
    if s["last"] is None:
        return ["Tap the tag, or press Watered, each time you water this plant."]
    due = s["last"] + timedelta(days=s["every"])
    times = sorted(_times(tag), reverse=True)[:10]
    return [("Last watered", f"{_ago(s['ago'])}, {_day(s['last'])}"),
            ("Next time", f"{_day(due)}" if s["state"] != "dry" else "Now"),
            {"heading": "The last times"}, *((_day(t.date()), f"{t:%H:%M}") for t in times)]


# ── the smart home ──────────────────────────────────────────────────────────
@app.sensor("Needs water", type="yesno")
def needs_water(tag):
    return None if _state(tag)["last"] is None else _state(tag)["state"] == "dry"


@app.sensor("Days since watered", unit="days")
def days_since_watered(tag):
    return _state(tag)["ago"]


@app.every(minutes=15)
def tick(tag) -> None:
    """Nothing to fetch: this only lets the plant follow the days."""

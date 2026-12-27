"""meds - one person's medicines for today, by time of day, in large print.

The screen, in large print (14 px text; the name 20): the person's name at the top, today's
date under it (so you can see the tag is up to date), then only what matters now:
  - the times of day that have come and aren't marked taken: a red heading ("Morning 8am")
    and their medicines and amounts in red
  - or else the next time of day still to come, in black
  - "Later 6pm, 9pm" for the rest of the day, and a check mark with the times taken
  - "All done today" once everything is taken
The phone page shows the whole day and tomorrow.

Setting "screen" = landscape turns the tag sideways for extra-large print (layout.landscape.xml):
a slim name and date bar, then only the time of day that matters now, its medicines in big
letters, and one small line for the rest of the day. It is per tag, so one person's tag can be
landscape and another's portrait; left at "as set for the app", the tag follows the app's
orientation on the Apps page.
A medicine shows only on the days it is for.

The print is as large as the panel allows: bigger on a 7.4" or 4.4" screen, smaller when a lot
is due at once. Nothing is left out unsaid: when even the smallest print doesn't hold it, the
screen names the times it left out ("Also due 6pm, 9pm") or ends with "+2 more", and the phone
page has the whole list.

More than one tag can work as one (Link tags on the app's page): what doesn't fit on the first
goes on the next, in the largest print in which everything fits. "+2 more" then only comes when
all of them are full.

Settings (Apps > the tag > settings):
  person   the name at the top
  screen   as set for the app, portrait, or landscape (extra-large print)
  tap      whether a tap marks the due doses taken (on by default)
  times    when each time of day is, e.g. "am 8:00, noon 12:00, pm 18:00, bed 21:00".
           A dose can also use a clock time of its own ("14:30").
  med1..med8, one medicine each:   name | doses | days
     doses   time [amount], comma separated:   am 500 mg, pm 1000 mg
             a time without an amount is fine:  bed
     days    left out or "daily" = every day
             Mon Wed Fri       those weekdays (Mon Tue Wed Thu Fri Sat Sun)
             weekdays, weekends
             every 2 days from 2026-12-13     every Nth day, counted from a date
             1st, 15th          those days of the month
     e.g.  Vitamin D | am 1000 IU | Mon Wed Fri
           Metformin | am 500 mg, pm 1000 mg
           Methotrexate | am 2.5 mg x4 | Sun
A line that can't be read shows as "check settings" on the tag, and the app's log says why.

Marking doses taken: tapping the tag with a phone marks every time that has come as taken
(and one coming within the next 30 minutes, for pills taken a little early). The tag reports
the tap itself, so this works without the phone page; the page, when it opens, says what was
marked. A second tap within 2 minutes counts as the same one. Turning the "tap" setting off stops that, and then the page's
"Took the due meds" button does it. The page always has "Undo". Nothing else is logged:
the tag is a reminder, not a record.

For a smart home (Home Assistant, Gladys), only when the owner shares the app: "Medicine due",
"Times left today" and the event "Medicine taken". The medicine names are in the settings and
the picture, which are shared along with it.

The screen changes when a time of day comes, when doses are marked and when the day turns,
so the tag is sent a few pictures a day.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from shelfkit.inkservices import InkApp

N_MEDS = 8
KEEP_DAYS = 14
EARLY_MIN = 30          # a time of day this close counts as due when marking
SAME_TAP_MIN = 2        # the tag's radio report and the phone's page, this close, are one tap
TAP_NOTE_MIN = 15       # how long the page says what a tap marked
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
SLOT_LABELS = {"am": "Morning", "noon": "Noon", "pm": "Evening", "bed": "Bedtime"}

app = InkApp("meds", title="Medicine reminders",
             description="A person's medicines for today, by time of day, with the date.",
             layout="layout.xml", icon="pill", spreads=True)
app.config_field("person", label="Name at the top", default="")
app.config_field("screen", label="Screen", type="choice", default="auto",
                 options=[("auto", "As set for the app"), ("portrait", "Portrait"),
                          ("landscape", "Landscape, extra-large print")],
                 help="Landscape: turn the tag sideways; the medicines are about twice as tall")
app.config_field("tap", label="A tap marks the due meds taken", type="toggle", default=True)
app.config_field("times", label="Times of day (name H:MM, comma separated)",
                 default="am 8:00, noon 12:00, pm 18:00, bed 21:00")
for _n in range(1, N_MEDS + 1):
    app.config_field(f"med{_n}", label=f"Medicine {_n}: name | doses (am 500 mg, pm 1 tab) | days",
                     default="")
app.event("taken", "Medicine taken")


class SettingError(ValueError):
    pass


# ── reading the settings ─────────────────────────────────────────────────────
def _clock(text: str) -> time | None:
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", text.strip().lower())
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    return time(h, mi) if h < 24 and mi < 60 else None


def parse_times(text: str) -> dict[str, time]:
    """"am 8:00, noon 12:00" -> {"am": 08:00, "noon": 12:00}."""
    out = {}
    for part in str(text or "").split(","):
        bits = part.split()
        if len(bits) >= 2:
            t = _clock(" ".join(bits[1:]))
            if t is not None:
                out[bits[0].lower()] = t
    return out


def parse_days(text: str):
    """A function date -> bool for the days part of a medicine line."""
    s = " ".join(str(text or "").lower().replace(",", " ").split())
    if s in ("", "daily", "every day", "everyday"):
        return lambda d: True
    if s == "weekdays":
        return lambda d: d.weekday() < 5
    if s == "weekends":
        return lambda d: d.weekday() >= 5
    m = re.fullmatch(r"every (\d+) days? from (\d{4}-\d{2}-\d{2})", s)
    if m:
        n, start = int(m.group(1)), date.fromisoformat(m.group(2))
        if n < 1:
            raise SettingError("every 0 days")
        return lambda d: (d - start).days % n == 0
    words = s.split()
    if all(w[:3] in WEEKDAYS for w in words):
        wanted = {WEEKDAYS.index(w[:3]) for w in words}
        return lambda d: d.weekday() in wanted
    if all(re.fullmatch(r"\d{1,2}(st|nd|rd|th)?", w) for w in words):
        wanted = {int(re.match(r"\d+", w).group()) for w in words}
        return lambda d: d.day in wanted
    raise SettingError(f"can't read the days {text.strip()!r}")


def parse_med(line: str, times: dict[str, time]) -> dict | None:
    """'Metformin | am 500 mg, pm 1000 mg | daily' -> {name, doses: [(slot, amount)], on}."""
    if not str(line or "").strip():
        return None
    parts = [p.strip() for p in line.split("|")]
    if len(parts) < 2 or not parts[0]:
        raise SettingError(f"needs name | doses: {line.strip()!r}")
    doses = []
    for d in parts[1].split(","):
        bits = d.split(None, 1)
        if not bits:
            continue
        slot = bits[0].lower()
        if slot not in times and _clock(slot) is None:
            raise SettingError(f"unknown time {bits[0]!r} in {parts[0]!r}")
        doses.append((slot, bits[1].strip() if len(bits) > 1 else ""))
    if not doses:
        raise SettingError(f"no doses for {parts[0]!r}")
    return {"name": parts[0], "doses": doses, "on": parse_days(parts[2] if len(parts) > 2 else "")}


def _screen_setting(config: dict) -> str | None:
    """The "screen" setting: "auto", "portrait", "landscape", or None when it can't be read."""
    v = str(config.get("screen") or "auto").strip().lower()
    return v if v in ("auto", "portrait", "landscape") else None


def _tap_setting(config: dict) -> bool | None:
    """The "tap" setting: True, False, or None when it can't be read (then taps do nothing)."""
    v = config.get("tap", True)
    if isinstance(v, bool):
        return v
    v = str(v).strip().lower()
    return True if v in ("yes", "on", "true", "1") else False if v in ("no", "off", "false", "0") \
        else None


def read_settings(config: dict) -> tuple[dict[str, time], list[dict], list[str]]:
    times = parse_times(config.get("times", ""))
    meds, errors = [], []
    if _screen_setting(config) is None:
        errors.append(f"screen: use auto, portrait or landscape, not {str(config.get('screen')).strip()!r}")
    if _tap_setting(config) is None:
        errors.append(f"tap: use yes or no, not {str(config.get('tap')).strip()!r}")
    for n in range(1, N_MEDS + 1):
        try:
            med = parse_med(config.get(f"med{n}", ""), times)
        except (SettingError, ValueError) as exc:
            errors.append(f"medicine {n}: {exc}")
            continue
        if med:
            meds.append(med)
    return times, meds, errors


# ── today's plan ─────────────────────────────────────────────────────────────
def _slot_time(slot: str, times: dict[str, time]) -> time:
    return times.get(slot) or _clock(slot) or time(0, 0)


def _slot_label(slot: str, times: dict[str, time]) -> str:
    t = _slot_time(slot, times)
    minutes = f":{t.minute:02d}" if t.minute else ""
    clock = f"{t.hour % 12 or 12}{minutes}{'am' if t.hour < 12 else 'pm'}"
    name = SLOT_LABELS.get(slot)
    return f"{name} {clock}" if name else clock


def plan(now: datetime, times: dict[str, time], meds: list[dict], taken: list[str]) -> list[dict]:
    """Today's times of day, in order, each with its doses and a state:
    "later" (still to come), "due" (has come, not taken) or "taken"."""
    today = now.date()
    slots: dict[str, list[str]] = {}
    for med in meds:
        if not med["on"](today):
            continue
        for slot, amount in med["doses"]:
            slots.setdefault(slot, []).append(f"{med['name']} {amount}".strip())
    out = []
    for slot in sorted(slots, key=lambda s: _slot_time(s, times)):
        if slot in taken:
            state = "taken"
        elif now.time() >= _slot_time(slot, times):
            state = "due"
        else:
            state = "later"
        out.append({"slot": slot, "label": _slot_label(slot, times), "state": state,
                    "short": _short(slot, times), "taken": state == "taken", "due": state == "due", "later": state == "later",
                    "meds": [{"text": t} for t in slots[slot]],
                    "meds_text": ", ".join(slots[slot])})
    return out


def _now(tag) -> datetime:
    now = tag.now
    return now.astimezone().replace(tzinfo=None) if now.tzinfo else now


def _taken_today(tag, today: date) -> list[str]:
    return list((tag.data.get("taken") or {}).get(today.isoformat(), []))


# ── the screen ───────────────────────────────────────────────────────────────
@app.data
def data(tag):
    now = _now(tag)
    times, meds, errors = read_settings(tag.config)
    slots = plan(now, times, meds, _taken_today(tag, now.date()))
    due = [s for s in slots if s["due"]]
    later = [s for s in slots if s["later"]]
    # In large print only what matters now: the times that are due, or else the next one.
    # The rest of the day is one short line each (the phone page has it all).
    focus = due or later[:1]
    rest = [s for s in later if s not in focus]
    done = [s for s in slots if s["taken"]]
    if errors:
        footer = "Check settings"
    elif not slots:
        footer = "No meds today"
    elif not focus:
        footer = "All done today"
    else:
        footer = ""
    # Landscape shows one time of day in big letters; the rest goes on one small line.
    later_txt = ("Later " + ", ".join(_short(s["slot"], times) for s in rest)) if rest else ""
    also = ("Also due " + ", ".join(_short(s["slot"], times) for s in focus[1:])) if len(due) > 1 else ""
    done_txt = ", ".join(_short(s["slot"], times) for s in done)
    return {"person": (tag.config.get("person") or "").strip() or (tag.alias or tag.hex_id),
            "big": [] if errors else focus[:1],
            "big_footer": footer if (errors or not focus) else "",
            "small": "" if errors else " · ".join(t for t in (done_txt, also, later_txt) if t),
            "date": f"{now:%a} {now:%b} {now.day}",
            "focus": focus, "any_due": bool(due), "also": "",
            "later": "Later " + ", ".join(_short(s["slot"], times) for s in rest)
                     if rest and not errors else "",
            "done": ", ".join(_short(s["slot"], times) for s in done),
            "footer": footer, "errors": bool(errors)}


def _short(slot: str, times: dict[str, time]) -> str:
    """'8am', '12pm', '2:30pm': a time of day in as few characters as possible."""
    t = _slot_time(slot, times)
    minutes = f":{t.minute:02d}" if t.minute else ""
    return f"{t.hour % 12 or 12}{minutes}{'am' if t.hour < 12 else 'pm'}"


@app.every(minutes=5)
def tick(tag):
    """Lets the screen follow the clock (a time of day coming, the day turning); logs a
    settings problem once, and forgets taken marks older than two weeks."""
    _, _, errors = read_settings(tag.config)
    msg = "; ".join(errors)
    if msg != tag.data.get("errors_logged", ""):
        if msg:
            tag.log(f"Settings: {msg}")
        tag.data["errors_logged"] = msg
    taken = tag.data.get("taken") or {}
    cutoff = (_now(tag).date() - timedelta(days=KEEP_DAYS)).isoformat()
    if any(k < cutoff for k in taken):
        tag.data["taken"] = {k: v for k, v in taken.items() if k >= cutoff}


# ── drawing: portrait or landscape, per tag ──────────────────────────────────
# Print sizes, largest first: (the panel's short side is at least this many px, the name or the
# landscape heading, the medicines, the small lines). A panel starts at its first row and steps down.
PORTRAIT_SIZES = [(400, 48, 40, 28), (400, 40, 32, 24), (250, 32, 24, 20), (250, 24, 18, 16),
                  (0, 20, 14, 12), (0, 16, 12, 11)]
LANDSCAPE_SIZES = [(400, 48, 72, 32), (400, 40, 48, 28), (400, 32, 32, 24), (400, 28, 24, 20), (250, 32, 48, 22), (0, 20, 28, 14)]    # these also shrink


def _ladder(landscape: bool, short_side: int) -> list[dict]:
    rows = LANDSCAPE_SIZES if landscape else PORTRAIT_SIZES
    return [{"head": h, "text": t, "small": s, "pad": 8 if h >= 40 else 5 if h >= 24 else 3}
            for least, h, t, s in rows if short_side >= least]


def _shorten(slot: dict, keep: int) -> dict:
    """The time of day with only its first medicines, and how many are left out."""
    meds = slot["meds"][:keep] + [{"text": f"+{len(slot['meds']) - keep} more"}]
    return {**slot, "meds": meds, "meds_text": ", ".join(m["text"] for m in meds)}


def _variants(d: dict, landscape: bool, short_side: int):
    """The screen's data in the ways to draw it, best first: everything in ever smaller print,
    then fewer times of day, then fewer medicines; each says what it leaves out."""
    ladder = _ladder(landscape, short_side)
    for z in ladder:
        yield {**d, "z": z}
    z, focus = ladder[-1], d["focus"]
    if not focus:
        return

    def also(keep):
        return "Also due " + ", ".join(s["short"] for s in focus[keep:]) if focus[keep:] else ""

    if not landscape:                           # landscape shows one time of day anyway
        for keep in range(len(focus) - 1, 0, -1):
            yield {**d, "z": z, "focus": focus[:keep], "also": also(keep)}
    for keep in range(len(focus[0]["meds"]) - 1, 0, -1):
        one = [_shorten(focus[0], keep)]
        yield {**d, "z": z, "focus": one, "big": one if d["big"] else [], "also": also(1)}


def _spread(tag, d: dict, landscape: bool, draw):
    """A set of tags: what this one shows of the day. The first is filled, the next goes on, all in
    the largest print in which everything fits. Each tag works out the same division by itself."""
    focus = [] if d["errors"] and landscape else d["focus"]
    units = [(slot, med) for slot in focus for med in slot["meds"]]
    ladders = [_ladder(landscape, min(p.width, p.height)) for p in tag.screens]

    def part(k: int, a: int, b: int) -> dict:
        slots = []
        for slot, med in units[a:b]:
            if not slots or slots[-1]["slot"] != slot["slot"]:
                slots.append({**slot, "meds": []})
            slots[-1]["meds"].append(med)
        for slot in slots:
            slot["meds_text"] = ", ".join(m["text"] for m in slot["meds"])
        footer = d["footer"] if k == 0 else "" if slots else "Nothing more now"
        out = {**d, "focus": slots, "footer": footer,
               "big": slots[:1] if not d["errors"] else [], "big_footer": "" if slots else footer,
               "done": d["done"] if k == 0 else "", "later": d["later"] if b >= len(units) else "",
               "also": "More on the next tag" if b < len(units) else ""}
        out["small"] = "" if d["errors"] else " · ".join(
            t for t in (out["done"], out["also"] or (
                "Also due " + ", ".join(s["short"] for s in slots[1:]) if slots[1:] else ""), out["later"]) if t)
        return out

    def divide(step: int) -> list[tuple[int, int]]:
        cuts, a = [], 0
        for k, ladder in enumerate(ladders):
            z, top = ladder[min(step, len(ladder) - 1)], len(units)
            if landscape:                       # one time of day per tag
                while top > a and units[top - 1][0]["slot"] != units[a][0]["slot"]:
                    top -= 1

            def fits(b: int) -> bool:
                return not draw({**part(k, a, b), "z": z}, tag.screens[k])[1]

            low, high = a, top                  # the most that fits: all of it, or by halves
            if low < high and not fits(high):
                while high - low > 1:
                    mid = (low + high) // 2
                    low, high = (mid, high) if fits(mid) else (low, mid)
                high = low
            cuts.append((a, high))
            a = high
        return cuts

    for step in range(max(map(len, ladders))):
        cuts = divide(step)
        if cuts[-1][1] == len(units):
            break
    me, (a, b) = tag.screen_index, cuts[tag.screen_index]
    if me == len(cuts) - 1 and b < len(units):  # even the last is full: say what is left out
        rest = part(me, a, len(units))
        return _variants(rest, landscape, min(tag.display.width, tag.display.height))
    ladder = ladders[me]
    return [{**part(me, a, b), "z": z} for z in ladder[min(step, len(ladder) - 1):]]


@app.render
def render(tag, canvas):
    """Draws layout.xml (portrait) or layout.landscape.xml (extra-large print), or the panel's own
    one (layout.landscape.480x800.xml). The tag's "screen" setting picks; left at auto, the
    canvas says which way the app is set to face."""
    from pathlib import Path

    from shelfkit import inklayout
    from shelfkit.inkservices.sdk import pick_layout
    from shelfkit.inkservices.screen import LayoutError, tag_view

    chosen = _screen_setting(tag.config)
    if chosen not in ("portrait", "landscape"):
        chosen = "landscape" if canvas.width > canvas.height else "portrait"
    name = "layout.landscape.xml" if chosen == "landscape" else "layout.xml"
    folder = Path(__file__).parent

    def draw(d, display):
        own = pick_layout(name, display, lambda n: (folder / n).is_file())
        source = (folder / own).read_text(encoding="utf-8")
        result = inklayout.render(source, d, tag=tag_view(tag), display=display.id,
                                  now=tag.now, shared=tag.shared, orientation=chosen)
        if not result.ok:
            raise LayoutError(result)
        return result, [x["msg"] for x in result.diagnostics if x["level"] == "warn"]

    d, landscape = data(tag), chosen == "landscape"
    variants = (_spread(tag, d, landscape, draw) if tag.screen_count > 1
                else _variants(d, landscape, min(canvas.width, canvas.height)))
    best, best_cuts = None, []
    for d in variants:
        result, cuts = draw(d, tag.display)
        if best is None or len(cuts) < len(best_cuts):
            best, best_cuts = result, cuts
        if not cuts:
            break
    for msg in best_cuts:                       # the host logs only the layouts it draws itself
        tag.log(f"layout warn: {msg}")
    canvas.image = best.image


# ── the phone page ───────────────────────────────────────────────────────────
@app.page
def page(tag):
    now = _now(tag)
    times, meds, errors = read_settings(tag.config)
    out = []
    tap = tag.data.get("last_tap") or {}
    if tap.get("at"):
        age = now - datetime.fromisoformat(tap["at"])
        if timedelta(0) <= age <= timedelta(minutes=TAP_NOTE_MIN):
            if not tap.get("slots"):
                out.append({"note": "Your tap found nothing due, so nothing was marked."})
            elif (tag.data.get("last_marked") or {}).get("at") == tap["at"]:
                out.append({"note": "Your tap marked " + ", ".join(
                    _slot_label(s, times) for s in tap["slots"]) + " taken. Undo is at the bottom."})
    out.append({"heading": "Today"})
    slots = plan(now, times, meds, _taken_today(tag, now.date()))
    for s in slots:
        mark = {"taken": "taken", "due": "due now", "later": "later"}[s["state"]]
        out.append((f"{s['label']} ({mark})", ", ".join(m["text"] for m in s["meds"])))
    if not slots:
        out.append("No medicines today.")
    tomorrow = plan(datetime.combine(now.date() + timedelta(days=1), time(0, 0)), times, meds, [])
    if tomorrow:
        out.append({"heading": "Tomorrow"})
        for s in tomorrow:
            out.append((s["label"], ", ".join(m["text"] for m in s["meds"])))
    for e in errors:
        out.append({"note": f"Settings: {e}"})
    return out


def mark_due(tag, how: str) -> list[str]:
    """Marks every time of day that has come (or comes within EARLY_MIN) as taken today.
    Returns the slots marked; remembers them for Undo and for the page's note."""
    now = _now(tag)
    times, meds, _ = read_settings(tag.config)
    soon = (datetime.combine(now.date(), now.time()) + timedelta(minutes=EARLY_MIN))
    soon = soon if soon.date() == now.date() else datetime.combine(now.date(), time(23, 59))
    due = [s["slot"] for s in plan(soon, times, meds, _taken_today(tag, now.date()))
           if s["due"]]
    if not due:
        tag.log("Nothing due to mark")
        return []
    taken = dict(tag.data.get("taken") or {})
    key = now.date().isoformat()
    taken[key] = list(taken.get(key, [])) + due
    tag.data["taken"] = taken
    tag.data["last_marked"] = {"day": key, "slots": due, "at": now.isoformat(), "how": how}
    tag.log(f"Taken ({how}): " + ", ".join(_slot_label(s, times) for s in due))
    tag.emit("taken", times=", ".join(_slot_label(s, times) for s in due), how=how)
    return due


def _today(tag) -> list[dict]:
    now = _now(tag)
    times, meds, _ = read_settings(tag.config)
    return plan(now, times, meds, _taken_today(tag, now.date()))


@app.sensor("Medicine due", type="yesno", id="due")
def is_due(tag):
    return any(s["due"] for s in _today(tag))


@app.sensor("Times left today", id="left")
def times_left(tag):
    return sum(not s["taken"] for s in _today(tag))


@app.on_tap         # the tag's own report over the radio: works without the phone page
@app.on_open        # and a phone that opens the page; both for one tap, in either order
def tapped(tag):
    if _tap_setting(tag.config) is not True:
        return
    now, last = _now(tag), tag.data.get("last_tap") or {}
    if last.get("at"):
        age = now - datetime.fromisoformat(last["at"])
        if timedelta(0) <= age < timedelta(minutes=SAME_TAP_MIN):
            return          # already handled; also keeps an Undo from being marked again
    tag.data["last_tap"] = {"at": now.isoformat(), "slots": mark_due(tag, "tap")}


@app.button("Took the due meds", id="took")
def took(tag):
    mark_due(tag, "button")


@app.button("Undo", id="undo")
def undo(tag):
    last = tag.data.get("last_marked")
    if not last:
        tag.log("Nothing to undo")
        return
    taken = dict(tag.data.get("taken") or {})
    left = [s for s in taken.get(last["day"], []) if s not in last["slots"]]
    taken[last["day"]] = left
    tag.data["taken"] = taken
    tag.data.pop("last_marked", None)
    tag.log("Undone: " + ", ".join(last["slots"]))

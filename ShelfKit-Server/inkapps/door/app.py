"""door - what to take with you, on the tag next to the front door.

Umbrella, coat, slippery roads, sun cream, bike lights: a few short notes worked out from the
forecast for the rest of today. In the evening it turns to tomorrow. Your own reminders for
certain days ("Mon Wed: gym bag") and one note left from a phone stand with them.

The forecast comes from Open-Meteo (https://open-meteo.com), free and without an API key.
Only the place's coordinates are sent there, rounded to about a kilometre.

Every picture costs the tag battery, so the notes use whole hours and no current
temperature: the screen changes only when the advice does, and not at night.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from shelfkit.inkservices import InkApp

app = InkApp("door", title="Door tag",
             description="What to take with you: umbrella, coat, sun cream, bike lights and your own reminders.",
             layout="layout.xml", icon="umbrella")
app.config_field("latitude", label="Latitude", type="number", min=-90, max=90, help="For example 52.09")
app.config_field("longitude", label="Longitude", type="number", min=-180, max=180, help="For example 5.12")
app.config_field("reminders", label="Your reminders", default="",
                 help="Days, a colon and what to take, with ; between them. "
                      "For example: Mon Wed: gym bag; weekdays: laptop; daily: keys")
app.config_field("bike", label="I go by bike", type="toggle", default=False,
                 help="Rain gear instead of an umbrella, and notes about lights and strong wind")
app.config_field("until", label="Show tomorrow from", type="time", default="21:00",
                 help="An evening time")
app.config_field("units", label="Temperature", type="choice", default="c",
                 options=[("c", "Celsius"), ("f", "Fahrenheit")])

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
CACHE_MINUTES = 25              # a little under the timer, so each run fetches once
MAX_AGE_HOURS = 12              # older than this, no advice is better than wrong advice
MORNING = 7                     # tomorrow's advice, and the night's, starts here
NOTE_LENGTH = 60
QUIET_UNTIL = 5                 # before this hour the screen stays as it was

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
FREEZING = (56, 57, 66, 67)     # WMO weather codes, as Open-Meteo reports them
SNOW = (71, 73, 75, 77, 85, 86)
THUNDER = (95, 96, 99)


# ── the forecast ───────────────────────────────────────────────────────────
def _place(tag):
    """(latitude, longitude) or None and the reason."""
    lat, lon = str(tag.config.get("latitude", "")).strip(), str(tag.config.get("longitude", "")).strip()
    if not lat or not lon:
        return None, "Set the latitude and longitude of your home for this tag on the Apps page."
    try:
        lat, lon = round(float(lat), 2), round(float(lon), 2)
    except ValueError:
        return None, "Latitude and longitude must be numbers, such as 52.09 and 5.12."
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None, "That latitude or longitude is off the globe."
    return (lat, lon), ""


def _kept(tag) -> dict:
    """The newest forecast for the tag's place, {} without one."""
    place, _ = _place(tag)
    return tag.shared.get("forecasts", {}).get(f"{place[0]},{place[1]}", {}) if place else {}


@app.on_tap
@app.every(minutes=30)
def update(tag):
    place, _ = _place(tag)
    if place is None:
        return
    now = tag.now.timestamp()
    forecasts = tag.shared.setdefault("forecasts", {})
    if not 0 <= now - _kept(tag).get("at", 0) < CACHE_MINUTES * 60:
        try:
            forecast = tag.fetch_json(FORECAST_URL, {
                "latitude": place[0], "longitude": place[1],
                "hourly": "apparent_temperature,precipitation,precipitation_probability,snowfall,"
                          "weather_code,wind_gusts_10m,uv_index",
                "daily": "sunset", "timezone": "auto", "forecast_days": 2})
        except Exception as exc:                     # the last forecast will do for a while
            tag.log(f"no new forecast: {exc}")
        else:
            forecasts[f"{place[0]},{place[1]}"] = {"at": now, "data": forecast}
            for old in [k for k, v in forecasts.items() if now - v["at"] > 86400]:
                del forecasts[old]                   # places no tag shows any more
    if not _asleep(tag):
        tag.data["screen"] = {"made_for": _made_for(tag), "shows": _screen(tag)}


def _local(tag, forecast: dict | None) -> datetime:
    """The time at the tag's place, without a zone: what the forecast's own times are in."""
    offset = (forecast or {}).get("utc_offset_seconds")
    if offset is None:
        return tag.now.replace(tzinfo=None)
    return datetime.fromtimestamp(tag.now.timestamp(), timezone(timedelta(seconds=offset))).replace(tzinfo=None)


def _hours(forecast: dict, start: datetime, end: datetime) -> list[dict]:
    """The hours from start to end. Rain, snow, gusts and UV in the forecast are about the hour
    *before* their time, so the hour from 8 to 9 takes those from 9, and its feel from 8."""
    h = forecast.get("hourly") or {}

    def at(name, i):
        values = h.get(name) or []
        return (values[i] if i < len(values) else None) or 0

    out = []
    for i, when in enumerate(h.get("time") or []):
        t = datetime.fromisoformat(when)
        if start <= t < end and i + 1 < len(h["time"]):
            out.append({"at": t, "feels": at("apparent_temperature", i), "rain": at("precipitation", i + 1),
                        "chance": at("precipitation_probability", i + 1), "snow": at("snowfall", i + 1),
                        "code": at("weather_code", i + 1), "gusts": at("wind_gusts_10m", i + 1),
                        "uv": at("uv_index", i + 1)})
    return out


# ── the notes ──────────────────────────────────────────────────────────────
def _clock(hour: int) -> str:
    return "midnight" if hour % 24 == 0 else f"{hour}:00"


def _when(hours: list[dict], hit) -> str:
    """The hours that hit, in a few words: "8:00-11:00", "from 15:00", "on and off", "all day"."""
    on = [i for i, h in enumerate(hours) if hit(h)]
    if len(on) >= 0.8 * len(hours):
        return "all day" if hours[0]["at"].hour <= 10 else "until late"
    if any(b - a > 2 for a, b in zip(on, on[1:])):       # one dry hour does not count
        return "on and off"
    first, last = hours[on[0]]["at"].hour, hours[on[-1]]["at"].hour + 1
    if on[0] == 0:
        return f"until {_clock(last)}"
    return f"from {_clock(first)}" if on[-1] == len(hours) - 1 else f"{_clock(first)}-{_clock(last)}"


def _wet(h: dict) -> bool:
    return (h["rain"] >= 0.2 and h["chance"] >= 50) or (h["rain"] >= 1 and h["chance"] >= 30)


def _note(icon: str, big: str, text: str, why: str, urgent: bool = False) -> dict:
    return {"icon": icon, "big": big, "text": text, "why": why, "urgent": urgent}


def _degrees(tag, celsius: float) -> str:
    return f"{round(celsius * 9 / 5 + 32)}°F" if tag.config.get("units") == "f" else f"{round(celsius)}°C"


def advice(tag, hours: list[dict], sunset: datetime | None) -> list[dict]:
    """The notes the weather asks for, the most important first."""
    if not hours:
        return []
    bike, out = bool(tag.config.get("bike")), []
    coldest, warmest = min(h["feels"] for h in hours), max(h["feels"] for h in hours)
    gusts = max(h["gusts"] for h in hours)

    def snowing(h):
        return h["snow"] >= 0.2 or h["code"] in SNOW and h["chance"] >= 50

    def icy(h):
        return h["code"] in FREEZING

    def thunder(h):
        return h["code"] in THUNDER

    if any(map(icy, hours)):
        out.append(_note("warning", "big-snow", "Slippery roads", f"Ice {_when(hours, icy)}", True))
    if gusts >= 75:
        out.append(_note("wind", "big-storm", "Storm: hold on", f"Gusts {_when(hours, lambda h: h['gusts'] >= 75)}", True))
    if any(map(thunder, hours)):
        out.append(_note("bolt", "big-storm", "Thunderstorm", _when(hours, thunder).capitalize(), True))
    if any(map(snowing, hours)):
        out.append(_note("snow", "big-snow", "Good boots", f"Snow {_when(hours, snowing)}", True))

    def raining(h):
        return _wet(h) and not snowing(h)

    if any(map(raining, hours)):
        take = "Rain gear" if bike else "Raincoat" if gusts >= 50 else "Umbrella"
        out.append(_note("umbrella", "big-rain", take, f"Rain {_when(hours, raining)}", True))
    if bike and 50 <= gusts < 75:
        out.append(_note("wind", "big-cloud", "Hard wind", f"Gusts {_when(hours, lambda h: h['gusts'] >= 50)}"))

    # the edge of the step, not the temperature itself: that changes every hour, and each change is a picture
    for limit, icon, big, wear in ((-5, "thermometer", "big-thermometer", "Hat, scarf, gloves"),
                                   (3, "thermometer", "big-thermometer", "Hat and gloves"),
                                   (10, "shirt", "big-thermometer", "Warm coat"), (16, "shirt", "big-partly", "Jacket")):
        if coldest <= limit:
            out.append(_note(icon, big, wear, f"{_degrees(tag, limit)} or colder"))
            break
    if warmest >= 27:
        out.append(_note("drop", "big-drop", "Bottle of water", f"{_degrees(tag, 27)} or more"))
    if max(h["uv"] for h in hours) >= 3:            # the WHO advises protection from 3
        out.append(_note("sun", "big-sun", "Sun cream", f"Sun {_when(hours, lambda h: h['uv'] >= 3)}"))
    if bike and sunset and sunset <= hours[-1]["at"]:
        out.append(_note("bike", "big-moon", "Bike lights", f"Dark from {sunset.hour}:{sunset:%M}" if hours[0]["at"] < sunset else "It is dark"))
    return out


def reminders(text: str, day: datetime) -> list[str]:
    """What "Mon Wed: gym bag; daily: keys" asks for on this day. Without days it is every day."""
    out = []
    for part in re.split(r"[;\n]", text or ""):
        days, colon, what = part.partition(":")
        words = [w for w in re.split(r"[\s,&]+", days.strip().lower()) if w and w != "and"]
        known = {w: {"daily": range(7), "weekdays": range(5), "weekend": (5, 6)}.get(
            w, [DAYS.index(w[:3])] if w[:3] in DAYS else None) for w in words}
        if not colon or not words or None in known.values():
            what, on = part, True                    # no days in front: the colon is part of the text
        else:
            on = any(day.weekday() in d for d in known.values())
        if on and what.strip():
            out.append(what.strip()[0].upper() + what.strip()[1:])
    return out


def view(tag) -> dict:
    """The day the tag is about, and its notes."""
    kept = _kept(tag)
    forecast = kept.get("data")
    now = _local(tag, forecast)
    try:
        turn = datetime.strptime(tag.config.get("until") or "21:00", "%H:%M").time()
    except ValueError:
        turn = datetime.strptime("21:00", "%H:%M").time()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow = turn.hour >= 12 and now.time() >= turn
    day = midnight + timedelta(days=1) if tomorrow else midnight
    # an hour that is nearly over no longer counts
    start = max(day + timedelta(hours=MORNING), (now + timedelta(minutes=15)).replace(minute=0, second=0, microsecond=0))
    end = day + timedelta(hours=22 if tomorrow else max(22, (turn.hour if turn.hour >= 12 else 23) + 2))
    out = {"day": day, "tomorrow": tomorrow, "now": now, "notes": [], "known": False}

    if forecast and 0 <= tag.now.timestamp() - kept["at"] < MAX_AGE_HOURS * 3600:
        hours = _hours(forecast, start, end)
        out["known"] = bool(hours)
        sunsets = [datetime.fromisoformat(s) for s in (forecast.get("daily") or {}).get("sunset") or []]
        out["notes"] += advice(tag, hours, next((s for s in sunsets if s.date() == day.date()), None))
    out["notes"] += [_note("bag", "big-bag", r, "") for r in reminders(tag.config.get("reminders"), day)]
    return out


def _asleep(tag) -> bool:
    return _local(tag, _kept(tag).get("data")).hour < QUIET_UNTIL


def _made_for(tag) -> list:
    return [dict(tag.config), tag.data.get("note") or ""]


def _screen(tag) -> dict:
    v = view(tag)
    day, notes = v["day"], v["notes"]
    return {"setup": False, "title": "Tomorrow" if v["tomorrow"] else "Today",
            "day": f"{day:%a} {day.day}", "long_day": f"{day:%A} {day.day} {day:%B}",
            "first": notes[0] if notes else None, "rest": notes[1:], "note": tag.data.get("note") or "",
            "calm": not notes and v["known"], "unknown": not v["known"]}


@app.data
def data(tag):
    place, why = _place(tag)
    if place is None:
        return {"setup": True, "why": why, "rest": []}
    last = tag.data.get("screen") or {}
    if _asleep(tag) and last.get("made_for") == _made_for(tag):
        shows = last["shows"]                        # nobody reads it at night: no picture for it
    else:
        shows = _screen(tag)
    side = min(tag.display.width, tag.display.height)
    room = (4 if side >= 400 else 3 if side >= 150 else 2) - (2 if shows["note"] else 0)
    if len(shows["rest"]) > room and not shows["note"]:
        room -= 1                                    # for the line that says how many more
    return {**shows, "rest": shows["rest"][:room], "more": max(0, len(shows["rest"]) - room)}


# ── the phone page and the smart home ──────────────────────────────────────
@app.page
def page(tag):
    place, why = _place(tag)
    if place is None:
        return [why]
    v = view(tag)
    out = [{"heading": f"{'Tomorrow' if v['tomorrow'] else 'Today'}, {v['day']:%A}"}]
    if tag.data.get("note"):
        out.append(("Note", tag.data["note"]))
    out += [(n["text"], n["why"] or "Your reminder") for n in v["notes"]]
    if not v["known"]:
        out.append("There is no recent forecast, so there is no advice about the weather.")
    elif not v["notes"]:
        out.append("Nothing special to take with you.")
    if _kept(tag):
        made = datetime.fromtimestamp(_kept(tag)["at"])
        out.append({"note": f"Forecast by Open-Meteo.com, fetched {made:%a %H:%M}"})
    return out


@app.text_input("Leave a note", placeholder="Back at six, dinner is in the fridge", id="note")
def leave_note(tag, text):
    tag.data["note"] = " ".join(text.split())[:NOTE_LENGTH]


@app.button("Clear the note", id="clear")
def clear_note(tag):
    tag.data.pop("note", None)


def _weather(tag, icon: str):
    v = view(tag) if _place(tag)[0] else {"known": False}
    return any(n["icon"] == icon for n in v["notes"]) if v["known"] else None


@app.sensor("Rain expected", type="yesno", id="rain")
def rain(tag):
    return _weather(tag, "umbrella")


@app.sensor("Slippery roads", type="yesno", id="slippery")
def slippery(tag):
    return _weather(tag, "warning")


@app.sensor("Advice", type="text", id="advice")
def advice_text(tag):
    return ", ".join(n["text"] for n in view(tag)["notes"]) or "Nothing special" if _place(tag)[0] else None

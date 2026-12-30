"""climate - the temperature now, the humidity, and a line for the last 24 hours.

The two readings are ordinary settings. Link them (Apps > the tag > settings > Link) to a Home
Assistant sensor, an MQTT topic or a web address, and they follow it. Humidity may stay empty.

Every picture costs a coin cell something, and a thermometer never quite stands still, so the
app looks every 5 minutes but gives the tag a new picture only:

  * when it moved a whole degree, or 3 points of humidity, and the last picture is at least
    30 minutes old (setting "Minutes between redraws");
  * otherwise every 2 hours, to move the line on;
  * when the tag is tapped.

That is why it keeps its own log and not tag.keep(), which draws again at every step. The line
starts empty and fills in 24 hours: nothing is read back from the smart home.

A linked sensor that goes silent keeps its last value here. An app can't see that; the server
says so in its Logs after an hour.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta

from shelfkit import series
from shelfkit.inkservices import InkApp

app = InkApp("climate", title="Temperature",
             description="Temperature and humidity now, and the last 24 hours.",
             layout="layout.xml", icon="thermometer")
app.config_field("title", label="Name at the top", default="Temperature")
app.config_field("temp", label="Temperature", type="number", default="",
                 help="Link this to a sensor")
app.config_field("humidity", label="Humidity in %", type="number", default="",
                 help="Link this to a sensor, or leave it empty")
app.config_field("unit", label="Degrees", type="choice", default="C",
                 options=[("C", "Celsius"), ("F", "Fahrenheit")])
app.config_field("clock", label="Clock", type="choice", default="24",
                 options=[("24", "24 hours"), ("12", "am and pm")])
app.config_field("every", label="Minutes between redraws", type="number", default="30", min=5, max=720)

STEP = 30                               # minutes between two points of the line
POINTS = 49                             # 24 hours, both ends included
LINE_EVERY = timedelta(hours=2)


def number(value) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def whole(v: float) -> int:
    return math.floor(v + 0.5)


def snapshot(tag) -> dict | None:
    """What the screen would show now, or None without a temperature."""
    temp = number(tag.config.get("temp"))
    if temp is None:
        return None
    line = series.read(tag.data.get("log"), tag.now.timestamp(), POINTS, STEP)
    return {"temp": temp, "humidity": number(tag.config.get("humidity")),
            "at": tag.now.isoformat(), "line": line[:-1] + [temp]}


def worth_a_picture(old: dict | None, new: dict, every: timedelta) -> bool:
    if not old:
        return True
    age = datetime.fromisoformat(new["at"]) - datetime.fromisoformat(old["at"])
    if age >= LINE_EVERY or age < timedelta(0):     # or the clock was set back
        return True
    if (old["humidity"] is None) != (new["humidity"] is None):
        return True
    return age >= every and (
        abs(new["temp"] - old["temp"]) >= 1
        or new["humidity"] is not None and abs(new["humidity"] - old["humidity"]) >= 3)


def look(tag, force: bool = False) -> None:
    temp = number(tag.config.get("temp"))
    if temp is None:
        return                                      # keeps what it shows
    tag.data["log"] = series.add(tag.data.get("log"), temp, tag.now.timestamp(), POINTS, STEP)
    new, every = snapshot(tag), timedelta(minutes=number(tag.config.get("every")) or 30)
    if force or worth_a_picture(tag.data.get("shown"), new, every):
        tag.data["shown"] = new


@app.every(minutes=5)
def tick(tag):
    look(tag)


@app.on_tap
def tapped(tag):
    look(tag, force=True)


# ── the screen ───────────────────────────────────────────────────────────────
def clock(tag, t: datetime) -> str:
    return t.strftime("%I:%M %p").lstrip("0") if tag.config.get("clock") == "12" else t.strftime("%H:%M")


def hour(tag, h: int) -> str:
    if tag.config.get("clock") != "12":
        return f"{h}h"            # "18:00" has no room on the 2.2" and 2.6"
    return "noon" if h == 12 else f"{h % 12 or 12}{'a' if h < 12 else 'p'}"


def labels(tag, end: datetime) -> list[str]:
    """Under the first point of each quarter of the day."""
    end = end.replace(minute=end.minute // STEP * STEP, second=0, microsecond=0)
    times = [end - timedelta(minutes=STEP * k) for k in range(POINTS - 1, -1, -1)]
    return [hour(tag, t.hour) if t.hour % 6 == 0 and t.minute == 0 else "" for t in times]


@app.data
def data(tag):
    title = str(tag.config.get("title") or "Temperature")
    s = tag.data.get("shown") or snapshot(tag)      # just set up: don't wait for the timer
    if not s:
        return {"title": title, "ready": False, "line": False,
                "why": "Link the temperature to a sensor: Apps, this tag, settings"}
    at = datetime.fromisoformat(s["at"])
    nums = [v for v in s["line"] if v is not None]
    return {"title": title, "ready": True, "temp": whole(s["temp"]),
            "humidity": None if s["humidity"] is None else whole(s["humidity"]),
            "at": clock(tag, at), "line": len(nums) >= 4, "values": s["line"], "labels": labels(tag, at),
            "lo": math.floor(min(nums)), "hi": max(math.ceil(max(nums)), math.floor(min(nums)) + 1),
            "low": whole(min(nums)), "high": whole(max(nums))}


@app.page
def page(tag):
    s = tag.data.get("shown") or snapshot(tag)
    if not s:
        return []
    unit, nums = "°" + str(tag.config.get("unit") or "C"), [v for v in s["line"] if v is not None]
    out = [("Temperature", f"{s['temp']:.1f} {unit}")]
    if s["humidity"] is not None:
        out.append(("Humidity", f"{s['humidity']:.0f}%"))
    return out + [("Shown since", clock(tag, datetime.fromisoformat(s["at"]))),
                  ("Highest in 24 hours", f"{max(nums):.1f} {unit}"),
                  ("Lowest in 24 hours", f"{min(nums):.1f} {unit}")]

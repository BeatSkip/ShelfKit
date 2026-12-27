"""The standard setup: what a visitor finds the first time, and after "Reset demo".

It is not a recording. The tags get their screens through the server's own queue, in a past that
takes a second or two: see turns.past().
"""

from __future__ import annotations

import json
import random
from datetime import date, timedelta

from . import turns
from .tag import CALLISTO, GANYMEDE, Tag

DAY = 86400.0


def tags() -> tuple[list[Tag], list[Tag]]:
    """(ours, a stranger's)"""
    return [
        Tag(0xB0CD, "Kitchen", 3.02),
        Tag(0x5C1E, "Medicine", 2.96),
        Tag(0x4F97, "Pills", 2.93),
        Tag(0x7A20, "Desk", 2.99),
        Tag(0x2A31, "Hallway", 2.47),
        Tag(0x18F3, "Shed", 2.79),
        Tag(0x5E08, "Garage", 2.84, fw="1.1.1-82"),
        Tag(0x3BD7, "Apples", 2.98, CALLISTO),
        Tag(0x3C12, "Bread", 2.88, CALLISTO),
        Tag(0x6C87, "Living room", 3.01, GANYMEDE),
        Tag(0x71E4, "Office", 2.93, GANYMEDE),
    ], [Tag(0xD15C, "New tag", 3.04)]


SHELVES = {"1": "Home", "2": "Around the house", "3": "Shop", "4": "Big ones"}
PLACES = [["B0CD", "5C1E", "4F97", "7A20"], ["2A31", "5E08", "18F3"], ["3BD7", "3C12"], ["6C87", "71E4"]]

TEMPERATURE = """<screen orientation="landscape" padding="8" gap="4">
  <row justify="between"><text size="18" bold="true">{{ data.room }}</text><icon name="thermometer"/></row>
  <line/>
  <text size="64" bold="true">{{ data.temp }}°</text>
  <spacer h="fill"/>
  <row justify="between"><text size="14">Humidity {{ data.humidity }}%</text>
    <text if="data.note" size="14" color="red">{{ data.note }}</text></row>
</screen>"""
PRICE = """<screen orientation="landscape" padding="6" gap="2">
  <text size="18" bold="true" fit="shrink">{{ data.product }}</text>
  <text size="11">{{ data.unit }}</text>
  <spacer h="fill"/>
  <row justify="between" align="end">
    <stack if="data.offer" bg="red" padding="4 6"><text size="14" bold="true" color="white">{{ data.offer }}</text></stack>
    <text size="40" bold="true">{{ data.price }}</text>
  </row>
</screen>"""
ROOM = """<screen orientation="landscape" padding="24" gap="14">
  <row justify="between" align="center">
    <text size="48" bold="true">{{ data.room }}</text>
    <stack bg="{{ data.busy ? 'red' : 'yellow' }}" padding="8 18">
      <text size="28" bold="true" color="{{ data.busy ? 'white' : 'black' }}">{{ data.busy ? 'Occupied' : 'Free' }}</text>
    </stack>
  </row>
  <line width="3"/>
  <text size="36" bold="true">{{ data.first }}</text>
  <text size="28">{{ data.second }}</text>
  <text size="28">{{ data.third }}</text>
  <spacer h="fill"/>
  <stack bg="yellow" padding="8 14"><text size="22">{{ data.note }}</text></stack>
</screen>"""


DINNERS = {"Monday": "Lentil soup with bread", "Tuesday": "Pasta with tomato and basil",
           "Wednesday": "Vegetable curry, rice", "Thursday": "Leftovers", "Friday": "Homemade pizza",
           "Saturday": "Sam cooks: surprise", "Sunday": "Roast vegetables, couscous"}
DINNER = """<screen orientation="landscape" padding="16" gap="6">
  <row bg="red" padding="8 16" justify="between" align="center">
    <text size="36" bold="true" color="white">Dinner this week</text><icon name="big-mug" color="white"/>
  </row>
""" + "".join(f"""  <row gap="16" padding="6 12" align="center" bg="{{{{ data.today == '{day}' ? 'yellow' : 'white' }}}}">
    <text w="180" size="24" bold="true">{day}</text><text w="fill" size="24">{{{{ data.{day.lower()} }}}}</text>
  </row>
""" for day in DINNERS) + "</screen>"


def _var(name: str, default, kind: str = "text", label: str = "") -> dict:
    return {"name": name, "label": label or name.capitalize(), "type": kind, "default": default}


def forecast(_url: str = "", _params: dict | None = None, _timeout: float = 0) -> dict:
    """Weather that could be real, for when Open-Meteo can't be reached."""
    days = [(date.today() + timedelta(days=n)).isoformat() for n in range(3)]
    hours = range(48)
    return {"current": {"temperature_2m": 18.4, "weather_code": 2, "wind_speed_10m": 12, "is_day": 1},
            "daily": {"time": days, "weather_code": [2, 61, 0], "temperature_2m_max": [20.1, 17.2, 22.0],
                      "temperature_2m_min": [11.3, 12.1, 10.4],
                      "sunset": [f"{day}T18:40" for day in days]},
            # rain from 15:00 to 18:00, for the door app
            "hourly": {"time": [f"{days[n // 24]}T{n % 24:02d}:00" for n in hours],
                       "apparent_temperature": [9 + min(n % 24, 24 - n % 24) for n in hours],
                       "precipitation": [1.1 if 15 < n % 24 <= 18 else 0 for n in hours],
                       "precipitation_probability": [75 if 15 < n % 24 <= 18 else 10 for n in hours],
                       "snowfall": [0] * 48, "weather_code": [61 if 15 < n % 24 <= 18 else 2 for n in hours],
                       "wind_gusts_10m": [22] * 48, "uv_index": [2 if 10 < n % 24 < 16 else 0 for n in hours]}}


def history(app, ours: list[Tag]) -> None:
    """Thirty days of readings, for Diagnostics."""
    noise, end, rows, reports = random.Random(7), turns.wall(), [], []
    for tag in ours:
        used = 0.03 + noise.random() * 0.05
        reports.append((f"{tag.addr:04X}", end - 30 * DAY, tag.fw, 9, 60))
        for n in range(30 * 8):
            at = end - 30 * DAY + n * 3 * 3600 + noise.random() * 600
            volts = tag.volts + used * (1 - n / 240) + noise.gauss(0, 0.004)
            rows.append((f"{tag.addr:04X}", at, round(volts * 256), tag.fw, round(20 + 2 * noise.random())))
    db = app.store._db
    db.executemany("INSERT INTO voltage(hex_id, at, raw, fw, temp) VALUES(?,?,?,?,?)", rows)
    db.executemany("INSERT INTO fw_reports(hex_id, at, version, avg_ua, uptime_s) VALUES(?,?,?,?,?)", reports)
    db.commit()


def seed(world) -> None:
    app, host, templates = world.app, world.host, world.app.templates

    def done(what: dict) -> None:
        if not what.get("ok", True):
            raise RuntimeError(f"standard setup: {what}")

    def template(name: str, display: str, layout: str, variables: list) -> str:
        return templates.save({"name": name, "display": display, "layout": layout, "variables": variables})["id"]

    def show(template_id: str, hex_id: str, values: dict) -> None:
        done(templates.apply([hex_id], template_id, values)[hex_id])

    history(app, world.tags[:-1])
    app.set_layout([{"hex": hex_id, "grid_row": row, "grid_col": col}
                    for row, ids in enumerate(PLACES, 1) for col, hex_id in enumerate(ids, 1)], SHELVES)
    room = template("Temperature", "vusion-2.6-bwr", TEMPERATURE, [
        _var("room", "Kitchen"), _var("temp", "21.4", label="Temperature"), _var("humidity", "48"), _var("note", "")])
    price = template("Price", "vusion-2.2-bwr", PRICE, [
        _var("product", "Elstar apples"), _var("unit", "per kg"), _var("price", "€2.49"), _var("offer", "")])
    meeting = template("Meeting room", "vusion-7.4-bwry", ROOM, [
        _var("room", "Meeting room"), _var("busy", False, "bool", "Occupied"), _var("first", ""), _var("second", ""),
        _var("third", ""), _var("note", "")])

    dinner = template("Dinner", "vusion-7.4-bwry", DINNER, [
        {**_var("today", "Monday", "choice"), "options": list(DINNERS)}, *(_var(day.lower(), "") for day in DINNERS)])

    # two days ago: the last that was heard of the shed
    world.pass_time(20)
    show(room, "18F3", {"room": "Shed", "temp": "9.8", "humidity": "71", "note": "Close the door"})
    world.until_idle()
    world.tag(0x18F3).away = True

    # and what the others have been doing just now
    turns.past(600)
    world.pass_time(5)
    show(room, "B0CD", {"room": "Kitchen", "temp": "21.4", "humidity": "48"})
    show(price, "3BD7", {"product": "Elstar apples", "unit": "per kg", "price": "€2.49"})
    show(price, "3C12", {"product": "Sourdough bread", "unit": "800 g", "price": "€3.95", "offer": "2 for €7"})
    show(meeting, "71E4", {"room": "Meeting room", "busy": True, "first": "Now: Planning, until 11:00",
                           "second": "11:30  Interview", "third": "14:00  Design review",
                           "note": "Free between 12:30 and 14:00"})
    show(dinner, "6C87", {"today": list(DINNERS)[date.today().weekday()],
                          **{day.lower(): meal for day, meal in DINNERS.items()}})
    done(host.bind("4F97", "pill", {"pack_start": (date.today() - timedelta(days=9)).isoformat()}))
    done(host.bind("5C1E", "meds", {"person": "Sam", "med1": "Vitamin D | am 1000 IU",
                                    "med2": "Metformin | am 500 mg, pm 1000 mg", "med3": "Magnesium | bed 1 tab"}))
    done(host.bind("2A31", "plant", {"name": "Monstera", "days": "7", "winter_days": "7"}))
    done(host.run_action("2A31", "on", "5 days ago"))       # nearly due: a tap makes it stand up
    done(host.bind("7A20", "weather", {"place": "Amsterdam", "latitude": "52.37", "longitude": "4.90"}))
    done(app.enqueue("service", 0x5E08, "service label"))
    world.until_idle()
    done(app.tagkeys.queue(0x4F97, show=False))
    world.until_idle()

    # a tap opens a tag's own page
    for tag in world.tags[:-1]:
        link = world.link(tag)
        app.store.update_tag(f"{tag.addr:04X}", nfc_url=link, nfc_at=turns.wall())
        app.tag_meta[tag.addr]["nfc_url"] = link
    turns.now()
    # still waiting for the shed to come back
    show(room, "18F3", {"temp": "7.2"})


def as_json(world) -> bytes:
    return json.dumps({"v": 1, "real_pace": world.real_pace, "hubs": {p: h.radio for p, h in world.hubs.items()},
                       "tags": [t.save() for t in world.tags]}).encode()

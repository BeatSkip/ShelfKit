"""What a tag looks like on MQTT: pure functions, no connection.

One retained message per tag, in Home Assistant's device discovery format
(https://www.home-assistant.io/integrations/mqtt/#device-discovery-payload). Gladys reads the
same message but knows fewer kinds of entity, keeps numbers only, and its value templates do
nothing beyond `{{ value_json.name }}`. So everything it can use is written that way.

`tag` is the dict that service.Integrations._tags() makes.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

EVENT_TYPES = ["tap", "button"]
TEXT_MAX = 255          # Home Assistant's limit for a text entity; the set topic takes more
ORIGIN = {"name": "ShelfKit", "url": "https://github.com/BeatSkip/ShelfKit"}


def tag_topic(prefix: str, hex_id: str, leaf: str) -> str:
    return f"{prefix}/tag/{hex_id}/{leaf}"


def config_topic(discovery_prefix: str, uid: str) -> str:
    return f"{discovery_prefix}/device/shelfkit_{uid}/config"


def _field(var: dict) -> dict:
    """A template variable as an entity."""
    path = f"value_json.{var['name']}"
    # an empty field is "None", which Home Assistant shows as unknown
    blank = "{{ %s if %s != '' else None }}" % (path, path)
    kind = var["type"]
    if kind == "bool":
        return {"p": "switch", "value_template": "{{ %s }}" % path}
    if kind == "number":
        return {"p": "number", "min": -1000000, "max": 1000000, "step": 0.01, "mode": "box",
                "value_template": blank}
    if kind == "choice":
        return {"p": "select", "options": var["options"], "value_template": blank}
    if kind == "date":
        return {"p": "date", "value_template": blank}
    return {"p": "text", "max": TEXT_MAX, "value_template": "{{ %s[:%d] }}" % (path, TEXT_MAX)}


def _path(name: str) -> str:
    """Gladys only knows the first form."""
    return f"value_json.{name}" if re.fullmatch(r"[A-Za-z_]\w*", name, re.ASCII) else f"value_json[{json.dumps(name)}]"


def option_names(options: list) -> dict[str, str]:
    """{value: what a person sees} of a choice; the values themselves where names could be
    taken for another option."""
    names = {value: label for value, label in options}
    if len(set(names.values())) < len(names) or any(n in names and n != v for v, n in names.items()):
        return {v: v for v in names}
    return names


def _setting(field: dict) -> dict:
    """A setting of an app as an entity."""
    path, kind = _path(field["key"]), field["type"]
    blank = "{{ %s if %s != '' else None }}" % (path, path)
    if kind == "toggle":
        return {"p": "switch", "value_template": "{{ %s }}" % path}
    if kind == "number":
        out = {"p": "number", "mode": "box", "value_template": blank,
               "min": -1000000 if field["min"] is None else field["min"],
               "max": 1000000 if field["max"] is None else field["max"],
               "step": max(field["step"] or 0.01, 0.001)}
        return out if out["min"] < out["max"] else {"p": "text", "value_template": "{{ %s }}" % path}
    if kind == "choice":
        names = option_names(field["options"])
        return {"p": "select", "options": list(names.values()),
                "value_template": "{{ %s.get(%s) }}" % (json.dumps(names), path)}
    if kind == "date":
        return {"p": "date", "value_template": blank}
    # a time of day is text such as 20:00: not every Home Assistant has time over MQTT
    return {"p": "text", "max": TEXT_MAX, "value_template": "{{ %s[:%d] }}" % (path, TEXT_MAX)}


def _app(app: dict, topic, reachable: dict, server: dict) -> dict[str, dict]:
    """What a shared app offers. The app's id is in every key: another app on the tag can use
    the same name for another kind of entity."""
    out = {}
    for s in app["sensors"]:
        item = {"p": "sensor", "name": s["label"], "state_topic": topic("sensors"),
                "value_template": "{{ %s }}" % _path(s["id"]), **reachable}
        if s["type"] == "yesno":
            item["p"] = "binary_sensor"
        elif s["type"] == "number":
            item["state_class"] = "measurement"
            if s["unit"]:
                item["unit_of_measurement"] = s["unit"]
        out[f"sensor_{app['id']}_{s['id']}"] = item
    for e in app["events"]:
        out[f"event_{app['id']}_{e['id']}"] = {
            "p": "event", "name": e["label"], "event_types": [e["id"]],
            "state_topic": topic(f"event/{e['id']}"), "availability": [server]}
    for c in app["controls"]:
        item = {"p": "button", "name": c["label"], "command_topic": topic(f"do/{c['id']}"), **reachable}
        if c["kind"] == "text":
            item.update(p="text", max=TEXT_MAX)
        out[f"do_{app['id']}_{c['id']}"] = item
    for f in app["settings"]:
        out[f"set_{app['id']}_{f['key']}"] = {
            **_setting(f), "name": f["label"], "state_topic": topic("values"),
            "command_topic": topic(f"set/{f['key']}"), "entity_category": "config", **reachable}
    return out


def components(tag: dict, prefix: str) -> dict[str, dict]:
    """{key: component} for everything this tag has."""
    def topic(leaf: str) -> str:
        return tag_topic(prefix, tag["hex"], leaf)

    server = {"topic": f"{prefix}/status"}
    reachable = {"availability": [server, {"topic": topic("availability")}], "availability_mode": "all"}
    state = {"state_topic": topic("state"), **reachable}
    diag = {"entity_category": "diagnostic"}

    out = {
        "battery": {"p": "sensor", "name": "Battery", "device_class": "battery", "state_class": "measurement",
                    "unit_of_measurement": "%", "value_template": "{{ value_json.battery }}", **state, **diag},
        "voltage": {"p": "sensor", "name": "Battery voltage", "device_class": "voltage",
                    "state_class": "measurement", "unit_of_measurement": "V",
                    "suggested_display_precision": 2,
                    "value_template": "{{ value_json.voltage }}", **state, **diag},
        "rssi": {"p": "sensor", "name": "Signal", "device_class": "signal_strength",
                 "state_class": "measurement", "unit_of_measurement": "dBm",
                 "value_template": "{{ value_json.rssi }}", **state, **diag},
        "last_seen": {"p": "sensor", "name": "Last check-in", "device_class": "timestamp",
                      "value_template": "{{ value_json.last_seen }}", **state, **diag},
        "firmware": {"p": "sensor", "name": "Firmware", "value_template": "{{ value_json.firmware }}",
                     **state, **diag},
        "screen": {"p": "sensor", "name": "Shows", "value_template": "{{ value_json.screen }}", **state},
        "picture": {"p": "sensor", "name": "Picture", "value_template": "{{ value_json.picture }}",
                    **state, **diag},
        # only the server has to be there for this one, so it can say that the tag is not
        "online": {"p": "binary_sensor", "name": "Checking in", "device_class": "connectivity",
                   "state_topic": topic("availability"), "payload_on": "online", "payload_off": "offline",
                   "availability": [server], **diag},
    }
    if tag["temp"] is not None:
        out["temperature"] = {"p": "sensor", "name": "Temperature", "device_class": "temperature",
                              "state_class": "measurement", "unit_of_measurement": "°C",
                              "value_template": "{{ value_json.temperature }}", **state, **diag}
    if tag["taps"] or tag["buttons"]:
        out["event"] = {"p": "event", "name": "Tapped", "event_types": EVENT_TYPES,
                        "state_topic": topic("event"), "availability": [server]}
    if tag["owner"]:
        out["refresh"] = {"p": "button", "name": "Refresh", "command_topic": topic("refresh"),
                          "entity_category": "config", **reachable}
    if tag["image"]:
        out["image"] = {"p": "image", "name": "Screen", "image_topic": topic("image"),
                        "content_type": "image/png", "availability": [server]}
    for var in tag["fields"]:
        item = {**_field(var), "name": var["label"], "state_topic": topic("values"), **reachable}
        if var["linked"]:
            # it follows something else, so it can be seen but not set
            kind = item["p"]
            item = {k: v for k, v in item.items()
                    if k not in ("min", "max", "step", "mode", "options")}
            item["p"] = "binary_sensor" if kind == "switch" else "sensor"
            if kind == "number":
                item["state_class"] = "measurement"
        else:
            item["command_topic"] = topic(f"set/{var['name']}")
        # another key, because an entity can't change its kind
        out[f"{'link' if var['linked'] else 'field'}_{var['name']}"] = item
    if tag["app"]:
        out.update(_app(tag["app"], topic, reachable, server))
    for key, item in out.items():
        item["unique_id"] = f"shelfkit_{tag['uid']}_{key}"
    return out


def device(tag: dict, prefix: str, gone: dict[str, str] | None = None) -> dict:
    """The discovery message. `gone` are {key: platform} of entities it no longer has: Home
    Assistant removes one when it is sent with nothing but its platform."""
    info = {"identifiers": [f"shelfkit_{tag['uid']}"], "name": tag["alias"] or f"Tag {tag['hex']}",
            "manufacturer": "ShelfKit", "serial_number": tag["hex"]}
    if tag["model"]:
        info["model"] = tag["model"]
    if tag["fw"]:
        info["sw_version"] = tag["fw"]
    cmps = components(tag, prefix)
    for key, platform in (gone or {}).items():
        cmps[key] = {"p": platform}
    return {"device": info, "origin": ORIGIN, "components": cmps}


def state(tag: dict) -> dict:
    seen = tag["seen_at"]
    return {"battery": tag["percent"], "voltage": tag["volts"], "rssi": tag["rssi"],
            "temperature": tag["temp"],
            "last_seen": datetime.fromtimestamp(int(seen), timezone.utc).isoformat() if seen else None,
            "firmware": tag["fw"], "screen": tag["screen"], "picture": tag["picture"]}


def values(tag: dict) -> dict:
    """The template's values, or the app's settings."""
    if tag["app"]:
        return {f["key"]: _said(f["value"]) for f in tag["app"]["settings"]}
    return {v["name"]: _said(v["value"]) for v in tag["fields"]}


def sensors(tag: dict) -> dict:
    return {s["id"]: _said(s["value"]) for s in tag["app"]["sensors"]} if tag["app"] else {}


def _said(value):
    """Yes and no are ON and OFF, what a switch wants to hear."""
    return ("ON" if value else "OFF") if isinstance(value, bool) else value


def dumps(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

"""Linked fields that follow an MQTT topic or a web address: reading them, and picking one value
out of what they hold. Home Assistant has its own file.

A path is a list of keys and positions, ["sensors", 0, "temp"]; [] is the whole message.
"""

from __future__ import annotations

import json
from urllib.parse import urlparse

from .homeassistant import SourceError, _no_redirect_cls

MAX_BYTES = 2_000_000
MAX_CHOICES = 300
EVERY_MIN = (15, 60, 360, 1440)         # how often a web address may be read


def clean_link_url(raw) -> str:
    text = str(raw or "").strip()
    if text and "://" not in text:
        text = "https://" + text
    try:
        parts = urlparse(text)
        parts.port                      # raises on a bad one
    except ValueError:
        parts = urlparse("")
    if (parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc
            or len(text) > 1000 or any(c <= " " for c in text)):
        raise SourceError("the web address looks like https://example.com/data.json")
    return parts._replace(fragment="").geturl()


def clean_topic(raw, own_prefix: str) -> str:
    topic = str(raw or "").strip()
    if not topic or len(topic) > 300 or any(c in topic for c in "+#\0"):
        raise SourceError("enter one topic, such as zigbee2mqtt/window (no + or #)")
    if topic.startswith(own_prefix + "/"):
        raise SourceError("that topic is ShelfKit's own")
    return topic


def clean_path(raw) -> list:
    """From the picker a list; typed by hand 'sensors.0.temp'."""
    if raw in (None, ""):
        return []
    parts = raw if isinstance(raw, list) else [p for p in str(raw).split(".") if p]
    if len(parts) > 20 or not all(isinstance(p, (str, int)) and len(str(p)) <= 200 for p in parts):
        raise SourceError("that is not a place in the message")
    return parts


def read(raw: bytes):
    """A message as a value: JSON when it is that, else its text."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SourceError("the answer is not text") from None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return text.strip()


def pick(value, path: list, lists: bool = False):
    """One value out of a message, or with `lists` a whole list."""
    for key in path:
        if isinstance(value, dict) and str(key) in value:
            value = value[str(key)]
        elif isinstance(value, list) and str(key).isdigit() and int(key) < len(value):
            value = value[int(key)]
        else:
            raise SourceError(f"has no {'.'.join(map(str, path))} right now")
    if isinstance(value, (dict, list)) and not lists:
        raise SourceError("choose one value out of the message")
    return value


def _keys(row, before: str = "") -> list[str]:
    """title, start.dateTime, ...: the single values in one row of a list."""
    if not isinstance(row, dict):
        return []
    out: list[str] = []
    for key, value in row.items():
        if isinstance(value, dict) and before.count(".") < 3:
            out += _keys(value, f"{before}{key}.")
        elif not isinstance(value, dict):
            out.append(f"{before}{key}")
    return out[:60]


def choices(value, lists: bool = False) -> list[dict]:
    """Every single value in a message: [{path, label, value}]. `lists`: every list instead, with
    what its first row looks like and `keys`, what a column can be filled from."""
    out: list[dict] = []

    def walk(at, path: list) -> None:
        if len(out) >= MAX_CHOICES or len(path) > 20:
            return
        if lists and isinstance(at, list) and at:
            out.append({"path": path, "label": ".".join(map(str, path)) or "the whole message",
                        "value": f"{len(at)} rows, the first: {json.dumps(at[0], ensure_ascii=False)}"[:160],
                        "keys": _keys(at[0])})
            if len(path) >= 6:
                return
        if isinstance(at, dict):
            for key, below in at.items():
                walk(below, [*path, key])
        elif isinstance(at, list):
            for n, below in enumerate(at):
                walk(below, [*path, n])
        elif not lists:
            out.append({"path": path, "label": ".".join(map(str, path)) or "the whole message",
                        "value": "" if at is None else str(at)[:80]})

    walk(value, [])
    return out


def fetch_url(url: str, token: str | None = None, timeout: float = 15.0):
    """GET, as JSON or text. A redirect is followed only when there is no token to give away."""
    import urllib.error
    import urllib.request

    headers = {"Accept": "application/json, text/plain;q=0.9, */*;q=0.1", "User-Agent": "ShelfKit"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    handlers = [urllib.request.ProxyHandler({})] + ([_no_redirect_cls()] if token else [])
    try:
        with urllib.request.build_opener(*handlers).open(
                urllib.request.Request(url, headers=headers), timeout=timeout) as response:
            raw = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise SourceError("the web address refuses the token" if token
                              else "the web address wants a token") from None
        raise SourceError(f"the web address answers with error {exc.code}") from None
    except (OSError, ValueError) as exc:
        raise SourceError(f"can't reach the web address: {getattr(exc, 'reason', None) or exc}") from None
    except Exception as exc:  # noqa: BLE001 - http.client's own errors
        raise SourceError(f"the web address does not answer properly: {type(exc).__name__}") from None
    if len(raw) > MAX_BYTES:
        raise SourceError("the answer is larger than 2 MB")
    return read(raw)

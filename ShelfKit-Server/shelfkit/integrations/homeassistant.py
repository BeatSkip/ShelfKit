"""Values out of Home Assistant, for linked template fields.

One GET of /api/states gives every value at once, so 1 link or 50 cost the same. It only reads:
ShelfKit never calls a service there.
"""

from __future__ import annotations

import json
import math
import threading
import time
from datetime import datetime
from urllib.parse import urlparse

MAX_BYTES = 30_000_000
FRESH_S = 30.0
_YES = {"on", "open", "home", "true", "yes", "1"}
_NO = {"off", "closed", "not_home", "false", "no", "0"}


class SourceError(Exception):
    """Something to show the owner."""


_OPENER_CACHE = None
_NO_REDIRECT_CLS = None


def _no_redirect_cls():
    global _NO_REDIRECT_CLS
    if _NO_REDIRECT_CLS is None:
        import urllib.request

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):         # the token must not travel along
                return None

        _NO_REDIRECT_CLS = _NoRedirect
    return _NO_REDIRECT_CLS


def _get_opener():
    global _OPENER_CACHE
    if _OPENER_CACHE is None:
        import urllib.request
        _OPENER_CACHE = urllib.request.build_opener(_no_redirect_cls(), urllib.request.ProxyHandler({}))
    return _OPENER_CACHE


def clean_url(raw) -> str:
    text = str(raw or "").strip().rstrip("/")
    if text and "://" not in text:
        text = "http://" + text
    try:
        parts = urlparse(text)
        parts.port                                       # raises on a bad one
    except ValueError:
        parts = urlparse("")
    if not text:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        raise SourceError("the address looks like http://homeassistant.local:8123")
    return f"{parts.scheme}://{parts.netloc}"


def fetch_states(url: str, token: str, timeout: float = 15.0) -> list[dict]:
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url + "/api/states", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        with _get_opener().open(request, timeout=timeout) as response:
            raw = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise SourceError("Home Assistant refuses the token") from None
        raise SourceError(f"Home Assistant answers with error {exc.code}") from None
    except (OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise SourceError(f"can't reach Home Assistant: {reason}") from None
    try:
        states = json.loads(raw) if len(raw) <= MAX_BYTES else None
    except ValueError:
        states = None
    if not isinstance(states, list):
        raise SourceError("that address does not answer like Home Assistant")
    return [s for s in states if isinstance(s, dict) and isinstance(s.get("entity_id"), str)]


def title(state: dict) -> str:
    return str((state.get("attributes") or {}).get("friendly_name") or state["entity_id"])


def value_for(state: dict | None, source: dict, var: dict):
    """What the field gets. SourceError when there is nothing usable right now: then the tag
    keeps the value it has."""
    if state is None:
        raise SourceError("Home Assistant has no such entity any more")
    attributes = state.get("attributes") or {}
    name = source.get("attribute")
    raw = attributes.get(name) if name else state.get("state")
    if var["type"] == "list":
        if isinstance(raw, (list, dict)) or isinstance(raw, str) and raw.lstrip()[:1] == "[":
            return raw
        raise SourceError("is not a list")
    if raw is None or isinstance(raw, (dict, list)) or raw in ("unavailable", "unknown", ""):
        raise SourceError("has no value right now")
    kind = var["type"]
    if kind == "bool":
        word = str(raw).strip().lower()
        if word in _YES | _NO:
            return word in _YES
        raise SourceError(f"'{str(raw)[:40]}' is not yes or no")
    if kind == "date":
        text = str(raw)
        try:
            if len(text) > 10:                           # a moment: the day it is here
                return datetime.fromisoformat(text).astimezone().date().isoformat()
            return datetime.fromisoformat(text).date().isoformat()
        except ValueError:
            raise SourceError(f"'{text[:40]}' is not a date") from None
    try:
        number = None if isinstance(raw, bool) else float(raw)
        if number is not None and not math.isfinite(number):
            number = None
    except (TypeError, ValueError):
        number = None
    digits = source.get("round")
    if kind == "number":
        if number is None:
            raise SourceError(f"'{str(raw)[:40]}' is not a number")
        return number if digits is None else round(number, digits)
    text = str(raw) if number is None or digits is None else f"{number:.{digits}f}"
    unit = attributes.get("unit_of_measurement")
    if kind == "text" and source.get("unit") and unit and not name:
        text += f" {unit}"
    return text[:500]


class HomeAssistant:
    def __init__(self, fetch=fetch_states) -> None:
        self.fetch = fetch
        self._lock = threading.Lock()
        self._states: dict[str, dict] = {}
        self._at = 0.0
        self._of = None
        self.error: str | None = None

    def states(self, url: str, token: str, max_age: float = 0.0) -> dict[str, dict]:
        """{entity id: state}, at most `max_age` seconds old."""
        if not url or not token:
            raise SourceError("Home Assistant is not set up yet (Settings, Smart home)")
        with self._lock:
            if self._of == (url, token) and self._at and time.monotonic() - self._at < max_age:
                return self._states
            try:
                states = {s["entity_id"]: s for s in self.fetch(url, token)}
            except SourceError as exc:
                self.error = str(exc)
                raise
            self._states, self._at, self._of, self.error = states, time.monotonic(), (url, token), None
            return states


def search(states: dict[str, dict], words: str, limit: int = 40) -> list[dict]:
    """The entities whose name or id has all the words."""
    wanted = str(words or "").lower().split()
    found = []
    for entity, state in states.items():
        name = title(state)
        text = f"{name} {entity}".lower()
        if all(w in text for w in wanted):
            found.append((not name.lower().startswith(wanted[0]) if wanted else False, name.lower(), entity))
    out = []
    for _rank, _name, entity in sorted(found)[:limit]:
        state = states[entity]
        attributes = state.get("attributes") or {}
        out.append({"entity": entity, "title": title(state), "state": str(state.get("state"))[:80],
                    "unit": attributes.get("unit_of_measurement"),
                    "attributes": sorted(k for k, v in attributes.items()
                                         if isinstance(v, (str, int, float)) and k != "friendly_name")})
    return out

"""Webhooks. Out: a POST to an address of the owner when something happens to a tag. In: an
address of ours, /hook/<token>, that sets template fields.

Out goes through threads of its own, so a dead address holds nothing up. Secrets and tokens are
shown once, when they are made; of a token only its hash is kept.
"""

from __future__ import annotations

import hashlib
import heapq
import hmac
import itertools
import json
import secrets
import threading
import time
from datetime import datetime

from .homeassistant import _get_opener

EVENTS = {
    "tap": "Somebody taps the tag",
    "button": "A button on the tag's phone page (shared apps)",
    "app_event": "An app reports something (shared apps)",
    "silent": "The tag stopped checking in",
    "back": "The tag checks in again",
    "battery_low": "The battery is low",
    "picture_shown": "A new picture is on the tag",
    "picture_failed": "A picture did not make it",
}
RETRY_S = (5.0, 30.0)                   # two more tries after the first
TIMEOUT_S = 10.0
BATTERY_BACK_V = 0.05                   # it has to rise this much before "low" is news again
MAX_WAITING = 500
MAX_HOOKS = 20


def body_of(event: str, tag: dict | None, data: dict) -> bytes:
    return json.dumps({"event": event, "tag": tag, "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                       "data": data}, ensure_ascii=False).encode()


def signature(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def post(url: str, secret: str, body: bytes, timeout: float = TIMEOUT_S) -> tuple[str | None, bool]:
    """-> (None or what went wrong, whether trying again makes sense)"""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, body, {
        "Content-Type": "application/json", "User-Agent": "ShelfKit",
        "X-ShelfKit-Signature": signature(secret, body)})
    try:
        with _get_opener().open(request, timeout=timeout):
            return None, False
    except urllib.error.HTTPError as exc:
        exc.close()
        return f"it answers with error {exc.code}", exc.code >= 500 or exc.code in (408, 429)
    except (OSError, ValueError) as exc:
        return f"can't reach it: {getattr(exc, 'reason', None) or exc}", True
    except Exception as exc:  # noqa: BLE001 - http.client's own errors
        return f"it does not answer properly: {type(exc).__name__}", True


class Sender:
    """Delivers, and tries again later. `done(hook id, error)` after the last try."""

    WORKERS = 3

    def __init__(self, done, send=post, retry_s=RETRY_S) -> None:
        self.done, self.send, self.retry_s = done, send, retry_s
        self._cond = threading.Condition()
        self._heap: list = []
        self._order = itertools.count()
        self._stop = False
        self._threads: list[threading.Thread] = []

    def put(self, hook: dict, body: bytes) -> bool:
        with self._cond:
            if self._stop or len(self._heap) >= MAX_WAITING:
                return False
            if not self._threads:
                for _ in range(self.WORKERS):
                    self._threads.append(threading.Thread(target=self._work, name="webhook", daemon=True))
                    self._threads[-1].start()
            heapq.heappush(self._heap, (time.monotonic(), next(self._order), 0, hook, body))
            self._cond.notify()
        return True

    def _work(self) -> None:
        while True:
            with self._cond:
                while not self._stop and (not self._heap or self._heap[0][0] > time.monotonic()):
                    self._cond.wait(self._heap[0][0] - time.monotonic() if self._heap else None)
                if self._stop:
                    return
                _at, _n, tried, hook, body = heapq.heappop(self._heap)
            error, again = self.send(hook["url"], hook["secret"], body)
            if error and again and tried < len(self.retry_s):
                with self._cond:
                    heapq.heappush(self._heap, (time.monotonic() + self.retry_s[tried],
                                                next(self._order), tried + 1, hook, body))
                    self._cond.notify()
                continue
            self.done(hook["id"], error)

    def drop(self, hook_id: str) -> None:
        with self._cond:
            self._heap = [x for x in self._heap if x[3]["id"] != hook_id]
            heapq.heapify(self._heap)

    def close(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()


class Watch:
    """Turns the state of the tags into events, by comparing it with the last look. The first look
    is only a start: a restart must not report every silent tag again."""

    def __init__(self) -> None:
        self._before: dict[str, dict] = {}

    def look(self, facts: dict[str, dict], uids: dict[str, str], low_v: float) -> list[tuple[str, str, dict]]:
        """-> [(event, hex id, data)]"""
        out, now = [], {}
        for hex_id, tag in facts.items():
            uid = uids.get(hex_id)
            if not uid:
                continue
            old = self._before.get(uid)
            volts, push = tag["volts"], tag["push"]
            low = bool(old and old["low"])
            if volts is not None:
                low = volts < low_v + (BATTERY_BACK_V if low else 0.0)
            state = {"silent": tag["presence"] == "silent", "low": low,
                     "picture": (tag["picture"], push[1] if push else None)}
            now[uid] = state
            if old is None:
                continue
            if state["silent"] != old["silent"]:
                out.append(("silent" if state["silent"] else "back", hex_id, {}))
            if low and not old["low"]:
                out.append(("battery_low", hex_id, {"voltage": round(volts, 2), "battery": tag["percent"]}))
            if state["picture"] != old["picture"] and tag["picture"] in ("shown", "failed"):
                out.append((f"picture_{tag['picture']}", hex_id, {}))
        self._before = now
        return out


def new_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(24)
    return token, hash_of(token)


def hash_of(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def find(hooks: list[dict], token: str) -> dict | None:
    got, found = hash_of(token), None
    for hook in hooks:
        if hmac.compare_digest(hook["hash"], got):
            found = hook
    return found

"""How often a tag gets a new picture because of something outside ShelfKit.

A value that changes every minute must not mean a refresh at every check-in: each costs battery.
The first change is drawn at once, then at most one picture per interval; the values are stored
meanwhile, so what is drawn then is the newest.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

TAP_S = 30.0        # after a tap somebody is looking, and the tag checks in again within seconds


class Pacer:
    def __init__(self, interval_s: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.interval_s = interval_s
        self.clock = clock
        self._lock = threading.Lock()
        self._wanted: dict[str, bool] = {}       # tag -> urgent
        self._drawn: dict[str, float] = {}
        self._tapped: dict[str, float] = {}

    def has_pending(self) -> bool:
        with self._lock:
            return bool(self._wanted)

    def want(self, hex_id: str, urgent: bool = False) -> None:
        with self._lock:
            self._wanted[hex_id] = urgent or self._wanted.get(hex_id, False)

    def tapped(self, hex_id: str) -> None:
        with self._lock:
            self._tapped[hex_id] = self.clock()

    def drawn(self, hex_id: str) -> None:
        with self._lock:
            self._drawn[hex_id] = self.clock()

    def take(self, free: Callable[[str], bool] = lambda _hex: False) -> list[str]:
        """The tags to draw now. `free`: a picture is still waiting for the tag, so a newer one
        takes its place and costs nothing extra."""
        with self._lock:
            wanted = dict(self._wanted)
        ready = [h for h, urgent in wanted.items() if urgent or self._may(h) or free(h)]
        with self._lock:
            for hex_id in ready:
                self._wanted.pop(hex_id, None)
        return ready

    def _may(self, hex_id: str) -> bool:
        with self._lock:
            now, drawn, tapped = self.clock(), self._drawn.get(hex_id), self._tapped.get(hex_id)
        return (drawn is None or now - drawn >= self.interval_s
                or (tapped is not None and now - tapped <= TAP_S))

"""A full refresh now and then for a tag whose picture never changes.

The ink drifts towards grey between refreshes, and only a full refresh puts it back
(Documentation/panel-contrast.md). Apps and templates skip a picture that is the same, so without
this a fixed label is never refreshed at all. After `redraw_days` (Settings, 0 = never) a tag gets
the picture it already shows once more, pixel for pixel: about 2.8 mAh a year at once a week.

Tags take turns, so a whole shelf does not go off at once or use up the hub's air time. One that is
out of reach, has a weak cell or is too cold or warm for a good refresh waits for a better moment.
"""

from __future__ import annotations

import threading
import time

DAY = 24 * 3600
TICK_S = 60
GAP_S = 15 * 60                 # between two tags
RETRY_S = 6 * 3600              # the same tag again, when it did not work
GOOD_C = (15, 28)               # here the maker's waveforms work best ...
LATE = 1.5                      # ... but this many times the interval is long enough to wait for it
USABLE_C = (5, 40)
MAX_AIR = 50                    # percent of the hub's air time per hour; the rest is for new pictures
SOURCE = "redraw"               # App.enqueue(): any newer picture takes the place of a waiting one


class Redraw:
    def __init__(self, app):
        self.app = app
        self.last = 0.0                     # when a tag was last given its picture again
        self.tried: dict[int, float] = {}

    def start(self) -> None:
        threading.Thread(target=self._loop, name="redraw", daemon=True).start()

    def _loop(self) -> None:
        while True:
            time.sleep(TICK_S)
            try:
                self.step()
            except Exception as exc:  # noqa: BLE001 - the next turn may work
                self.app.note(self.app.hub_key, f"# the regular redraw failed: {exc}")

    def step(self, now: float | None = None) -> int | None:
        """Gives at most one tag its picture again; which one, or None."""
        app, now = self.app, time.time() if now is None else now
        days = app.prefs.get("redraw_days", 0)
        if not days or now - self.last < GAP_S or app.flash.active:
            return None
        with app.lock:
            if any(j["params"].get("source") == SOURCE and j["state"] in ("pending", "running") for j in app.queue):
                return None
            busy = {j["addr"] for j in app.queue if j["state"] in ("pending", "running")}
            pushed = sorted((push[1], addr) for addr, push in app.tag_push.items() if push[2] and addr not in busy)
        for at, addr in pushed:             # the longest ago first
            if now - at < days * DAY:
                return None
            if now - self.tried.get(addr, 0) < RETRY_S or not self._good(addr, now - at >= LATE * days * DAY, now):
                continue
            self.tried[addr] = now
            app.partial.forget(addr)        # a full refresh, whatever we think the glass shows
            if app.send_last_again(addr, source=SOURCE):
                self.last = now
                app.note(app.hub_key_for(addr), f"# {addr:04X}: no refresh for {(now - at) / DAY:.0f} days, "
                                                "so it draws its picture again")
                return addr
        return None

    def _good(self, addr: int, late: bool, now: float) -> bool:
        app = self.app
        if app.presence(addr, now) != "online":
            return False
        vdd = app._vdd_of(addr, now)
        if vdd and vdd["volts"] < app.prefs["low_battery_v"]:
            return False
        temp = ((app.tag_meta.get(addr) or {}).get("load") or {}).get("temp_c")
        low, high = USABLE_C if late else GOOD_C
        if temp is not None and not low <= temp <= high:
            return False
        air = app.airtime(app.hub_key_for(addr))
        return not air or air["percent"] < MAX_AIR

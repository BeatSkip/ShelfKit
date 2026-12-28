"""The meeting channel and the work channel (868/915 MHz tags; Documentation/radio-profiles.md).

Every tag starts on radio profile 0, and goes back to it when it loses its hub: that is where
ShelfKits and tags meet. It allows 1 % airtime. So a tag that is locked to us moves on to the work
channel from Settings, which allows more, as long as one of our hubs lives there.

A tag that turns up on profile 0 again (its poll says so: pf= SM_PF_FALLBACK) stays there as long as it
gets an answer. It is told to keep profile 0 and then moved once more; the second time in a day it
stays. With one hub, a "visit" puts that hub on profile 0 for ten minutes to find new tags.
"""

from __future__ import annotations

import threading
import time

from . import hubhost

SETTING = "channels"
BOARDS = {0x11, 0x14}       # Europa, Callisto: the tags with an 868/915 MHz radio
MEETING = 0
WEAK_DBM = -97              # heard no better than this: the tag stays on the meeting channel
TRIAL = 3                   # this many tags at a time may be on the work channel unproven
PROVEN = 3                  # check-ins there that prove it
TRIAL_S = 86400.0           # a tag that is gone does not hold up the others for longer
AGAIN_S = 3600.0            # a tag that did not take the command is asked again after this
FALLS = 2                   # lost its hub this often within FALL_S: it stays
FALL_S = 86400.0
SETTLED_S = 2 * 3600.0      # a hub that was away counts against no tag: 6 missed check-ins of 10 min, twice
VISIT_S = 600.0
VISIT_MORE_S = 900.0        # a tag being locked may finish


class Channels:
    def __init__(self, app) -> None:
        self.app = app
        self.lock = threading.RLock()
        self.visits: dict[str, float] = {}          # pane -> when its hub goes back to its own channel
        self.since: dict[str, float] = {}           # pane -> on the work channel without a break since
        self.sent: dict[int, list[int]] = {}        # profile -> [frames, repeats], since the start
        self.rev = 0
        saved = app.store.setting(SETTING) if app.store is not None else None
        saved = saved if isinstance(saved, dict) else {}
        self.stay: dict[str, str] = dict(saved.get("stay") or {})       # tag -> why it is not moved
        self.falls: dict[str, list[float]] = dict(saved.get("falls") or {})
        self.trial: dict[str, list[float]] = dict(saved.get("trial") or {})     # tag -> [since, check-ins]

    def _save(self) -> None:
        self.rev += 1
        self.app._save_setting(SETTING, {"stay": self.stay, "falls": self.falls, "trial": self.trial})

    @property
    def work(self) -> int:
        """The work channel's profile; 0 = not used."""
        return int(self.app.prefs.get("work_channel", 0) or 0)

    # ── the hubs ───────────────────────────────────────────────────────────
    def _homes(self, band: str) -> list[str]:
        """The open hubs that live on the work channel, also while one is on a visit."""
        app, work, now = self.app, self.work, time.time()
        out = []
        for key in app.hub_keys():
            if (app._hub_radio_kind(key) == "axsem" and app.panes[key].worker.is_open
                    and app._hub_band(key) == band
                    and (app.hub_home_profile(key) if key in self.visits else app._hub_radio(key)) == work):
                out.append(key)
                if key not in self.visits:
                    self.since.setdefault(key, now)
                    continue
            self.since.pop(key, None)
        return out

    def visit(self, key: str, seconds: float = VISIT_S) -> dict:
        """Put a hub on the meeting channel for a while, to find and lock new tags."""
        app = self.app
        pane = app.panes.get(key)
        if pane is None or not app.is_hub(key) or app._hub_radio_kind(key) != "axsem":
            return {"ok": False, "error": "this hub has no 868/915 MHz radio"}
        if not pane.worker.is_open:
            return {"ok": False, "error": "no open hub port"}
        with self.lock:
            if key in self.visits:
                return {"ok": False, "error": "this hub is looking for new tags already"}
            if app._hub_radio(key) == MEETING:
                return {"ok": False, "error": "this hub is on the channel of new tags already"}
            for other in app._peers_on(key, MEETING):
                return {"ok": False, "error": f"{app.panes[other].label or app.panes[other].spec.name} "
                                              "listens for new tags already"}
            self.visits[key] = time.time() + seconds
            self.since.pop(key, None)
            self.rev += 1
        app._event("radio", None, "looking for new tags")
        threading.Thread(target=self._visit, args=(key,), name="channel-visit", daemon=True).start()
        return {"ok": True, "key": key, "seconds": seconds}

    def end_visit(self, key: str) -> dict:
        with self.lock:
            if key not in self.visits:
                return {"ok": False, "error": "this hub is not looking for new tags"}
            self.visits[key] = 0.0
        return {"ok": True, "key": key}

    def _busy_with_one(self, key: str) -> bool:
        """A tag that this visit found is being locked, or still has to be told where to go."""
        app = self.app
        with app.lock:
            return bool(app.tagkeys.talks) or any(
                j["state"] in ("pending", "running") and j["kind"] in ("lock", "nfc", "radio")
                and app.tag_hub.get(j["addr"]) == key and self._profile(j["addr"]) == MEETING
                for j in app.queue)

    def _visit(self, key: str) -> None:
        app = self.app
        app.sync_hub_radio(key)
        while True:
            end = self.visits.get(key, 0.0)
            over = time.time() - end
            if over >= 0 and (not end or over > VISIT_MORE_S or not self._busy_with_one(key)):
                break
            time.sleep(0.5)
        with self.lock:
            self.visits.pop(key, None)
            self.rev += 1
        for _try in range(5):
            if app.sync_hub_radio(key).get("ok"):
                return
            time.sleep(5.0)         # its next start puts it right as well

    # ── the tags ───────────────────────────────────────────────────────────
    def _profile(self, addr: int) -> int:
        """The profile the tag keeps, whatever it is on now."""
        code = (self.app.tag_meta.get(addr) or {}).get("radio")
        return hubhost.split_code(code)[0] if code is not None else MEETING

    def _level(self, addr: int, homes: list[str]) -> float | None:
        levels = {k: v[0] for k, v in self.app._tag_levels.get(addr, {}).items() if v[0] is not None}
        there = [levels[k] for k in homes if k in levels]
        return max(there or levels.values(), default=(self.app.tag_meta.get(addr) or {}).get("rssi"))

    def checked_in(self, addr: int) -> None:
        """Called at every check-in, before the tag gets its next queued command."""
        app, work, hex_id = self.app, self.work, f"{addr:04X}"
        if not work or app.tagkeys.state.get(addr) != "locked":
            return
        with app.lock:
            meta = app.tag_meta.get(addr) or {}
            keeps, lost = self._profile(addr), bool(meta.get("radio_fallback"))
            if (app._radio_refusal(addr, app._tag_band(addr)) or app._board_of(addr) not in BOARDS
                    or any(j["addr"] == addr and j["state"] in ("pending", "running") for j in app.queue)):
                return
            homes, now = self._homes(app._tag_band(addr)), time.time()
            if keeps == work and not lost:
                trial = self.trial.get(hex_id)
                if trial is not None:
                    trial[1] += 1
                    if trial[1] >= PROVEN:
                        del self.trial[hex_id]
                    self._save()
                return
            if keeps == work:
                if not homes:
                    return                      # nobody to go back to: it is served here meanwhile
                if any(now - self.since.get(k, now) >= SETTLED_S for k in homes):
                    falls = [at for at in self.falls.get(hex_id, []) if now - at < FALL_S] + [now]
                    self.falls[hex_id] = falls
                    if len(falls) >= FALLS:
                        self.stay[hex_id] = "it lost its hub on the work channel twice in a day"
                        self.falls.pop(hex_id)
                self.trial.pop(hex_id, None)
                self._save()
                # the same profile again would change nothing: first off it, then on it
                app.queue_tag_radio(addr, MEETING)
                return
            if keeps != MEETING or hex_id in self.stay or not homes:
                return
            level = self._level(addr, homes)
            if level is not None and level < WEAK_DBM:
                return
            for old in [h for h, (at, _n) in self.trial.items() if now - at > TRIAL_S]:
                del self.trial[old]
            tried = self.trial.get(hex_id)
            if now - tried[0] < AGAIN_S if tried else len(self.trial) >= TRIAL:
                return                          # it did not take the last command, or it has to wait its turn
            self.trial[hex_id] = [now, 0]
            self._save()
            app.queue_tag_radio(addr, work)

    def by_hand(self, addr: int, profile) -> None:
        """The owner picked this tag's channel: it keeps that, unless it is the work channel."""
        hex_id = f"{addr:04X}"
        with self.app.lock:
            self.falls.pop(hex_id, None)
            self.trial.pop(hex_id, None)
            if self.work and profile == self.work:
                self.stay.pop(hex_id, None)
            else:
                self.stay[hex_id] = "you picked its channel"
            self._save()

    def unlocked(self, addr: int) -> None:
        """Anybody may have it now: back to where a new owner can find it."""
        if self.work and self._profile(addr) == self.work:
            self.app.queue_tag_radio(addr, MEETING)

    # ── what the page shows ────────────────────────────────────────────────
    def count(self, profile: int, frames: int, attempts: int) -> None:
        with self.lock:
            row = self.sent.setdefault(profile, [0, 0])
            row[0] += frames
            row[1] += max(0, attempts - 1)

    def view(self) -> dict:
        now = time.time()
        with self.lock:
            return {"work": self.work, "stay": dict(self.stay), "trial": sorted(self.trial),
                    "visits": {k: max(0, round(end - now)) for k, end in self.visits.items()},
                    "sent": {str(p): list(row) for p, row in sorted(self.sent.items())}}

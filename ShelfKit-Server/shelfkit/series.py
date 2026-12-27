"""The last values of something, evenly spaced in time, for a <chart>.

Used for a template's variables, an app's settings and tag.keep(). A value is kept per slot of
`every` minutes; within a slot the newest one counts. A slot in which nothing came in has the value
from before it, so a sensor that reports only its changes still gives a line that is right in time.

Points are stored as [[slot, value], ...], oldest first. Slots count from midnight here, so "every
1440" is a day and not a day in Greenwich.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta

MAX_KEEP = 200
EVERY = (15, 30, 60, 120, 180, 360, 720, 1440)      # minutes the pages offer


def slot(now: float, every: int) -> int:
    return int((now + (time.localtime(now).tm_gmtoff or 0)) // (every * 60))


def add(points: list | None, value, now: float, keep: int, every: int) -> list:
    """The points with this value as the newest."""
    this = slot(now, every)
    out = [p for p in points or [] if p[0] < this] + [[this, value]]
    first = this - keep + 1
    older = [p for p in out if p[0] < first]
    return older[-1:] + [p for p in out if p[0] >= first]     # one older: it holds until the next


def read(points: list | None, now: float, keep: int, every: int) -> list:
    """`keep` values, the newest last; None for the time before the first."""
    points, out, i, last = points or [], [], 0, None
    this = slot(now, every)
    for s in range(this - keep + 1, this + 1):
        while i < len(points) and points[i][0] <= s:
            last = points[i][1]
            i += 1
        out.append(last)
    return out


def check(keep, every) -> tuple[int, int]:
    """(keep, every) as whole numbers, (0, 0) for none; ValueError when they make no sense."""
    try:
        keep, every = int(keep or 0), int(every or 60)
    except (TypeError, ValueError):
        raise ValueError("history is a number of values, and minutes between them") from None
    if keep <= 0:
        return 0, 0
    if not 2 <= keep <= MAX_KEEP or not 5 <= every <= 10080:
        raise ValueError(f"history keeps 2 to {MAX_KEEP} values, 5 minutes to a week apart")
    return keep, every


def times(now: float, keep: int, every: int) -> list[str]:
    """Labels for the values of read(): only some have one, at round moments. Hours for up to two
    days, weekdays for up to two weeks, else dates."""
    this, hours = slot(now, every), keep * every / 60
    starts = [datetime(1970, 1, 1) + timedelta(minutes=s * every) for s in range(this - keep + 1, this + 1)]
    out, before = [], None
    for at in starts:
        if hours <= 48:
            step = 1 if hours <= 6 else 3 if hours <= 14 else 6 if hours <= 30 else 12
            mark = (at.date(), at.hour // step)
            text = f"{at.hour // step * step}:00"
        else:
            mark = at.date()
            text = at.strftime("%a")[:2] if hours <= 24 * 14 else f"{at.day} {at.strftime('%b')}"
        out.append("" if mark == before or before is None and (at.minute or at.hour % (step if hours <= 48 else 24)) else text)
        before = mark
    if hours > 24 * 14:                          # a date about every sixth of the width
        gap, last = max(1, keep // 5), -keep
        for i, text in enumerate(out):
            if text and i - last < gap:
                out[i] = ""
            elif text:
                last = i
    return out

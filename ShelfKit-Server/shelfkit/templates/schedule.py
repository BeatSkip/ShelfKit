"""When a tag shows what: "on weekdays at 07:00 the menu, at 17:00 the timetable".

A schedule is a list of steps {days: [0 = Monday, ...], at: "07:00", show: template id or "app:<id>"}.
What counts is the last step that has passed, so a server that was off catches up. Something the
owner puts on the tag in between stays until the next step.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from .variables import TemplateError

MAX_STEPS = 20
_AT = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


def check(raw) -> list[dict]:
    """The steps, in the order of the day. What they show is checked by the caller."""
    if not isinstance(raw, list) or len(raw) > MAX_STEPS:
        raise TemplateError(f"a schedule is a list of at most {MAX_STEPS} steps")
    out, taken = [], set()
    for step in raw:
        at = _AT.fullmatch(str(step.get("at") or "").strip()) if isinstance(step, dict) else None
        if at is None:
            raise TemplateError("each step has a time, such as 07:00")
        days = step.get("days")
        if not isinstance(days, list) or not days or not all(type(d) is int and 0 <= d <= 6 for d in days):
            raise TemplateError("choose at least one day for each step")
        at, days, show = f"{int(at[1]):02d}:{at[2]}", sorted(set(days)), str(step.get("show") or "")
        if not show:
            raise TemplateError("choose what each step shows")
        if any((d, at) in taken for d in days):
            raise TemplateError(f"there are two steps at {at} on the same day")
        taken |= {(d, at) for d in days}
        out.append({"days": days, "at": at, "show": show})
    return sorted(out, key=lambda s: (s["at"], s["days"]))


def _moments(steps: list[dict], now: datetime, back: bool):
    for step in steps:
        hour, minute = map(int, step["at"].split(":"))
        for n in range(8):
            day = now + timedelta(days=-n if back else n)
            moment = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if moment.weekday() in step["days"] and (moment <= now if back else moment > now):
                yield moment, step
                break


def current(steps: list[dict], now: datetime) -> tuple[datetime, dict] | None:
    """(since when, the step that counts now)"""
    return max(_moments(steps, now, True), key=lambda m: m[0], default=None)


def upcoming(steps: list[dict], now: datetime) -> tuple[datetime, dict] | None:
    return min(_moments(steps, now, False), key=lambda m: m[0], default=None)

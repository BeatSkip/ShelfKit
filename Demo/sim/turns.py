"""Threads for a Python that has none (Pyodide in a browser).

install() replaces Thread, Timer, Event, Lock, Condition and time.sleep. A started thread waits in a
list until somebody waits: every sleep() and wait() first lets the others run. So all code
runs on one stack, one piece at a time, and nothing has to know about it.

Waiting takes no real time either, or a transfer would freeze the page for seconds. The clock is
moved ahead instead, and then held still until real time has caught up: borrowed and paid back.

past() starts the clock some time ago instead, and it then only moves by waiting: the standard setup
lives its last two days that way, before anybody looks. now() goes back to real time.

What this cannot do: two threads that wait for each other. The one below on the stack only goes on
when the one above is done, so the upper one waits until its timeout. Loops that never end must not
be started at all; world.py calls one round of each now and then.
"""

from __future__ import annotations

import threading
import time
import traceback

_wall, _start = time.time, time.monotonic


def _mono() -> float:
    """In a browser this clock starts at zero, and past() would make it negative: the server takes
    0 for "never". So it starts a year on."""
    return _start() + 365 * 86400


_ahead = 0.0                # the virtual clock, in time.monotonic() seconds
_past = False               # past() to now(): real time does not pull the clock along
_waiting: list = []         # (when, what to call)
before: list = []           # called on every turn: the hubs hand over what they said
endless: tuple = ()         # names of threads that never end, and are not started
errors: list[str] = []


def monotonic() -> float:
    global _ahead
    if not _past:
        _ahead = max(_ahead, _mono())
    return _ahead


def wall() -> float:
    return _wall() + monotonic() - _mono()


def past(seconds: float) -> None:
    """It is this long ago now."""
    global _ahead, _past
    _ahead, _past = _mono() - seconds, True


def now() -> None:
    global _past
    _past = False


def turn() -> None:
    """Let everybody whose time has come run."""
    for call in before:
        call()
    due = monotonic()
    for item in sorted((i for i in _waiting if i[0] <= due), key=lambda i: i[0]):
        if item in _waiting:            # not taken by a turn inside this one
            _waiting.remove(item)
            item[1]()
    for call in before:
        call()


def sleep(seconds: float = 0.0) -> None:
    global _ahead
    _ahead = monotonic() + max(0.0, seconds)
    turn()


class Thread:
    _count = 0

    def __init__(self, group=None, target=None, name=None, args=(), kwargs=None, *, daemon=None):
        Thread._count += 1
        self.ident = Thread._count
        self.name = name or f"Thread-{self.ident}"
        self.daemon = daemon
        self._call = (target, args, kwargs or {})
        self._busy = False

    def start(self) -> None:
        if self.name.startswith(endless):
            return
        self._busy = True
        _waiting.append((monotonic(), self.run_now))

    def run(self) -> None:
        target, args, kwargs = self._call
        if target is not None:
            target(*args, **kwargs)

    def run_now(self) -> None:
        try:
            self.run()
        except Exception:  # noqa: BLE001 - like a real thread: report it, the rest goes on
            errors.append(traceback.format_exc())
            print(errors[-1])
        finally:
            self._busy = False

    def join(self, timeout: float | None = None) -> None:
        end = monotonic() + (30.0 if timeout is None else timeout)
        while self._busy and monotonic() < end:
            sleep(0.05)

    def is_alive(self) -> bool:
        return self._busy


class Timer(Thread):
    def __init__(self, interval, function, args=None, kwargs=None):
        super().__init__(target=function, args=args or (), kwargs=kwargs)
        self._after, self._off = interval, False

    def start(self) -> None:
        _waiting.append((monotonic() + self._after, lambda: None if self._off else self.run_now()))

    def cancel(self) -> None:
        self._off = True


class Event:
    def __init__(self) -> None:
        self._set = False

    def set(self) -> None:
        self._set = True

    def clear(self) -> None:
        self._set = False

    def is_set(self) -> bool:
        return self._set

    def wait(self, timeout: float | None = None) -> bool:
        end = monotonic() + (30.0 if timeout is None else timeout)
        while not self._set and (left := end - monotonic()) > 0:
            sleep(min(0.05, left))
        return self._set


class Lock:
    """Taken means: by somebody lower on this same stack, who can't go on before we are done. So
    waiting for it is no use, and without a timeout it would never end."""

    def __init__(self) -> None:
        self._taken = False

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if self._taken:
            if blocking and timeout < 0:
                raise RuntimeError("a lock is held across a wait: this would never end")
            return False
        self._taken = True
        return True

    def release(self) -> None:
        self._taken = False

    def locked(self) -> bool:
        return self._taken

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *_exc) -> None:
        self.release()


class Condition:
    def __init__(self, lock=None) -> None:
        self._lock = lock or threading.RLock()
        self.acquire, self.release = self._lock.acquire, self._lock.release

    def __enter__(self):
        return self._lock.__enter__()

    def __exit__(self, *exc):
        return self._lock.__exit__(*exc)

    def notify(self, n: int = 1) -> None:
        pass

    notify_all = notify

    def wait(self, timeout: float | None = None) -> bool:
        sleep(0.05 if timeout is None else min(0.05, timeout))
        return True             # maybe for nothing: callers look again, as they always must


def install(never_ending: tuple) -> None:
    global endless
    endless = never_ending
    time.time, time.monotonic, time.sleep = wall, monotonic, sleep
    threading.Thread, threading.Timer = Thread, Timer
    threading.Event, threading.Lock, threading.Condition = Event, Lock, Condition

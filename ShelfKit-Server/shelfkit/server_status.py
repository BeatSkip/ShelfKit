"""The state of the whole ShelfKit system, for apps (tag.server()) and the Develop screen's AI:
the computer the server runs on, every hub, every tag on every hub, and the apps.

Only looks, never changes anything, and leaves out keys, addresses and serial ports. A figure
this computer does not give is None.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from pathlib import Path

HERE = Path(__file__).resolve().parent
AVERAGE_S = 15 * 60             # the processor figure is the average of this long
SAMPLE_S = 15
JOB_WORDS = {"image": "picture", "service": "service label", "firmware": "firmware update", "nfc": "NFC link",
             "interval": "check-in interval", "rail": "power mode", "radio": "radio setting"}

EMPTY = {
    "name": "", "system": "", "version": None, "uptime_s": 0, "computer_uptime_s": None,
    "cpu_percent": None, "cpu_temp_c": None, "memory_percent": None, "memory_used_gb": None,
    "memory_total_gb": None, "disk_percent": None, "disk_used_gb": None, "disk_total_gb": None,
    "queue_waiting": 0, "tags_total": 0, "tags_online": 0,
    "hubs": [], "tags": [], "attention": [], "apps": [],
}


# ── the computer ───────────────────────────────────────────────────────────
def _read(path: str) -> str:
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _cpu_times() -> tuple[float, float] | None:
    """(busy, all) processor time so far, in any unit."""
    if os.name == "nt":
        import ctypes
        idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        total = kernel.value + user.value           # Windows counts idle time as kernel time
        return total - idle.value, total
    fields = _read("/proc/stat").partition("\n")[0].split()
    if len(fields) < 6 or fields[0] != "cpu":
        return None
    times = [float(x) for x in fields[1:9]]
    return sum(times) - times[3] - times[4], sum(times)     # 3 and 4: idle, and waiting for a disk


def _memory() -> tuple[float, float] | None:
    """(used, all) memory in bytes."""
    if os.name == "nt":
        import ctypes
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in
                ("total", "free", "page_total", "page_free", "virtual_total", "virtual_free", "extended")]
        status = Status(length=ctypes.sizeof(Status))
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return status.total - status.free, status.total
    found = {}
    for line in _read("/proc/meminfo").splitlines():
        name, _, rest = line.partition(":")
        if name in ("MemTotal", "MemAvailable"):
            found[name] = float(rest.split()[0]) * 1024
    return (found["MemTotal"] - found["MemAvailable"], found["MemTotal"]) if len(found) == 2 else None


def _uptime() -> int | None:
    if os.name == "nt":
        import ctypes
        ticks = ctypes.windll.kernel32.GetTickCount64
        ticks.restype = ctypes.c_ulonglong
        return int(ticks() // 1000)
    text = _read("/proc/uptime").split()
    return int(float(text[0])) if text else None


def _system_name() -> str:
    board = _read("/proc/device-tree/model").strip("\0 \n")
    if board:
        return board
    import platform
    if os.name != "nt":
        try:
            return platform.freedesktop_os_release().get("PRETTY_NAME") or platform.system()
        except OSError:
            pass
    return f"{platform.system()} {platform.release()}".strip()


class Machine:
    """The computer's load. sample() is called every 15 s by the app scheduler."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cpu: deque = deque(maxlen=AVERAGE_S // SAMPLE_S + 1)
        self._system: str | None = None

    def sample(self) -> None:
        times = _cpu_times()
        if times is not None:
            with self._lock:
                self._cpu.append(times)

    def _cpu_percent(self) -> float | None:
        if len(self._cpu) < 2:                  # just started: a short look instead
            self.sample()
            time.sleep(0.1)
            self.sample()
        with self._lock:
            if len(self._cpu) < 2:
                return None
            (busy0, all0), (busy1, all1) = self._cpu[0], self._cpu[-1]
        return round(min(100.0, max(0.0, 100 * (busy1 - busy0) / (all1 - all0)))) if all1 > all0 else None

    def info(self) -> dict:
        import shutil
        import socket

        if self._system is None:
            self._system = _system_name()
        out = {"name": socket.gethostname(), "system": self._system, "computer_uptime_s": _uptime(),
               "cpu_percent": self._cpu_percent()}
        heat = _read("/sys/class/thermal/thermal_zone0/temp").strip()
        out["cpu_temp_c"] = round(int(heat) / 1000) if heat.isdigit() else None
        try:
            disk = shutil.disk_usage(HERE)
            disk = (disk.used, disk.total)
        except OSError:
            disk = None
        for what, pair in (("memory", _memory()), ("disk", disk)):
            used, total = pair or (None, None)
            out[f"{what}_percent"] = round(100 * used / total) if total else None
            out[f"{what}_used_gb"] = round(used / 1e9, 1) if total else None
            out[f"{what}_total_gb"] = round(total / 1e9, 1) if total else None
        return out


# ── ShelfKit ───────────────────────────────────────────────────────────────
def _hub(app, pane: dict) -> dict:
    beat = (pane.get("heartbeat") or {}).get("state")
    problem = ("switched off" if pane["disabled"] else "not connected" if not pane["open"]
               else "not answering" if beat == "fail" else None)
    banner = (pane.get("caps") or {}).get("banner") or ""
    return {"name": pane["label"] or pane["title"] or pane["name"], "model": pane["title"],
            "radio": pane["radio_text"], "firmware": banner.rpartition(" fw=")[2] if " fw=" in banner else None,
            "connected": bool(pane["open"]), "problem": problem, "tags": pane["tags"]}


def hubs(app) -> list[dict]:
    with app.lock:
        counts = app._hub_tags()
        panes = {key: app._pane_state(key, counts) for key in app.keys}
    return [{"_key": key, **_hub(app, p)} for key, p in panes.items() if p["is_hub"] and not p["removed"]]


def tags(app, hub_names: dict) -> list[dict]:
    facts, now = app.tag_facts(), time.time()
    last = {job["addr"]: job for job in app.queue_jobs()}           # the newest one of each tag
    bound = {b["hex_id"]: b["app_id"] for b in app.store.app_bindings()} if app.store is not None else {}
    out = []
    for hex_id, fact in facts.items():
        job, volts = last.get(hex_id), fact["volts"]
        # the page's "Needs attention" (tagRows() in static/app.js), then the silent ones
        if job and job["state"] == "failed":
            problem = f"{JOB_WORDS.get(job['kind'], job['kind'])} failed"
        elif fact["picture"] == "failed":
            problem = "picture not shown"
        elif volts is not None and volts < app.prefs["low_battery_v"]:
            problem = "battery low"
        else:
            problem = "no check-in" if fact["presence"] == "silent" else None
        seen = fact["seen_at"]
        out.append({"id": hex_id, "name": fact["alias"] or hex_id, "model": fact["model"],
                    "hub": hub_names.get(app.tag_hub.get(int(hex_id, 16))), "state": fact["presence"],
                    "seen_minutes": round((now - seen) / 60) if seen else None,
                    "battery_percent": fact["percent"], "battery_volts": volts, "temp_c": fact["temp"],
                    "firmware": fact["fw"], "app": bound.get(hex_id), "problem": problem})
    return sorted(out, key=lambda t: t["name"].lower())


def apps(app) -> list[dict]:
    host = app.inkhost
    if host is None:
        return []
    used: dict[str, int] = {}
    for b in app.store.app_bindings():
        used[b["app_id"]] = used.get(b["app_id"], 0) + 1
    out = [{"id": i, "title": item.app.title if item.app else i, "tags": used.get(i, 0),
            "problem": "does not load" if item.error else None}
           for i, item in list(host.loaded.items()) if not item.disabled]
    return sorted(out, key=lambda a: (-a["tags"], a["title"].lower()))


def status(app, machine: Machine) -> dict:
    """What tag.server() returns; its fields are listed there."""
    the_hubs = hubs(app)
    the_tags = tags(app, {h.pop("_key"): h["name"] for h in the_hubs})
    return {**EMPTY, **machine.info(), "version": app.updates._current,
            "uptime_s": int(time.time() - app.started_at),
            "queue_waiting": sum(j["state"] == "pending" for j in app.queue_jobs()),
            "tags_total": len(the_tags), "tags_online": sum(t["state"] == "online" for t in the_tags),
            "hubs": the_hubs, "tags": the_tags, "attention": [t for t in the_tags if t["problem"]],
            "apps": apps(app)}


def summary(now: dict) -> str:
    """The system in a few lines, without names or ids: for the AI."""
    def count(items) -> str:
        found: dict[str, int] = {}
        for item in items:
            found[item["model"] or "unknown model"] = found.get(item["model"] or "unknown model", 0) + 1
        return ", ".join(f"{n} {what}" for what, n in sorted(found.items())) or "none"
    return (f"The ShelfKit server runs on: {now['system'] or 'unknown'}\n"
            f"Hubs: {count(now['hubs'])} ({sum(h['connected'] for h in now['hubs'])} connected)\n"
            f"Tags on all hubs: {count(now['tags'])} ({now['tags_online']} online, "
            f"{len(now['attention'])} need attention)\n"
            f"Apps: {len(now['apps'])}, {sum(a['tags'] > 0 for a in now['apps'])} of them on a tag")

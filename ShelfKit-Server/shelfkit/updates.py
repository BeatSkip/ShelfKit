"""New ShelfKit releases: look on GitHub once a day, and install one from the page.

    GET  /api/updates            what runs, the newest release, and how an install is going
    POST /api/updates/check      look now
    POST /api/updates/install    {"version": "v1.5.0"}, the one the page showed

Only a folder made by install.sh is updated here (`managed()`): a clone somebody works in is theirs
to pull. The steps themselves are install.sh's, run with --code-only: it needs no root, keeps a copy
of the database, and goes back by itself when a step fails. Then the server restarts through its
supervisor, and when the new version does not start, the supervisor calls rollback().

The steps are those of the version that was there before. So what a new version needs besides its code, the
new version gets itself when it starts: compiled_parts().

Anyone who can open the page can press the button, but never choose what is installed: the server
takes only the release GitHub calls the latest, from the address in REPO_URL.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
REPO_URL = os.environ.get("SHELFKIT_REPO_URL", "https://github.com/BeatSkip/ShelfKit")
API_URL = os.environ.get("SHELFKIT_API_URL", "https://api.github.com/repos/BeatSkip/ShelfKit")
SETTING_KEY = "updates"
CHECK_S = 24 * 3600
FIRST_CHECK_S = 60
RETRY_S = 3600                  # GitHub was out of reach
PARTS_TRIES = 24                # once an hour: a release may be out before its compiled parts are
SETTLE_S = 8                    # the new version is good once it has served this long
INSTALL_LIMIT_S = 30 * 60       # a first install of the packages on a small Pi is slow
BUSY_LIMIT_S = 15 * 60          # wait this long for a transfer to end before the restart
NOTES_MAX = 20_000
MARK = ".git/shelfkit-installer"
RE_TAG = re.compile(r"v\d+\.\d+\.\d+")


def number(tag: str | None) -> tuple[int, ...] | None:
    return tuple(int(n) for n in tag[1:].split(".")) if tag and RE_TAG.fullmatch(tag) else None


def managed(root: Path = REPO_ROOT) -> str | None:
    """What install.sh put in this folder ("v1.4.0", "main"), or None when it did not."""
    try:
        return (root / MARK).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _git(root: Path, *args: str) -> str | None:
    import subprocess
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


# ── what the next start has to know ────────────────────────────────────────
def _note_path(root: Path) -> Path:
    return root / "ShelfKit-Server" / "data" / "update.json"


def read_note(root: Path = REPO_ROOT) -> dict:
    try:
        note = json.loads(_note_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return note if isinstance(note, dict) else {}


def write_note(note: dict, root: Path = REPO_ROOT) -> None:
    path = _note_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(note, indent=1), encoding="utf-8")
    tmp.replace(path)


def rollback(root: Path = REPO_ROOT) -> bool:
    """Called by the supervisor when the server ended with an error. True = it was the first start
    of a new version, and the one before it is back in place."""
    note = read_note(root)
    if note.get("state") != "restarting" or not re.fullmatch(r"[0-9a-f]{40}", str(note.get("commit"))):
        return False
    # files changed on the Develop screen stay: they are set aside for the switch
    aside = bool(_git(root, "status", "--porcelain", "--untracked-files=no"))
    who = ("-c", "user.name=ShelfKit", "-c", "user.email=shelfkit@localhost")
    if aside and _git(root, *who, "stash", "push") is None:
        return False
    back = _git(root, "checkout", "--detach", note["commit"]) is not None
    if aside and _git(root, *who, "stash", "pop") is None:
        _git(root, "reset", "--hard")           # they clash; the stash still has them
    if not back:
        return False
    (root / MARK).write_text(f"{note.get('from')}\n", encoding="utf-8")
    write_note({**note, "state": "failed", "at": time.time(),
                "error": f"{note.get('to')} did not start, so {note.get('from')} is back"}, root)
    return True


class Updates:
    def __init__(self, app, root: Path = REPO_ROOT) -> None:
        self.app = app
        self.root = root
        self.lock = threading.Lock()
        saved = (app.store.setting(SETTING_KEY, {}) if app.store is not None else {}) or {}
        self.latest: dict | None = saved.get("latest") if isinstance(saved, dict) else None
        self.checked_at: float | None = saved.get("checked_at") if isinstance(saved, dict) else None
        self.error: str | None = None           # of the last look
        self.job: dict | None = None            # the install that runs now
        self.channel = managed(root)
        self._current_val: str | None = self.channel if number(self.channel) else None
        self._current_checked: bool = self._current_val is not None

    @property
    def _current(self) -> str | None:
        """The release version this copy runs (resolved lazily so startup never blocks on git)."""
        if not self._current_checked:
            with self.lock:
                if not self._current_checked:
                    tag = (_git(self.root, "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*")
                           if (self.root / ".git").exists() else None)
                    self._current_val = tag if number(tag) else None
                    self._current_checked = True
        return self._current_val

    @_current.setter
    def _current(self, value: str | None) -> None:
        self._current_val = value
        self._current_checked = True

    # ── looking ────────────────────────────────────────────────────────────
    def start(self) -> None:
        threading.Thread(target=self._loop, name="updates", daemon=True).start()
        if not self._current_checked:
            threading.Thread(target=lambda: self._current, name="updates-ver", daemon=True).start()
        if read_note(self.root).get("state") == "restarting":
            threading.Timer(SETTLE_S, self.settled).start()
        if self.channel is not None and os.name != "nt":
            threading.Thread(target=self._parts_loop, name="compiled-parts", daemon=True).start()

    def _parts_loop(self) -> None:
        time.sleep(SETTLE_S)            # not while the server and its hubs start
        for _try in range(PARTS_TRIES):
            if self.compiled_parts():
                return
            time.sleep(RETRY_S)

    def compiled_parts(self) -> bool:
        """Get the compiled parts (native/) of this release, if the update did not bring them: the one that
        installs an update is the version before it, which may not know them. False = try again later."""
        from . import eco, firmware, native, native_install

        if native.platform_tag() is None or os.environ.get("SHELFKIT_NO_NATIVE"):
            return True
        tag = self._current or (self.latest or {}).get("version")
        if not number(tag):
            return False
        try:
            stamp = (native.BIN_DIR / native.platform_tag() / native_install.STAMP_NAME).read_text(encoding="utf-8").strip()
        except OSError:
            stamp = None
        # a copy that follows main gets those of the newest release, which its last tag may not say
        if stamp and (stamp == tag or self.channel == "main" and stamp == (self.latest or {}).get("version")):
            return True
        try:
            ok, why = native_install.install_native(tag=tag)
        except Exception as exc:  # noqa: BLE001 - the server works without them
            ok, why = False, str(exc)
        if not ok:
            return "no archive" in why          # not made for this computer: asking again won't help
        native.reset_cache()
        firmware._reset_native()
        eco._native.cache_clear()
        self.app._event("update", None, f"compiled parts of {tag} installed")
        return True

    def _loop(self) -> None:
        time.sleep(FIRST_CHECK_S)
        while True:
            if self.app.prefs.get("update_check", True):
                wait = CHECK_S - (time.time() - (self.checked_at or 0))
                if wait <= 0:
                    self.check()
                    wait = RETRY_S if self.error else CHECK_S
            else:
                wait = CHECK_S
            time.sleep(min(max(wait, 60), RETRY_S))     # often enough to notice a changed setting

    def check(self) -> dict:
        import urllib.error
        import urllib.request

        request = urllib.request.Request(API_URL + "/releases/latest",
                                         headers={"Accept": "application/vnd.github+json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:
                found = json.loads(reply.read(1_000_000))
            tag = str(found.get("tag_name") or "")
            if not number(tag):
                raise ValueError(f"the latest release has no usable version ({tag[:40]!r})")
            self.latest = {"version": tag, "name": str(found.get("name") or tag)[:200],
                           "notes": str(found.get("body") or "")[:NOTES_MAX],
                           "at": str(found.get("published_at") or "")[:40],
                           "url": f"{REPO_URL}/releases/tag/{tag}"}
            self.error = None
            self.checked_at = time.time()
            self.app._save_setting(SETTING_KEY, {"latest": self.latest, "checked_at": self.checked_at})
        except urllib.error.HTTPError as exc:
            self.error = ("GitHub allows no more requests from this address for now" if exc.code in (403, 429)
                          else f"GitHub answered {exc.code}")
        except (OSError, ValueError) as exc:
            self.error = f"Could not ask GitHub: {getattr(exc, 'reason', None) or exc}"
        return self.info()

    def available(self) -> str | None:
        """The version of a newer release, or None."""
        new = number((self.latest or {}).get("version"))
        if not new:
            return None
        now = number(self._current)
        return self.latest["version"] if now and new > now else None

    def _why_not(self) -> str | None:
        """Why this server can't install one itself."""
        if self.channel is None:
            return ("This copy of ShelfKit was not made by the install script. Update it the way you "
                    "got it, for example with git pull.")
        if not (self.root / "install.sh").is_file() or os.name == "nt":
            return "Update it with the command: shelfkit update"
        if not (self.app.supervised and self.app._restart_cb is not None):
            return "The server runs without its supervisor, so it can't restart itself. Use: shelfkit update"
        return None

    def info(self) -> dict:
        note = read_note(self.root)
        last = ({k: note.get(k) for k in ("state", "from", "to", "at", "error")}
                if note.get("state") in ("done", "failed") else None)
        return {"current": self._current, "channel": "main" if self.channel == "main" else "release",
                "managed": self.channel is not None, "latest": self.latest, "available": self.available(),
                "checked_at": self.checked_at, "error": self.error, "why_not": self._why_not(),
                "job": self.job, "last": last}

    # ── installing ─────────────────────────────────────────────────────────
    def install(self, version: str) -> dict:
        why = self._why_not()
        if why:
            return {"ok": False, "error": why}
        if self.channel == "main":
            if version != "main":
                return {"ok": False, "error": "this ShelfKit follows the newest code, not the releases"}
        elif version != self.available():
            return {"ok": False, "error": "that is not a newer release; check again"}
        busy = self.app._busy_reasons()
        if busy:
            return {"ok": False, "error": f"ShelfKit is busy ({'; '.join(busy)}). Try again when it is done."}
        with self.lock:
            if self.job and self.job["state"] == "running":
                return {"ok": False, "error": "an update is already running"}
            self.job = {"state": "running", "to": version, "step": "Starting", "error": None, "at": time.time()}
        threading.Thread(target=self._install, args=(version,), name="update", daemon=True).start()
        return {"ok": True}

    def _install(self, version: str) -> None:
        job = self.job
        try:
            commit = _git(self.root, "rev-parse", "HEAD")
            if not commit:
                raise RuntimeError("git can't read the ShelfKit folder")
            # a copy: bash reads a script while it runs, and this one is replaced by the new version
            script = (self.root / "install.sh").read_text(encoding="utf-8")
            tail = self._run(script, version, job)
            if tail is not None:
                raise RuntimeError(tail)
            job["step"] = "Waiting for a transfer to finish"
            end = time.monotonic() + BUSY_LIMIT_S
            while self.app._busy_reasons() and time.monotonic() < end:
                time.sleep(1)
            write_note({"state": "restarting", "from": self.channel, "to": version, "commit": commit,
                        "at": time.time()}, self.root)
            job["step"] = "Restarting"
            ok, _status, answer = self.app.request_restart(force=True)
            if not ok:
                rollback(self.root)
                raise RuntimeError(answer.get("error") or "the server could not restart")
        except Exception as exc:  # noqa: BLE001 - shown on the page
            job.update(state="failed", error=str(exc)[-600:])
            self.app._event("update", None, f"update to {version} failed: {job['error'][:200]}")

    def _run(self, script: str, version: str, job: dict) -> str | None:
        """install.sh --code-only. None = fine, else what went wrong."""
        import subprocess

        env = {**os.environ, "NO_COLOR": "1"}
        proc = subprocess.Popen(
            ["bash", "-s", "--", "--code-only", "--dir", str(self.root), "--version", version],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", env=env, cwd=str(self.root))
        timer = threading.Timer(INSTALL_LIMIT_S, proc.kill)
        timer.start()
        lines: list[str] = []
        try:
            proc.stdin.write(script)
            proc.stdin.close()
            for line in proc.stdout:            # "  … Downloading\r  ✓ Downloading"
                text = line.replace("\r", "\n").strip().split("\n")[-1].strip()
                if text:
                    lines.append(text)
                    job["step"] = text.lstrip("✓✗!… ")
            code = proc.wait()
        finally:
            timer.cancel()
        if code == 0:
            return None
        errors = [line for line in lines if line.startswith("Error:")]
        return errors[-1].removeprefix("Error:").strip() if errors else "\n".join(lines[-3:]) or f"it ended with {code}"

    def settled(self) -> None:
        """The new version has served for a while: keep it."""
        note = read_note(self.root)
        if note.get("state") == "restarting":
            write_note({**note, "state": "done", "at": time.time()}, self.root)
            self.app._event("update", None, f"updated from {note.get('from')} to {note.get('to')}")

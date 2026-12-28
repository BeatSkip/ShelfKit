"""Restart supervisor for shelfkit-server.py.

Keeps shelfkit-server.py running as a child process so a localhost-only
POST /api/admin/restart can cleanly close COM ports + SQLite, exit with
RESTART_EXIT_CODE (42), verify Python syntax, and respawn in the same
console window without opening extra browser tabs.
"""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

from . import updates            # now, not when it is needed: a new version may be broken

RESTART_EXIT_CODE = 42
SUPERVISED_ENV = "SHELFKIT_SUPERVISED"
FAST_CRASH_S = 3.0
RESPAWN_DELAY_S = 0.05

# In-memory cache of syntax-verified (mtime_ns, size) per file path.
_SYNTAX_CACHE: dict[str, tuple[int, int]] = {}
_PYC_MAGIC = importlib.util.MAGIC_NUMBER


def _pyc_matches(path: Path, st: os.stat_result, now: float) -> bool:
    """True if a fresh timestamp-based .pyc for this exact file proves valid syntax."""
    if now - st.st_mtime < 2.0:
        return False
    try:
        pyc = Path(importlib.util.cache_from_source(str(path)))
        with pyc.open("rb") as fh:
            hdr = fh.read(16)
    except OSError:
        return False
    if len(hdr) != 16 or hdr[:4] != _PYC_MAGIC:
        return False
    bitfield, pyc_mtime, pyc_size = struct.unpack("<III", hdr[4:16])
    return (
        bitfield == 0
        and pyc_mtime == (int(st.st_mtime) & 0xFFFFFFFF)
        and pyc_size == (st.st_size & 0xFFFFFFFF)
    )


def status_path(server_dir: Path) -> Path:
    return server_dir / "data" / ".last-restart.json"


def consume_supervised_env() -> bool:
    """Return True if launched by run_supervised(), removing the marker so child
    processes (flasher, axsdb, InkApps) never inherit it. Works reliably through
    Windows .venv launcher stubs where os.getppid() is the stub PID."""
    return (os.environ.pop(SUPERVISED_ENV, None) or "").strip() == "1"


def check_syntax(server_dir: Path) -> list[str]:
    """In-memory syntax check of shelfkit-server.py and shelfkit/**/*.py (writes no .pyc).

    Skips recompiling untouched files already verified in this process or backed by a
    matching timestamp-based .pyc older than 2 s, while always compiling modified or
    uncached files.
    """
    errors: list[str] = []
    targets: list[Path] = []
    entry = server_dir / "shelfkit-server.py"
    if entry.is_file():
        targets.append(entry)
    pkg = server_dir / "shelfkit"
    if pkg.is_dir():
        for py in sorted(pkg.rglob("*.py")):
            if "__pycache__" in py.parts:
                continue
            targets.append(py)
    now = time.time()
    for path in targets:
        key = str(path)
        try:
            st = path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
            if _SYNTAX_CACHE.get(key) == stamp:
                continue
            if _pyc_matches(path, st, now):
                _SYNTAX_CACHE[key] = stamp
                continue
            source = path.read_bytes()
            compile(source, key, "exec")
            _SYNTAX_CACHE[key] = stamp
        except (SyntaxError, ValueError, OSError) as exc:
            _SYNTAX_CACHE.pop(key, None)
            errors.append(f"{path.name}: {exc}")
    return errors


def _write_status(server_dir: Path, payload: dict) -> None:
    path = status_path(server_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def read_last_status(server_dir: Path) -> dict | None:
    path = status_path(server_dir)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _child_args(argv: list[str], restarted: bool) -> list[str]:
    out = [a for a in argv if a != "--no-supervise"]
    if restarted and "--no-browser" not in out:
        out.append("--no-browser")
    return out


def _stop_child(proc: subprocess.Popen | None, already_signalled: bool = False) -> None:
    """Wait for the child to close COM ports/SQLite cleanly before escalating."""
    if proc is None or proc.poll() is not None:
        return
    if already_signalled:
        # On POSIX Ctrl+C already reaches the process group; wait first so we do
        # not send a duplicate SIGINT while the child's finally block is closing ports.
        try:
            proc.wait(timeout=2.0)
            return
        except subprocess.TimeoutExpired:
            pass
    if os.name != "nt":
        try:
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=4.0)
            return
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            proc.wait(timeout=4.0)
            return
        except subprocess.TimeoutExpired:
            pass
    try:
        proc.terminate()
        proc.wait(timeout=2.0)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
        except OSError:
            pass


def run_supervised(script: Path, argv: list[str]) -> int:
    """Spawn `script` in a restart loop until it exits cleanly or crashes."""
    server_dir = script.resolve().parent
    restarted = False
    proc: subprocess.Popen | None = None
    terminating = False

    def _on_term(_signum, _frame) -> None:
        nonlocal terminating
        terminating = True
        _stop_child(proc, already_signalled=False)

    prev_sigterm = None
    if hasattr(signal, "SIGTERM"):
        try:
            prev_sigterm = signal.signal(signal.SIGTERM, _on_term)
        except (ValueError, OSError):
            prev_sigterm = None

    try:
        while not terminating:
            if restarted:
                errors = check_syntax(server_dir)
                if errors:
                    msg = "restart aborted: Python syntax error:\n" + "\n".join(errors)
                    print(msg, file=sys.stderr, flush=True)
                    _write_status(server_dir, {
                        "ok": False, "at": time.time(), "phase": "syntax", "errors": errors,
                    })
                    return 1
                time.sleep(RESPAWN_DELAY_S)

            env = dict(os.environ)
            env[SUPERVISED_ENV] = "1"
            cmd = [sys.executable, str(script), *_child_args(argv, restarted)]
            started = time.monotonic()

            try:
                proc = subprocess.Popen(cmd, env=env)
            except OSError as exc:
                print(f"supervisor: failed to start server: {exc}", file=sys.stderr, flush=True)
                _write_status(server_dir, {
                    "ok": False, "at": time.time(), "phase": "spawn", "error": str(exc),
                })
                return 1

            try:
                code = proc.wait()
            except KeyboardInterrupt:
                _stop_child(proc, already_signalled=True)
                return 0

            if terminating:
                return 0

            if code == RESTART_EXIT_CODE:
                restarted = True
                print("supervisor: restarting ShelfKit server...", flush=True)
                continue

            if code != 0 and updates.rollback(server_dir.parent):
                restarted = True
                print("supervisor: the new version did not start; the one before it is back", flush=True)
                continue

            elapsed = time.monotonic() - started
            if restarted and code != 0 and elapsed < FAST_CRASH_S:
                _write_status(server_dir, {
                    "ok": False, "at": time.time(), "phase": "crash",
                    "exit_code": code, "elapsed_s": round(elapsed, 2),
                })
            return code
    finally:
        if prev_sigterm is not None:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except (ValueError, OSError):
                pass
    return 0

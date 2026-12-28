"""Discover and load compiled native shared libraries (`shelfkit_core`, `shelfkit_draw`, `shelfkit_web`).

Libraries live in the git-ignored folder:

    ShelfKit-Server/native/bin/<os>-<arch>/<name><ext>

where `<os>-<arch>` is one of:
    windows-x64, linux-arm64, linux-armv7, linux-x64, darwin-arm64, darwin-x64

All libraries expose a plain C ABI loaded via `ctypes`, so one binary works across Python versions.
In environments where native libraries cannot load (such as the browser Pyodide demo) or are not
installed, `load(name)` returns `None` and `reason(name)` explains why.

Set `SHELFKIT_NO_NATIVE=1` (or a comma-separated list of library names) to force the Python path
for comparison tests or debugging.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

NATIVE_DIR = Path(__file__).resolve().parents[1] / "native"
BIN_DIR = NATIVE_DIR / "bin"
KNOWN_LIBRARIES = ("shelfkit_core", "shelfkit_draw", "shelfkit_web")

_lock = threading.Lock()
_libs: dict[str, object | None] = {}
_reasons: dict[str, str | None] = {}


def normalize_name(name: str) -> str:
    """'core' -> 'shelfkit_core', 'shelfkit_core' -> 'shelfkit_core'."""
    clean = str(name or "").strip()
    if not clean:
        raise ValueError("library name must not be empty")
    return clean if clean.startswith("shelfkit_") else f"shelfkit_{clean}"


def _arch_tag() -> str | None:
    import platform

    machine = (platform.machine() or "").strip().lower()
    if machine in ("amd64", "x86_64", "x64"):
        return "x64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    if machine in ("armv7l", "armv7", "armv7hl", "armhf"):
        return "armv7"
    return None


def platform_tag() -> str | None:
    """Canonical `<os>-<arch>` folder name, or None on unsupported / browser (Pyodide) platforms."""
    if sys.platform == "emscripten" or "pyodide" in sys.modules:
        return None
    if sys.platform == "win32":
        os_name = "windows"
    elif sys.platform.startswith("linux"):
        os_name = "linux"
    elif sys.platform == "darwin":
        os_name = "darwin"
    else:
        return None
    arch = _arch_tag()
    return f"{os_name}-{arch}" if arch else None


def extension(tag: str | None = None) -> str:
    """Shared library file extension for `tag` (or this host)."""
    t = tag or platform_tag() or ""
    if t.startswith("windows-") or (not t and sys.platform == "win32"):
        return ".dll"
    if t.startswith("darwin-") or (not t and sys.platform == "darwin"):
        return ".dylib"
    return ".so"


def _disabled(base: str) -> bool:
    raw = (os.environ.get("SHELFKIT_NO_NATIVE") or "").strip().lower()
    if not raw or raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on", "all", "*"):
        return True
    parts = {p.strip() for p in raw.split(",") if p.strip()}
    short = base.removeprefix("shelfkit_")
    return base in parts or short in parts


def library_path(name: str, tag: str | None = None) -> Path | None:
    """Path to the native library for `name`, preferring `<name><ext>` then `lib<name><ext>`."""
    base = normalize_name(name)
    plat = tag if tag is not None else platform_tag()
    if not plat:
        return None
    ext = extension(plat)
    folder = BIN_DIR / plat
    direct = folder / f"{base}{ext}"
    if direct.is_file():
        return direct
    if ext != ".dll":
        prefixed = folder / f"lib{base}{ext}"
        if prefixed.is_file():
            return prefixed
    return direct


def _version_problem(lib, base: str, abi: int | None) -> str | None:
    if abi is None:
        return None
    import ctypes

    try:
        version = getattr(lib, f"sk_{base.removeprefix('shelfkit_')}_abi_version")
    except AttributeError as exc:
        return str(exc)
    version.argtypes, version.restype = [], ctypes.c_uint32
    return None if version() == abi else f"it is version {version()}, this server needs {abi}"


def load(name: str, abi: int | None = None):
    """Load `name` (e.g. 'shelfkit_core' or 'core') via ctypes. Returns CDLL or None.

    `abi`: the version the caller was written for, which the library must give in
    `sk_<core|draw|web>_abi_version()`. An update whose download failed leaves the libraries of the
    version before it, and those must not be called in another way than they expect."""
    base = normalize_name(name)
    with _lock:
        if base in _libs:
            lib = _libs[base]
            why = _version_problem(lib, base, abi) if lib is not None else None
            if why:                         # loaded before by a caller that named no version
                _libs[base], _reasons[base] = None, f"could not load {base}: {why}"
            return _libs[base]

    if _disabled(base):
        why = f"{base} disabled via SHELFKIT_NO_NATIVE"
        with _lock:
            _libs[base] = None
            _reasons[base] = why
        return None

    plat = platform_tag()
    if not plat:
        if sys.platform == "emscripten" or "pyodide" in sys.modules:
            why = f"{base} unavailable in browser/Pyodide environment"
        else:
            import platform

            why = f"{base} has no prebuilt platform tag for {sys.platform}/{platform.machine()}"
        with _lock:
            _libs[base] = None
            _reasons[base] = why
        return None

    path = library_path(base, plat)
    if path is None or not path.is_file():
        why = (
            f"{base} not found at {path} "
            "(build with ShelfKit-Server/native/build.py or download release binaries)"
        )
        with _lock:
            _libs[base] = None
            _reasons[base] = why
        return None

    try:
        import ctypes

        lib = ctypes.CDLL(str(path))
        why = _version_problem(lib, base, abi)
        if why:
            raise OSError(why)
    except OSError as exc:
        why = f"could not load {path}: {exc}"
        with _lock:
            _libs[base] = None
            _reasons[base] = why
        return None

    with _lock:
        _libs[base] = lib
        _reasons[base] = None
    return lib


def reason(name: str) -> str | None:
    """Why `load(name)` returned None, or None if loaded (attempts load if not yet checked)."""
    base = normalize_name(name)
    if base not in _libs:
        load(base)
    with _lock:
        return _reasons.get(base)


def reset_cache() -> None:
    """Clear cached library handles and failure reasons (for tests)."""
    with _lock:
        _libs.clear()
        _reasons.clear()


def status(names: tuple[str, ...] = KNOWN_LIBRARIES) -> dict:
    """Summary of platform and native library load status."""
    plat = platform_tag()
    items = {}
    for name in names:
        base = normalize_name(name)
        lib = load(base)
        path = library_path(base, plat)
        items[base] = {
            "loaded": lib is not None,
            "path": str(path) if path is not None else None,
            "reason": reason(base),
        }
    return {"platform": plat, "libraries": items}

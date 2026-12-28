#!/usr/bin/env python3
"""Download and SHA-256 verify prebuilt ShelfKit native libraries for this platform.

    python ShelfKit-Server/shelfkit/native_install.py                # latest release, if missing
    python ShelfKit-Server/shelfkit/native_install.py --version v1.5.0 --force

Used on Windows, by setup.cmd and by start.cmd when it installs the Python packages.
On Linux, install.sh performs the same verified download automatically.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from shelfkit import native  # noqa: E402

REPO_URL = os.environ.get("SHELFKIT_REPO_URL", "https://github.com/BeatSkip/ShelfKit").rstrip("/")
STAMP_NAME = ".release"
RE_LIB_FILE = re.compile(r"^(?:lib)?shelfkit_[a-z0-9_]+\.(?:dll|so|dylib)$")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _latest_tag(repo_url: str, timeout: float = 15.0) -> str | None:
    req = urllib.request.Request(f"{repo_url}/releases/latest", headers={"User-Agent": "ShelfKit"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final = resp.geturl()
    except (OSError, urllib.error.URLError, ValueError):
        return None
    if "/releases/tag/" not in final:
        return None
    return final.rsplit("/releases/tag/", 1)[1].strip("/") or None


def _download(url: str, dest: Path, timeout: float = 60.0) -> bool:
    req = urllib.request.Request(url, headers={"User-Agent": "ShelfKit"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            with dest.open("wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
        return True
    except (OSError, urllib.error.URLError, ValueError):
        return False


def _parse_sums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            out[parts[1].lstrip("*")] = parts[0].lower()
    return out


def install_native(
    *,
    tag: str | None = None,
    repo_url: str = REPO_URL,
    bin_dir: Path | None = None,
    plat: str | None = None,
    force: bool = False,
    timeout: float = 30.0,
) -> tuple[bool, str]:
    """Download, verify, and extract native libraries for `plat`. Returns (ok, message)."""
    plat = plat or native.platform_tag()
    if not plat:
        return False, "no prebuilt native libraries for this platform"
    ext = native.extension(plat)
    dest_dir = (bin_dir or native.BIN_DIR) / plat
    core_file = dest_dir / f"shelfkit_core{ext}"
    stamp_file = dest_dir / STAMP_NAME

    if not force and core_file.is_file():       # one built here has no stamp
        if not tag or (stamp_file.is_file() and stamp_file.read_text(encoding="utf-8").strip() == tag):
            return True, f"already installed in {dest_dir}"

    resolved_tag = tag or _latest_tag(repo_url, timeout=min(timeout, 15.0))
    if not resolved_tag:
        return False, "could not resolve latest release tag"

    archive_name = (
        f"shelfkit-native-{plat}.zip"
        if plat.startswith("windows-")
        else f"shelfkit-native-{plat}.tar.gz"
    )
    base_url = f"{repo_url}/releases/download/{resolved_tag}"

    with tempfile.TemporaryDirectory(prefix="shelfkit-native-") as td:
        tmp = Path(td)
        sums_file = tmp / "SHA256SUMS.txt"
        if not _download(f"{base_url}/SHA256SUMS-native.txt", sums_file, timeout=timeout):
            return False, f"release {resolved_tag} has no native checksums"

        sums = _parse_sums(sums_file.read_text(encoding="utf-8", errors="replace"))
        expected = sums.get(archive_name)
        if not expected:
            return False, f"release {resolved_tag} has no archive {archive_name}"

        archive_path = tmp / archive_name
        if not _download(f"{base_url}/{archive_name}", archive_path, timeout=timeout):
            return False, f"could not download {archive_name}"

        actual = _sha256(archive_path)
        if actual != expected:
            return False, f"checksum mismatch for {archive_name} (expected {expected[:12]}, got {actual[:12]})"

        dest_dir.mkdir(parents=True, exist_ok=True)
        extracted: list[str] = []
        if archive_name.endswith(".zip"):
            with zipfile.ZipFile(archive_path) as zf:
                for member in zf.infolist():
                    name = Path(member.filename).name
                    if member.is_dir() or name != member.filename or not RE_LIB_FILE.fullmatch(name):
                        continue
                    target = dest_dir / name
                    tmp_out = dest_dir / f".{name}.tmp"
                    tmp_out.write_bytes(zf.read(member))
                    tmp_out.replace(target)
                    extracted.append(name)
        else:
            with tarfile.open(archive_path, "r:gz") as tf:
                for member in tf.getmembers():
                    name = Path(member.name).name
                    if not member.isfile() or name != member.name.lstrip("./") or not RE_LIB_FILE.fullmatch(name):
                        continue
                    src_fh = tf.extractfile(member)
                    if src_fh is None:
                        continue
                    target = dest_dir / name
                    tmp_out = dest_dir / f".{name}.tmp"
                    tmp_out.write_bytes(src_fh.read())
                    os.chmod(tmp_out, 0o755)
                    tmp_out.replace(target)
                    extracted.append(name)

        if not extracted:
            return False, f"{archive_name} contained no shelfkit_* libraries"
        stamp_file.write_text(f"{resolved_tag}\n", encoding="utf-8")
        return True, f"installed {', '.join(sorted(extracted))} ({resolved_tag}) into {dest_dir}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--version", default="", help="release tag (default: latest)")
    ap.add_argument("--force", action="store_true", help="re-download even if already present")
    ap.add_argument("--quiet", action="store_true", help="only print errors")
    args = ap.parse_args(argv)
    try:
        ok, msg = install_native(tag=args.version or None, force=args.force)
    except (OSError, tarfile.TarError, zipfile.BadZipFile) as exc:      # such as a library in use on Windows
        ok, msg = False, str(exc)
    if not ok:
        print(f"No compiled parts installed: {msg}. The server works without them, slower.", file=sys.stderr)
    elif not args.quiet:
        print(f"Compiled parts: {msg}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

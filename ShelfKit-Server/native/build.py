#!/usr/bin/env python3
"""Build ShelfKit's native Rust libraries into ShelfKit-Server/native/bin/<os>-<arch>/.

    python ShelfKit-Server/native/build.py                       # build all workspace crates for this host
    python ShelfKit-Server/native/build.py --crate core          # build one crate
    python ShelfKit-Server/native/build.py --target aarch64-unknown-linux-gnu --dist dist/

Outputs:
    ShelfKit-Server/native/bin/<os>-<arch>/shelfkit_<crate><ext>

With `--dist <dir>`, also packages `shelfkit-native-<os>-<arch>.tar.gz` (or `.zip` on Windows)
and appends/writes `SHA256SUMS-native.txt` ready to attach to a GitHub release.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

NATIVE_DIR = Path(__file__).resolve().parent
BIN_DIR = NATIVE_DIR / "bin"

TARGET_TO_PLATFORM = {
    "x86_64-pc-windows-msvc": ("windows-x64", ".dll", ""),
    "x86_64-pc-windows-gnu": ("windows-x64", ".dll", ""),
    "x86_64-unknown-linux-gnu": ("linux-x64", ".so", "lib"),
    "aarch64-unknown-linux-gnu": ("linux-arm64", ".so", "lib"),
    "armv7-unknown-linux-gnueabihf": ("linux-armv7", ".so", "lib"),
    "aarch64-apple-darwin": ("darwin-arm64", ".dylib", "lib"),
    "x86_64-apple-darwin": ("darwin-x64", ".dylib", "lib"),
}


def host_platform() -> tuple[str, str, str]:
    """Return (platform_tag, ext, cargo_lib_prefix) for this machine."""
    machine = (platform.machine() or "").strip().lower()
    if machine in ("amd64", "x86_64", "x64"):
        arch = "x64"
    elif machine in ("aarch64", "arm64"):
        arch = "arm64"
    elif machine in ("armv7l", "armv7", "armv7hl", "armhf"):
        arch = "armv7"
    else:
        raise SystemExit(f"unsupported host architecture: {machine!r}")
    if sys.platform == "win32":
        return f"windows-{arch}", ".dll", ""
    if sys.platform.startswith("linux"):
        return f"linux-{arch}", ".so", "lib"
    if sys.platform == "darwin":
        return f"darwin-{arch}", ".dylib", "lib"
    raise SystemExit(f"unsupported host OS: {sys.platform!r}")


def workspace_crates() -> list[tuple[str, str]]:
    """Read workspace members from native/Cargo.toml -> [(member_dir, lib_name)]."""
    manifest = (NATIVE_DIR / "Cargo.toml").read_text(encoding="utf-8")
    match = re.search(r"members\s*=\s*\[(.*?)\]", manifest, re.S)
    if not match:
        return []
    members = re.findall(r'"([^"]+)"', match.group(1))
    out: list[tuple[str, str]] = []
    for member in members:
        crate_toml = NATIVE_DIR / member / "Cargo.toml"
        if not crate_toml.is_file():
            continue
        text = crate_toml.read_text(encoding="utf-8")
        # Prefer [lib] name if present, else [package] name
        lib_block = re.search(r"\[lib\](.*?)(?:\n\[|\Z)", text, re.S)
        name_m = (
            re.search(r'^\s*name\s*=\s*"([^"]+)"', lib_block.group(1), re.M)
            if lib_block
            else None
        )
        if not name_m:
            name_m = re.search(r'^\s*name\s*=\s*"([^"]+)"', text, re.M)
        if name_m:
            out.append((member, name_m.group(1)))
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def package_dist(plat: str, out_dir: Path, files: list[Path], dist_dir: Path) -> Path:
    dist_dir.mkdir(parents=True, exist_ok=True)
    if plat.startswith("windows-"):
        archive = dist_dir / f"shelfkit-native-{plat}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for f in sorted(files):
                zf.write(f, f.name)
    else:
        archive = dist_dir / f"shelfkit-native-{plat}.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            for f in sorted(files):
                tf.add(f, arcname=f.name)
    sums_path = dist_dir / "SHA256SUMS-native.txt"
    existing: dict[str, str] = {}
    if sums_path.is_file():
        for line in sums_path.read_text(encoding="utf-8").splitlines():
            parts = line.strip().split()
            if len(parts) == 2:
                existing[parts[1].lstrip("*")] = parts[0]
    existing[archive.name] = sha256_file(archive)
    sums_path.write_text(
        "".join(f"{digest}  {name}\n" for name, digest in sorted(existing.items())),
        encoding="utf-8",
        newline="\n",
    )
    return archive


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--crate", action="append", help="workspace member or package name to build (default: all)")
    ap.add_argument("--target", default="", help="Rust target triple for cross-compilation")
    ap.add_argument("--profile", default="release", choices=("release", "debug"))
    ap.add_argument("--target-dir", default="", help="override Cargo target directory")
    ap.add_argument("--out", default="", help="override output directory (default: native/bin/<os>-<arch>)")
    ap.add_argument("--dist", default="", help="also write release archive + SHA256SUMS-native.txt here")
    args = ap.parse_args(argv)

    if shutil.which("cargo") is None:
        print("cargo not found on PATH: install Rust or download prebuilt binaries.", file=sys.stderr)
        return 1

    all_crates = workspace_crates()
    if not all_crates:
        print(f"no workspace crates found in {NATIVE_DIR / 'Cargo.toml'}", file=sys.stderr)
        return 1

    if args.crate:
        wanted = set(args.crate)
        selected = [(m, pkg) for m, pkg in all_crates if m in wanted or pkg in wanted]
        if not selected:
            print(f"unknown crate(s): {', '.join(args.crate)}", file=sys.stderr)
            return 1
    else:
        selected = all_crates

    if args.target:
        if args.target not in TARGET_TO_PLATFORM:
            print(f"unsupported target triple {args.target!r}; known: {', '.join(TARGET_TO_PLATFORM)}",
                  file=sys.stderr)
            return 1
        plat, ext, cargo_prefix = TARGET_TO_PLATFORM[args.target]
    else:
        plat, ext, cargo_prefix = host_platform()

    target_dir = Path(args.target_dir).resolve() if args.target_dir else (NATIVE_DIR / "target")
    cmd = ["cargo", "build", "--manifest-path", str(NATIVE_DIR / "Cargo.toml"),
           "--target-dir", str(target_dir)]
    if args.profile == "release":
        cmd.append("--release")
    if args.target:
        cmd += ["--target", args.target]
    for _member, pkg in selected:
        cmd += ["-p", pkg]

    print(f"Building {', '.join(pkg for _, pkg in selected)} for {plat} ({args.profile})...", flush=True)
    done = subprocess.run(cmd, cwd=str(NATIVE_DIR))
    if done.returncode != 0:
        return done.returncode

    artifact_dir = target_dir / (args.target if args.target else "") / args.profile
    out_dir = Path(args.out).resolve() if args.out else (BIN_DIR / plat)
    out_dir.mkdir(parents=True, exist_ok=True)

    copied: list[Path] = []
    for _member, pkg in selected:
        src = artifact_dir / f"{cargo_prefix}{pkg}{ext}"
        if not src.is_file():
            print(f"expected compiled library not found: {src}", file=sys.stderr)
            return 1
        dst = out_dir / f"{pkg}{ext}"
        if not (dst.is_file() and sha256_file(dst) == sha256_file(src)):
            shutil.copy2(src, dst)
        copied.append(dst)
        print(f"  -> {dst} ({dst.stat().st_size:,} bytes)", flush=True)

    if args.dist:
        archive = package_dist(plat, out_dir, copied, Path(args.dist).resolve())
        print(f"  packaged {archive} ({archive.stat().st_size:,} bytes)", flush=True)

    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Build the browser demo into Demo/dist: plain files for any static web server.

    python Demo/build.py            build
    python Demo/build.py --serve    build, then open it at http://127.0.0.1:8770/ShelfKit/

The page is ShelfKit's own (ShelfKit-Server/shelfkit/static) with other addresses for its files and
demo.js in front. Pyodide is downloaded once into Demo/.cache and checked against the sums below.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import http.server
import json
import re
import shutil
import subprocess
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SERVER = ROOT / "ShelfKit-Server"
STATIC = SERVER / "shelfkit" / "static"
DIST, CACHE = HERE / "dist", HERE / ".cache"
PYODIDE = "314.0.8"
SOURCE = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE}/full/"
SUMS = json.loads((HERE / "pyodide-sums.json").read_text())


def pyodide(out: Path) -> None:
    out.mkdir(parents=True)
    kept = CACHE / PYODIDE
    kept.mkdir(parents=True, exist_ok=True)
    for name, want in SUMS.items():
        path = kept / name
        if not path.is_file():
            print("  downloading", name)
            with urllib.request.urlopen(SOURCE + name, timeout=60) as res:
                path.write_bytes(res.read())
        have = hashlib.sha256(path.read_bytes()).hexdigest()
        if have != want:
            raise SystemExit(f"{path} is not the file it should be (sha256 {have})")
        shutil.copy(path, out / name)


def server_zip(path: Path) -> None:
    """The Python side: the server, the apps that come with it and the simulation. Of the server
    and its apps only what git knows: an app you are still making must not end up on a website."""
    listed = subprocess.run(["git", "ls-files", "-z", "ShelfKit-Server/shelfkit", "ShelfKit-Server/inkapps"],
                            cwd=ROOT, capture_output=True, check=True, text=True).stdout.split("\0")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in filter(None, listed):
            if "/static/" not in name and (ROOT / name).is_file():
                z.write(ROOT / name, name)
        for file in sorted((HERE / "sim").glob("*.py")):
            z.write(file, f"sim/{file.name}")


def page(name: str) -> str:
    """One of ShelfKit's pages, for a site that is not at the top of its domain."""
    html = (STATIC / name).read_text(encoding="utf8")
    html = re.sub(r'^\s*<link [^>]*https://fonts\.g[^>]*>\n', "", html, flags=re.M)   # nothing leaves the browser
    return re.sub(r'(href|src)="/(?!/)', r'\1="./', html)


def index(version: str) -> str:
    """The first page. Its links carry the version, so a new demo never mixes with files a browser kept."""
    html = page("index.html")
    # the page asks for its first state before the scripts load: here nobody answers yet
    early = '(typeof fetch === "function")'
    if html.count(early) != 1:
        raise SystemExit("index.html fetches its first state another way: look at Demo/build.py")
    html = html.replace(early, "false")
    scripts = re.findall(r'^\s*<script src="(\./[^"]+)"(?: defer)?></script>\n', html, re.M)
    if not scripts:
        raise SystemExit("index.html has no script tags any more: look at Demo/build.py")
    html = re.sub(r'^\s*<script src="\./[^"]+"(?: defer)?></script>\n', "", html, flags=re.M)
    html = html.replace('"./style.css"', f'"./style.css?v={version}"')
    html = html.replace("</head>", f'  <link rel="stylesheet" href="./demo.css?v={version}">\n</head>', 1)
    links = json.dumps([f"{src}?v={version}" for src in scripts])
    return html.replace("</body>", f"  <script src=\"./demo.js?v={version}\" data-scripts='{links}'></script>\n</body>", 1)


def build() -> None:
    if DIST.exists():
        shutil.rmtree(DIST)             # only ever made by this script
    DIST.mkdir()
    for file in STATIC.iterdir():
        if file.suffix in (".js", ".css"):
            shutil.copy(file, DIST / file.name)
    for file in (HERE / "web").iterdir():
        shutil.copy(file, DIST / file.name)
    (DIST / "inkapps.html").write_text(page("inkapps.html"), encoding="utf8", newline="\n")
    (DIST / ".nojekyll").touch()
    server_zip(DIST / "shelfkit.zip")
    files = sorted(f for f in DIST.iterdir() if f.is_file())
    version = hashlib.sha256(b"".join(f.read_bytes() for f in files)).hexdigest()[:10]
    (DIST / "index.html").write_text(index(version), encoding="utf8", newline="\n")
    pyodide(DIST / "pyodide")
    size = sum(f.stat().st_size for f in DIST.rglob("*") if f.is_file())
    print(f"built {DIST} ({size / 1e6:.1f} MB)")


class Files(http.server.SimpleHTTPRequestHandler):
    """As GitHub Pages serves them: under /ShelfKit/."""
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".mjs": "text/javascript", ".js": "text/javascript", ".wasm": "application/wasm"}

    def translate_path(self, path: str) -> str:
        return super().translate_path(path.removeprefix("/ShelfKit") if path.startswith("/ShelfKit/") else "/no")

    def log_message(self, *_args) -> None:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--serve-only", action="store_true", help="serve what the last build made")
    parser.add_argument("--port", type=int, default=8770)
    args = parser.parse_args()
    if not args.serve_only:
        build()
    if args.serve or args.serve_only:
        print(f"http://127.0.0.1:{args.port}/ShelfKit/   (Ctrl+C stops it)")
        http.server.ThreadingHTTPServer(("127.0.0.1", args.port),
                                        functools.partial(Files, directory=str(DIST))).serve_forever()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Updates (shelfkit/updates.py), --base-path and --open-hubs.

    python ShelfKit-Server/tests/updates_test.py

No network: a small server on this computer plays GitHub, and git works on a repository made here.
"""

from __future__ import annotations

import http.client
import json
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from shelfkit import updates, webapp  # noqa: E402
from shelfkit.app import App  # noqa: E402
from shelfkit.serial_link import PortSpec  # noqa: E402
from shelfkit.store import Store  # noqa: E402

FAILED: list[str] = []
RELEASE = {"tag_name": "v1.5.0", "name": "ShelfKit 1.5.0", "body": "notes", "published_at": "2026-12-27T20:00:00Z"}
STATUS = [200]


def check(what: str, ok) -> None:
    print(("ok    " if ok else "FAIL  ") + what)
    if not ok:
        FAILED.append(what)


class GitHub(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        body = json.dumps(RELEASE).encode()
        self.send_response(STATUS[0])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false",
                           *args], check=True, capture_output=True, text=True).stdout.strip()


def ask(port: int, method: str, path: str, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(method, path, None if body is None else json.dumps(body), headers or {})
    reply = conn.getresponse()
    data = reply.read()
    conn.close()
    return reply.status, reply.getheader("Location"), data


def looking(app: App) -> None:
    up = app.updates
    up.channel, up._current = "v1.4.0", "v1.4.0"
    up.check()
    check("a newer release is found", up.available() == "v1.5.0" and up.info()["latest"]["notes"] == "notes")
    check("and named in the state for the page", app.state()["update"] == "v1.5.0")
    for now, want in (("v1.5.0", None), ("v1.10.0", None), ("v1.4.9", "v1.5.0"), (None, None)):
        up._current = now
        check(f"running {now}: offers {want}", up.available() == want)
    up._current = "v1.4.0"
    RELEASE["tag_name"] = "v1.5.0; rm -rf /"
    check("a strange version is refused, the last good one stays", up.check()["error"] and up.latest["version"] == "v1.5.0")
    RELEASE["tag_name"] = "v1.5.0"
    STATUS[0] = 403
    check("GitHub's limit is told in words", "no more requests" in up.check()["error"])
    STATUS[0] = 200
    up.check()


def installing(app: App) -> None:
    up = app.updates
    up.channel = None
    check("a clone is never updated", not up.install("v1.5.0")["ok"] and "git pull" in up.info()["why_not"])
    up.channel = "v1.4.0"
    app.supervised, app._restart_cb = True, None
    check("not without the supervisor", not up.install("v1.5.0")["ok"])
    app._restart_cb = lambda: None
    why, up._why_not = up._why_not, lambda: None
    ran: list[str] = []
    up._install = ran.append
    check("only the newest release", not up.install("v1.4.0")["ok"] and not up.install("main")["ok"]
          and not up.install("--dir=/")["ok"] and not ran)
    app._busy_reasons = lambda: ["image push in progress"]
    check("not during a transfer", "busy" in up.install("v1.5.0")["error"])
    del app._busy_reasons
    check("the newest release installs", up.install("v1.5.0")["ok"])
    check("one at a time", "already" in (up.install("v1.5.0")["error"] or ""))
    time.sleep(0.1)
    check("with the version that was asked", ran == ["v1.5.0"])
    up._why_not, up.job = why, None


def compiled_parts(app: App, root: Path) -> None:
    """The updater of 1.4.2 and older doesn't know them: the new version gets them itself."""
    from shelfkit import native, native_install
    kept = native.BIN_DIR, native_install.install_native, native.platform_tag, app.updates.channel
    asked: list[str] = []
    answer = [(False, "release v1.5.0 has no native checksums")]

    def fake(tag=None, **_more):
        asked.append(tag)
        return answer[0]

    native.BIN_DIR, native_install.install_native = root / "bin", fake
    native.platform_tag = lambda: "linux-arm64"
    up = app.updates
    try:
        up.channel, up._current = "v1.5.0", "v1.5.0"
        check("not there yet: tried again later", up.compiled_parts() is False and asked == ["v1.5.0"])
        answer[0] = (False, "release v1.5.0 has no archive x")
        check("not made for this computer: left at that", up.compiled_parts())
        answer[0] = (True, "installed")
        check("fetched", up.compiled_parts() and len(asked) == 3)
        (root / "bin" / "linux-arm64").mkdir(parents=True)
        (root / "bin" / "linux-arm64" / ".release").write_text("v1.5.0\n", encoding="utf-8")
        check("not when the update brought them", up.compiled_parts() and len(asked) == 3)
        up._current = "v1.4.0"
        check("those of another version are replaced", up.compiled_parts() and asked[-1] == "v1.4.0")
    finally:
        native.BIN_DIR, native_install.install_native, native.platform_tag, up.channel = kept
        native.reset_cache()


def rolling_back(root: Path) -> None:
    git(root.parent, "init", "-q", str(root))
    (root / "code.py").write_text("one\n", encoding="utf-8")
    (root / "layout.xml").write_text("a\nb\nc\nd\ne\nf\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "one")
    old = git(root, "rev-parse", "HEAD")
    (root / "code.py").write_text("two\n", encoding="utf-8")
    git(root, "commit", "-qam", "two")
    (root / updates.MARK).write_text("v2.0.0\n", encoding="utf-8")
    (root / "layout.xml").write_text("a\nb\nc\nd\ne\nmine\n", encoding="utf-8")
    note = {"state": "restarting", "from": "v1.0.0", "to": "v2.0.0", "commit": old}
    updates.write_note({**note, "state": "done"}, root)
    check("no going back once it runs", not updates.rollback(root))
    updates.write_note({**note, "commit": "--force"}, root)
    check("nor to something that is not a commit", not updates.rollback(root))
    updates.write_note(note, root)
    check("a version that does not start is taken back", updates.rollback(root))
    check("the old code is there", (root / "code.py").read_text(encoding="utf-8") == "one\n"
          and updates.managed(root) == "v1.0.0")
    check("the owner's change too", "mine" in (root / "layout.xml").read_text(encoding="utf-8"))
    check("the page can say why", updates.read_note(root)["state"] == "failed" and "v2.0.0" in updates.read_note(root)["error"])
    check("and only once", not updates.rollback(root))


def under_a_path(app: App) -> None:
    server = webapp.make_server(app, "127.0.0.1", 0, webapp.clean_base_path("shelfkit/"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    check("the path without a slash leads to it with one", ask(port, "GET", "/shelfkit")[:2] == (301, "/shelfkit/"))
    page = ask(port, "GET", "/shelfkit/")
    check("the page is there", page[0] == 200 and b"ShelfKit" in page[2])
    check("and at the top, for a proxy that takes the path off", ask(port, "GET", "/")[2] == page[2])
    check("the API too", json.loads(ask(port, "GET", "/shelfkit/api/updates")[2])["available"] == "v1.5.0")
    check("a POST too", ask(port, "POST", "/shelfkit/api/prefs", {"update_check": False})[0] == 200
          and app.prefs["update_check"] is False)
    check("another path is not", ask(port, "GET", "/shelfkits/api/state")[0] == 404)
    check("not from another site", ask(port, "POST", "/shelfkit/api/updates/install", {"version": "v1.5.0"},
                                       {"Origin": "http://evil.example"})[0] == 403)
    check("tag links have the path", app.server_base == f"http://127.0.0.1:{port}/shelfkit")
    server.shutdown()
    for bad in ("/api", "/a b", "/../x", "/tag/x", "/a?b"):
        try:
            webapp.clean_base_path(bad)
            check(f"{bad} is no path", False)
        except ValueError:
            pass
    check("empty and / are no path", webapp.clean_base_path("") == webapp.clean_base_path("/") == "")


def relative_pages() -> None:
    """One address from the top in the page, and it breaks under /shelfkit."""
    wrong = []
    for path in sorted((SERVER / "shelfkit" / "static").iterdir()):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"""["'`]/api/|(href|src)=["']/(?!/)|location\.origin""", line):
                wrong.append(f"{path.name}:{n}")
    check(f"every address in the page is relative {wrong or ''}", not wrong)


def opening_hubs() -> None:
    app = App([PortSpec("A", "loop://", 115200, guessed=True), PortSpec("B", "", 115200)])
    check("a guessed port is left alone", app.open_hubs() == [])
    pane = app.panes["a"]
    pane.spec.guessed, pane.hub_role = False, True
    check("a hub that was added is opened", app.open_hubs() == ["a"] and pane.reconnect)
    pane.disabled = True
    check("a disabled one is not", app.open_hubs() == [])


def main() -> int:
    hub = ThreadingHTTPServer(("127.0.0.1", 0), GitHub)
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    updates.API_URL = f"http://127.0.0.1:{hub.server_address[1]}"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        store = Store(str(Path(folder) / "t.db"))
        app = App([PortSpec("A", "", 115200), PortSpec("B", "", 115200)], store=store)
        app.updates.root = Path(folder)         # its notes go here, not next to the real database
        looking(app)
        installing(app)
        under_a_path(app)
        check("the find is kept", updates.Updates(app, Path(folder)).latest["version"] == "v1.5.0")
        compiled_parts(app, Path(folder))
        rolling_back(Path(folder) / "repo")
        relative_pages()
        opening_hubs()
        store.close()
    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

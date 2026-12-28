#!/usr/bin/env python3
"""An update from the last release, and the way back, with a database that has something in it.

    python ShelfKit-Server/tests/upgrade_test.py [v1.4.2 ...]     # default: the newest release before this code

The old version runs from its git tag, in its own process. What is checked is the update policy in
README.md ("Updates don't break anything"): the new version keeps everything the old one stored, a page
of the old version that is still open finds what it reads, and the old version still runs on the database
after the new one had it. Exit code 0 = everything passed; without the tag there is nothing to compare.
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FAILED: list[str] = []

# runs in either version: only what 1.4.0 already had
SCRIPT = r"""
import json, sys, threading, time, urllib.request
sys.path.insert(0, sys.argv[1])
from shelfkit import webapp
from shelfkit.app import App
from shelfkit.serial_link import PortSpec
from shelfkit.store import Store
db, fill = sys.argv[2], sys.argv[3] == "fill"
store = Store(db)
if fill:
    for hex_id in ("0100", "3F2A"):
        store.touch_tag(hex_id)
    store.update_tag("0100", alias="Kitchen", notes="by the door", board=0x11, radio=1, rail_off=1, poll_s=300,
                     nfc_url="http://home.example/tag/0100", grid_row=1, grid_col=2)
    store.record_fw("0100", "1.3.0", 93, 20, 900, time.time())
    store.add_voltage("0100", 0x02F8, time.time())
    store.put_house_key("11" * 32)
    store.put_tag_key("0100", "22" * 16)
    store.add_job("0100", "nfc", "NFC link", time.time(), "{}")
app = App([PortSpec("A", ""), PortSpec("B", "")], store=store)
if fill:
    assert app.set_prefs({"hub_radio": 1, "own_only": True, "public_url": "http://home.example",
                          "shelf_names": {"1": "Hall"}, "late_after_s": 400})["ok"]
server = webapp.make_server(app, "127.0.0.1", 0)
threading.Thread(target=server.serve_forever, daemon=True).start()
with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/api/state", timeout=20) as r:
    state = json.loads(r.read())
with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/api/poll?e=0", timeout=20) as r:
    poll = json.loads(r.read())
tag = state["tag_info"][str(0x0100)]
print("RESULT" + json.dumps({
    "kept": {**{k: tag[k] for k in ("alias", "notes", "row", "col", "nfc_url", "rail_off", "radio", "board", "poll_s")},
             "fw": (tag["fw"] or {}).get("version"), "locked": tag["key"]["state"], "tags": state["tags"],
             "prefs": state["prefs"], "volts": len(store.voltage_history("0100")) if hasattr(store, "voltage_history") else 0,
             "house": store.house_keys(), "key": store.tag_keys()},
    "reads": {"state": sorted(state), "tag": sorted(tag), "prefs": sorted(state["prefs"]),
              "pane": sorted(state["panes"][0]), "poll": sorted(poll)}}))
"""


def check(what: str, ok, detail=None) -> None:
    print(("ok    " if ok else "FAIL  ") + what + ("" if ok or detail is None else f"  <<< {detail}"))
    if not ok:
        FAILED.append(what)


def git(*args: str) -> bytes | None:
    done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True)
    return done.stdout if done.returncode == 0 else None


def run(server: Path, db: Path, mode: str) -> dict | None:
    done = subprocess.run([sys.executable, "-c", SCRIPT, str(server), str(db), mode],
                          capture_output=True, text=True, encoding="utf-8", timeout=90)
    found = re.search(r"^RESULT(.*)$", done.stdout, re.M)
    if found is None:
        print(done.stdout[-1500:], done.stderr[-2500:])
    return json.loads(found.group(1)) if found else None


def differs(before: dict, after: dict) -> list:
    """What changed; settings the other version doesn't have don't count."""
    out = [k for k in before if k != "prefs" and before[k] != after[k]]
    return out + [f"prefs.{k}" for k, v in before["prefs"].items() if k in after["prefs"] and after["prefs"][k] != v]


def upgrade(tag: str) -> None:
    print(f"from {tag}")
    packed = git("archive", "--format=tar", tag, "ShelfKit-Server/shelfkit", "ShelfKit-Server/inkapps")
    if packed is None:
        print(f"  SKIP {tag} is not in this repository")
        return
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
            tar.extractall(folder, filter="data")
        old_code, db = Path(folder) / "ShelfKit-Server", Path(folder) / "t.db"
        old = run(old_code, db, "fill")
        check("the old version runs", old is not None)
        if old is None:
            return
        new = run(ROOT / "ShelfKit-Server", db, "look")
        check("the new one starts on its database", new is not None)
        if new is None:
            return
        check("and has everything that was stored", not differs(old["kept"], new["kept"]), differs(old["kept"], new["kept"]))
        gone = {part: sorted(set(names) - set(new["reads"][part])) for part, names in old["reads"].items()}
        check("a page of the old version finds what it reads", not any(gone.values()), gone)
        back = run(old_code, db, "look")
        check("the old version runs again after it", back is not None)
        check("with everything still there", back and not differs(old["kept"], back["kept"]),
              back and differs(old["kept"], back["kept"]))


def main() -> int:
    tags = sys.argv[1:]
    if not tags:
        found = (git("tag", "--list", "v[0-9]*", "--sort=-v:refname") or b"").decode().split()
        here = (git("tag", "--points-at", "HEAD") or b"").decode().split()
        tags = [t for t in found if t not in here][:1]
        if not tags:
            print("  SKIP no release tag in this repository to update from")
    for tag in tags:
        upgrade(tag)
    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

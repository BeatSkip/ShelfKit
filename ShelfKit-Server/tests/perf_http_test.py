#!/usr/bin/env python3
"""HTTP caching, compression, poll versioning/wakeup, and image fast-path tests.

    python ShelfKit-Server/tests/perf_http_test.py

No pytest, no hardware. Covers the optimisations added for Pi 3 web UX:
* pre-compressed static assets, ETag / 304 Not Modified, and disk-change invalidation,
* the page's files under content versions: kept for good, new when a file changes, also under a path,
* gzip on dynamic JSON APIs and ETag / 304 on /api/preview.png,
* /api/poll state_version + state_unchanged and invalidation on mutations,
* /api/poll?wait= immediate wakeup on log line, state change, and shutdown,
* single-threaded Demo safety (long_poll=False never blocks),
* Store cached event cursor across add/forget/trim,
* C-accelerated BWR png2epd / preview pixel accuracy.
"""

from __future__ import annotations

import gzip
import http.client
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from PIL import Image, ImageDraw  # noqa: E402

from shelfkit import firmware, png2epd, preview, store as store_mod, webapp  # noqa: E402
from shelfkit import app as app_mod  # noqa: E402
from shelfkit.app import App  # noqa: E402
from shelfkit.serial_link import PortSpec  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  PASS {name}")
        return
    FAILED.append(name)
    print(f"  FAIL {name}" + (f"  <<< {detail}" if detail is not None else ""))


def req(port: int, path: str, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10.0)
    conn.request("GET", path, headers=headers or {})
    resp = conn.getresponse()
    body = resp.read()
    hdrs = {k.lower(): v for k, v in resp.getheaders()}
    conn.close()
    return resp.status, hdrs, body


def test_static_and_gzip(port: int) -> None:
    print("\n-- static asset cache, gzip, ETag/304 --")
    st, h, body = req(port, "/app.js", {"Accept-Encoding": "gzip"})
    check("static asset returns 200 gzipped", st == 200 and h.get("content-encoding") == "gzip")
    raw = gzip.decompress(body)
    check("gzip shrinks app.js by >3x", len(raw) > len(body) * 3, (len(body), len(raw)))
    check("static sends no-cache + Vary + ETag",
          h.get("cache-control") == "no-cache" and "accept-encoding" in (h.get("vary") or "").lower()
          and bool(h.get("etag")), h)

    etag = h["etag"]
    st2, h2, b2 = req(port, "/app.js", {"Accept-Encoding": "gzip", "If-None-Match": etag})
    check("If-None-Match returns 304 empty body", st2 == 304 and b2 == b"" and h2.get("etag") == etag, (st2, len(b2)))

    st3, h3, b3 = req(port, "/app.js")
    check("without Accept-Encoding returns plain bytes", st3 == 200 and "content-encoding" not in h3 and b3 == raw)

    # Disk invalidation test on a temporary static file
    orig_dir = webapp.STATIC_DIR
    orig_assets = dict(webapp.ASSETS)
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "probe.js"
        p.write_text("var x = 1;\n" * 100, encoding="utf-8")
        webapp.STATIC_DIR = Path(td)
        webapp.ASSETS["/probe.js"] = "probe.js"
        try:
            s1, h1, _ = req(port, "/probe.js", {"Accept-Encoding": "gzip"})
            time.sleep(0.02)
            p.write_text("var x = 222;\n" * 110, encoding="utf-8")
            s2, h2, b2 = req(port, "/probe.js", {"Accept-Encoding": "gzip", "If-None-Match": h1["etag"]})
            check("static cache invalidates on disk edit",
                  s1 == 200 and s2 == 200 and h2["etag"] != h1["etag"] and b"222" in gzip.decompress(b2))
        finally:
            webapp.STATIC_DIR = orig_dir
            webapp.ASSETS.clear()
            webapp.ASSETS.update(orig_assets)
            webapp._ASSET_CACHE.pop("probe.js", None)


def test_versions(app: App, port: int) -> None:
    print("\n-- the page's files under the version of their content --")
    _, h, page = req(port, "/")
    versions = json.loads(re.search(rb"window\.__assetVer=(\{.*?\});", page)[1])
    source = (webapp.STATIC_DIR / "app.js").read_text(encoding="utf-8")
    late = json.loads(re.search(r"LATE_SCRIPTS = (\[.*?\]);", source, re.S)[1])
    check("the page itself is asked for again each time", h["cache-control"] == "no-cache")
    check("every script the page needs has a version", set(late) | {"app.js", "style.css"} == set(versions),
          set(late) ^ set(versions))
    links = re.findall(rb'(?:src|href)="([^"]+\?v=[^"]+)"', page)
    check("its links are relative and carry them",
          links == [f"./{n}?v={versions[n]}".encode() for n in ("style.css", "app.js")], links)
    for name in ("app.js", "diag.js"):
        _, h, body = req(port, f"/{name}?v={versions[name]}")
        check(f"{name} is kept for good", "immutable" in h["cache-control"] and h["etag"].strip('"').startswith(versions[name]))
        _, old, same = req(port, f"/{name}?v=00000000")
        check(f"{name} under an old version is not", old["cache-control"] == "no-cache" and same == body)

    real = webapp.STATIC_DIR
    with tempfile.TemporaryDirectory() as td:       # a changed file, without touching the real ones
        webapp.STATIC_DIR = Path(shutil.copytree(real, Path(td) / "static"))
        webapp._ASSET_CACHE.clear()
        try:
            _, before, _ = req(port, "/")
            with (webapp.STATIC_DIR / "diag.js").open("a", encoding="utf-8") as f:
                f.write("\n// changed\n")
            st, after, page = req(port, "/", {"If-None-Match": before["etag"]})
            changed = json.loads(re.search(rb"window\.__assetVer=(\{.*?\});", page)[1])
            check("a changed script gives a new page with only its version new",
                  st == 200 and [n for n in versions if versions[n] != changed[n]] == ["diag.js"], st)
        finally:
            webapp.STATIC_DIR = real
            webapp._ASSET_CACHE.clear()

    under = webapp.make_server(app, "127.0.0.1", 0, "/shelfkit")
    threading.Thread(target=under.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        sub = under.server_address[1]
        check("the same page under a path", req(sub, "/shelfkit/")[2] == req(port, "/")[2])
        check("and its files", "immutable" in req(sub, f"/shelfkit/app.js?v={versions['app.js']}")[1]["cache-control"])
    finally:
        under.shutdown()
        under.server_close()


def test_connection(port: int) -> None:
    print("\n-- one connection --")
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(b"POST /api/prefs HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 2\r\nExpect: 100-continue\r\n\r\n")
        check("100 Continue comes before the body is sent", s.recv(100).startswith(b"HTTP/1.1 100"))
        s.sendall(b"{}")
        check("then the answer", b" 200 " in s.recv(100))


def test_state_and_poll(app: App, port: int) -> None:
    print("\n-- /api/state, /api/poll versioning & wakeup --")
    st, h, body = req(port, "/api/state", {"Accept-Encoding": "gzip"})
    check("/api/state gzipped when requested", st == 200 and h.get("content-encoding") == "gzip")
    state = json.loads(gzip.decompress(body))
    ver = state.get("state_version")
    check("/api/state includes numeric state_version", isinstance(ver, int), ver)

    cursors = ",".join(f"{p['key']}={p['epoch']}:{p['cursor']}" for p in state["panes"])
    # Legacy caller without v= still gets full state
    st, _, body = req(port, f"/api/poll?c={cursors}&e=0")
    p_legacy = json.loads(body)
    check("legacy /api/poll without v= still returns full state",
          st == 200 and "state" in p_legacy and "state_unchanged" not in p_legacy)
    ec = p_legacy["event_cursor"]

    # Caller with current v= gets compact state_unchanged
    st, _, body = req(port, f"/api/poll?c={cursors}&e={ec}&v={ver}")
    p_same = json.loads(body)
    check("/api/poll with current v= returns state_unchanged and omits state",
          st == 200 and p_same.get("state_unchanged") is True and "state" not in p_same
          and len(body) < 400, (len(body), p_same))

    # A change nothing announced still reaches an open page, within STATE_VERSION_MAX_S
    app.tag_meta.setdefault(0x0100, {})["notes"] = "unannounced"
    app._state_version_at -= app_mod.STATE_VERSION_MAX_S
    late = json.loads(req(port, f"/api/poll?c={cursors}&e={ec}&v={ver}")[2])
    check("a missed change is sent after the longest time a version may stand",
          (late.get("state") or {}).get("tag_info", {}).get("256", {}).get("notes") == "unannounced", str(late)[:200])
    ver = late["state_version"]

    tail = json.loads(req(port, f"/api/poll?c={cursors}&e=tail")[2])
    check("e=tail skips the events so far", tail["events"] == [] and tail["event_cursor"] == app.event_cursor())
    app.store.add_event("push", "0100", "newer")
    newer = json.loads(req(port, f"/api/poll?c={cursors}&e={tail['event_cursor']}")[2])
    check("and gets the ones after", [row[4] for row in newer["events"]] == ["newer"], newer["events"])
    ec = newer["event_cursor"]

    # Mutate tag metadata -> version must advance immediately (no stale cache!)
    app.set_tag("0100", alias="Kitchen")
    st, _, body = req(port, f"/api/poll?c={cursors}&e={ec}&v={ver}")
    p_mut = json.loads(body)
    check("set_tag invalidates state_version immediately",
          st == 200 and "state" in p_mut and p_mut["state_version"] != ver
          and p_mut["state"]["tag_info"]["256"]["alias"] == "Kitchen")
    ver = p_mut["state_version"]

    # Mutate prefs -> version must advance immediately
    app.set_prefs({"wall_size": "half"})
    st, _, body = req(port, f"/api/poll?c={cursors}&e={ec}&v={ver}")
    p_pref = json.loads(body)
    check("set_prefs invalidates state_version immediately",
          st == 200 and "state" in p_pref and p_pref["state"]["prefs"]["wall_size"] == "half")
    ver = p_pref["state_version"]

    # Long-poll wakeup on log line (must wake far faster than wait=3)
    def push_line():
        time.sleep(0.08)
        app.note(app.keys[0], "# live test line")

    t0 = time.monotonic()
    threading.Thread(target=push_line, daemon=True).start()
    st, _, body = req(port, f"/api/poll?c={cursors}&e={ec}&v={ver}&wait=3")
    dt = time.monotonic() - t0
    p_wake = json.loads(body)
    lines = p_wake["panes"][app.keys[0]]["lines"]
    check("long-poll wakes immediately on new log line",
          st == 200 and dt < 1.0 and any("live test line" in row[2] for row in lines), (dt, lines))

    # Update cursors & version, test wakeup on state mutation
    cursors = ",".join(f"{k}={v['epoch']}:{v['cursor']}" for k, v in p_wake["panes"].items())
    ver = p_wake["state_version"]
    ec = p_wake["event_cursor"]

    def mutate_tag():
        time.sleep(0.08)
        app.set_tag("0100", notes="updated")

    t0 = time.monotonic()
    threading.Thread(target=mutate_tag, daemon=True).start()
    st, _, body = req(port, f"/api/poll?c={cursors}&e={ec}&v={ver}&wait=3")
    dt = time.monotonic() - t0
    p_wake2 = json.loads(body)
    check("long-poll wakes immediately on state mutation",
          st == 200 and dt < 1.0 and p_wake2.get("state", {}).get("tag_info", {}).get("256", {}).get("notes") == "updated",
          dt)

    # Single-threaded Demo safety: long_poll=False must NEVER block even with wait=3
    app.long_poll = False
    try:
        t0 = time.monotonic()
        app.poll({k: f"{p.epoch}:{p.seq}" for k, p in app.panes.items()}, app.event_cursor(),
                 state_version=p_wake2["state_version"], wait=3.0)
        check("long_poll=False returns immediately (Demo safe)", time.monotonic() - t0 < 0.2)
    finally:
        app.long_poll = True


def test_preview_etag(app: App, store: store_mod.Store, port: int, tmp: Path) -> None:
    print("\n-- /api/preview.png ETag/304 --")
    img = Image.new("RGB", (152, 296), (255, 255, 255))
    img_path = tmp / "sample.png"
    img.save(img_path)
    rendered = preview.render(img_path, "stretch", "threshold")
    store.put_bitmap(rendered, name="sample.png")

    st, h, body = req(port, f"/api/preview.png?t={rendered.key}&kind=device")
    check("preview PNG returns 200 with ETag & immutable cache",
          st == 200 and body.startswith(b"\x89PNG") and bool(h.get("etag"))
          and "immutable" in (h.get("cache-control") or ""))
    st2, _, b2 = req(port, f"/api/preview.png?t={rendered.key}&kind=device", {"If-None-Match": h["etag"]})
    check("preview PNG returns 304 on matching ETag", st2 == 304 and b2 == b"")


def test_store_event_cursor(tmp: Path) -> None:
    print("\n-- Store cached event cursor --")
    st = store_mod.Store(tmp / "events.db")
    try:
        check("empty store has event cursor 0", st.latest_event_id() == 0 and st.events_since(0) == [])
        e1 = st.add_event("sync", "0100", "a")
        e2 = st.add_event("push", "0100", "b")
        check("add_event advances cursor", st.latest_event_id() == e2 and len(st.events_since(e1)) == 1)
        check("events_since(latest) returns empty", st.events_since(e2) == [])
        st.forget_tags(["0100"])
        check("forget_tags updates cached cursor", st.latest_event_id() == 0)
    finally:
        st.close()


def test_imaging_accuracy(tmp: Path) -> None:
    print("\n-- C-accelerated BWR imaging accuracy --")
    img = Image.new("RGBA", (152, 296), (255, 255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 50, 100], fill=(0, 0, 0, 255))
    d.rectangle([51, 0, 100, 100], fill=(220, 20, 20, 255))
    d.rectangle([0, 101, 151, 200], fill=(128, 128, 128, 255))
    d.rectangle([101, 0, 151, 100], fill=(0, 0, 0, 128))  # semi-transparent -> light grey

    bw, red = png2epd.to_planes(img, False)
    # Verify exact pure-colour pixels
    back = preview.planes_to_image(bw, red, (152, 296))
    check("threshold black pixel", back.getpixel((10, 10)) == (0, 0, 0))
    check("threshold red pixel", back.getpixel((70, 10)) == (255, 0, 0))
    check("threshold white pixel", back.getpixel((10, 250)) == (255, 255, 255))
    check("threshold light grey -> white", back.getpixel((120, 10)) == (255, 255, 255))

    # Compare planes_to_image against naive pixel loop
    ref = Image.new("RGB", (152, 296), (255, 255, 255))
    px = ref.load()
    for y in range(296):
        for x in range(152):
            idx = (y * 152 + x) >> 3
            mask = 0x80 >> (x & 7)
            if not bw[idx] & mask:
                px[x, y] = (0, 0, 0)
            elif not red[idx] & mask:
                px[x, y] = (255, 0, 0)
    check("planes_to_image matches reference bit-for-bit", back.tobytes() == ref.tobytes())

    # FS dither on grey produces ~50% black, ~50% white (tiny red error diffusion allowed)
    grey = Image.new("RGBA", (152, 296), (128, 128, 128, 255))
    bw_fs, red_fs = png2epd.to_planes(grey, True)
    fs_img = preview.planes_to_image(bw_fs, red_fs, (152, 296))
    colors = {rgb: cnt for cnt, rgb in fs_img.getcolors()}
    black_frac = colors.get((0, 0, 0), 0) / (152 * 296)
    red_frac = colors.get((255, 0, 0), 0) / (152 * 296)
    check("FS dither grey -> ~50% black, <1% red",
          0.35 < black_frac < 0.65 and red_frac < 0.01, colors)

    # Bayer dither on grey produces mix of black and white, zero red
    bw_b, red_b = preview._planes_bayer(grey)
    b_img = preview.planes_to_image(bw_b, red_b, (152, 296))
    bcolors = {rgb: cnt for cnt, rgb in b_img.getcolors()}
    bfrac = bcolors.get((0, 0, 0), 0) / (152 * 296)
    check("Bayer dither grey -> ~50% black, no red",
          0.35 < bfrac < 0.65 and bcolors.get((255, 0, 0), 0) == 0, bcolors)

    # Midtone ratio: pure red & white = 0.0, pure grey = 1.0
    check("midtone ratio of grey is 1.0", preview._midtone_ratio(grey) == 1.0)
    pure_red = Image.new("RGBA", (152, 296), (255, 0, 0, 255))
    check("midtone ratio of pure red is 0.0", preview._midtone_ratio(pure_red) == 0.0)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="shelfkit-perf-test-") as td:
        tmp = Path(td)
        store = store_mod.Store(tmp / "test.db")
        store.touch_tag("0100")
        app = App([PortSpec("hub", ""), PortSpec("tag", "")], auto_open=False, store=store)
        server = webapp.make_server(app, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        port = server.server_address[1]
        try:
            test_static_and_gzip(port)
            test_versions(app, port)
            test_connection(port)
            test_state_and_poll(app, port)
            test_preview_etag(app, store, port, tmp)
            test_store_event_cursor(tmp)
            test_imaging_accuracy(tmp)
        finally:
            app.closing = True
            app.wake_pollers()
            server.shutdown()
            server.server_close()
            store.close()
    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

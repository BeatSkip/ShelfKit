#!/usr/bin/env python3
"""Comparison and unit tests for shelfkit/native.py and the shelfkit_core Rust library.

    python ShelfKit-Server/tests/native_core_test.py

Verifies that:
* shelfkit.native reports clear reasons when a library is missing or disabled,
* shelfkit_core matches the pure-Python implementation bit-for-bit across
  CRC-16, Intel HEX parsing, image loading and board/version inspection,
* a check-in is stored whole, in order, and after the tag had its answer,
* waiting for the hub, a queued update and the Linux serial reader lose no time.
"""

from __future__ import annotations

import gzip
import hashlib
import http.server
import os
import random
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from shelfkit import firmware, native, native_install, serial_link, store as store_mod, supervisor  # noqa: E402
from shelfkit.app import App  # noqa: E402
from shelfkit.serial_link import PortSpec, SerialWorker  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  PASS {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name}" + (f"  <<< {detail}" if detail is not None else ""))


def make_hex(blobs: dict[int, bytes], use_segment: bool = False) -> str:
    lines, upper = [], None

    def rec(addr16: int, rtype: int, data: bytes) -> str:
        raw = bytes([len(data), addr16 >> 8, addr16 & 0xFF, rtype]) + data
        return ":" + (raw + bytes([(-sum(raw)) & 0xFF])).hex().upper()

    for base, blob in sorted(blobs.items()):
        for off in range(0, len(blob), 16):
            addr = base + off
            if use_segment and addr < 0x100000:
                seg = (addr >> 4) & 0xF000
                if seg != upper:
                    upper = seg
                    lines.append(rec(0, 0x02, seg.to_bytes(2, "big")))
                lines.append(rec(addr - (seg << 4), 0x00, blob[off:off + 16]))
            else:
                if addr >> 16 != upper:
                    upper = addr >> 16
                    lines.append(rec(0, 0x04, upper.to_bytes(2, "big")))
                lines.append(rec(addr & 0xFFFF, 0x00, blob[off:off + 16]))
    lines.append(":00000001FF")
    return "\n".join(lines) + "\n"


def stamps(board: int, major: int = 1, minor: int = 2, patch: int = 3, build: int = 99) -> bytes:
    fw = bytearray(b"SKFW" + bytes([major, minor, patch, build & 0xFF, build >> 8]))
    fw.append((-sum(fw)) & 0xFF)
    return bytes(fw) + b"SKBD" + bytes([board, board ^ 0xFF])


def have_library() -> bool:
    path = native.library_path("shelfkit_core")
    return path is not None and path.is_file()


def test_loader() -> None:
    print("-- native.py loader --")
    check("normalize_name short and full",
          native.normalize_name("core") == "shelfkit_core"
          and native.normalize_name("shelfkit_core") == "shelfkit_core")
    plat = native.platform_tag()
    check("platform_tag returns os-arch string", isinstance(plat, str) and "-" in plat, plat)

    # Missing library returns None with clear reason
    native.reset_cache()
    missing = native.load("shelfkit_does_not_exist")
    why = native.reason("shelfkit_does_not_exist")
    check("missing library returns None with explanation",
          missing is None and why is not None and "not found" in why, why)

    # SHELFKIT_NO_NATIVE disables loading cleanly
    prev = os.environ.get("SHELFKIT_NO_NATIVE")
    try:
        os.environ["SHELFKIT_NO_NATIVE"] = "1"
        native.reset_cache()
        check("SHELFKIT_NO_NATIVE=1 disables load",
              native.load("shelfkit_core") is None
              and "disabled" in (native.reason("shelfkit_core") or ""))
        os.environ["SHELFKIT_NO_NATIVE"] = "core"
        native.reset_cache()
        check("SHELFKIT_NO_NATIVE=core disables shelfkit_core",
              native.load("shelfkit_core") is None)
    finally:
        if prev is None:
            os.environ.pop("SHELFKIT_NO_NATIVE", None)
        else:
            os.environ["SHELFKIT_NO_NATIVE"] = prev
        native.reset_cache()

    if not have_library():
        return
    lib = native.load("shelfkit_core")
    check("shelfkit_core loads cleanly", lib is not None and native.reason("shelfkit_core") is None,
          native.reason("shelfkit_core"))
    if lib is not None:
        check("shelfkit_core ABI version == 1", lib.sk_core_abi_version() == 1)


def with_native(enabled: bool):
    """Toggle native shelfkit_core on/off cleanly."""
    if enabled:
        os.environ.pop("SHELFKIT_NO_NATIVE", None)
    else:
        os.environ["SHELFKIT_NO_NATIVE"] = "1"
    native.reset_cache()
    firmware._reset_native()
    firmware._info_cache.clear()
    firmware._board_cache.clear()


def test_crc16_comparison() -> None:
    print("-- CRC-16 native vs Python --")
    rng = random.Random(42)
    samples = [
        b"",
        b"\x00",
        b"123456789",
        bytes(range(256)),
        bytes(rng.randrange(256) for _ in range(42000)),
    ]
    # Also verify against naive bit-by-bit reference
    def ref_crc16(data: bytes, crc: int = 0xFFFF) -> int:
        for b in data:
            crc ^= b << 8
            for _ in range(8):
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
        return crc

    for i, sample in enumerate(samples):
        for init in (0xFFFF, 0x0000, 0x1D0F):
            with_native(False)
            py_val = firmware.crc16(sample, init)
            with_native(True)
            nat_val = firmware.crc16(sample, init)
            if len(sample) <= 256:
                ref_val = ref_crc16(sample, init)
                check(f"crc16 sample {i} init=0x{init:04X} matches naive/py/native",
                      py_val == nat_val == ref_val, (py_val, nat_val, ref_val))
            else:
                check(f"crc16 42KB init=0x{init:04X} py == native",
                      py_val == nat_val, (py_val, nat_val))


def test_hex_comparison(tmp: Path) -> None:
    print("-- Intel HEX native vs Python --")
    rng = random.Random(7)
    europa = bytearray(rng.randrange(256) for _ in range(24000))
    europa[0:3] = b"\x02\x01\x00"
    europa[500:516] = stamps(0x11, 1, 3, 0, 96)
    europa_hex = make_hex({0: bytes(europa[:10000]), 12000: bytes(europa[12000:])})

    gany = bytearray(rng.randrange(256) for _ in range(90000))
    gany[0:8] = (0x20008000).to_bytes(4, "little") + (0x00004101).to_bytes(4, "little")
    while gany.find(b"SKBD") != -1 or gany.find(b"SKFW") != -1:
        idx = gany.find(b"SK")
        gany[idx:idx + 2] = b"\0\0"
    gany[256:272] = stamps(0x13, 1, 3, 0, 96)
    gany_hex = make_hex({0x4000: bytes(gany)})
    seg_hex = make_hex({0x10000: b"\xAA\xBB\xCC\xDD"}, use_segment=True)
    rp_hex = make_hex({0x10000000: stamps(0xA3, 1, 0, 0, 5) + b"\x00" * 32})

    p_eu = tmp / "europa.hex"
    p_eu.write_text(europa_hex, encoding="ascii")
    p_ga = tmp / "ganymede.hex"
    p_ga.write_text(gany_hex, encoding="ascii")
    p_rp = tmp / "rp2350.hex"
    p_rp.write_text(rp_hex, encoding="ascii")
    p_bin = tmp / "raw.bin"
    p_bin.write_bytes(bytes(europa))

    for label, text, max_a, base_a in [
        ("Europa with gap", europa_hex, 0x10000, 0),
        ("Ganymede >64KB", gany_hex, 0x40000, 0x4000),
        ("Extended segment 0x02", seg_hex, 0x20000, 0x10000),
    ]:
        with_native(False)
        py_bin = firmware.hex_to_binary(text, max_a, base_a)
        with_native(True)
        nat_bin = firmware.hex_to_binary(text, max_a, base_a)
        check(f"hex_to_binary {label} identical", py_bin == nat_bin)

    for label, path in [("europa.hex", p_eu), ("ganymede.hex", p_ga), ("raw.bin", p_bin)]:
        with_native(False)
        py_res = firmware.load_image_at(path)
        py_b, py_i = firmware.file_board(path), firmware.file_info(path)
        with_native(True)
        nat_res = firmware.load_image_at(path)
        nat_b, nat_i = firmware.file_board(path), firmware.file_info(path)
        check(f"load_image_at {label} identical", py_res == nat_res)
        check(f"file_board/file_info {label} identical", (py_b, py_i) == (nat_b, nat_i),
              ((py_b, py_i), (nat_b, nat_i)))

    with_native(False)
    py_rp = (firmware.file_board(p_rp), firmware.file_info(p_rp))
    with_native(True)
    nat_rp = (firmware.file_board(p_rp), firmware.file_info(p_rp))
    check("RP2350 0x10000000 file_board/file_info identical", py_rp == nat_rp == (0xA3, None),
          (py_rp, nat_rp))

    # Error parity
    bad_cases = [
        ("not hex record", "hello\n"),
        ("bad hex chars", ":02000000ZZZZ00\n"),
        ("bad checksum", ":01000000AA00\n"),
        ("unsupported type", ":00000009F7\n"),
        ("no data records", ":00000001FF\n"),
        ("above 64KB", make_hex({0x10000: b"\x01"})),
        ("below base", make_hex({0x0100: b"\x01"})),
    ]
    for label, bad_text in bad_cases:
        def run(enabled: bool):
            with_native(enabled)
            try:
                firmware.hex_to_binary(bad_text, 0x10000, 0x0200 if label == "below base" else 0)
                return None
            except firmware.ImageError as exc:
                return str(exc)

        e_py, e_nat = run(False), run(True)
        check(f"error '{label}' identical", e_py == e_nat and e_py is not None, (e_py, e_nat))

    odd = {"rp2350": rp_hex, "past 256 KB": make_hex({0x0: b"\x02\x01\x00\x00", 0x40000: b"\x01"}),
           "AX8052 past 64 KB": make_hex({0x0: b"\x02\x01\x00\x00", 0x10000: b"\x01"})}
    for label, bad_text in odd.items():
        path = tmp / "odd.hex"
        path.write_text(bad_text, encoding="ascii")
        said = []
        for enabled in (False, True):
            with_native(enabled)
            try:
                said.append(firmware.load_image_at(path))
            except firmware.ImageError as exc:
                said.append(str(exc))
        check(f"load_image_at refuses '{label}' in the same words", said[0] == said[1] and isinstance(said[0], str), said)


def test_versions() -> None:
    print("-- a library of another version --")
    with_native(True)
    check("the version this server is written for is taken", native.load("core", firmware.CORE_ABI) is not None)
    native.reset_cache()
    check("another one is not", native.load("core", firmware.CORE_ABI + 1) is None and "needs" in native.reason("core"),
          native.reason("core"))
    native.reset_cache()
    native.status()                 # loads it without naming a version
    check("not even when it was loaded before", native.load("core", firmware.CORE_ABI + 1) is None)
    with_native(True)


POLL = "POLL src=0101 seq=01 rssi=-50 st=00 vdd=0300 fw=1.3.0-96 avg=45uA life=500d up=20s radio=0 pf=00 board=11"


def new_app(path) -> App:
    return App([PortSpec("hub", ""), PortSpec("tag", "")], auto_open=False, store=store_mod.Store(path))


def test_checkin(tmp: Path) -> None:
    print("-- what a check-in stores --")
    app = new_app(tmp / "checkin.db")
    st = app.store
    commits = []
    st._db.set_trace_callback(lambda sql: commits.append(sql) if sql.startswith("COMMIT") else None)
    seen_first = []

    def answer(addr):
        seen_first.append(len(commits))
        app._event("queue", f"{addr:04X}", "the answer")
    app._checked_in = answer
    app.panes["hub"].hub_seen = True        # the first line of a new hub stores its port as well
    app.note("hub", POLL)
    check("the tag is answered before anything is written", seen_first == [0], seen_first)
    check("then its data goes in with one commit", len(commits) == 2, commits)      # + the answer's own event
    check("the events keep their order", [e[3] for e in st.events_since(0)] ==
          ["queue", "sync", "firmware", "installed"], st.events_since(0))

    before = (st.tags(), st.events_since(0), st.voltage_fw_between("0101", 0, 9e9), st.latest_event_id())
    try:
        st.record_poll("0101", board=0x11, voltage=("not a number", 1.0, {}), events=[("sync", "0101", None)])
        check("a bad value raises", False)
    except ValueError:
        pass
    st.add_event("settings", None, "later")             # its commit must not take half a check-in along
    after = (st.tags(), st.events_since(0)[:-1], st.voltage_fw_between("0101", 0, 9e9), st.latest_event_id() - 1)
    check("a check-in that fails halfway leaves nothing behind", before == after, (before, after))
    st.close()
    app.hubdisp.stop()


def test_waiting(tmp: Path) -> None:
    print("-- waiting for the hub --")
    app = new_app(tmp / "wait.db")
    pane = app.panes["hub"]

    class Late:                     # the answer lands right after the log was looked at
        def __enter__(self):
            if not pane.seq:
                pane.cond = real
                app.note("hub", "PONG")
            return real.__enter__()

        def __exit__(self, *a):
            return real.__exit__(*a)
    real, pane.cond = pane.cond, Late()
    began = time.monotonic()
    found = app._wait_line("hub", re.compile("PONG"), 0, 3.0)
    check("a line that lands in between is not waited for", found and time.monotonic() - began < 0.5,
          time.monotonic() - began)
    ser = serial_link._make_serial(PortSpec("x", "COM250" if os.name == "nt" else "/dev/null"))
    check("a port's read timeout is still 50 ms: the bootloader flasher counts on it", ser.timeout == 0.05, ser.timeout)
    app.store.close()
    app.hubdisp.stop()


def test_prepare(tmp: Path) -> None:
    print("-- an update that waits for its tag --")
    path = tmp / "wait.hex"
    image = bytearray(b"\x02\x01\x00" + bytes(range(200)) * 5)
    path.write_text(make_hex({0: bytes(image)}), encoding="ascii")
    app = new_app(tmp / "ahead.db")
    app.enqueue("firmware", 0x0101, "update", path=str(path))
    end = time.monotonic() + 5
    while not firmware._ready and time.monotonic() < end:
        time.sleep(0.01)
    real, firmware.check_image = firmware.check_image, None         # reading it again would fail
    try:
        got = firmware.prepare(path, firmware.SM_FW_CHUNK)
    finally:
        firmware.check_image = real
    check("it is read when it is queued", got == (bytes(image), 0x0100, list(firmware.frames(bytes(image)))))
    image[5] ^= 0xFF
    path.write_text(make_hex({0: bytes(image) + b"\x01"}), encoding="ascii")
    check("and again when the file changed", firmware.prepare(path, firmware.SM_FW_CHUNK)[0] == bytes(image) + b"\x01")
    app.store.close()
    app.hubdisp.stop()


def test_linux_reader() -> None:
    if os.name != "posix":
        return
    print("-- the Linux reader --")
    import pty
    import tty
    master, slave = pty.openpty()
    tty.setraw(master)
    tty.setraw(slave)
    lines: list[tuple[str, float]] = []
    worker = SerialWorker(PortSpec("hub", os.ttyname(slave)), on_line=lambda t: lines.append((t, time.monotonic())))
    worker.open()
    delays = []
    for i in range(20):
        time.sleep(0.01)
        sent = time.monotonic()
        os.write(master, f"line {i}\r\n".encode())
        while len(lines) <= i and time.monotonic() - sent < 2:
            time.sleep(0.0005)
        delays.append(lines[i][1] - sent if len(lines) > i else 9)
    check("a line is there within 20 ms", sorted(delays)[10] < 0.02, delays)
    began = time.monotonic()
    worker.close()
    check("close() does not wait for a line", time.monotonic() - began < 0.5 and not worker.lost)
    worker.open()
    os.write(master, b"again\n")
    time.sleep(0.1)
    check("it opens again", lines[-1][0] == "again" and worker.is_open, lines[-1])
    os.close(slave)
    os.close(master)                # the cable comes out
    end = time.monotonic() + 2
    while not worker.lost and time.monotonic() < end:
        time.sleep(0.01)
    check("an unplugged port is noticed", worker.lost and bool(worker.error), worker.error)
    worker.close()


def test_build_dist(tmp: Path) -> None:
    print("-- native/build.py --dist packaging --")
    if shutil.which("cargo") is None:
        print("  skipped: no cargo here")
        return
    dist = tmp / "dist"
    done = subprocess.run(
        [sys.executable, str(SERVER / "native" / "build.py"), "--crate", "core", "--dist", str(dist)],
        capture_output=True, text=True,
    )
    check("build.py --crate core --dist succeeds", done.returncode == 0, done.stderr[-300:])
    sums = dist / "SHA256SUMS-native.txt"
    check("SHA256SUMS-native.txt created", sums.is_file())
    if sums.is_file():
        lines = [ln.strip().split() for ln in sums.read_text(encoding="utf-8").splitlines() if ln.strip()]
        check("SHA256SUMS-native.txt has archive entry", len(lines) == 1)
        digest, name = lines[0]
        archive = dist / name
        got = hashlib.sha256(archive.read_bytes()).hexdigest()
        check("archive SHA-256 matches checksum file", got == digest, (got, digest))
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as zf:
                check("zip contains shelfkit_core.dll", "shelfkit_core.dll" in zf.namelist(), zf.namelist())


def test_native_installer(tmp: Path) -> None:
    print("-- native_install.py verified download --")
    serve_dir = tmp / "release_srv"
    dl_dir = serve_dir / "releases" / "download" / "v9.9.9"
    dl_dir.mkdir(parents=True)

    # Create a valid zip (windows-x64) and a valid tar.gz (linux-arm64)
    zpath = dl_dir / "shelfkit-native-windows-x64.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("shelfkit_core.dll", b"FAKE-DLL-BYTES")
        zf.writestr("../escape.dll", b"EVIL")

    tpath = dl_dir / "shelfkit-native-linux-arm64.tar.gz"
    with tarfile.open(tpath, "w:gz") as tf:
        payload = tmp / "shelfkit_core.so"
        payload.write_bytes(b"FAKE-SO-BYTES")
        tf.add(payload, arcname="shelfkit_core.so")

    sums = (
        f"{hashlib.sha256(zpath.read_bytes()).hexdigest()}  {zpath.name}\n"
        f"{hashlib.sha256(tpath.read_bytes()).hexdigest()}  {tpath.name}\n"
    )
    (dl_dir / "SHA256SUMS-native.txt").write_text(sums, encoding="utf-8")

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(serve_dir), **kw)

        def log_message(self, *_a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        repo = f"http://127.0.0.1:{port}"
        bin_root = tmp / "installed_bin"

        ok, msg = native_install.install_native(
            tag="v9.9.9", repo_url=repo, bin_dir=bin_root, plat="windows-x64", force=True
        )
        check("install_native verifies & extracts windows-x64 zip",
              ok and (bin_root / "windows-x64" / "shelfkit_core.dll").read_bytes() == b"FAKE-DLL-BYTES"
              and not (bin_root / "escape.dll").exists(), msg)

        ok2, msg2 = native_install.install_native(
            tag="v9.9.9", repo_url=repo, bin_dir=bin_root, plat="linux-arm64", force=True
        )
        check("install_native verifies & extracts linux-arm64 tar.gz",
              ok2 and (bin_root / "linux-arm64" / "shelfkit_core.so").read_bytes() == b"FAKE-SO-BYTES", msg2)

        # Corrupt checksum must be rejected
        (dl_dir / "SHA256SUMS-native.txt").write_text("0" * 64 + f"  {zpath.name}\n", encoding="utf-8")
        ok3, msg3 = native_install.install_native(
            tag="v9.9.9", repo_url=repo, bin_dir=tmp / "bad_bin", plat="windows-x64", force=True
        )
        check("install_native rejects mismatched SHA-256",
              (not ok3) and "checksum mismatch" in msg3
              and not (tmp / "bad_bin" / "windows-x64" / "shelfkit_core.dll").exists(), msg3)
    finally:
        srv.shutdown()
        srv.server_close()


def test_core_perf_behaviors(tmp: Path) -> None:
    print("-- core perf behaviors (record_poll, settings cache, syntax cache, lazy gzip, serial) --")
    st = store_mod.Store(tmp / "core.db")
    try:
        # Settings cache returns independent copies and updates on set/forget
        st.set_setting("k1", {"x": 1})
        got = st.setting("k1")
        got["x"] = 999
        check("Store.setting cache is mutation-safe", st.setting("k1") == {"x": 1})
        st.forget_setting("k1")
        check("Store.forget_setting invalidates cache", st.setting("k1") is None)

        # record_poll persists everything atomically in one transaction
        seen = st.record_poll(
            "0101",
            hub_pane="hub",
            radio=2,
            rail_off=1,
            board=0x11,
            fw_info={"version": "1.3.0", "build": 96, "avg_ua": 45, "life_days": 500, "at": 1000.0, "uptime_s": 10},
            voltage=(768, 1000.0, {"sag": 5, "temp": 22, "esag": 8}),
            events=[("sync", "0101", None), ("firmware", "0101", "1.3.0-96")],
        )
        tags = {r["hex_id"]: r for r in st.tags()}
        evs = st.events_since(0)
        volts = st.voltage_fw_between("0101", 0, 2000)
        check("Store.record_poll persists tag, fw, voltage, and events",
              seen == 1
              and tags["0101"]["hub_pane"] == "hub"
              and tags["0101"]["radio"] == 2
              and tags["0101"]["rail_off"] == 1
              and tags["0101"]["board"] == 0x11
              and tags["0101"]["fw_version"] == "1.3.0"
              and len(volts) == 1 and volts[0][2] == "1.3.0-96"
              and [e[2:4] for e in evs] == [["0101", "sync"], ["0101", "firmware"], ["0101", "installed"]],
              (seen, tags.get("0101"), volts, evs))

        # App.state_encoded(need_gzip=False) skips gzip, then need_gzip=True populates it lazily
        app = App([PortSpec("hub", ""), PortSpec("tag", "")], auto_open=False, store=st)
        raw1, gz1, ver1 = app.state_encoded(need_gzip=False)
        raw2, gz2, ver2 = app.state_encoded(need_gzip=True)
        check("state_encoded lazy gzip populates on demand without re-serialising",
              gz1 is None and gz2 is not None and ver1 == ver2 and gzip.decompress(gz2) == raw1 == raw2)
        app.hubdisp.stop()
    finally:
        st.close()

    # SerialWorker._consume handles partial and multi-line bursts accurately
    lines: list[str] = []
    w = SerialWorker(PortSpec("hub", ""), on_line=lines.append)
    buf = bytearray()
    w._consume(b"line1\r\nline2\npart", buf)
    w._consume(b"ial\n\nline4\r\n", buf)
    check("SerialWorker._consume splits multi-line bursts cleanly",
          lines == ["line1", "line2", "partial", "line4"] and buf == bytearray(), (lines, buf))

    # supervisor.check_syntax detects syntax error even after caching a valid version
    syn_dir = tmp / "syn_srv"
    (syn_dir / "shelfkit").mkdir(parents=True)
    mod_file = syn_dir / "shelfkit" / "m.py"
    mod_file.write_text("x = 1\n", encoding="utf-8")
    check("supervisor.check_syntax clean file passes", supervisor.check_syntax(syn_dir) == [])
    mod_file.write_text("def broken(:\n", encoding="utf-8")
    check("supervisor.check_syntax catches edit immediately",
          len(supervisor.check_syntax(syn_dir)) == 1)
    mod_file.write_text("x = 2\n", encoding="utf-8")
    check("supervisor.check_syntax recovers after fix", supervisor.check_syntax(syn_dir) == [])


def main() -> int:
    if shutil.which("cargo"):           # so it is the library of these sources that is compared
        subprocess.run([sys.executable, str(SERVER / "native" / "build.py"), "--crate", "core"], check=True)
    try:
        test_loader()
        with tempfile.TemporaryDirectory(prefix="shelfkit-native-test-") as td:
            tmp = Path(td)
            if have_library():
                test_crc16_comparison()
                test_hex_comparison(tmp)
                test_versions()
            else:
                print("-- NOT compared with Python: no shelfkit_core here, and no cargo to build it --")
            test_checkin(tmp)
            test_waiting(tmp)
            test_prepare(tmp)
            test_linux_reader()
            test_build_dist(tmp)
            test_native_installer(tmp)
            test_core_perf_behaviors(tmp)
    finally:
        with_native(True)
    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

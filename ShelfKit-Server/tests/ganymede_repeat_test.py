"""Ganymede's picture decoder (jupiter/ganymede/src/eco_rx.c) when the hub sends blocks again.

    .venv\\Scripts\\python.exe ShelfKit-Server\\tests\\ganymede_repeat_test.py

The hub missed an ACK, so the server sends the whole batch once more: the tag must skip what it
has and show the same picture. The real C code runs here, built with gcc (on Windows the one in
WSL). Skipped without a gcc.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ShelfKit-Server"))
from PIL import Image, ImageDraw                                        # noqa: E402

from shelfkit import displays, hubhost, png2epd                         # noqa: E402

GANYMEDE = ROOT / "ShelfKit-Firmware" / "jupiter" / "ganymede"
SHELFLINK = ROOT / "ShelfKit-Firmware" / "common" / "shelflink" / "inc"
HARNESS = r"""
#include <stdio.h>
#include "eco_rx.h"
static FILE *out;
void epd_stream_write(const uint8_t *d, uint32_t n) { fwrite(d, 1, n, out); }
int main(int argc, char **argv)          /* frames: length byte, frame; as main.c takes them */
{
    static uint8_t m[256]; int n, ok = 1; FILE *in = fopen(argv[1], "rb");
    out = fopen(argv[2], "wb");
    while ((n = fgetc(in)) != EOF) {
        if (fread(m, 1, (size_t)n, in) != (size_t)n) return 2;
        uint16_t v = (uint16_t)(m[2] | (m[3] << 8));
        if (m[0] == 1) { eco_reset(); ok = 1; }
        else if (m[0] == 11) ok = ok && eco_chunk(m[1], v, m + 4, (uint8_t)(n - 4));
        else if (m[0] == 12) ok = ok && (eco_plane_done(m[1]) || eco_end_plane(m[1], v));
    }
    puts(ok && eco_has_planes() && eco_decode_bwry() ? "shown" : "broken");
    return 0;
}
"""
FAILED: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f"  <<< {detail}"))
    if not ok:
        FAILED.append(name)


def tools():
    """What runs gcc, and how it writes a path; None without one."""
    if shutil.which("gcc"):
        return [], str
    if sys.platform == "win32" and shutil.which("wsl"):
        try:
            if subprocess.run(["wsl", "-e", "which", "gcc"], capture_output=True, timeout=60).returncode == 0:
                return ["wsl", "-e"], lambda p: "/mnt/" + Path(p).drive[0].lower() + Path(p).as_posix()[2:]
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def picture_frames() -> list[bytes]:
    panel = displays.VUSION_74_BWRY
    img = Image.new("RGB", (panel.width, panel.height), "white")
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 799, 60), fill="black")
    for i in range(40):
        d.ellipse((20 * i, 80 + 9 * i, 20 * i + 70, 150 + 9 * i), fill=[(255, 0, 0), (255, 255, 0), "black"][i % 3])
        d.text((15 * i, 460 - 8 * i), f"tag {i}", fill="black")
    return [bytes(m) for m in hubhost.image_messages(*png2epd.to_bwry_planes(img))]


def main() -> int:
    found = tools()
    if found is None:
        print("skipped: no gcc")
        return 0
    pre, path = found
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "h.c").write_text(HARNESS)
        r = subprocess.run([*pre, "gcc", "-O1", "-Wall", "-I", path(GANYMEDE / "include"), "-I", path(SHELFLINK),
                            path(tmp / "h.c"), path(GANYMEDE / "src" / "eco_rx.c"), "-o", path(tmp / "h")],
                           capture_output=True, text=True)
        check("the decoder builds here", r.returncode == 0, r.stderr[-600:])
        if r.returncode:
            return 1

        def show(frames) -> tuple[str, bytes]:
            (tmp / "in").write_bytes(b"".join(bytes([len(f)]) + f for f in frames))
            r = subprocess.run([*pre, path(tmp / "h"), path(tmp / "in"), path(tmp / "out")],
                               capture_output=True, text=True)
            return r.stdout.strip(), (tmp / "out").read_bytes()

        frames = [f for f in picture_frames() if f[0] in (1, 11, 12)]
        check("the picture is compressed and longer than two batches", len(frames) > 33
              and sum(f[0] == 11 for f in frames) > 32, len(frames))
        state, good = show(frames)
        check("without repeats: shown", state == "shown" and len(good) == 96000, (state, len(good)))
        size = 16
        batches = [frames[i:i + size] for i in range(0, len(frames), size)]
        for got in (1, 5, 16):          # that many arrived before the ACK got lost
            sent = [f for b in batches for f in b[:got] + b]
            check(f"every batch again after {got} of 16 blocks", show(sent) == ("shown", good), show(sent)[0])
        check("every block twice", show([f for f in frames if f[0] == 1]
                                        + [f for f in frames if f[0] != 1 for _ in (0, 1)]) == ("shown", good))
        check("a block that never came is still refused", show(frames[:9] + frames[10:])[0] == "broken")
    print("FAILED: " + ", ".join(FAILED) if FAILED else "all passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

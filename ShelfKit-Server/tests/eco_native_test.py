"""The Rust encoder (native/draw) makes the same ECO files as shelfkit/eco.py, byte for byte.

    python tests/eco_native_test.py

Skipped, with a line that says so, when the library is not built for this computer.
"""
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shelfkit import eco  # noqa: E402

if eco._native() is None:
    print("  SKIP shelfkit_draw is not built for this computer (ShelfKit-Server/native/bin)")
    sys.exit(0)

FAILED: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'PASS' if ok else 'FAIL'} {name}" + (f"  <<< {detail}" if not ok and detail is not None else ""))
    if not ok:
        FAILED.append(name)


def picture(r: random.Random, w: int, h: int, values: int) -> bytes:
    """Rectangles, slanted lines and noise, one byte per pixel."""
    px = bytearray([r.randrange(values)]) * (w * h)
    for _ in range(r.randrange(12)):
        x, y, v, slope = r.randrange(w), r.randrange(h), r.randrange(values), r.choice((-2, -1, 0, 0, 1))
        wide = r.randrange(1, w + 1)
        for row in range(y, min(h, y + r.randrange(1, h + 1))):
            a = max(0, min(w, x + slope * (row - y)))
            b = min(w, a + wide)
            px[row * w + a:row * w + b] = bytes([v]) * (b - a)
    for _ in range(r.choice((0, 0, 5, w * h // 9, w * h))):
        px[r.randrange(w * h)] = r.randrange(values)
    return bytes(px)


def python_file(px: bytes, w: int, h: int, colours: bytes) -> bytes:
    tables = [eco._items(eco._chains(eco._mtf(bytes(p == c for p in px)), w)) for c in colours]
    return eco._smallest(tables, w, h)


r = random.Random(11)
wrong, n, until = [], 0, time.monotonic() + 12
while time.monotonic() < until:
    w, h = r.choice(((r.randrange(1, 9), r.randrange(1, 60)), (r.randrange(1, 90), r.randrange(1, 90)), (152, 296), (104, 212)))
    colours = bytes(r.sample(range(4), r.randrange(1, 4)))
    px = picture(r, w, h, 4)
    n += 1
    if eco._compress_native(px, w, h, colours) != python_file(px, w, h, colours):
        wrong.append((w, h, list(colours)))
check(f"{n} random pictures", n > 100 and not wrong, wrong[:5])

frame = eco._pack_2bpp(picture(r, 480, 800, 4))
made = eco.compress_bwry(frame)
check("a Ganymede frame comes back from the decoder", eco.decode_bwry(made) == frame)
plane = eco._pack_bits(picture(r, 152, 296, 2))
check("a Europa plane too", eco.decode(eco.compress(plane)) == plane)
check("a picture of the wrong length is left to Python", eco._compress_native(b"\0" * 10, 20, 20, b"\1") is None)

print()
print("all passed" if not FAILED else f"{len(FAILED)} FAILED: {', '.join(FAILED)}")
sys.exit(1 if FAILED else 0)

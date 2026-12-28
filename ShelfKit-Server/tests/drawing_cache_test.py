"""What the drawing code remembers must never show: an edited layout is used at once, nothing grows
without a limit, and several threads drawing at the same time get the pictures one thread gets.

    python tests/drawing_cache_test.py

That the pictures are also those of an older version is what drawing_identity.py compares.
"""
import io
import os
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from bench_drawing import _template_fixtures  # noqa: E402
from shelfkit import displays, inklayout, partial, png2epd, preview, service_image, store  # noqa: E402
from shelfkit.inklayout import engine, expr, sprites  # noqa: E402
from shelfkit.inkservices import sdk  # noqa: E402
from shelfkit.inkservices.host import AppHost  # noqa: E402

FAILED: list[str] = []
NOW = datetime(2026, 12, 28, 10, 30)
SCREEN = '<screen{}><text size="14">{}</text></screen>'


def check(name: str, ok: bool, detail=None) -> None:
    print(f"  {'PASS' if ok else 'FAIL'} {name}" + (f"  <<< {detail}" if not ok and detail is not None else ""))
    if not ok:
        FAILED.append(name)


def shown(host, display="vusion-2.6-bwr") -> str:
    return host._render("demo", "0101", display)[1].layout[1]["text"]


print("== an app that is edited while the server runs")
with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    folder = root / "inkapps" / "demo"
    folder.mkdir(parents=True)
    (folder / "app.py").write_text("from shelfkit.inkservices import InkApp\napp = InkApp('demo', layout='layout.xml')\n")
    (folder / "layout.xml").write_text(SCREEN.format("", "one"))
    db = store.Store(root / "test.db")
    host = AppHost(db, lambda *a, **k: {"ok": True}, lambda hx: {}, root=root / "inkapps", image_dir=root / "img", clock=lambda: NOW)

    def screens() -> dict:
        return {s["display"]: (s["layout"], s["orientation"]) for s in host.apps()[0]["screens"]}

    check("the first layout", shown(host) == "one")
    (folder / "layout.xml").write_text(SCREEN.format("", "two"))
    check("an edit shows in the next picture", shown(host) == "two")
    old = time.time() - 60
    os.utime(folder, (old, old))                    # a folder nobody touched for a while: remembered
    check("one layout for every panel", {v[0] for v in screens().values()} == {"layout.xml"}, screens())
    check("the folder is remembered", str(folder) in sdk._DIR_FILES_CACHE)
    (folder / "layout.bwry.xml").write_text(SCREEN.format(' orientation="landscape"', "wide"))
    check("a layout added for one panel is seen at once", screens()["vusion-7.4-bwry"] == ("layout.bwry.xml", "landscape"), screens())
    # a second change in the same clock tick leaves the folder's time as it was
    stamp = os.stat(folder).st_mtime_ns
    (folder / "layout.104x212.xml").write_text(SCREEN.format("", "small"))
    os.utime(folder, ns=(stamp, stamp))
    check("also one added in the same tick", screens()["vusion-2.2-bwr"][0] == "layout.104x212.xml", screens())
    check("and it is drawn", shown(host, "vusion-2.2-bwr") == "small")
    (folder / "layout.104x212.xml").unlink()
    check("a layout that is removed is gone", screens()["vusion-2.2-bwr"][0] == "layout.xml", screens())
    (folder / "layout.xml").write_text(SCREEN.format(' orientation="landscape"', "three"))
    check("a new orientation is seen", screens()["vusion-2.6-bwr"][1] == "landscape", screens())
    host.close()
    db.close()

print("== nothing grows without a limit")
for i in range(700):
    inklayout.render(f'<screen><text>{{{{ data.a{i} }}}} {i}</text></screen>', {f"a{i}": "x" * (i % 40)}, now=NOW)
for w in range(8, 400, 8):
    png2epd.bwry_codes(Image.new("RGB", (w, 8)), "bayer4")
for i in range(300):
    sdk._DIR_FILES_CACHE[f"gone {i}"] = (0, frozenset())
sdk._folder_files(Path(__file__).resolve().parents[1] / "native")
for fn in (engine._parse_xml, engine._ink, engine._ink_v, engine._line_h, engine._icon_masks, expr._tokens, service_image.font):
    info = fn.cache_info()
    check(f"{fn.__name__}: {info.currsize} of at most {info.maxsize}", info.maxsize is not None and info.currsize <= info.maxsize)
check("bayer tiles", len(png2epd._BWRY_BAYER_CACHE) <= 9)
check("folders", len(sdk._DIR_FILES_CACHE) <= 301)
check("patterns", len(engine._PAT_MASKS) <= len(engine.PATTERNS))

print("== several threads")
PANELS = [p["id"] for p in displays.app_sizes()]


def draw(job) -> bytes:
    kind, panel = job
    preset = displays.preset(panel)
    if kind == "label":
        img = service_image.draw(0xB0CD, alias="Kitchen", note="A note", when=NOW, display=panel)
    else:
        fx = FIXTURES[kind]
        img = inklayout.render(fx["layout"], fx["data"], display=panel, now=NOW, assets=sprites.Assets(files=fx["files"])).image
    bw, red = preview.render_planes(preview.turn_for_panel(img, preset), "stretch", "threshold", preset)
    return img.tobytes() + bw + red


FIXTURES = _template_fixtures()
jobs = [(kind, panel) for kind in (*range(len(FIXTURES)), "label") for panel in PANELS]
alone = {job: draw(job) for job in jobs}
for fn in (engine._parse_xml, engine._ink, engine._ink_v, engine._icon_masks, expr._tokens, service_image.font, service_image._font):
    fn.cache_clear()                                # so that the threads also fill them together
for cache in (engine._PAT_MASKS, sprites._PAL_CACHE, png2epd._BWRY_BAYER_CACHE):
    cache.clear()
sys.setswitchinterval(1e-5)
start = threading.Barrier(8)


def worker(n: int) -> list:
    start.wait()
    return [job for job in (jobs[n:] + jobs[:n]) * 3 if draw(job) != alone[job]]


with ThreadPoolExecutor(8) as pool:
    wrong = [job for found in pool.map(worker, range(8)) for job in found]
check(f"{len(jobs) * 24} pictures from 8 threads", not wrong, wrong[:4])

print("== the short versions of a calculation")
data = bytes(range(256)) * 3
value = 0xFFFF
for byte in data:
    value ^= byte
    for _ in range(8):
        value = value >> 1 ^ (0x8408 if value & 1 else 0)
check("partial.crc()", partial.crc(data) == value and partial.crc(b"") == 0xFFFF)
codes = bytes(i * 7 % 4 for i in range(4096))
check("png2epd.pack_2bpp()", png2epd.pack_2bpp(codes) == bytes(
    a << 6 | b << 4 | c << 2 | d for a, b, c, d in zip(*[iter(codes)] * 4)) and png2epd.unpack_2bpp(png2epd.pack_2bpp(codes)) == codes)
palette = dict(displays.preset("vusion-7.4-bwry").colors)
img = Image.new("RGBA", (64, 64))
img.putdata([(x * 4, y * 4, 118 + x % 20, 126 + y % 4) for y in range(64) for x in range(64)])
buf = io.BytesIO()
img.save(buf, "PNG")
want = [(*sprites._nearest(p[:3], palette), 255) if p[3] >= 128 else (0, 0, 0, 0) for p in img.convert("RGBA").get_flattened_data()]
check("a PNG gets the nearest colours, not the nearest after rounding",
      list(sprites.parse_png(buf.getvalue(), palette).get_flattened_data()) == want)

print()
print("all passed" if not FAILED else f"{len(FAILED)} FAILED: {', '.join(FAILED)}")
sys.exit(1 if FAILED else 0)

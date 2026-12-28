#!/usr/bin/env python3
"""Benchmark for ShelfKit's drawing, imaging and app stack. drawing_identity.py checks the pictures.

Runs on both PC and Raspberry Pi with no hardware attached and without touching any
live database. Measures:
  * Cold startup import + load_apps() timing (in a fresh Python subprocess)
  * AppHost.apps() (/api/inkapps) and TemplateService.listing() (/api/templates)
  * Rendering every shipped app across 104x212 (Callisto), 152x296 (Europa) and 800x480 (Ganymede)
  * Rendering rich InkLayout templates (text, grid, repeat, charts, gauges, bars, QR, patterns, sprites)
  * preview.render() across all panels, dither modes (threshold, floyd-steinberg, bayer4) and fit modes
  * png2epd (BWR & BWRY encode/decode, 2bpp pack/unpack)
  * ECO compression & decompression (BWR N=1 and BWRY N=3)
  * Partial refresh (CRC-CCITT & pixel diff)
  * Service label rendering across all three panels
  * Memory in use at the end

Usage:
    python ShelfKit-Server/tests/bench_drawing.py
    python ShelfKit-Server/tests/bench_drawing.py --quick
    python ShelfKit-Server/tests/bench_drawing.py --server <another ShelfKit-Server folder>
    python ShelfKit-Server/tests/bench_drawing.py --json /tmp/before.json
"""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

SERVER = Path(sys.argv[sys.argv.index("--server") + 1] if "--server" in sys.argv else Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(SERVER))

FIXED_NOW = datetime(2026, 12, 28, 10, 30, 0)
PANELS = ("vusion-2.2-bwr", "vusion-2.6-bwr", "vusion-7.4-bwry")
DITHERS = ("threshold", "floyd-steinberg", "bayer4")
FITS = ("cover", "contain", "stretch")
SKIP_APPS = {"system_status"}  # owner's unfinished local app


def _rss_mb() -> float | None:
    if sys.platform.startswith("linux"):
        try:
            for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 2)
        except OSError:
            return None
    if sys.platform == "win32":
        try:
            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]
            pmc = PROCESS_MEMORY_COUNTERS()
            pmc.cb = ctypes.sizeof(pmc)
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
            psapi.GetProcessMemoryInfo.restype = ctypes.c_int
            if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return round(pmc.WorkingSetSize / (1024.0 * 1024.0), 2)
        except Exception:
            return None
    return None


def _time_fn(fn, iters: int, warmup: int = 1) -> tuple[float, float, object]:
    """Return (median_ms, min_ms, last_result)."""
    res = None
    for _ in range(warmup):
        res = fn()
    times = []
    for _ in range(iters):
        t0 = time.perf_counter()
        res = fn()
        times.append((time.perf_counter() - t0) * 1000.0)
    return round(statistics.median(times), 3), round(min(times), 3), res


def _app_sample_setup(app_id: str) -> tuple[dict, dict]:
    """Realistic (config, data) for each shipped app so layouts render full screens."""
    if app_id == "hello":
        return {"greeting": "Welcome!"}, {"n": 42, "msg": "ShelfKit benchmark"}
    if app_id == "pill":
        return {"remind_at": "20:00", "pack_start": "2026-12-01"}, {
            "taken": {f"2026-12-{d:02d}": "08:15" for d in range(1, 27) if d not in (10, 19)},
        }
    if app_id == "door":
        return {
            "latitude": "52.09", "longitude": "5.12",
            "reminders": "Mon Wed: gym bag; daily: keys",
            "bike": True, "until": "21:00", "units": "c",
        }, {
            "note": "Bring parcel",
            "forecast": {
                "fetched": "2026-12-28T09:00:00+00:00",
                "hourly": {
                    "time": [f"2026-12-28T{h:02d}:00" for h in range(24)],
                    "temperature_2m": [2 + (h % 8) for h in range(24)],
                    "precipitation_probability": [70 if 12 <= h <= 16 else 10 for h in range(24)],
                    "precipitation": [1.8 if 12 <= h <= 16 else 0.0 for h in range(24)],
                    "wind_speed_10m": [32 if 13 <= h <= 15 else 14 for h in range(24)],
                    "uv_index": [1.0 for _ in range(24)],
                    "weather_code": [61 if 12 <= h <= 16 else 2 for h in range(24)],
                },
                "daily": {
                    "time": ["2026-12-28", "2026-12-29"],
                    "sunrise": ["2026-12-28T08:47", "2026-12-29T08:47"],
                    "sunset": ["2026-12-28T16:33", "2026-12-29T16:34"],
                },
            },
        }
    if app_id == "meds":
        return {
            "person": "Oma",
            "screen": "auto",
            "times": "am 8:00, noon 12:00, pm 18:00, bed 21:00",
            "med1": "Vitamin D | am 1000 IU | daily",
            "med2": "Metformin | am 500 mg, pm 1000 mg | daily",
            "med3": "Aspirin | noon 100 mg | Mon Wed Fri",
            "med4": "Magnesium | bed 250 mg | daily",
        }, {}
    if app_id == "plant":
        return {"name": "Monstera", "kind": "leafy", "days": "7", "count": True}, {
            "watered": ["2026-12-23T09:00:00"],
        }
    if app_id == "slogan":
        return {"minutes": "60", "quiet": "22-7", "extra": ""}, {
            "current": "★ Keep shipping fast code",
            "bag": [],
            "at": "2026-12-28T10:00:00",
        }
    if app_id == "trash_day":
        return {"street": "Oudegracht", "postcode": "3511AL", "number": "12", "city": "Utrecht"}, {}
    if app_id == "weather":
        return {"place": "Utrecht", "latitude": "52.09", "longitude": "5.12"}, {
            "place": "Utrecht",
            "fetched": "2026-12-28T10:00:00+00:00",
            "current": {"temp": 6, "code": 3, "wind": 18},
            "today": {"lo": 2, "hi": 8, "code": 61, "rain": 45},
            "days": [
                {"date": "2026-12-29", "lo": 1, "hi": 7, "code": 2, "rain": 20},
                {"date": "2026-12-30", "lo": -1, "hi": 5, "code": 0, "rain": 5},
            ],
        }
    return {}, {}


def _template_fixtures() -> list[dict]:
    """Rich InkLayout templates covering text, grid, repeat, charts, gauges, bars, QR, patterns, sprites."""
    sprite_text = "\n".join([
        "; tiny 12x12 bin",
        "....####....",
        "############",
        "............",
        ".##########.",
        ".#r#.##.#r#.",
        ".#r#.##.#r#.",
        ".#r#.##.#r#.",
        ".#r#.##.#r#.",
        ".#r#.##.#r#.",
        ".#r#.##.#r#.",
        ".##########.",
        "............",
    ])
    from PIL import Image, ImageDraw
    png_img = Image.new("RGBA", (48, 48), (255, 255, 255, 0))
    d = ImageDraw.Draw(png_img)
    d.ellipse([2, 2, 45, 45], fill=(220, 30, 30, 255), outline=(0, 0, 0, 255), width=2)
    d.rectangle([14, 18, 34, 30], fill=(255, 255, 255, 255))
    buf = io.BytesIO()
    png_img.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    price_layout = """<screen padding="6" gap="4">
      <row bg="black" padding="4 6" align="center" justify="between">
        <text size="14" bold="true" color="white" fit="shrink">{{ data.title }}</text>
        <icon name="star" size="12" color="yellow/red"/>
      </row>
      <row gap="4" align="center">
        <text size="28" bold="true" color="red" fit="shrink">€{{ data.price | fixed:2 }}</text>
        <col w="fill" gap="2">
          <text size="11" fit="ellipsis">{{ data.subtitle }}</text>
          <text size="10" font="mono" bg="checker" padding="2 4">SKU {{ data.sku }}</text>
        </col>
      </row>
      <line color="black" dash="3"/>
      <bar value="{{ data.stock }}" min="0" max="50" style="segments" segments="10" red-below="10" color="black" track="dots"/>
      <row gap="4" h="fill" align="center" justify="between">
        <col w="fill" gap="2">
          <repeat each="data.notes" as="n">
            <text size="11" fit="ellipsis">• {{ n }}</text>
          </repeat>
        </col>
        <qr value="https://example.com/item/{{ data.sku }}" w="48" h="48"/>
      </row>
    </screen>"""

    dashboard_layout = """<screen padding="6" gap="4">
      <row align="center" justify="between" bg="hatch" padding="3 5" border="1 black">
        <text size="14" bold="true" fit="shrink">{{ data.room }}</text>
        <text size="12" font="mono" bold="true" color="red">{{ data.temp | fixed:1 }}°C</text>
      </row>
      <row gap="6" align="center">
        <gauge type="half" style="round" value="{{ data.humidity }}" min="0" max="100" red-from="75" label="{{ data.humidity }}%" w="fill"/>
        <gauge type="arc" style="needle" value="{{ data.co2 }}" min="400" max="2000" red-from="1200" label="{{ data.co2 }}" w="fill"/>
      </row>
      <chart type="line" style="smooth" values="data.temps" labels="data.hours" axis="full" points="value" fill="hatch" grid="3" h="fill"/>
      <row gap="4" align="center">
        <bar value="{{ data.battery }}" min="0" max="100" style="battery" red-below="20" w="50%" h="16"/>
        <bar value="{{ data.power }}" min="0" max="100" style="knob" red-from="80" w="fill" h="14"/>
      </row>
    </screen>"""

    menu_layout = """<screen padding="6" gap="4">
      <row gap="4" align="center">
        <image src="bin.sprite" scale="2"/>
        <text size="18" bold="true" fit="shrink" w="fill">{{ data.heading }}</text>
        <image src="badge.png" w="24" h="24" fit="contain" dither="true"/>
      </row>
      <line color="red" width="2"/>
      <grid cols="2" gap="4" h="fill">
        <repeat each="data.items" as="it">
          <col border="1 black" radius="4" padding="4" gap="2" bg="{{ loop.index % 2 == 0 ? 'dots' : 'white' }}">
            <text size="12" bold="true" fit="shrink">{{ it.name }}</text>
            <text size="11" fit="wrap" lines="2">{{ it.desc }}</text>
            <text size="12" font="mono" color="red" align="right">€{{ it.price | fixed:2 }}</text>
          </col>
        </repeat>
      </grid>
      <chart type="bar" style="round" values="data.sales" axis="line" h="36"/>
    </screen>"""

    return [
        {
            "name": "tpl_price",
            "layout": price_layout,
            "data": {
                "title": "Organic Espresso",
                "price": 12.5,
                "subtitle": "Whole beans 500g",
                "sku": "ESP-402",
                "stock": 8,
                "notes": ["Single origin", "Medium roast", "Fair trade"],
            },
            "files": {},
        },
        {
            "name": "tpl_dashboard",
            "layout": dashboard_layout,
            "data": {
                "room": "Living Room",
                "temp": 21.4,
                "humidity": 58,
                "co2": 840,
                "battery": 74,
                "power": 35,
                "temps": [18.5, 18.2, 18.0, 18.4, 19.1, 20.0, 20.8, 21.2, 21.4, 21.3, 21.0, 20.6],
                "hours": ["00", "", "", "06", "", "", "12", "", "", "18", "", "22"],
            },
            "files": {},
        },
        {
            "name": "tpl_menu",
            "layout": menu_layout,
            "data": {
                "heading": "Today's Specials",
                "items": [
                    {"name": "Tomato Soup", "desc": "Fresh basil and toasted sourdough", "price": 6.5},
                    {"name": "Club Sandwich", "desc": "Smoked chicken, bacon, egg", "price": 9.75},
                    {"name": "Caesar Salad", "desc": "Romaine, parmesan, croutons", "price": 8.9},
                    {"name": "Apple Pie", "desc": "Warm slice with cream", "price": 4.5},
                ],
                "sales": [12, 19, 15, 24, 31, 22, 18, 27],
            },
            "files": {"bin.sprite": sprite_text, "badge.png": png_bytes},
        },
    ]


def _make_sample_photo(path: Path) -> None:
    """Create a deterministic 400x300 RGBA photo-like test image (gradients, red shapes, alpha)."""
    from PIL import Image, ImageDraw
    w, h = 400, 300
    buf = bytearray(w * h * 4)
    idx = 0
    for y in range(h):
        for x in range(w):
            # smooth gradient + mild deterministic pattern + red band + partial alpha corner
            r = (x * 255) // w
            g = (y * 255) // h
            b = ((x ^ y) * 3) & 255
            a = 180 if (x < 60 and y < 60) else 255
            if 120 <= x <= 220 and 80 <= y <= 180:
                r, g, b = 230, 30, 25
            elif 250 <= x <= 340 and 80 <= y <= 180:
                r, g, b = 250, 240, 20
            buf[idx] = r
            buf[idx + 1] = g
            buf[idx + 2] = b
            buf[idx + 3] = a
            idx += 4
    img = Image.frombytes("RGBA", (w, h), bytes(buf))
    d = ImageDraw.Draw(img)
    d.rectangle([20, 210, 380, 280], fill=(10, 10, 10, 255))
    d.rectangle([30, 220, 370, 270], fill=(255, 255, 255, 255))
    img.save(path, format="PNG")


def bench_cold_startup() -> dict:
    """Measure fresh-process import of AppHost + TemplateService + load_apps() and per-app breakdown."""
    code = r"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
t0 = time.perf_counter()
from shelfkit.inkservices import host as ink_host
from shelfkit.templates.service import TemplateService
from shelfkit.inkservices import loader
t_import = time.perf_counter() - t0
t1 = time.perf_counter()
loaded = {}
root = loader.INKAPPS_DIR
per_app = {}
for folder in sorted(root.iterdir()):
    if not folder.is_dir() or folder.name[:1] in "_." or folder.name == "system_status" or not (folder / "app.py").is_file():
        continue
    ta = time.perf_counter()
    loaded[folder.name] = loader.load_app(folder)
    per_app[folder.name] = round((time.perf_counter() - ta) * 1000.0, 2)
t_load = time.perf_counter() - t1
print(json.dumps({
    "import_services_ms": round(t_import * 1000.0, 2),
    "load_apps_ms": round(t_load * 1000.0, 2),
    "total_ms": round((t_import + t_load) * 1000.0, 2),
    "pil_loaded_at_startup": "PIL" in sys.modules,
    "inklayout_loaded_at_startup": "shelfkit.inklayout.engine" in sys.modules,
    "per_app_ms": per_app,
    "apps_ok": sum(1 for v in loaded.values() if v.app is not None),
}))
"""
    done = subprocess.run([sys.executable, "-c", code, str(SERVER)], capture_output=True, text=True, check=True)
    return json.loads(done.stdout.strip())


def run_benchmark(quick: bool = False) -> dict:
    """Run all benchmarks. Returns the measurements."""
    from PIL import Image
    from shelfkit import ai, displays, eco, inklayout, partial, png2epd, preview, service_image, store as store_mod
    from shelfkit.inklayout import icons, sprites
    from shelfkit.inkservices.host import AppHost
    from shelfkit.inkservices.screen import draw_screen
    from shelfkit.inkservices.sdk import TagContext
    from shelfkit.templates.service import TemplateService

    iters_fast = 5 if quick else 20
    iters_med = 3 if quick else 8
    iters_slow = 2 if quick else 4

    metrics: dict = {
        "meta": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "machine": platform.machine(),
            "quick": quick,
        },
        "startup": {},
        "api_services": {},
        "apps": {},
        "templates": {},
        "preview": {},
        "png2epd": {},
        "eco": {},
        "partial": {},
        "service_image": {},
        "memory": {},
    }
    # 1. Cold startup in subprocess
    metrics["startup"] = bench_cold_startup()

    # 2. AppHost.apps() & TemplateService.listing() with temp DB
    with tempfile.TemporaryDirectory(prefix="shelfkit-bench-") as td:
        tmp = Path(td)
        st = store_mod.Store(tmp / "bench.db")
        try:
            host = AppHost(st, lambda *a, **kw: {"ok": True},
                           lambda hx: {"alias": f"Tag {hx}", "notes": "", "battery": 3.0, "display": "vusion-2.6-bwr"},
                           image_dir=tmp / "apps", clock=lambda: FIXED_NOW)
            # Filter out skipped apps if any
            for skip in list(SKIP_APPS):
                host.loaded.pop(skip, None)

            t0 = time.perf_counter()
            apps_first = host.apps()
            first_apps_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            med_apps, min_apps, _ = _time_fn(host.apps, iters_fast, warmup=2)
            metrics["api_services"]["host_apps_first_ms"] = first_apps_ms
            metrics["api_services"]["host_apps_ms"] = med_apps
            metrics["api_services"]["host_apps_min_ms"] = min_apps
            metrics["api_services"]["host_apps_count"] = len(apps_first)

            # Templates service with 3 saved templates
            tsvc = TemplateService(st, lambda *a, **kw: {"ok": True},
                                   lambda hx: {"alias": f"Tag {hx}", "notes": "", "battery": 3.0, "display": "vusion-2.6-bwr"},
                                   lambda hx: None, image_dir=tmp / "tpls",
                                   apps=lambda: {k: v.app.title for k, v in host.loaded.items() if v.app},
                                   clock=lambda: FIXED_NOW)
            for fx in _template_fixtures():
                if not fx["files"]:
                    tsvc.save({"name": fx["name"], "display": "vusion-2.6-bwr", "layout": fx["layout"], "variables": []})
                else:
                    tsvc.save({"name": fx["name"], "display": "vusion-2.6-bwr",
                               "layout": '<screen padding="6"><text size="14">{{ data.heading }}</text></screen>',
                               "variables": [{"name": "heading", "label": "Heading", "type": "text", "default": "Specials"}]})

            def tpl_endpoint():
                return {**tsvc.listing(), "icons": icons.names(), "ai": ai.describe(st)}

            t0 = time.perf_counter()
            tpl_endpoint()
            first_tpl_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            med_tpl, min_tpl, _ = _time_fn(tpl_endpoint, iters_fast, warmup=2)
            metrics["api_services"]["templates_list_first_ms"] = first_tpl_ms
            metrics["api_services"]["templates_list_ms"] = med_tpl
            metrics["api_services"]["templates_list_min_ms"] = min_tpl

            # 3. Shipped apps across all 3 panels
            sample_planes: dict[str, tuple[bytes, bytes]] = {}
            for app_id, item in sorted(host.loaded.items()):
                if item.app is None or app_id in SKIP_APPS:
                    continue
                app_obj = item.app
                cfg_raw, data_raw = _app_sample_setup(app_id)
                cfg = app_obj.read_config(cfg_raw)
                for panel_id in PANELS:
                    preset = displays.preset(panel_id)

                    def draw_one(_app=app_obj, _cfg=cfg, _data=data_raw, _preset=preset):
                        tag = TagContext(
                            hex_id="0101", alias="Bench", notes="note",
                            config=dict(_cfg), data=dict(_data), shared={},
                            db=None, battery=3.0, display=_preset, now=FIXED_NOW,
                        )
                        img, _res = draw_screen(_app, tag)
                        return img

                    med_ms, min_ms, img = _time_fn(draw_one, iters_med, warmup=1)
                    key = f"{app_id}@{panel_id}"
                    metrics["apps"][key] = {"median_ms": med_ms, "min_ms": min_ms, "size": list(img.size)}

                    # Also encode planes for pixel-exact tag output check
                    turned = preview.turn_for_panel(img.convert("RGB"), preset)
                    if preset.encoding == "bwry":
                        p0, p1 = png2epd.to_bwry_planes(turned, False)
                    else:
                        if turned.size != (preset.width, preset.height):
                            turned = preview._upright(turned, preset)[0]
                        p0, p1 = png2epd.to_planes(turned, False)
                    if app_id in ("weather", "pill", "meds"):
                        sample_planes[key] = (bytes(p0), bytes(p1))

            # 4. Rich templates across all 3 panels
            for fx in _template_fixtures():
                assets = sprites.Assets(files=fx["files"]) if fx["files"] else None
                for panel_id in PANELS:
                    preset = displays.preset(panel_id)

                    def render_tpl(_fx=fx, _pid=panel_id, _assets=assets):
                        return inklayout.render(
                            _fx["layout"], _fx["data"],
                            tag={"hex_id": "0101", "id": "0101", "alias": "Bench", "display": _pid},
                            display=_pid, now=FIXED_NOW, assets=_assets,
                        )

                    med_ms, min_ms, res = _time_fn(render_tpl, iters_med, warmup=1)
                    key = f"{fx['name']}@{panel_id}"
                    metrics["templates"][key] = {"median_ms": med_ms, "min_ms": min_ms, "ok": res.ok}
                    turned = preview.turn_for_panel(res.image.convert("RGB"), preset)
                    if preset.encoding == "bwry":
                        p0, p1 = png2epd.to_bwry_planes(turned, False)
                    else:
                        if turned.size != (preset.width, preset.height):
                            turned = preview._upright(turned, preset)[0]
                        p0, p1 = png2epd.to_planes(turned, False)
                    if fx["name"] == "tpl_dashboard":
                        sample_planes[key] = (bytes(p0), bytes(p1))

            # 5. preview.render() across panels x dithers x fits (clearing cache each iter)
            photo = tmp / "sample_photo.png"
            _make_sample_photo(photo)
            for panel_id in PANELS:
                for dither in DITHERS:
                    for fit in FITS:
                        # Benchmark full matrix for default fit, plus cover/contain/stretch on threshold
                        do_bench = (fit == "cover") or (dither == "threshold")
                        def do_preview(_p=photo, _f=fit, _d=dither, _disp=panel_id):
                            preview._CACHE.clear()
                            return preview.render(_p, _f, _d, _disp)

                        if do_bench:
                            med_ms, min_ms, rnd = _time_fn(do_preview, iters_slow if "7.4" in panel_id else iters_med, warmup=1)
                            metrics["preview"][f"{panel_id}|{dither}|{fit}"] = {"median_ms": med_ms, "min_ms": min_ms}
                        else:
                            rnd = do_preview()

            # 6. png2epd standalone primitives
            bwry_img = Image.open(photo).convert("RGB").resize((800, 480), Image.LANCZOS)
            bwry_native = png2epd.bwry_native(bwry_img)
            codes_bwry = png2epd.bwry_codes(bwry_native, False)
            frame_bwry = png2epd.pack_2bpp(codes_bwry)
            for label, fn in (
                ("bwry_codes_threshold", lambda: png2epd.bwry_codes(bwry_native, False)),
                ("bwry_codes_fs", lambda: png2epd.bwry_codes(bwry_native, "floyd-steinberg")),
                ("bwry_codes_bayer4", lambda: png2epd.bwry_codes(bwry_native, "bayer4")),
                ("pack_2bpp_800x480", lambda: png2epd.pack_2bpp(codes_bwry)),
                ("unpack_2bpp_800x480", lambda: png2epd.unpack_2bpp(frame_bwry)),
                ("bwry_planes_to_image", lambda: png2epd.bwry_planes_to_image(frame_bwry[:48000], frame_bwry[48000:])),
            ):
                med_ms, min_ms, res = _time_fn(fn, iters_med, warmup=1)
                metrics["png2epd"][label] = {"median_ms": med_ms, "min_ms": min_ms}

            # 7. ECO compression & decompression on realistic screens
            for skey, (p0, p1) in sorted(sample_planes.items()):
                panel_id = skey.split("@")[1]
                preset = displays.preset(panel_id)
                if preset.encoding == "bwry":
                    frame = p0 + p1
                    med_c, min_c, comp = _time_fn(lambda _f=frame: eco.compress_bwry(_f), iters_slow, warmup=1)
                    med_d, min_d, dec = _time_fn(lambda _c=comp: eco.decode_bwry(_c), iters_slow, warmup=1)
                    metrics["eco"][f"compress_bwry:{skey}"] = {"median_ms": med_c, "min_ms": min_c, "bytes": len(comp)}
                    metrics["eco"][f"decode_bwry:{skey}"] = {"median_ms": med_d, "min_ms": min_d}
                else:
                    sz = (preset.width, preset.height)
                    med_c, min_c, comp_bw = _time_fn(lambda _p=p0, _s=sz: eco.compress(_p, _s), iters_med, warmup=1)
                    med_d, min_d, dec_bw = _time_fn(lambda _c=comp_bw, _s=sz: eco.decode(_c, size=_s), iters_med, warmup=1)
                    comp_red = eco.compress(p1, sz)
                    dec_red = eco.decode(comp_red, size=sz)
                    metrics["eco"][f"compress_bwr:{skey}"] = {"median_ms": med_c, "min_ms": min_c, "bytes": len(comp_bw)}
                    metrics["eco"][f"decode_bwr:{skey}"] = {"median_ms": med_d, "min_ms": min_d}

            # 8. Partial refresh CRC & pixel diff
            eur_bw, eur_red = sample_planes["weather@vusion-2.6-bwr"]
            med_crc, min_crc, crc_val = _time_fn(lambda: partial.crc(eur_red), iters_fast, warmup=2)
            med_chg, min_chg, chg_val = _time_fn(lambda: partial.changed(eur_bw, eur_red), iters_fast, warmup=2)
            metrics["partial"]["crc_ms"] = med_crc
            metrics["partial"]["changed_ms"] = med_chg

            # 9. Service image across all 3 panels
            for panel_id, board_id in (("vusion-2.2-bwr", 0x14), ("vusion-2.6-bwr", 0x11), ("vusion-7.4-bwry", 0x13)):
                preset = displays.preset(panel_id)
                med_s, min_s, simg = _time_fn(
                    lambda _p=preset, _b=board_id: service_image.draw(
                        0xB0CD, alias="Kitchen", note="Bench note", when=FIXED_NOW,
                        fw={"version": "1.3.0", "build": 95}, battery={"volts": 2.95, "percent": 82},
                        poll_s=120, rssi=-52, display=_p, board_id=_b,
                    ),
                    iters_med, warmup=1,
                )
                metrics["service_image"][panel_id] = {"median_ms": med_s, "min_ms": min_s}

            host.close()
        finally:
            st.close()

    metrics["memory"] = {"rss_mb": _rss_mb()}
    return metrics


def _print_summary(m: dict) -> None:
    print(f"ShelfKit Drawing & Apps Benchmark ({m['meta']['python']} on {m['meta']['machine']})")
    s = m["startup"]
    print(f"\n[Startup] total={s['total_ms']}ms (import_services={s['import_services_ms']}ms, "
          f"load_apps={s['load_apps_ms']}ms, PIL_loaded={s['pil_loaded_at_startup']}, "
          f"inklayout_engine_loaded={s['inklayout_loaded_at_startup']})")
    print("  per-app ms:", ", ".join(f"{k}={v}" for k, v in sorted(s["per_app_ms"].items())))

    a = m["api_services"]
    print(f"\n[API services] host.apps() first={a['host_apps_first_ms']}ms med={a['host_apps_ms']}ms | "
          f"templates list first={a['templates_list_first_ms']}ms med={a['templates_list_ms']}ms")

    print("\n[Apps draw_screen (median ms)]")
    for panel in PANELS:
        row = [f"{k.split('@')[0]}={v['median_ms']}" for k, v in sorted(m["apps"].items()) if k.endswith(f"@{panel}")]
        total = round(sum(v["median_ms"] for k, v in m["apps"].items() if k.endswith(f"@{panel}")), 2)
        print(f"  {panel:16s} sum={total:6.2f}ms | " + ", ".join(row))

    print("\n[Templates render (median ms)]")
    for panel in PANELS:
        row = [f"{k.split('@')[0]}={v['median_ms']}" for k, v in sorted(m["templates"].items()) if k.endswith(f"@{panel}")]
        total = round(sum(v["median_ms"] for k, v in m["templates"].items() if k.endswith(f"@{panel}")), 2)
        print(f"  {panel:16s} sum={total:6.2f}ms | " + ", ".join(row))

    print("\n[preview.render (median ms)]")
    for k, v in sorted(m["preview"].items()):
        print(f"  {k:40s} {v['median_ms']:7.2f} ms")

    print("\n[png2epd primitives (median ms)]")
    for k, v in sorted(m["png2epd"].items()):
        print(f"  {k:28s} {v['median_ms']:7.2f} ms")

    print("\n[ECO compress/decode (median ms)]")
    for k, v in sorted(m["eco"].items()):
        extra = f" ({v['bytes']} B)" if "bytes" in v else ""
        print(f"  {k:44s} {v['median_ms']:7.2f} ms{extra}")

    print(f"\n[Partial] crc={m['partial']['crc_ms']}ms, changed={m['partial']['changed_ms']}ms")
    print("[Service image] " + ", ".join(f"{k}={v['median_ms']}ms" for k, v in sorted(m["service_image"].items())))
    mem = m["memory"]
    print(f"[Memory] RSS={mem['rss_mb']} MB")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--quick", action="store_true", help="fewer iterations (faster on a Pi)")
    ap.add_argument("--json", type=Path, help="write raw benchmark JSON to this file")
    ap.add_argument("--server", help="measure the server in this folder instead of the one the script is in")
    args = ap.parse_args()

    metrics = run_benchmark(quick=args.quick)
    _print_summary(metrics)

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
        print(f"\nWrote metrics to {args.json}")

    return 0


if __name__ == "__main__":
    sys.exit(main())

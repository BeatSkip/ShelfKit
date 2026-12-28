#!/usr/bin/env python3
"""Draw the same screens with two copies of the server and compare them byte for byte.

A tag redraws, and spends battery, when a single pixel of its picture changes. So a change to the
drawing code that is meant to be only faster has to give the same pictures as the code before it:

    git worktree add ../before <commit>            (or: git archive <commit> | tar x -C ../before)
    python ShelfKit-Server/tests/drawing_identity.py --against ../before/ShelfKit-Server

FUZZ_SEED=<number> in the environment draws other random layouts. Each copy runs in processes of its own, one per part. Compared are pixels, diagnostics, layout boxes,
the planes and radio messages made from them, and what the app host queues.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import itertools
import json
import os
import random
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 28, 10, 30, 0)
PANELS = ("vusion-2.2-bwr", "vusion-2.6-bwr", "vusion-7.4-bwry", "g1-4.4-bwr")
SENDABLE = PANELS[:3]
FUZZ = 4                        # processes for the random layouts
FUZZ_EACH = 500                 # layouts in each


def sha(data) -> str:
    if not isinstance(data, (bytes, bytearray)):
        data = json.dumps(data, sort_keys=True, default=str).encode()
    return hashlib.sha256(data).hexdigest()[:20]


def pixels(img) -> str:
    return f"{img.mode} {img.size} {sha(img.tobytes())}"


def planes_of(img, preset, dither="threshold") -> tuple[bytes, bytes]:
    """The way a drawn screen goes to a tag: a PNG file, then preview.render()."""
    from shelfkit import preview
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "a.png"
        preview.turn_for_panel(img.convert("RGB"), preset).save(path)
        done = preview.render(path, "stretch", dither, preset.id)
    return done.bw, done.red


def sent(bw: bytes, red: bytes) -> str:
    from shelfkit import hubhost
    return sha(b"|".join(hubhost.image_messages(bw, red)))


# ── parts ────────────────────────────────────────────────────────────────────
def part_apps(out: dict) -> None:
    from bench_drawing import _app_sample_setup
    from shelfkit import displays
    from shelfkit.inkservices.loader import load_apps
    from shelfkit.inkservices.screen import draw_screen, screen_orientation
    from shelfkit.inkservices.sdk import TagContext

    def no_net(*_a, **_k):
        raise OSError("no network in this test")

    for app_id, item in load_apps().items():
        if item.app is None or app_id == "system_status":
            continue
        config, data = _app_sample_setup(app_id)
        for (kind, cfg, state), panel, turn in itertools.product(
                (("full", config, data), ("empty", {}, {}), ("fresh", config, {})), PANELS,
                (None, "portrait", "landscape", "landscape-flipped")):
            random.seed(7)
            preset = displays.preset(panel)
            tag = TagContext(hex_id="0101", alias="Kitchen", notes="note", config=item.app.read_config(dict(cfg)),
                             data=json.loads(json.dumps(state)), shared={}, db=None, battery=2.9, display=preset,
                             now=NOW, fetch=no_net)
            key = f"{app_id}/{kind}/{panel}/{turn}"
            try:
                img, res = draw_screen(item.app, tag, turn)
            except Exception as exc:  # noqa: BLE001 - the failure must be the same too
                out[key] = f"{type(exc).__name__}: {exc}"
                continue
            out[key] = [pixels(img), sha(res.diagnostics) if res else "", res.boxes if res else ""]
            out[key + "/orientation"] = screen_orientation(item.app, None, preset)
            if panel in SENDABLE:
                bw, red = planes_of(img, preset)
                out[key + "/sent"] = [sha(bw), sha(red), sent(bw, red)]


GAUGE = {"type": ("half", "arc", "ring", "x"), "style": ("solid", "round", "segments", "ticks", "dots", "needle", "x")}
BAR = {"style": ("solid", "round", "segments", "steps", "battery", "knob", "ticks", "x"), "dir": ("up", "right")}
CHART = {"type": ("line", "bar", "area", "dots", "x"), "style": ("smooth", "steps", "round", "ball", "lollipop", "x"),
         "axis": ("full", "line", "none"), "points": ("all", "last", "value")}
COLOURS = ("black", "red", "white", "yellow", "yellow/red", "none", "purple")
FILLS = COLOURS + ("checker", "dots", "hatch", "hatch red", "dots yellow", "checker white")


def _render(out: dict, key: str, xml: str, panel: str, data: dict, assets=None, planes=False, **kw) -> None:
    from shelfkit import displays, inklayout
    try:
        res = inklayout.render(xml, data, tag={"id": "0101"}, display=panel, now=NOW, assets=assets, **kw)
    except Exception as exc:  # noqa: BLE001
        out[key] = f"{type(exc).__name__}: {exc}"
        return
    out[key] = [pixels(res.image), sha(res.diagnostics), sha(res.layout), sha(res.boxes)]
    if planes and panel in SENDABLE:
        bw, red = planes_of(res.image, displays.preset(panel))
        out[key + "/sent"] = [sha(bw), sha(red), sent(bw, red)]


def part_widgets(out: dict) -> None:
    """Every widget type and style, at sizes and values where rounding matters."""
    values = {"v": [3, 7.5, 2, None, 9, 14, 11, 6, -2, 4], "l": ["a", "b", "", "d", "e", "", "g", "h", "i", "j"]}
    rnd = random.Random(5)
    n = 0

    def some(**options) -> str:
        return " ".join(f'{k}="{rnd.choice(v)}"' for k, v in options.items() if rnd.random() < 0.45)

    for panel in PANELS[:3]:
        for kind, style in itertools.product(GAUGE["type"], GAUGE["style"]):
            for value in ("", "0", "3", "50", "100", "140"):
                n += 1
                more = some(color=COLOURS, track=FILLS, ink=COLOURS, segments=("3", "12", "40"), width=("3", "9", "30"),
                            axis=("full",), label=("42%", "a long label"), caption=("CO2",), icon=("sun", "x"),
                            **{"red-from": ("70",), "red-below": ("20",)})
                _render(out, f"gauge/{panel}/{kind}/{style}/{value}/{n}",
                        f'<screen padding="3"><gauge type="{kind}" style="{style}" value="{value}" '
                        f'w="{rnd.choice(("37", "fill", "101", "64"))}" h="{rnd.choice(("auto", "61", "fill"))}" {more}/></screen>',
                        panel, {})
        for style, direction in itertools.product(BAR["style"], BAR["dir"]):
            for value in ("", "0", "4", "37.5", "100"):
                n += 1
                more = some(color=COLOURS, track=FILLS, ink=COLOURS, segments=("1", "7", "33"), label=("37%",),
                            **{"red-from": ("70",), "red-below": ("40",)})
                _render(out, f"bar/{panel}/{style}/{direction}/{value}/{n}",
                        f'<screen padding="5"><bar style="{style}" dir="{direction}" value="{value}" '
                        f'w="{rnd.choice(("19", "fill", "83"))}" h="{rnd.choice(("auto", "7", "23", "90"))}" {more}/></screen>',
                        panel, {})
        for kind, style, axis, points in itertools.product(*CHART.values()):
            n += 1
            more = some(color=COLOURS, ink=COLOURS, track=FILLS, fill=FILLS, grid=("3",), goal=("6",), mark=("max", "last"),
                        width=("1", "3", "6"), min=("0", "-5"), max=("20",), labels=("data.l",), size=("10", "14"),
                        **{"red-from": ("9",), "red-below": ("3",)})
            _render(out, f"chart/{panel}/{kind}/{style}/{axis}/{points}/{n}",
                    f'<screen padding="4"><chart type="{kind}" style="{style}" axis="{axis}" points="{points}" '
                    f'values="data.v" h="{rnd.choice(("auto", "41", "fill"))}" {more}/></screen>', panel, values)


SPRITE = "..##..\n.#rr#.\n#rwwr#\n#ryyr#\n.#rr#.\n..##.."


def _photo(size=(61, 47), seed=3):
    from PIL import Image
    rnd = random.Random(seed)
    img = Image.new("RGBA", size)
    img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256), rnd.choice((0, 90, 127, 128, 200, 255)))
                 for _ in range(size[0] * size[1])])
    return img


def _ramp():
    """Colours close to where one of the panel's colours is nearer than another."""
    from PIL import Image
    img = Image.new("RGB", (128, 128))
    img.putdata([(120 + x // 8, (y * 2) % 256, 120 + (x % 8) + (y // 64) * 5) for y in range(128) for x in range(128)])
    return img


def _file(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _pictures() -> dict:
    return {"a.sprite": SPRITE, "p.png": _file(_photo()), "ramp.png": _file(_ramp()),
            "grey.png": _file(_ramp().convert("L")), "bad.png": b"nope", "bad.sprite": "#?#"}


def part_sprites(out: dict) -> None:
    from shelfkit import displays
    from shelfkit.inklayout import icons, sprites
    out["icons"] = sha({k: list(v) for k, v in icons.ICONS.items()})
    out["icon names"] = sha([icons.names(), icons.small_names(), icons.big_names()])
    assets = sprites.Assets(files=_pictures())
    for panel, name in itertools.product(PANELS, [*_pictures(), "none.png", "../x.png", ""]):
        palette = dict(displays.preset(panel).colors)
        jobs = {"load": lambda: sprites.load(assets, name, palette)}
        for size, fit, dither in itertools.product(((40, 40), (13, 90)), ("contain", "cover"), (False, True)):
            jobs[f"{size}/{fit}/{dither}"] = lambda s=size, f=fit, d=dither: sprites.fitted(assets, name, palette, s, f, d)
        for what, job in jobs.items():
            try:
                out[f"{panel}/{name}/{what}"] = pixels(job())
            except Exception as exc:  # noqa: BLE001
                out[f"{panel}/{name}/{what}"] = f"{type(exc).__name__}: " + re.sub("0x[0-9A-F]+", "", str(exc))
    for panel, name in itertools.product(PANELS[:3], icons.names()):
        _render(out, f"icon/{panel}/{name}", f'<screen><icon name="{name}"/><icon name="{name}" size="48" color="red"/>'
                f'<row h="9"><icon name="{name}" size="24"/></row></screen>', panel, {})


def part_templates(out: dict) -> None:
    from bench_drawing import _template_fixtures
    from shelfkit.inklayout import skill, sprites
    for fx, panel, turn in itertools.product(_template_fixtures(), PANELS, ("portrait", "landscape")):
        _render(out, f"{fx['name']}/{panel}/{turn}", fx["layout"], panel, fx["data"],
                sprites.Assets(files=fx["files"]), planes=True, orientation=turn)
    out["skill"] = sha([str(getattr(skill, name)()) for name in ("text", "build", "generate") if hasattr(skill, name)])
    for path in sorted((Path(sys.path[0]) / "inkapps").glob("*/layout*.xml")):
        for panel in PANELS:
            _render(out, f"{path.parent.name}/{path.name}/{panel}", path.read_text(encoding="utf-8"), panel, {})


def _random_layout(rnd: random.Random) -> str:
    size = lambda: rnd.choice(("", "auto", "fill", "fill:2", "50%", "33.5%", "7", "24", "60", "180", "x", "²", "٣"))   # noqa: E731
    words = ("Hello", "a much longer piece of text that wraps", "Wg {{ data.n }}", "{{ data.gone }}", "€ 12,50", "ijl | {{ loop.index }}",
             "Donaudampfschifffahrtsgesellschaft", "", "{{ data.t | upper }}", "}} {{", "{{ 1 / 0 }}")

    def attrs(**options) -> str:
        common = {"w": size, "h": size, "bg": lambda: rnd.choice(FILLS), "border": lambda: rnd.choice(("1 black", "3 red", "2", "0", "x")),
                  "radius": lambda: rnd.choice(("3", "9", "200")), "padding": lambda: rnd.choice(("2", "3 7", "1 2 3 4", "1 2 3", "x")),
                  "if": lambda: rnd.choice(("data.n", "data.n > 3", "data.gone", "not data.n", "(("))}
        found = [(k, v()) for k, v in common.items() if rnd.random() < (0.05 if k == "if" else 0.22)]
        found += [(k, rnd.choice(v)) for k, v in options.items() if rnd.random() < 0.5]
        return "".join(f' {k}="{v}"' for k, v in found if v != "").replace("> ", "&gt; ")

    def element(depth: int) -> str:
        kind = rnd.choice(("text", "text", "text", "icon", "line", "spacer", "image", "qr", "gauge", "bar", "chart")
                          + (("col", "row", "grid", "stack", "col", "row", "repeat") * 2 if depth < 4 else ()))
        if kind == "text":
            return (f"<text{attrs(size=('9', '11', '14', '17', '28', '96'), font=('mono', 'sans', 'x'), bold=('true',), color=COLOURS, align=('left', 'center', 'right'), fit=('shrink', 'wrap', 'ellipsis', 'x'), lines=('1', '2', '5'))}>"
                    f"{rnd.choice(words)}</text>")
        if kind == "icon":
            return f"<icon{attrs(name=('sun', 'star', 'heart', 'x'), size=('12', '24', '31', '48'), color=COLOURS)}/>"
        if kind == "line":
            return f"<line{attrs(color=COLOURS, width=('1', '2', '5'), dash=('1', '3', '8'))}/>"
        if kind == "spacer":
            return f'<spacer w="{size() or 3}" h="{size() or 3}"/>'
        if kind == "image":
            return f"<image{attrs(src=('a.sprite', 'p.png', 'ramp.png', 'x.png'), scale=('1', '2', '4'), fit=('contain', 'cover', 'x'), dither=('true',), color=COLOURS)}/>"
        if kind == "qr":
            return f"<qr{attrs(value=('https://example.com/t/0101', 'x' * 60, ''), color=COLOURS)}/>"
        if kind == "gauge":
            return f"<gauge{attrs(value=('0', '42', '99'), label=('42%',), axis=('full',), track=FILLS, color=COLOURS, **GAUGE)}/>"
        if kind == "bar":
            return f"<bar{attrs(value=('0', '42', '99'), label=('42%',), track=FILLS, color=COLOURS, **BAR)}/>"
        if kind == "chart":
            return f"<chart{attrs(values=('data.v', '1, 2, 3', 'data.gone', '5'), fill=FILLS, color=COLOURS, width=('1', '3'), **CHART)}/>"
        inside = "".join(element(depth + 1) for _ in range(rnd.randrange(1, 5)))
        if kind == "repeat":
            return f'<repeat each="{rnd.choice(("data.v", "3", "data.gone"))}" as="v">{inside}</repeat>'
        return (f"<{kind}{attrs(gap=('0', '3', '11'), cols=('1', '3'), align=('start', 'center', 'end', 'stretch', 'top left', 'x'), justify=('start', 'center', 'end', 'between', 'x'))}>"
                f"{inside}</{kind}>")

    top = attrs(gap=("2", "6"), align=("center", "end"), justify=("between", "end"), orientation=("landscape",))
    return f"<screen{top}>{''.join(element(0) for _ in range(rnd.randrange(1, 6)))}</screen>"


def part_fuzz(out: dict, number: int) -> None:
    from shelfkit.inklayout import sprites
    assets = sprites.Assets(files=_pictures())
    rnd = random.Random(int(os.environ.get("FUZZ_SEED", 100)) + number)
    data = {"n": 5, "t": "tomato", "v": [1, 4, 2, 8]}
    for i in range(FUZZ_EACH):
        xml = _random_layout(rnd)
        _render(out, f"{i}: {xml}", xml, PANELS[i % 4], data, assets, planes=i % 12 < 3)
    for name, xml in {"doctype": "<!DOCTYPE x><screen/>", "comment": "<screen><!-- a --><text>b</text></screen>", "cut": "<screen><text>",
                      "root": "<col/>", "empty": "", "unknown": "<screen><b/></screen>"}.items():
        _render(out, name, xml, PANELS[0], data)


def part_preview(out: dict) -> None:
    from bench_drawing import _make_sample_photo
    from PIL import Image
    from shelfkit import hubhost, png2epd, preview
    with tempfile.TemporaryDirectory() as td:
        photo = Path(td) / "photo.png"
        _make_sample_photo(photo)
        with Image.open(photo) as opened:
            base = opened.convert("RGBA")
        files = {}
        for name, img in {"rgba": base, "rgb": base.convert("RGB"), "grey": base.convert("L"), "p": base.convert("RGB").quantize(40),
                          "one": base.convert("1"), "la": base.convert("LA"), "tall": base.rotate(90, expand=True), "noise": _photo((200, 170)),
                          "europa": base.convert("RGB").resize((152, 296)), "ganymede": base.convert("RGB").resize((800, 480)),
                          "tiny": base.resize((3, 5)), "wide": base.resize((900, 40))}.items():
            files[name] = Path(td) / f"{name}.png"
            img.save(files[name])
        for (name, path), panel in itertools.product(files.items(), SENDABLE):
            for dither, fit in itertools.product(("threshold", "floyd-steinberg", "bayer4"), ("cover", "contain", "stretch")):
                if panel.startswith("vusion-7") and fit != "cover" and name not in ("rgba", "tall", "noise"):
                    continue
                r = preview.render(path, fit, dither, panel)
                out[f"{name}/{panel}/{dither}/{fit}"] = [
                    sha(r.bw), sha(r.red), r.angle, r.source, r.fitted, r.midtone, r.display,
                    pixels(Image.open(io.BytesIO(r.original_png))), pixels(Image.open(io.BytesIO(r.device_png))),
                    sent(r.bw, r.red) if fit == "cover" else ""]
        for name in ("rgba", "p", "la", "noise", "europa"):
            with Image.open(files[name]) as img:
                img = img.resize((152, 296))
                for dither in (False, True):
                    try:
                        out[f"to_planes/{name}/{dither}"] = [sha(bytes(p)) for p in png2epd.to_planes(img, dither)]
                    except Exception as exc:  # noqa: BLE001
                        out[f"to_planes/{name}/{dither}"] = f"{type(exc).__name__}: {exc}"
                for dither in (False, "floyd-steinberg", "bayer4"):
                    out[f"bwry/{name}/{dither}"] = sha(bytes(png2epd.to_bwry_frame(img.resize((800, 480)), dither)))
        with Image.open(files["europa"]) as img:
            out["load_planes"] = [sha(bytes(p)) for p in png2epd.load_planes(files["europa"], 0)]
            out["plain messages"] = sha(b"|".join(hubhost.image_messages(*png2epd.to_planes(img, True), compress=False)))


def part_labels(out: dict) -> None:
    from shelfkit import displays, hub_display, partial, service_image, stats_image
    rnd = random.Random(1)
    for panel, board, i in itertools.product((*PANELS, None), (0x11, 0x12, 0x13, 0x14, 0x21, None, 0x77), range(3)):
        img = service_image.draw(rnd.randrange(65536), alias=(None, "Kitchen", "A very long name for one small tag")[i],
                                 note=(None, "Bench", "Behind the cupboard, next to the second window on the left")[i], when=NOW,
                                 fw=(None, {"version": "1.3.0", "build": 95}, {"version": "10.12.14", "build": 1234})[i],
                                 battery=(None, {"volts": 2.95, "percent": 82}, {"volts": 2.1, "percent": 4})[i],
                                 poll_s=(None, 120, 86400)[i], rssi=(None, -52, -101)[i], display=panel, board_id=board)
        out[f"service/{panel}/{board}/{i}"] = pixels(img)
        if panel in SENDABLE:
            bw, red = planes_of(img, displays.preset(panel))
            out[f"service/{panel}/{board}/{i}/sent"] = sent(bw, red)
    rows = [("CPU", 12.0, "12%"), ("RAM", 95.0, "95%"), ("DISK", 40.0, "40%  12 GB free")]
    stats_image._uptime_s = lambda: 123456.0
    stats_image.platform.node = lambda: "a-host"
    out["stats"] = pixels(stats_image.render(rows, NOW))
    for size, rotate, stats in itertools.product(((296, 152), (212, 104)), (None, 90), (None, rows)):
        out[f"hub/{size}/{rotate}/{bool(stats)}"] = pixels(hub_display.render(
            [0xB0CD, 0x0101, 0xAC09], {0xB0CD: "Kitchen"}, when=NOW, stats=stats, uptime_s=3600.0, host="pi", rotate=rotate, size=size))
    for i in range(200):
        data = rnd.randbytes(rnd.randrange(0, 6000))
        out[f"crc/{i}"] = partial.crc(data)


def part_host(out: dict) -> None:
    """What the app host and the templates queue, and what they answer the page."""
    from bench_drawing import _app_sample_setup, _template_fixtures
    from PIL import Image
    from shelfkit import displays, preview, store
    from shelfkit.inkservices.host import AppHost
    from shelfkit.inkservices.loader import INKAPPS_DIR
    from shelfkit.templates.service import TemplateService
    import shutil

    def no_net(*_a, **_k):
        raise OSError("no network in this test")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        shutil.copytree(INKAPPS_DIR, root / "inkapps", ignore=shutil.ignore_patterns("data", "system_status", "__pycache__"))
        for i, panel in enumerate(SENDABLE):
            hx = f"010{i}"
            db = store.Store(root / f"{i}.db")
            queued = []

            def enqueue(kind, addr, label, **kw):
                with Image.open(kw["path"]) as img:
                    shown = pixels(img.convert("RGB"))
                done = preview.render(kw["path"], kw["fit"], kw["dither"], panel)
                queued.append([kind, addr, label, kw["fit"], kw["dither"], shown, sha(done.bw), sha(done.red), sent(done.bw, done.red)])
                return {"ok": True}

            info = lambda _hx: {"alias": "Kitchen", "notes": "", "battery": 2.9, "display": panel}      # noqa: E731, B023
            host = AppHost(db, enqueue, info, root=root / "inkapps", image_dir=root / f"img{i}", fetch=no_net, clock=lambda: NOW)
            listed = host.apps()
            for row in listed:
                for key in [k for k in row if k in ("installed", "installed_at", "path", "folder")]:
                    row.pop(key)
            out[f"{panel}/apps"] = json.loads(json.dumps(listed, default=str).replace(json.dumps(str(root))[1:-1], "ROOT"))
            for app_id in sorted(host.loaded):
                config, data = _app_sample_setup(app_id)
                for turn in ("portrait", "landscape-flipped"):
                    random.seed(3)
                    try:
                        host.set_orientation(app_id, turn)
                    except Exception as exc:  # noqa: BLE001
                        out[f"{panel}/{app_id}/{turn}/orientation"] = f"{type(exc).__name__}: {exc}"
                    host.store.bind_app(hx, app_id)
                    st = host.store_of(app_id)
                    st.set_config(hx, config)
                    st.set_state(hx, data)
                    out[f"{panel}/{app_id}/{turn}"] = [host.refresh(hx), host.refresh(hx), host.refresh(hx, force=True)]
                    out[f"{panel}/{app_id}/{turn}/png"] = pixels(Image.open(io.BytesIO(host.preview_png(app_id, hx))))
                    out[f"{panel}/{app_id}/{turn}/sizes"] = sha([{k: v for k, v in s.items() if k != "png"} for s in host.sizes(app_id, hx)])
            out[f"{panel}/queued"] = queued[:]
            queued.clear()
            templates = TemplateService(db, enqueue, info, lambda _hx: None, image_dir=root / f"tpl{i}", apps=lambda: {}, clock=lambda: NOW)
            for fx in _template_fixtures():
                if fx["files"]:
                    continue
                saved = templates.save({"name": fx["name"], "display": panel, "layout": fx["layout"], "variables": []})
                out[f"{panel}/{fx['name']}"] = templates.apply([hx], saved["id"], {})
            out[f"{panel}/template queue"] = queued[:]
            out[f"{panel}/template displays"] = displays.app_sizes()
            host.close()
            db.close()


PARTS = {"apps": part_apps, "widgets": part_widgets, "sprites": part_sprites, "templates": part_templates,
         "preview": part_preview, "labels": part_labels, "host": part_host,
         **{f"fuzz{n}": (lambda out, n=n: part_fuzz(out, n)) for n in range(FUZZ)}}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--against", type=Path, help="the ShelfKit-Server folder of the version to compare with")
    ap.add_argument("--reference", type=Path, help="keep the results of --against in this file, and use them when it exists")
    ap.add_argument("--parts", nargs="*", default=list(PARTS), choices=list(PARTS))
    ap.add_argument("--jobs", type=int, default=4, help="processes at once")
    ap.add_argument("--draw", type=Path, help=argparse.SUPPRESS)        # what a process of its own is started with
    args = ap.parse_args()

    if args.draw:
        import bench_drawing                                           # noqa: F401 - puts this server on sys.path
        sys.path.insert(0, str(args.draw))
        import shelfkit
        if Path(shelfkit.__file__).resolve().parents[1] != args.draw.resolve():
            raise SystemExit(f"drew with {shelfkit.__file__} instead of {args.draw}")
        out: dict = {}
        PARTS[args.parts[0]](out)
        sys.stdout.buffer.write(json.dumps(out).encode())
        return 0
    if not args.against:
        ap.error("--against is needed")

    def run(job) -> dict:
        part, server = job
        done = subprocess.run([sys.executable, __file__, "--draw", str(server.resolve()), "--parts", part],
                              capture_output=True, env={**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        if done.returncode:
            raise SystemExit(f"{part} with {server} failed:\n{done.stderr.decode('utf-8', 'replace')[-3000:]}")
        return json.loads(done.stdout)

    kept = json.loads(args.reference.read_text("utf-8")) if args.reference and args.reference.exists() else {}
    jobs = [(part, HERE) for part in args.parts] + [(part, args.against) for part in args.parts if part not in kept]
    with ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(run, jobs))
    kept.update({part: found for (part, server), found in zip(jobs, results) if server is args.against})
    if args.reference:
        args.reference.write_text(json.dumps(kept), encoding="utf-8")
    bad = 0
    for part, got in zip(args.parts, results):
        want = kept[part]
        wrong = [k for k in want.keys() | got.keys() if want.get(k, "-") != got.get(k, "-")]
        bad += len(wrong)
        print(f"{part:10} {len(want):5} results, {len(wrong)} differ")
        for key in sorted(wrong, key=len)[:4]:
            print(f"   {key[:900]}\n      before {str(want.get(key, '-'))[:300]}\n      now    {str(got.get(key, '-'))[:300]}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

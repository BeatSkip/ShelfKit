#!/usr/bin/env python3
"""Tests for InkLayout, the screen description language (Documentation/InkLayout.md).

    python ShelfKit-Server/tests/inklayout_test.py

Same style as smoke.py: no pytest, exit code 0 = everything passed.
"""

from __future__ import annotations

import hashlib
import io
import sys
import tempfile
from datetime import datetime
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from PIL import Image  # noqa: E402
from shelfkit.inklayout import render  # noqa: E402

FAILED: list[str] = []
PALETTE = {(0, 0, 0), (255, 255, 255), (255, 0, 0)}


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  PASS {name}")
        return
    FAILED.append(name)
    print(f"  FAIL {name}" + (f"  <<< {detail}" if detail is not None else ""))


def colours(img) -> set:
    return {c for _, c in img.getcolors(1 << 20)}


def msgs(result, level=None) -> str:
    return " | ".join(d["msg"] for d in result.diagnostics
                      if level is None or d["level"] == level)


def box(result, path):
    return next((b for b in result.layout if b["path"] == path), None)


def test_basics() -> None:
    print("basics")
    r = render('<screen><text size="16" bold="true">Hello</text></screen>')
    check("renders ok", r.ok, msgs(r))
    check("panel size", r.image.size == (152, 296))
    check("only panel colours", colours(r.image) <= PALETTE, colours(r.image))
    check("text was drawn", (0, 0, 0) in colours(r.image))
    check("boxes text describes it", "text" in r.boxes and "Hello" in r.boxes, r.boxes)

    r = render('<screen orientation="landscape"><text>Wide</text></screen>')
    check("landscape swaps the size", r.image.size == (296, 152))

    r = render('<screen bg="red"><text color="white">On red</text></screen>')
    check("named colours", colours(r.image) == {(255, 0, 0), (255, 255, 255)}, colours(r.image))


def test_errors() -> None:
    print("errors are explained, never crash")
    r = render("<screen><txt>typo</txt></screen>")
    check("unknown element is an error", not r.ok and "txt" in msgs(r, "error")
          and "text" in msgs(r, "error"), msgs(r))
    r = render('<screen><text colour="red">x</text></screen>')
    check("unknown attribute is a warning", r.ok and "colour" in msgs(r, "warn"), msgs(r))
    r = render('<screen><text color="orange">x</text></screen>')
    check("colour the panel lacks", not r.ok and "orange" in msgs(r, "error")
          and "red" in msgs(r, "error"), msgs(r))
    r = render("<screen><text>unclosed</screen>")
    check("broken XML is an error, not an exception", not r.ok and r.image is not None, msgs(r))
    r = render('<!DOCTYPE x [<!ENTITY a "b">]><screen><text>&a;</text></screen>')
    check("DOCTYPE / entities refused", not r.ok and "DOCTYPE" in msgs(r, "error"), msgs(r))
    r = render("<col><text>x</text></col>")
    check("root must be <screen>", not r.ok and "screen" in msgs(r, "error"), msgs(r))
    r = render('<screen><text size="15">x</text></screen>')
    check("size snaps to an allowed one, with a note",
          r.ok and "15" in msgs(r, "info") and "14" in msgs(r, "info"), msgs(r))


def test_text_fit() -> None:
    print("text never leaves its box")
    long = "Wednesday the twelfth of November"
    r = render(f'<screen padding="4"><text size="16" bold="true">{long}</text></screen>')
    check("cut text is reported with numbers",
          "cut" in msgs(r, "warn") and "px" in msgs(r, "warn"), msgs(r))
    check("cut text ends in an ellipsis", "…" in r.boxes, r.boxes)
    right = r.image.crop((152 - 4, 0, 152, 296))
    check("nothing drawn in the right padding", colours(right) == {(255, 255, 255)})

    r = render(f'<screen padding="4"><text size="24" fit="shrink">{long[:20]}</text></screen>')
    check("shrink picks a smaller size", "shrink" in msgs(r, "info") or r.ok, msgs(r))
    b = box(r, "screen/text[1]")
    check("shrunk text fits without a cut", b and "…" not in b["text"] and b["size"] < 24, b)

    r = render('<screen padding="0"><stack w="18" h="15" border="2 red">'
               '<text size="10" align="center">12</text></stack></screen>')
    b = box(r, "screen/stack[1]/text[1]")
    check("a single line fits by its ink in a tight cell", r.ok and b and b["text"] == "12"
          and not msgs(r, "warn"), (b, msgs(r)))

    r = render(f'<screen padding="4"><text size="14" lines="2">{long} {long}</text></screen>')
    b = box(r, "screen/text[1]")
    check("lines=2 wraps onto two lines", b and b["lines"] == 2, b)


def test_layout() -> None:
    print("layout engine")
    r = render('<screen padding="0" gap="0">'
               '<col h="fill"/><col h="fill:2"/><col h="100"/></screen>')
    a, b, c = (box(r, f"screen/col[{i}]") for i in (1, 2, 3))
    check("fill shares the rest by weight", a and b and c and c["h"] == 100
          and a["h"] + b["h"] == 196 and abs(b["h"] - 2 * a["h"]) <= 1, (a, b, c))
    check("whole pixels everywhere", all(isinstance(x[k], int) for x in r.layout
                                         for k in ("x", "y", "w", "h")))

    r = render('<screen padding="4"><row justify="between">'
               '<text>Left</text><text>Right</text></row></screen>')
    left, rt = box(r, "screen/row[1]/text[1]"), box(r, "screen/row[1]/text[2]")
    check("justify=between pushes to the edges", left and rt and left["x"] == 4
          and rt["x"] + rt["w"] == 148, (left, rt))

    r = render('<screen padding="2"><grid cols="7" gap="2">'
               + "<col h='10' bg='black'/>" * 14 + "</grid></screen>")
    cells = [b for b in r.layout if b["path"].startswith("screen/grid[1]/col")]
    check("grid makes equal cells", len(cells) == 14 and len({c["w"] for c in cells}) == 1
          and cells[7]["y"] > cells[0]["y"], [(c["x"], c["y"], c["w"]) for c in cells[:8]])

    r = render('<screen padding="0"><col h="40"><col h="30"/><col h="30"/></col></screen>')
    check("overflow is reported", "need" in msgs(r, "warn"), msgs(r))

    r = render('<screen><row><icon name="pill" size="24"/><text>Taken</text></row></screen>')
    check("icon renders", r.ok and box(r, "screen/row[1]/icon[1]")["w"] == 24, msgs(r))
    r = render('<screen><icon name="unicorn"/></screen>')
    check("unknown icon is reported with the list", "unicorn" in msgs(r) and "pill" in msgs(r),
          msgs(r))
    r = render('<screen><bar value="3" max="4" h="10" border="1 black"/></screen>')
    check("bar renders", r.ok and (0, 0, 0) in colours(r.image), msgs(r))


def test_patterns() -> None:
    print("patterns instead of grey")
    r = render('<screen padding="0"><col h="20" bg="checker"/></screen>')
    px = [r.image.getpixel((x, 5)) for x in range(4)]
    check("checker alternates pixels", px[0] != px[1] and px[0] == px[2], px)
    check("patterns stay in the palette", colours(r.image) <= PALETTE)
    r = render('<screen padding="0"><col h="20" bg="hatch red"/></screen>')
    check("coloured pattern", (255, 0, 0) in colours(r.image))


def test_data() -> None:
    print("data binding")
    data = {"name": "Kitchen", "n": 3,
            "days": [{"d": 1, "taken": True}, {"d": 2, "taken": False}, {"d": 3, "taken": True}],
            "note": ""}
    src = """<screen>
      <text>{{ data.name | upper }}: {{ data.n }}</text>
      <grid cols="7"><repeat each="data.days" as="day">
        <col h="10" bg="{{ day.taken ? 'black' : 'white' }}" border="1 black"/>
      </repeat></grid>
      <text if="data.note">{{ data.note }}</text>
      <text>{{ data.nope | default:"-" }}</text>
      <text>{{ data.missing }}</text>
    </screen>"""
    r = render(src, data=data)
    check("interpolation and filters", "KITCHEN: 3" in r.boxes, r.boxes)
    cells = [b for b in r.layout if b["path"].startswith("screen/grid[1]/col")]
    check("repeat makes one element per item", len(cells) == 3, len(cells))
    check("if= false drops the element", not any("text[2]" in b["path"] and b.get("text") == ""
                                                for b in r.layout) and r.boxes.count("text") == 3,
          r.boxes)
    check("default filter", "'-'" in r.boxes, r.boxes)
    check("missing path is reported", "data.missing" in msgs(r, "warn"), msgs(r))

    r = render('<screen><text>{{ tag.alias }} {{ now | time:"%H" }}</text></screen>',
               tag={"hex_id": "0101", "alias": "Shelf"})
    check("tag and now in context", "Shelf" in r.boxes, r.boxes)
    r = render('<screen><text>{{ data.n ~ 1 }}</text></screen>', data={"n": 1})
    check("bad expression is reported", not r.ok and "data.n ~ 1" in msgs(r, "error"), msgs(r))


def test_gauges() -> None:
    print("gauges, and red past a limit")
    red, black = (255, 0, 0), (0, 0, 0)

    def ink(attrs: str, data=None, tag_="gauge") -> tuple[int, int, object]:
        r = render(f'<screen padding="4"><{tag_} {attrs}/></screen>', data=data or {})
        px = list(r.image.getdata())
        return px.count(black), px.count(red), r

    empty, half, full = (ink(f'value="{v}" w="100"')[0] for v in (0, 50, 100))
    check("half circle: fuller is blacker", empty < half < full, (empty, half, full))
    check("half way is half", abs((half - empty) - (full - half)) < 0.15 * (full - empty), (empty, half, full))
    empty, half, full = (ink(f'type="ring" value="{v}" w="80"')[0] for v in (0, 50, 100))
    check("so does a ring", empty < half < full, (empty, half, full))
    check("past its ends it stays inside", ink('value="900" w="100"')[0] == ink('value="100" w="100"')[0]
          and ink('value="-5" w="100"')[0] == ink('value="0" w="100"')[0])
    check("another scale", ink('value="5" min="0" max="10" w="100"')[0] == ink('value="50" w="100"')[0])
    for tag_, size in (("gauge", 'w="100" style="solid"'), ("bar", 'h="12"')):
        reds = [ink(f'value="{v}" {limit} {size}', tag_=tag_)[1] > 0 for v, limit in
                ((79, 'red-from="80"'), (80, 'red-from="80"'), (20, 'red-below="20"'), (19, 'red-below="20"'))]
        check(f"{tag_}: red from, and below, a limit", reds == [False, True, False, True], reds)
    r = ink('value="{{ data.v }}" label="{{ data.v }}%" axis="full" w="120"', {"v": 72})[2]
    check("a value and label from data", r.ok and not [d for d in r.diagnostics if d["level"] == "warn"], msgs(r))
    check("a forgotten {{ }} is explained", "{{ data.v }}" in msgs(ink('value="data.v"', {"v": 1})[2], "error"))
    r = ink('value="{{ data.v }}" w="100"', {"v": ""})[2]
    check("no value yet is an empty gauge, not a broken screen", r.ok, msgs(r))
    r = ink('type="round" value="1"')[2]
    check("an unknown type is reported", bool(r.diagnostics), msgs(r))
    check("only the panel's colours", colours(ink('value="60" red-from="50" label="60" w="100"')[2].image) <= PALETTE)
    r = render('<screen><chart values="data.h" h="40"/></screen>', data={"h": [None, None, 3, 5]})
    check("a chart with nothing yet at its start", r.ok, msgs(r))


def test_styles() -> None:
    print("the looks of gauges, bars and charts")
    from shelfkit.inklayout import widgets
    red, black = (255, 0, 0), (0, 0, 0)

    def ink(body: str, colour=black, **data) -> int:
        r = render(f'<screen padding="4">{body}</screen>', data=data)
        bad = [d for d in r.diagnostics if d["level"] != "info"]
        check(f"clean: {body[:70]}", not bad and colours(r.image) <= PALETTE, bad) if bad else None
        return list(r.image.getdata()).count(colour)

    for kind in widgets.GAUGE_TYPES:
        for style in widgets.GAUGE_STYLES:
            body = f'<gauge type="{kind}" style="{style}" value="%d" w="100"/>'
            full = [ink(body % v) for v in (0, 50, 100)]
            pictures = {render(f"<screen>{body % v}</screen>").image.tobytes() for v in (10, 50, 90)}
            check(f"{style} {kind} gauge shows its value", len(pictures) == 3
                  and (style == "needle" or full[0] < full[1] < full[2]), full)
    for style in widgets.BAR_STYLES:
        for way in ("right", "up"):
            size = 'w="20" h="90"' if way == "up" else 'w="fill"'
            got = [ink(f'<bar style="{style}" dir="{way}" value="{v}" {size}/>') for v in (0.1, 0.5, 1)]
            check(f"{style} bar, {way}", got[0] < got[1] < got[2] if style != "knob" else len(set(got)) == 3, got)
    check("a bar from another minimum", ink('<bar min="10" max="20" value="15"/>') == ink('<bar value="0.5"/>'))
    zone = ink('<gauge value="20" red-from="80" w="100"/>', red)
    check("the scale shows where red starts", 0 < zone < ink('<gauge value="90" red-from="80" w="100"/>', red), zone)
    for body, says in (('<gauge style="fancy" value="1"/>', "needle"), ('<bar style="fancy" value="1"/>', "battery"),
                       ('<bar dir="left" value="1"/>', "right"), ('<chart type="bar" style="smooth" values="1,2"/>', "lollipop"),
                       ('<chart points="some" values="1,2"/>', "last")):
        check(f"unknown look: {body[:34]}", says in msgs(render(f"<screen>{body}</screen>"), "error"))
    dark = render('<screen bg="black" padding="8"><gauge ink="white" value="40" label="40" w="100"/></screen>').image
    check("on black in white", list(dark.getdata()).count((255, 255, 255)) > 200)
    line = "3,5,4,8,6"
    plain = ink(f'<chart values="{line}" h="60"/>')
    for more in ('style="smooth" width="2"', 'style="steps"', 'fill="dots"', 'points="all"', 'points="value"',
                 'grid="3"', 'goal="7"'):
        check(f"chart with {more}", ink(f'<chart values="{line}" h="60" {more}/>') != plain)
    check("only the values past the limit are red", ink('<chart type="bar" values="1,1,1,9" red-from="5"/>', red)
          and ink('<chart type="bar" values="1,1,1,9" red-from="5"/>') > 100)
    path = widgets.smooth([(0, 5), (10, 5), (20, 0), (30, 9)])
    check("a smooth line stays within its points", min(y for _, y in path) >= 0 and max(y for _, y in path) <= 9)
    for size in ((104, 212), (152, 296), (800, 480)):
        display = {104: "vusion-2.2-bwr", 152: "vusion-2.6-bwr", 800: "vusion-7.4-bwry"}[size[0]]
        r = render('<screen padding="4"><gauge type="arc" value="40" label="40" caption="now" icon="drop" axis="full" w="fill"/>'
                   '</screen>', display=display)
        check(f"a gauge on {display}", r.ok, msgs(r))


def test_expressions() -> None:
    print("sums and dates")
    now = datetime(2026, 12, 27, 15, 0)

    def says(expr: str, **data) -> str:
        r = render(f"<screen><text>[{{{{ {expr} }}}}]</text></screen>", data=data, now=now)
        return r.layout[1]["text"] if r.ok else msgs(r)

    for expr, wanted in (("1 + 2 * 3", "[7]"), ("(1 + 2) * 3", "[9]"), ("7 % 4 - 5", "[-2]"), ("-data.a", "[-6]"),
                         ("data.a / 4", "[1.5]"), ("data.a / 0", "[]"), ("data.a + data.none", "[]"),
                         ("data.a / 7 | fixed:2", "[0.86]"), ("'a' + 'b'", "[ab]"), ("data.t * 2 + 1", "[6]"),
                         ("data.d | relative", "[in 3 days]"), ("data.d | days", "[3]"), ("data.p | ago", "[12]"),
                         ("data.p | relative", "[12 days ago]"), ("now | relative", "[today]"),
                         ("5 > (data.d | days) ? 'soon' : 'later'", "[soon]"), ("'' | relative", "[]")):
        got = says(expr, a=6, t="2.5", d="2026-12-30", p="2026-12-15")
        check(f"{expr} = {wanted}", got == wanted, got)


def test_pictures() -> None:
    print("QR codes and scaled pictures")
    from shelfkit.inklayout import qr
    from shelfkit.inklayout.sprites import Assets
    # as read back by OpenCV when this was written; it also read every length from 1 to 271
    known = {"https://example.com": "ab", "a" * 200: "ab"}
    for text in known:
        code = qr.matrix(text)
        n = len(code)
        finder = [[max(abs(x - 3), abs(y - 3)) != 2 for x in range(7)] for y in range(7)]
        check(f"finder patterns ({n})", all([list(row[x:x + 7]) for row in code[y:y + 7]] == finder
                                            for x, y in ((0, 0), (n - 7, 0), (0, n - 7))))
    digest = hashlib.sha1(repr([qr.matrix(t) for t in known]).encode()).hexdigest()[:12]
    check("the codes are the ones a reader understood", digest == "59252bd03a95", digest)
    check("too long", qr.matrix("a" * 272) is None and "too long" in msgs(render(f'<screen><qr value="{"a" * 272}"/></screen>'), "error"))
    r = render('<screen padding="4"><qr value="https://example.com" w="70"/></screen>')
    check("a QR code draws", r.ok and not r.diagnostics and r.layout[1]["w"] == 70, msgs(r))
    check("too small for a phone is said", "too small" in msgs(render(
        '<screen><qr value="https://example.com" w="30" h="30"/></screen>'), "warn"))
    check("an empty one leaves its place", render('<screen><qr value="" w="40" h="40"/></screen>').ok)
    img = Image.new("RGB", (400, 200), "white")
    img.paste((128, 128, 128), (100, 0, 300, 200))
    out = io.BytesIO()
    img.save(out, "PNG")
    files = Assets(files={"p.png": out.getvalue()})
    r = render('<screen><image src="p.png" w="fill" fit="contain"/></screen>', assets=files)
    check("a picture as wide as its box, in proportion", r.ok and (r.layout[1]["w"], r.layout[1]["h"]) == (152, 76), r.layout[1:])
    dots = render('<screen><image src="p.png" w="100" h="100" fit="cover" dither="true"/></screen>', assets=files)
    black = list(dots.image.crop((0, 0, 100, 100)).getdata()).count((0, 0, 0))
    check("grey as dots, only the panel's colours", dots.ok and 2000 < black < 8000 and colours(dots.image) <= PALETTE, black)
    check("a missing picture says so", "no picture" in msgs(render('<screen><image src="q.png"/></screen>', assets=files), "error"))


def test_matches_panel() -> None:
    print("preview is exactly what the tag shows")
    from shelfkit import preview
    src = """<screen padding="4" gap="4">
      <row bg="black" padding="3"><text color="white" bold="true" size="16">KITCHEN</text></row>
      <text size="48" bold="true" color="red" align="center">12</text>
      <col h="20" bg="checker"/>
      <bar value="2" max="3" h="8" border="1 black"/>
      <row gap="4"><icon name="pill"/><text size="12" fit="shrink">Last taken 08:02</text></row>
    </screen>"""
    r = render(src)
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "s.png"
        r.image.save(path)
        rendered = preview.render(path, "stretch", "threshold")
        back = preview.planes_to_image(rendered.bw, rendered.red).convert("RGB")
    a, b = r.image.tobytes(), back.tobytes()
    diff = sum(1 for i in range(0, len(a), 3) if a[i:i + 3] != b[i:i + 3])
    check("the push pipeline changes no pixel", diff == 0, f"{diff} pixels differ")


def test_skill() -> None:
    print("skill file")
    from shelfkit.inklayout import ELEMENTS, icons, skill
    md = skill.skill_markdown()
    check("has skill front matter", md.startswith("---\nname: ") and "description:" in md[:400])
    check("names the display and its size", "152 x 296" in md and "black" in md and "red" in md)
    check("lists every element", all(f"<{e}>" in md for e in ELEMENTS),
          [e for e in ELEMENTS if f"<{e}>" not in md])
    check("lists every icon", all(n in md for n in icons.names()))
    check("lists the sharp sizes", "10, 11, 12" in md)
    check("says how much text fits", "characters" in md)
    check("warns against text on patterns", "pattern" in md and "text on" in md.lower())
    check("stays small enough for a cheap model's prompt", len(md) < 30000, len(md))
    for ex in skill.EXAMPLES:
        r = render(ex["layout"], ex["data"], tag=skill.SAMPLE_TAG)
        noisy = [d for d in r.diagnostics if d["level"] in ("error", "warn")]
        check(f"example '{ex['title']}' renders cleanly", r.ok and not noisy, noisy)
        check(f"example '{ex['title']}' is in the file with its boxes",
              ex["layout"].strip() in md and r.boxes.splitlines()[1] in md)
    landscape = skill.skill_markdown(orientation="landscape")
    check("landscape variant", "296 x 152" in landscape)


def main() -> int:
    for test in (test_basics, test_errors, test_text_fit, test_layout, test_patterns,
                 test_data, test_expressions, test_gauges, test_styles, test_pictures, test_matches_panel, test_skill):
        try:
            test()
        except Exception as exc:  # noqa: BLE001 - report and keep going
            import traceback
            traceback.print_exc()
            check(f"{test.__name__} ran", False, f"{type(exc).__name__}: {exc}")
    print("FAILED: " + ", ".join(FAILED) if FAILED else "ALL PASS")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())

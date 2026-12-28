"""App sprites for <image src="...">: small pictures from the app's own folder.

Two kinds of file, both reduced to the panel's own colours so what you see is what the
glass shows:

* ``name.png``: any PNG. Transparent pixels (alpha < 128) stay transparent; every other
  pixel becomes the nearest colour the display has (black, white, red).
* ``name.sprite``: pixel art as text, one character per pixel, so a model (or you) can
  write it like code::

      ; a bin, 8x8          <- lines starting with ';' are comments
      ..####..
      ########
      .#.##.#.
      .#.##.#.
      .######.

  ``#`` or ``k`` black, ``r`` red, ``w`` white, ``.`` or a space transparent. Rows may
  differ in length; short ones are padded with transparent.

A sprite is only ever scaled by a whole factor (``scale="2"``), so it stays sharp.
"""

from __future__ import annotations

import io
import re
import sys
from array import array
from pathlib import Path

from PIL import Image

from .. import displays

NAME = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,60}\.(png|sprite)$")
MAX_BYTES = 256_000
MAX_SIDE = 800                     # before scaling: the longest side of any panel
SPRITE_INK = {"#": "black", "k": "black", "r": "red", "w": "white", "y": "yellow"}
SPRITE_CLEAR = {".", " "}


class SpriteError(ValueError):
    """What is wrong with a sprite, in words for the layout's diagnostics."""


class Assets:
    """Where <image src> files come from: an app's folder, plus files not saved yet
    (a proposal or the editor's unsaved text), which win over the folder."""

    def __init__(self, folder: str | Path | None = None,
                 files: dict[str, str | bytes] | None = None) -> None:
        self.folder = Path(folder) if folder else None
        self.files = dict(files or {})

    def read(self, name: str) -> bytes | None:
        if name in self.files:
            value = self.files[name]
            return value.encode("utf-8") if isinstance(value, str) else value
        if self.folder is None:
            return None
        path = self.folder / name
        try:
            if path.is_file() and path.stat().st_size <= MAX_BYTES:
                return path.read_bytes()
        except OSError:
            return None
        return None

    def names(self) -> list[str]:
        out = {n for n in self.files if NAME.match(n)}
        if self.folder is not None and self.folder.is_dir():
            out |= {p.name for p in self.folder.iterdir() if p.is_file() and NAME.match(p.name)}
        return sorted(out)


def _nearest(rgb, palette: dict[str, tuple]) -> tuple:
    return min(palette.values(), key=lambda c: sum((a - b) ** 2 for a, b in zip(rgb, c)))


def parse_sprite(text: str, palette: dict[str, tuple]) -> Image.Image:
    """A .sprite file as an RGBA image in the display's colours."""
    rows = [r.rstrip("\r") for r in text.splitlines() if not r.lstrip().startswith(";")]
    while rows and not rows[0].strip():
        rows.pop(0)
    while rows and not rows[-1].strip():
        rows.pop()
    if not rows:
        raise SpriteError("the sprite has no pixels")
    width = max(len(r) for r in rows)
    if width > MAX_SIDE or len(rows) > MAX_SIDE:
        raise SpriteError(f"the sprite is {width}x{len(rows)}; at most {MAX_SIDE} on a side")
    img = Image.new("RGBA", (width, len(rows)), (0, 0, 0, 0))
    px = img.load()
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch in SPRITE_CLEAR:
                continue
            colour = SPRITE_INK.get(ch.lower() if ch != "#" else ch)
            if colour is None:
                raise SpriteError(f"row {y + 1}, column {x + 1}: {ch!r} is not a pixel; "
                                  "use # (black), r (red), y (yellow), w (white) or . (nothing)")
            rgb = palette.get(displays.pick_colour(palette, colour)[0])
            if rgb is None:
                raise SpriteError(f"this display has no {colour}")
            px[x, y] = (*rgb, 255)
    return img


_ALPHA_128 = [0] * 128 + [255] * 128
_PAL_CACHE: dict[tuple[tuple[int, int, int], ...], Image.Image] = {}


def _palette_img(palette: dict[str, tuple]) -> Image.Image:
    cols = tuple(tuple(rgb) for rgb in palette.values())
    pal = _PAL_CACHE.get(cols)
    if pal is None:
        pal = Image.new("P", (1, 1))
        pal.putpalette([c for rgb in cols for c in rgb] + list(cols[0]) * (256 - len(cols)))
        _PAL_CACHE[cols] = pal
    return pal


def _open_png(data: bytes) -> Image.Image:
    try:
        with Image.open(io.BytesIO(data)) as opened:
            src = opened.convert("RGBA")
    except Exception as exc:  # noqa: BLE001 - any decoding problem is the file's
        raise SpriteError(f"not a PNG this server can read ({exc})") from None
    if src.width > MAX_SIDE or src.height > MAX_SIDE:
        raise SpriteError(f"the picture is {src.width}x{src.height}; at most {MAX_SIDE} on a "
                          "side (scale it up with scale=\"2\" instead)")
    return src


def parse_png(data: bytes, palette: dict[str, tuple]) -> Image.Image:
    """A PNG as an RGBA image in the display's colours (alpha is either 0 or 255)."""
    src = _open_png(data)
    # per colour instead of per pixel. Not quantize(): that rounds a colour before it looks for the nearest
    colours = array("I", src.tobytes())
    inks = {}
    for value in set(colours):
        r, g, b, a = value.to_bytes(4, sys.byteorder)
        ink = (*_nearest((r, g, b), palette), 255) if a >= 128 else (0, 0, 0, 0)
        inks[value] = int.from_bytes(bytes(ink), sys.byteorder)
    return Image.frombytes("RGBA", src.size, array("I", map(inks.__getitem__, colours)).tobytes())


def fitted(assets: Assets | None, name: str, palette: dict[str, tuple], size: tuple[int, int], fit: str,
           dither: bool = False) -> Image.Image:
    """The picture scaled smoothly to a box and only then reduced to the display's colours.
    contain: all of it, the rest see-through. cover: the box filled, what sticks out is cut."""
    data = _read(assets, name)
    pixels = _open_png(data) if name.endswith(".png") else _parse(name, data, palette)
    ratios = size[0] / pixels.width, size[1] / pixels.height
    k = max(ratios) if fit == "cover" else min(ratios)
    new = max(1, round(pixels.width * k)), max(1, round(pixels.height * k))
    pixels = pixels.convert("RGBa").resize(new, Image.LANCZOS).convert("RGBA")
    box = Image.new("RGBA", size, (0, 0, 0, 0))
    box.paste(pixels, ((size[0] - new[0]) // 2, (size[1] - new[1]) // 2))
    solid = box.getchannel("A").point(_ALPHA_128)
    flat = Image.new("RGB", size, (255, 255, 255))
    flat.paste(box, (0, 0), box)
    out = flat.quantize(palette=_palette_img(palette),
                        dither=Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE).convert("RGBA")
    out.putalpha(solid)
    return out


def _read(assets: Assets | None, name: str) -> bytes:
    """The file `name`. Raises SpriteError."""
    if not NAME.match(name or ""):
        raise SpriteError(f"src=\"{name}\": the name of a .png or .sprite picture "
                          "(letters, digits, - _ . and no folders)")
    if assets is None:
        raise SpriteError("there are no pictures here: an <image> shows one of an app's folder, or one added to a template")
    data = assets.read(name)
    if data is None:
        have = assets.names()
        raise SpriteError(f"there is no picture {name!r}"
                          + (f"; there is {', '.join(have)}" if have else
                             ": add it to the template, or next to the app's layout.xml"))
    return data


def _parse(name: str, data: bytes, palette: dict[str, tuple]) -> Image.Image:
    if name.endswith(".sprite"):
        return parse_sprite(data.decode("utf-8", errors="replace"), palette)
    return parse_png(data, palette)


def load(assets: Assets | None, name: str, palette: dict[str, tuple]) -> Image.Image:
    """The sprite `name` from `assets`, in the display's colours. Raises SpriteError."""
    return _parse(name, _read(assets, name), palette)

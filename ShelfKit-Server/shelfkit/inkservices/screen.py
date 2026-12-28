"""Turn an app plus a TagContext into the tag's screen image.

One place for both ways an app can draw, used by the host and the render CLI alike:

* `@app.render`            - Python on a Canvas,
* `InkApp(layout="x.xml")` - an InkLayout file filled with `@app.data` (or tag.data).

A layout with errors is not pushed: a half-understood screen on a shelf is worse
than the previous one. Its warnings are returned so the host can log them.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .canvas import Canvas
from .sdk import InkApp, TagContext, pick_layout

if TYPE_CHECKING:
    from PIL import Image


class AppError(Exception):
    """Something the caller should show: the app is missing, broken, or raised."""


class LayoutError(AppError):
    def __init__(self, result) -> None:
        errors = [d for d in result.diagnostics if d["level"] == "error"]
        super().__init__("layout: " + "; ".join(f"{d['at']}: {d['msg']}" for d in errors[:3]))
        self.result = result


def tag_view(tag: TagContext) -> dict:
    """What a layout may read as `tag`."""
    return {"hex_id": tag.hex_id, "id": tag.hex_id, "alias": tag.alias or tag.hex_id,
            "notes": tag.notes or "", "battery": tag.battery, "config": tag.config,
            "display": tag.display.id,
            "screen_number": tag.screen_number, "screen_count": tag.screen_count}


# Cache layout XML orientation per (path, mtime_ns, size) so /api/inkapps doesn't
# re-read every app's layout files from disk every 5 seconds.
_ORIENT_CACHE: dict[str, tuple[tuple[int, int], str]] = {}
_RE_LANDSCAPE = re.compile(r'<screen\b[^>]*\borientation\s*=\s*"landscape"')


def screen_orientation(app: InkApp, chosen: str | None = None, display=None,
                       layout_path=None) -> str:
    """How the app's screen sits: the owner's choice, else InkApp(orientation=), else what
    the layout's <screen orientation=> says, else portrait."""
    if chosen or app.orientation:
        return chosen or app.orientation
    path = layout_path if layout_path is not None else (app.layout_path(display) if app.render_fn is None else None)
    if path is None:
        return "portrait"
    try:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        key = str(path)
        hit = _ORIENT_CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        orient = "landscape" if _RE_LANDSCAPE.search(path.read_text(encoding="utf-8")) else "portrait"
        if len(_ORIENT_CACHE) > 256:
            _ORIENT_CACHE.clear()
        _ORIENT_CACHE[key] = (stamp, orient)
        return orient
    except OSError:
        return "portrait"


def draw_screen(app: InkApp, tag: TagContext,
                orientation: str | None = None,
                unsaved: dict[str, str] | None = None) -> tuple[Image.Image, object | None]:
    """(image, layout result or None), drawn upright. `orientation` (any of
    sdk.ORIENTATIONS) overrides the app's and the layout's; the caller turns a "-flipped"
    one over for the glass. `unsaved`: texts of layouts and sprites that are used instead of the
    files (the Develop screen). Raises AppError for anything the app got wrong; exceptions from
    the app's own code pass through for the caller to log."""
    chosen = orientation or app.orientation
    base = chosen.split("-")[0] if chosen else None
    if app.render_fn is not None:
        canvas = Canvas(tag.display, landscape=None if base is None else base == "landscape")
        app.render_fn(tag, canvas)
        return canvas.image, None

    if app.layout_path() is None:
        raise AppError(f"app {app.id!r} has neither @app.render nor layout=")
    unsaved = unsaved or {}
    folder = app.layout_path().parent
    name = pick_layout(app.layout, tag.display, lambda n: n in unsaved or (folder / n).is_file())
    text = unsaved.get(name)
    if text is None:
        if not (folder / name).is_file():
            raise AppError(f"layout file {app.layout!r} not found in {app.folder}")
        text = (folder / name).read_text(encoding="utf-8")
    data = app.data_fn(tag) if app.data_fn is not None else tag.data
    if not isinstance(data, dict):
        raise AppError(f"@app.data must return a dict, not {type(data).__name__}")
    from .. import inklayout
    from ..inklayout import sprites

    result = inklayout.render(text, data, tag=tag_view(tag),
                              display=tag.display.id, now=tag.now, shared=tag.shared,
                              orientation=base, assets=sprites.Assets(
                                  app.folder, {k: v for k, v in unsaved.items() if k.endswith(".sprite")}))
    if not result.ok:
        raise LayoutError(result)
    return result.image, result

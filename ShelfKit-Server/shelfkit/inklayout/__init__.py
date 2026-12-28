"""InkLayout: a screen description language that always renders sharply on e-ink.

    from shelfkit.inklayout import render
    result = render('<screen><text size="16">Hello</text></screen>', data={...})
    result.image        # PIL image in the display's colours only
    result.diagnostics  # [{"level", "at", "msg"}] - what to change, in words
    result.boxes        # the layout as text, for a reader without eyes

See Documentation/InkLayout.md.
"""

__all__ = ["ALLOWED_SIZES", "ELEMENTS", "LayoutResult", "icons", "render"]
# the skill file generator is a submodule: from shelfkit.inklayout import skill
# engine (and PIL / ElementTree) load lazily on first access so importing
# shelfkit.inklayout.icons or .expr at server startup stays lightweight.

_ENGINE_EXPORTS = frozenset(("ALLOWED_SIZES", "ELEMENTS", "LayoutResult", "render"))


def __getattr__(name: str):
    if name == "icons":
        import importlib
        mod = importlib.import_module(f"{__name__}.icons")
        globals()["icons"] = mod
        return mod
    if name in _ENGINE_EXPORTS:
        import importlib
        _engine = importlib.import_module(f"{__name__}.engine")
        for export in _ENGINE_EXPORTS:
            globals()[export] = getattr(_engine, export)
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

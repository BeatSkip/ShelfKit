"""system_status - System status overview panel

Made with the Apps tab's New app wizard. Edit it, then press Reload apps.
The screen is layout.xml (InkLayout); this file says what data it shows.
"""

from shelfkit.inkservices import InkApp

app = InkApp("system_status", title="System status",
             description="System status overview panel",
             icon="info",
             layout="layout.xml",
             orientation="landscape")


@app.data
def data(tag):
    """What layout.xml sees as `data`. Runs on every redraw: change nothing here."""
    return {
        "title": "System status",
        "taps": tag.data.get("taps", 0),
    }


@app.every(minutes=30)
def refresh(tag):
    """Fetch fresh data here, for example with tag.fetch_json(url), and keep
    it in tag.data. The screen is sent only if it changed."""
    pass


@app.on_tap
def tapped(tag):
    tag.data["taps"] = tag.data.get("taps", 0) + 1
    tag.log(f"tapped ({tag.data['taps']})")

# The app SDK and how the host runs an app

Source: `ShelfKit-Server/shelfkit/inkservices/sdk.py`, `host.py`, `loader.py`, `screen.py`, `canvas.py`, `appstore.py`.

## An app on disk

```
ShelfKit-Server/inkapps/
  hello/
    app.py          # must define  app = InkApp("hello", ...)  at module level
    layout.xml      # optional: InkLayout screen (else @app.render draws in Python)
    layout.104x212.xml  # optional: another layout for one size, colour set or both (InkLayout.md)
    data/app.db     # created on first write; git-ignored
```

- The folder name is the app id: lower-case letters, digits, `-` and `_`. `InkApp("<id>")` must match it.
- Folders starting with `_` or `.` are ignored, which leaves room for templates and scratch work.
- **Loading:** each app is imported on server start and on **Reload apps** (`POST /api/inkapps/reload`), as a new module object every time.
- **Load errors:** a syntax error, an exception at import or a missing `app` is recorded against that app, as `"<Type>: <msg> (app.py line N)"`. The other apps and the server keep running.
- **No metadata file:** there is no manifest, version, author or dependency list. An app installed from a link has its source kept in the server DB (`inkapps.sources`). The only other metadata is the `InkApp(...)` arguments: `title`, `description`, `layout`, `icon`, `orientation` (`portrait`, `landscape`, `portrait-flipped`, `landscape-flipped`; the owner's pick on the Apps page's Screen card wins, is kept in the server DB under `inkapps.orientation`, and redraws every tag; the app always draws upright, the host turns a flipped one over before sending). `@app.every` takes `minutes=`, `hours=` and `days=`.

## The SDK (what an author writes)

```python
from shelfkit.inkservices import InkApp

app = InkApp("hello", title="Hello", description="A counter and a message", layout="layout.xml")
app.config_field("greeting", label="Greeting", default="Hello!")   # per-tag setting; type= picks the kind, see below

@app.data                       # what layout.xml sees as `data`; read-only, runs on every redraw
def data(tag):
    return {"greeting": tag.config.get("greeting", ""), "n": tag.data.get("n", 0)}

@app.render                     # alternative to a layout: draw in Python; wins over layout=
def draw(tag, canvas): ...

@app.button("Press me")         # phone page button  -> fn(tag)
def press(tag): tag.data["n"] = tag.data.get("n", 0) + 1

@app.text_input("Message", placeholder="Leave a message")   # -> fn(tag, text)
def message(tag, text): tag.data["msg"] = text.strip()

@app.on_tap                     # the tag reported an NFC tap over the radio (via the hub)
def tapped(tag): ...            # any phone/reader; no page or web address needed

@app.on_open                    # a phone opened the tag's page (/tag/<ID>)
def opened(tag): ...

@app.every(minutes=30)          # >= 1 min; runs once when bound, then every N min
def update(tag): tag.data["wx"] = tag.fetch_json("https://api.open-meteo.com/v1/forecast", {...})
```

**`TagContext` (the `tag` argument):**
- `hex_id`, `alias`, `notes`, `battery` (volts or None), `display` (a preset: width, height, colours; `size_key` like `104x212`, `color_key` like `bwry`)
- `config`: this tag's settings, with defaults filled in
- `data`: this tag's working JSON; change it in place and the host saves it
- `shared`: one JSON document shared by every tag running the app
- `db`: a raw `sqlite3` connection to the app's own database, for its own tables; the app commits itself
- `now`: the host's clock, which tests can set
- `screen_index` (from 0), `screen_number` (from 1), `screen_count`, `screens` (each display, in order): the tag's place in a **set**, 0 / 1 / 1 on its own
- `log(msg)`: a line in the app's log
- `server()`: the whole system (`shelfkit/server_status.py`): the computer's load and uptime, every hub, every tag with its problem, the apps. No network or key; fine in `data`. Its fields are in its docstring in `sdk.py`, which the Develop agent reads too.
- `fetch_json(url, params)`: http(s) only, 2 MB cap, generic User-Agent. Use it only from a timer or an action, never from `data` or `render`.

**`Canvas`** (for `@app.render`): `text(xy, s, size, color, bold, max_width)`, `wrap(...)`, `rect(box, fill, outline)`, `line(points)`, `paste(image, xy)`, plus `canvas.image`/`canvas.draw` (PIL). Text is 1-bit and clipped to the canvas.

**Sets.** The owner can link tags of an app into one view (`host.set_sets`, main store setting `inkapps.sets`). Settings and data are then the set's (in the app's database under `set:<key>`); a tap, button or timer runs once, as the first tag, and every tag is drawn by itself and sent only when its picture changed. `hex_id` and `alias` are the first tag's on all of them. An app that divides its content says `InkApp(..., spreads=True)`; `meds` is the example (`_spread`). Any other app shows the same on each.

**The smart home** (Home Assistant, Gladys). Nothing of an app is seen there until the owner shares it (Settings > Smart home); then its buttons, texts and settings are too.

```python
app.event("taken", "Medicine taken")            # something an automation can start on

@app.sensor("Pills left", unit="pills")         # type="number" (default), "text" or "yesno"; None = unknown
def pills_left(tag): return tag.state.get("n")  # only reads; runs after each action, timer and redraw, and once a minute

@app.button("Take one")
def take(tag):
    tag.emit("taken", count=1)                  # from buttons, texts, taps and timers; not from data or render
```

**Controls a phone can use:** only `button` and `text_input`. There is no checklist, select, number, date or confirmation control yet.

**Config fields:** `app.config_field(key, label, default, type=, options=, min=, max=, step=, help=, keep=, every=)`.
- `type` is `text` (default), `time` ("20:00"), `date` ("2026-12-31"), `number`, `choice` (needs `options=["a", ("c", "Celsius")]`) or `toggle`.
- The value in `tag.config` is a string, also for a number; only a toggle is a bool. Empty means the default.
- Saving a value that doesn't fit is refused with a message (`ConfigField.clean`). Values already in the app's database are not checked again (a toggle is always read as a bool), so an app should still survive a bad one.
- The owner can **Link** a setting to Home Assistant, an MQTT topic or a web address, exactly like a template field. The app sees a normal setting that changes; the host redraws. Links are rows in the main store's `links` with `template_id = "app:<id>"`, on the first tag of a set; a linked setting can't be changed by the form or from outside.
- `keep=24, every=60` (numbers only) remembers its last 24 values, an hour apart: `tag.history("level")`.

**Histories** (`shelfkit/series.py`, shared with templates): `tag.keep("temp", value, points=24, every=60)` in a timer or button, `tag.history("temp")` in `@app.data`, `<chart values="data.temps"/>`; `tag.history_times("temp")` gives its labels. Oldest first, `None` before the first value; a step without a call has the value before it. The host redraws when a step passes, so each step can cost a picture. Stored in `tag.data["_history"]`.

## Lifecycle (AppHost)

| Event | What happens |
|---|---|
| **Bind** (Run on this tag) | Saves the config, runs every timer once (fresh data), renders, and pushes with `force`. Any app the tag ran before is replaced. |
| **Render** | `@app.render`, or `layout.xml` filled with `@app.data` (default `tag.data`). A layout with **errors** is not pushed. Its warnings go to the app log. |
| **Refresh** (after an action, timer or config change) | Renders, saves `data/apps/<HEX>.png`, thresholds it, and compares the SHA1 of the panel planes with `app_bindings.last_hash`. If it's identical, nothing is pushed (`skipped: "identical"`). Otherwise it queues `kind="image", source="app"` on the server queue, which replaces any pending image for that tag. |
| **Action** (a phone button or text, or the admin "try" buttons) | Runs the callback under the app's lock, saves `data`/`shared`, then refreshes. |
| **NFC tap (radio)** | The tag polls at once with its `fw=` report. The server (`App._is_tap`) counts an `fw=` poll from a tag up 30 s or more as a tap (the other one is the boot report), once per 20 s, logs a `tap` event and runs `on_tap` of the app bound to that tag only, on its own thread. Needs the server and hub, not the web page. |
| **NFC tap (phone page)** | `GET /tag/<ID>` runs `on_open`, which is debounced for 10 s. It then redirects to `/tag/<ID>/view`. A phone tap usually runs both. |
| **Timers** | A scheduler thread checks every 15 s. After a server restart the first pass only learns the timers, so a restart doesn't trigger a burst of fetches. A failing timer waits its full interval. Runs are logged only when they push or fail. |
| **Unbind** (Stop) | The binding is removed. The tag keeps its last picture, and the app's data for it stays in the app's database. |
| **Tag renamed or forgotten** | The binding and every app's data for that tag follow the new id or are deleted. |
| **Exception in app code** | Caught. The result is an error, the traceback line goes to the app log, nothing is pushed, and the phone page shows the error. |

**The app log** is in memory, 200 lines per app, and is **lost when the server restarts**.

## Where the state lives

- **Main state DB** (`ShelfKit-Server/data/shelfkit.db`), table `app_bindings(hex_id PK, app_id, last_hash, last_push_at)`: one app per tag.
- **The app's DB** (`inkapps/<id>/data/app.db`):
  - `ink_config(hex_id, data JSON)`: per-tag settings.
  - `ink_state(hex_id, data JSON)`: per-tag data, plus the row `''` for the shared document.
  - `ink_meta`: the owning app id.
  - Any tables the app creates itself.
- Looking at an app (a preview) never creates its database.

## Developer tools outside the UI

```
cd ShelfKit-Server
python -m shelfkit.inkservices list
python -m shelfkit.inkservices render hello --tag 0101 --alias Kitchen --data '{"n":7}' --config '{}' --out hello.png --boxes
python -m shelfkit.inklayout render inkapps/hello/layout.xml --data d.json --out screen.png
python -m shelfkit.inklayout skill [--display ID] [--orientation landscape] [--out SKILL.md]
python tests/inkservices_test.py ; python tests/inklayout_test.py
python tests/drawing_identity.py --against <ShelfKit-Server folder of an older commit>   # after a change to the drawing code: is every pixel the same?
```

## The reference apps (good fixtures for UI ideas)

- **hello:** a layout app with a counter button, a message text field, a greeting setting and a date footer.
- **pill:** a contraceptive-pill tracker.
  - A tap logs today's pill. The phone page has *Taken* and *Undo last*.
  - The screen is a month grid: taken days solid black, missed days red, today ringed, pill-free days dotted.
  - The bottom bar shows the reminder state.
  - Settings: reminder time, pack start date, pill-free days.
- **weather:** Open-Meteo with no API key, fetched every 30 min.
  - One fetch per place is shared by every tag at that place.
  - The moon phase is computed locally.
  - When the forecast is stale, the screen says so.
  - Settings: place, latitude, longitude. Nothing is fetched until they are set.
- **plant:** a plant that stands, droops and hangs as the days since the last watering pass; a tap waters it.
  - Drawn in Python (`@app.render`) for any panel and both orientations: the example to follow for free drawing.
  - The day turns at 06:00, so there is one picture a day, or a few per watering with "Count the days" off.
- **door:** what to take with you, from the hourly forecast: umbrella, coat, slippery roads, sun cream, bike lights.
  - The most important note is large, the others are a list; from 21:00 it is about tomorrow.
  - Own reminders by weekday ("Mon Wed: gym bag; daily: keys") and one note left from a phone.
  - A good example of saving pictures: whole hours, temperature steps instead of the temperature, and no change before 05:00.

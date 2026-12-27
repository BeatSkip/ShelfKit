# HTTP API behind the apps UI

All on the server's one port. The admin routes are meant for `127.0.0.1` only. A reverse proxy should forward only `/tag/` (and the legacy `/t/`) to phones. Code: `shelfkit/inkservices/web.py` (admin) and `shelfkit/inkservices/phone.py` (phone pages).

## Admin (JSON unless noted)

| Route | Body / query | Returns / does |
|---|---|---|
| `GET /api/inkapps` | | `{apps, bindings, tags, displays, display_default, phone_base, phone_base_local}` (see below) |
| `GET /api/inkapps/sizes?app=&tag=` | | The app drawn on every panel: which layout each uses, a PNG, the error or the texts that were cut |
| `POST /api/dev/sizes` | `{app, now?, files?}` | The same for the virtual tag, with unsaved files |
| `GET /api/inkapps/preview.png?app=&tag=&display=` | | A PNG of what the app draws for that tag, with nothing pushed. Without `app`: the bound app's current screen. 422 with the error text if the app fails. |
| `GET /api/inkapps/data?app=` | | `{ok, path, size, shared, tags:[{hex_id, bound, config, state}], tables:[{name, rows}]}`. Only the app's own tables' row counts are returned, not their rows. |
| `GET /api/inkapps/log?app=` | | `{log: [[unix_time, line], ...]}`, up to 200 lines, in memory only |
| `GET /api/inkapps/layout?app=&display=` | | The app's layout (for that panel) as text (404 if it has none) |
| `POST /api/inkapps/reload` | `{}` | Re-imports every app. Returns `{ok, apps}`. |
| `POST /api/inkapps/grid` | `{grid}` | Saves the Apps grid: `["app_id", {id, name, apps: [...]}, ...]` (order and groups). Returned as `grid` by `GET /api/inkapps`. |
| `POST /api/inkapps/disable` | `{app}` | Stops the app on every tag and stops importing it; files and data stay. Returns `{ok, stopped}`. |
| `POST /api/inkapps/enable` | `{app}` | Imports it again. Returns `{ok, error}` (error: it did not load). |
| `POST /api/inkapps/create` | `{id, title, description, icon, draw, orientation, panels (`["104x212-bwr"]`: extra layouts), timer_minutes (1..43200), on_open, fields, buttons, dry_run?}` | The New app wizard (`inkservices/scaffold.py`): writes `inkapps/<id>/app.py` (+ `layout.xml`) and loads it. With `dry_run`: only returns `{files}`. |
| `POST /api/inkapps/install/look` | `{url}` | Fetches a git link (https) and lists the apps in it. Writes nothing to `inkapps/`. Returns a `job`. |
| `POST /api/inkapps/install` | `{job, app}` | Installs that app **disabled**; nothing is run |
| `POST /api/inkapps/update/check` | `{app}` | The changes between the installed app and its source, plus the files the owner changed |
| `POST /api/inkapps/update` | `{job}` | Checkpoint, then writes the new files; data is kept |
| `POST /api/inkapps/remove` | `{app}` | Moves the folder to `data/removed-apps/`, deletes its variables and secrets |
| `POST /api/inkapps/orientation` | `{app, orientation}` | The Apps page's Screen card: `portrait`, `landscape`, `portrait-flipped`, `landscape-flipped`, or `""` for what the app says. Redraws the app's tags. |
| `POST /api/inkapps/bind` | `{tag, app, config?}` | Puts the app on the tag: runs its timers, renders, pushes. Returns `{ok, pushed, skipped}` or `{ok:false, error}`. |
| `POST /api/inkapps/unbind` | `{tag, redraw?}` | Stops the app on that tag (its data is kept). `redraw: false`: don't redraw the rest of its set, when all of it is stopped |
| `POST /api/inkapps/sets` | `{app, sets: [[hex, hex], ...]}` | The tags that work as one view, in order; replaces all sets of that app |
| `POST /api/inkapps/config` | `{tag, config}` | Saves the tag's settings, then refreshes. `{ok: false, error}` when a value doesn't fit its field |
| `POST /api/inkapps/action` | `{tag, action, value?}` | Runs a button or text control as the phone would |
| `POST /api/inkapps/open` | `{tag}` | Simulates an NFC tap (`on_tap`, then `on_open`) |
| `POST /api/inkapps/refresh` | `{tag, force?}` | Runs the timers, redraws and sends if changed. With `force`: redraws and sends, without timers. |
| `POST /api/layout/render` | `{layout, data?, tag?, display?, orientation?}` | `{ok, png (base64), diagnostics, boxes, layout, display, size}`. Needs no app or AI. |
| `GET /api/layout/icons` | | `{size: 12, icons: {name: [12 rows of '#'/'.']}}`, the pixel icons, also used as app icons |
| `GET /api/layout/displays` | | `{displays:[{id,name,width,height,colors}], default}` |
| `GET /api/layout/skill?display=&orientation=` | | The InkLayout skill file (Markdown) |

What one entry of `GET /api/inkapps` `apps[]` looks like (from `InkApp.describe()` plus host fields):

```json
{"id": "hello", "title": "Hello", "description": "…",
 "controls": [{"id": "press-me", "kind": "button", "label": "Press me", "placeholder": ""},
              {"id": "message", "kind": "text", "label": "Message", "placeholder": "…"}],
 "config_fields": [{"key": "greeting", "label": "Greeting", "default": "Hello!", "type": "text", …}],
 "icon": "message", "disabled": false, "installed_at": 1794409966.5,
 "has_render": true, "layout": "layout.xml", "has_on_open": false, "has_on_tap": false,
 "timers": [{"id": "update", "minutes": 30}],
 "error": null, "tags": ["F466"]}
```

The other fields:
- `bindings[]`: `{hex_id, app_id, last_hash, last_push_at}`.
- `tags[]`: every tag the server knows, as `{id, alias, display, silent}`. An app has `sets` and `spreads` (it divides its content over a set).
- `phone_base`: the address the NFC links use (Settings → "Address phones use", or the server's own address).
- `phone_base_local`: true when only this computer can open that address.

## Templates (JSON)

Label layouts with variables, filled in per tag (`shelfkit/templates/`). They are not apps, but share the layout language, the push queue and the rule that a tag's screen has one owner. Variable types are `text number date bool choice list calc rule` (`templates/variables.py`); for the owner: `Documentation/templates.md`.

| Route | Body | Does |
|---|---|---|
| `GET /api/templates` | | `{templates: [{id, name, display, layout, layouts, pictures, variables, rev, tags, stale}], tags: {hex: {template, values, stale}}, displays, apps, app_names, schedules, kept, icons, ai, links}` |
| `POST /api/templates/render` | `{display, layout, variables, pictures?, id?, values?, tag?}` | A PNG (base64) and diagnostics of a saved or unsaved template |
| `POST /api/templates/save` | `{id?, rev?, name, display, layout, layouts?: {display: xml}, pictures?: {name: base64 or true}, variables}` | Creates or changes one. Sends nothing to tags: they become `stale`. `true` keeps a saved picture |
| `GET /api/templates/picture?id=&name=` | | One picture, as PNG |
| `POST /api/templates/schedule` | `{tags, steps: [{days: [0..6], at: "07:00", show: "<template id>" or "app:<id>"}]}` | What the tags show by day (0 = Monday) and time; no steps = no schedule |
| `POST /api/templates/apply` | `{tags, id, values?, source?}` | Shows it on these tags, and stops the app they ran |
| `POST /api/templates/values` | `{tags, values, source?}` | **The way in for integrations**: sets variables on tags that show a template (`null` = back to the default) |
| `POST /api/tags/add` | `{id, lock}` | a tag nearby becomes ours, and is locked if it can be; `/api/tags/ignore` `{id}`: not ours |
| `POST /api/tags/<id>/lock`, `/lock/code` `{match}`, `/unlock` | | the lock, `Documentation/wireless-security.md` |
| `GET/POST /api/keys/recovery` | `{code}` | the recovery code; only on the server's own computer |
| `GET/POST /api/integrations*` | see `integrations/web.py` | Settings › Smart home, linking a field to Home Assistant, an MQTT topic or a web address, and webhooks. `POST /hook/<token>` sets fields from outside |
| `POST /api/templates/update` | `{id}` | Redraws the stale tags |
| `POST /api/templates/release`, `/delete` | `{tag}`, `{id}` | The tags keep their picture |
| `POST /api/templates/ai`, `GET /api/templates/ai?job=` | `{prompt, display, orientation?, name?, layout?, variables?, history?, images?}` | An AI draft; nothing is saved. Links in the prompt are read; `notes` in the job lists the ones that could not be |

`apply`, `values` and `update` answer `{ok, results: {hex: {ok, pushed} or {ok: false, error}}}`.

Results of actions use `{ok, pushed, skipped: null | "identical" | "no on_open", error?}`.

Related server APIs a UI may want:
- `GET /api/poll`: the whole fleet state, including each tag's status, battery, last push and the queue. The main page draws from it.
- `POST /api/prefs`: settings, including `public_url`.
- `POST /api/tags/<hex>/nfc`: queues writing `<public_url>/tag/<ID>` to the tag's NFC chip at its next check-in (read back afterwards). Answers `{result, state}`. The tag's state carries `nfc_url` (as read back) and `nfc_pending`.
- The queue screen's APIs: the queue shows app pushes as `kind=image, source=app`.

## Phone pages (no JavaScript, strict CSP, relative links)

| Route | |
|---|---|
| `GET /tag/<ID>` | The NFC link. Runs `on_open` (debounced 10 s), then sends a 303 redirect to `view` |
| `GET /tag/<ID>/view` | The app title, alias and tag id, the current screen (`screen.png`), one form per control, the description |
| `GET /tag/<ID>/screen.png` | The tag's current screen |
| `POST /tag/<ID>/do` | `action=&value=` (form). Runs the control, then sends a 303 redirect back to `view` with a message |
| `GET /t/<ID>...` | A 301 redirect to `/tag/<ID>...` |

The pages enforce a same-site check (Host / X-Forwarded-Host) and cap form bodies at 16 KB. An unbound tag shows "No app runs on this tag yet".

The Develop screen's routes (`/api/dev/*`: files, save, checkpoints, virtual tag, agent) are listed in `ShelfKit-Server/README.md` under "AI services".

`images` (here and on `POST /api/dev/agent`) is a list of at most 5 reference pictures, as data URLs or base64.

## Not there yet (no route exists)

None of these exist yet:
- statistics (renders, pushes, skipped duplicates, errors)
- a persisted log
- AI safety review
- browsing an app's own tables

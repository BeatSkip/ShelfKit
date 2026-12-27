# InkLayout, the screen language

The full spec is in `Documentation/InkLayout.md`, and the engine is `ShelfKit-Server/shelfkit/inklayout/`. The authoritative, always-current element and attribute reference is the **generated skill file**: `GET /api/layout/skill?display=vusion-2.6-bwr&orientation=portrait`, or `python -m shelfkit.inklayout skill`. It is generated from the renderer's registry, so it can't drift from the code.

## Why it exists (relevant to UI design)

- **Made for cheap AI models and for people.** You describe structure (rows, columns, grids), never pixel positions. The engine does all the arithmetic.
- **Always sharp:**
  - whole pixels only
  - only the panel's colours
  - text drawn 1-bit, with a fit rule on every text element
  - grey only as `checker`/`dots`/`hatch` patterns
- **Data, not code.** It is safe to render AI-written layouts without a safety review.
- **The renderer answers in words.** Every render returns:
  - `diagnostics`: a list of `{level: error|warn|info, at: "screen/col[1]/text[2]", msg}`. Each message names the fix, e.g. "text cut to '…' (needs 131 px, box is 96 px). Use fit="shrink"…".
  - `boxes`: a text picture of every element's resolved size and position, so a model without vision can read it.
- **A layout with errors is never pushed to a tag.**

## The language, briefly

```xml
<screen padding="6" gap="6">                       <!-- display/orientation optional -->
  <row bg="black" padding="4 6" radius="3">
    <text color="white" bold="true" size="16">{{ tag.alias }}</text>
  </row>
  <text size="64" bold="true" color="red" fit="shrink">{{ data.n }}</text>
  <grid cols="7" gap="2">
    <repeat each="data.days" as="d">
      <col h="16" bg="{{ d.taken ? 'black' : 'white' }}" border="1 black"/>
    </repeat>
  </grid>
  <text if="data.message" fit="wrap" lines="4">{{ data.message }}</text>
  <spacer h="fill"/>
  <text size="11" align="center">{{ now | date:"%a %d %b" }}</text>
</screen>
```

- **Containers:** `col`, `row`, `grid` (cols, cell-h), `stack`.
- **Content:** `text`, `icon`, `image`, `qr`, `chart`, `bar`, `gauge`, `line`, `spacer`. `<image src="bin.sprite" scale="3" color="white"/>` shows a picture from the app's folder: a `.png` or a `.sprite` (pixel art as text, `#` black, `r` red, `y` yellow, `w` white, `.` see-through, `;` comments), reduced to the display's colours and scaled by whole factors, or with `fit="contain|cover"` (and `dither="true"` for a photo) to its `w` and `h`. Unsaved editor and proposal files win over the folder. Develop can edit `.sprite` files and the agent can write them.
- **Sizes:** px, `%`, `fill`, `fill:N` or `auto`. Also `padding`, `gap`, `align`, `justify`, `bg`, `border`, `radius`, `if=`.
- **Bindings:** `{{ path | filter }}` over `tag.*`, `data.*`, `now`. Filters: `upper`, `lower`, `time`, `date`, `round`, `default`, `count`, `abs`, and for dates `relative`, `days`, `ago` (the host then redraws daily). Supports `+ - * /`, `a ? 'x' : 'y'`, comparisons and `and/or/not`, plus `<repeat each as>` with `loop.index/first/last`.
- **Icons** (74 small, one colour, 12x12, sizes 12/24/36/48): apple, bag, battery, bed, bell, bike, bolt, book, bulb, bus, calendar, camera, car, cart, chart, check, clock, cloud, cross, cup, down, drop, eye, fire, flag, fog, gear, gift, heart, home, info, key, label, leaf, left, list, lock, mail, message, minus, moon, music, partly, paw, person, phone, pill, pin, plug, plus, power, question, rain, refresh, right, sad, search, shirt, smile, snow, star, sun, sunrise, sunset, thermometer, trash, tree, trophy, tv, umbrella, up, warning, wifi, wind.
- **Big pictures** (31, 32x32 in black and red, sizes 32/64/96; `color=` makes them one colour): big-bag, big-battery, big-bell, big-bin, big-bulb, big-bus, big-calendar, big-car, big-clock, big-cloud, big-drop, big-flame, big-gift, big-heart, big-house, big-key, big-mail, big-moon, big-mug, big-partly, big-person, big-pill, big-plant, big-rain, big-snow, big-storm, big-sun, big-thermometer, big-tree, big-trophy, big-washer.
- **Gauges and bars** (`inklayout/widgets.py`; picture of all looks: `Documentation/images/widget-looks.png`): `<gauge type="half|arc|ring" style="round|solid|segments|ticks|dots|needle" value="{{ data.level }}" min max label caption icon red-from red-below track ink segments width axis="full" size/>`; `<bar style="solid|round|segments|steps|battery|knob|ticks" dir="right|up" value min max label .../>`. They take a number (`{{ }}`); a chart takes a path (`values="data.temps"`).
- **QR:** `<qr value="https://..." w="70"/>` (`inklayout/qr.py`, versions 1-10).
- **Charts:** `<chart type="line|bar|area|dots" values="data.temps" labels="data.days" mark="3" axis="line|full|none" min max color width size style="smooth|steps|round|lollipop" fill track points="all|last|value" grid goal red-from red-below ink/>`. The engine scales, draws the axis and places labels; labels that don't fit are dropped (info). Default height 60.
- **Display presets:** `vusion-2.2-bwr` (104×212), `vusion-2.6-bwr` (152×296) and `vusion-7.4-bwry` (480×800, with yellow). One layout serves all, or a panel gets its own file: `layout.<size>-<colours>.xml`, `layout.<size>.xml`, `layout.<colours>.xml`, then `layout.xml`.
- **Colours per panel:** `yellow/red` = the first the panel has; a missing colour is drawn in a stand-in with a warning; `if="tag.colors.yellow"`. `GET /api/layout/displays` lists them.

## Status

Built:
- L1: the engine, diagnostics and boxes
- Most of L2: bindings, repeat, if, icons, bar, image (sprites), chart
- L3: the skill file

Fonts are bundled (`shelfkit/fonts/`, DejaVu), so output is the same on every machine.

Not built:
- The `pixel` font and a checked size list per font
- **L4, the AI chat loop:** a model adapter and `POST /api/layout/chat` with automatic fix rounds. Its UI was meant to be the Dev tab's Design pane.

## The planned AI loop (InkLayout §4)

1. The user describes the screen.
2. The server sends the skill file, the app's data shape with sample values, the current layout and the request to a cheap model.
3. The model returns one `<screen>`.
4. The server renders it. Any errors or warnings go back to the model automatically, for up to 2 rounds.
5. The user sees the preview and the boxes, and iterates.
6. Accepting saves `inkapps/<id>/layout.xml`.

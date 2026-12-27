# Templates: labels without code

A template is a layout with variables: one design for many tags, each with its own values. Make one under *Templates*, by
hand or by describing it to the AI, then double-click a tag on the shelf to give it the template and fill it in.
Everything a layout can draw is in [InkLayout.md](InkLayout.md), and works the same in apps.

## Variables

| Type | What it is for | Read it as |
|---|---|---|
| Text, number, date, yes/no, choice | One value per tag | `{{ data.name }}` |
| **List** | A menu, a timetable: rows with named columns, typed as one line per row with `\|` between the columns | `<repeat each="data.menu" as="m">{{ m.dish }}` |
| **Sum** | Worked out from the variables above it: `price / weight * 1000` | `{{ data.per_kilo \| fixed:2 }}` |
| **Rule** | An alarm without code: *if stock is below 10 show "Low" in red with a warning icon* | `{{ data.state }}`, `{{ data.state_color }}`, `{{ data.state_icon }}` |

- **Remember values** on a number keeps its history for a chart: `values="data.temp_history" labels="data.temp_times"`.
- **Dates in words:** `{{ data.best_before | relative }}` gives *today*, *tomorrow*, *in 3 days* or *12 days ago*. `| days` is the number of days
  to go and `| ago` the days since, for a rule or a colour. Such a tag is drawn again each day, and gets a new picture only when it looks different.
- **Link** under a field makes it follow Home Assistant, an MQTT topic or a web address: [integrations.md](integrations.md). A list can follow a
  JSON list, such as a calendar; write `title=summary` as the column when the names differ. Sums and rules follow their variables.

## One template, several tag sizes

*Add a size* starts a second layout as a copy, for another panel. The variables are shared; the AI can fit the copy to its size.
A tag gets the layout of its own panel, and a template is offered only to tags it has a layout for.

## Pictures and QR codes

- *Pictures* holds logos and photos of the template, at most 12, made smaller when needed. Draw one with
  `<image src="logo.png" w="fill" h="80" fit="contain"/>`; add `dither="true"` to a photo. For another picture per tag, make a *Choice*
  variable with the file names and use `src="{{ data.picture }}"`.
- `<qr value="{{ data.link }}" w="70"/>` draws a QR code. The longer the text, the smaller its blocks.

## By day and time

*Schedule* in a tag's template window changes what it shows: the breakfast menu at 07:00, the dinner menu at 17:00, an app at the weekend.
What you put on the tag by hand stays until the next step. Each template in the schedule keeps its values and links while another one is
showing. Every change is a picture, and costs battery.

## Export and import

*Export* saves a template with its sizes and pictures as one file, without any tag's values. *Import* opens such a file as a new
template, which is kept once you press *Save*.

## In the code

`ShelfKit-Server/shelfkit/templates/` (start at `service.py`), `static/templates.js`, `tests/templates_test.py` and
`tests/template_features_test.py`. The API is in the `shelfkit-apps` skill, `references/http-api.md`.

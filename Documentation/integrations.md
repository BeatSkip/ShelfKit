# Smart home: Home Assistant, Gladys, MQTT and webhooks

These work separately. All are set up under **Settings › Smart home**, and all are off until you do.

| You want | Use | Needs |
|---|---|---|
| A sensor's value on a tag | **Link** a template field or an app's setting | Home Assistant's address and a token, an MQTT broker, or a web address with data |
| Tags in your smart home: battery alerts, react to a tap, set a tag from an automation | **MQTT devices** | An MQTT broker, such as Home Assistant's Mosquitto add-on |

| ShelfKit and another program (n8n, a shop, a script) calling each other | **Webhooks** | Nothing else |

## A Home Assistant value on a tag

1. In Home Assistant: your profile › Security › Long-lived access tokens › Create token. ShelfKit only reads, but a token can
   do whatever its user can, so a separate user that is no administrator is safest.
2. In ShelfKit: Settings › Smart home › *Values from Home Assistant on a tag*: address and token, **Test**, **Save**.
3. Open a tag's **Template** and press **Link** under a field. Search the entity, pick its state or an attribute, choose the rounding, **Apply**.

ShelfKit looks once a minute, and right after a tap. If Home Assistant is away, the tag keeps its last value; after an hour that is in the Logs.
A linked field can't be typed in or set over MQTT until you unlink it. Another template or an app on the tag ends its links, except when
the tag has a schedule: then the templates in it keep theirs, and go on following while they are not showing.

**A list** ([templates.md](templates.md)) follows a JSON list: pick the list itself, and its columns are filled from the fields of each row.

An app's settings link the same way: **Link** under a setting on the app's page. The value must fit the setting (its limits,
its choices), or the last one stays and the page says why. In a set of tags the link counts for the whole set.

**A chart of a linked value.** Set **Remember values** on a number of a template and draw `<chart values="data.temp_history" h="60"/>`.
An app does it with `keep=` on a setting, or `tag.keep()`. The history starts when you switch it on; nothing is read back from Home Assistant.
Each step moves the chart on, and that is a new picture when it looks different: hourly is up to 24 a day, so choose the longest step that will do.

### From an MQTT topic or a web address

In the same **Link** window, choose *MQTT topic* or *Web address* after *Follow*, fill it in, press **Read it** and pick the value.

- **MQTT topic:** needs the broker of *Tags as devices*. The tag follows every message. One topic, no `+` or `#`.
  A topic that has said nothing yet can be linked too: type where the value is in its JSON, such as `sensors.0.temp`.
- **Web address:** JSON or plain text, read every 15 minutes, hour, 6 hours or day. If it wants a key, use the *Access token* field (sent as
  `Authorization: Bearer`): this page never shows it again, while the address itself is visible to anyone who can open ShelfKit.

While Home Assistant is set up, anyone who can open the ShelfKit page can search your Home Assistant entities and see their values.

## Tags as devices

1. In ShelfKit: Settings › Smart home › *Tags in Home Assistant and Gladys*: the broker's address, user and password. **Test connection**, then **Save and connect**.
2. **Home Assistant** needs its MQTT integration on the same broker. The tags appear by themselves under Settings › Devices.
3. **Gladys** (4.86 or newer, according to its forum) needs its MQTT integration on the same broker. Accept each tag in the MQTT discovery tab.

| | Home Assistant | Gladys |
|---|---|---|
| Battery, voltage, signal, temperature | yes | yes |
| Checking in (is the tag alive?) | yes | yes |
| Refresh button, yes/no fields | yes | yes |
| Firmware, last check-in, what it shows, picture | yes | no |
| Text, number, choice and date fields | yes | no: a scene with *Send an MQTT message* |
| Tap on the tag, button on its phone page | event entity | no: a scene with *MQTT message received* |
| A shared app: number and yes/no sensors, buttons, on/off settings | yes | yes |
| A shared app: text sensors, texts to send, its other settings | yes | no |
| A shared app: its events | event entity | no: a scene with *MQTT message received* |

Gladys copies a tag's setup when you accept it. After giving the tag another template, add it again there.
Taps come from Europa, Callisto and Ganymede (tag and Juno firmware 1.3.0-95 or newer), and not in battery saver mode.

### Examples

Home Assistant, a tap on tag `B0CD` switches a lamp (or pick the *Tapped* entity in the automation editor):

```yaml
triggers:
  - trigger: mqtt
    topic: shelfkit/tag/B0CD/event
    value_template: "{{ value_json.event_type }}"
    payload: tap
actions:
  - action: light.toggle
    target: { entity_id: light.kitchen }
```

Home Assistant, several fields at once:

```yaml
actions:
  - action: mqtt.publish
    data:
      topic: shelfkit/tag/B0CD/set
      payload: '{"title": "Milk", "price": 1.29}'
```

Gladys, one field: a scene with *Send an MQTT message*, topic `shelfkit/tag/B0CD/set/title`, message `Milk`.

### Apps

Tick an app under **Settings › Smart home** to share it. What it offers depends on the app: sensors, events, its buttons and its settings.
The bundled *meds* app has "Medicine due", "Times left today" and the event "Medicine taken", so a reminder or a lamp can follow the medicine box.
In your own app: [`@app.sensor`, `app.event` and `tag.emit`](../.agents/skills/shelfkit-apps/references/sdk-and-runtime.md).

## Webhooks

### ShelfKit calls you

*Add an address to call*: a name, the address, for which tags and when: a tap, a button or event of a shared app, stopped checking in, checks in
again, low battery (the limit is in Settings › General), a picture shown or failed. **Send a test** sends the event `test`, without a tag.

```json
{"event": "tap", "tag": {"id": "B0CD", "name": "Kitchen"}, "at": "2026-12-26T18:04:11+01:00", "data": {}}
```

`data` holds `button` for a button, `event` and the app's details for `app_event`, `voltage` and `battery` for `battery_low`.
Three tries, after 5 and 30 seconds; a 4xx answer is not tried again. A redirect counts as an error. What waits is lost at a restart.

The header `X-ShelfKit-Signature` is `sha256=` and the HMAC-SHA256 of the body with the signing secret, which is shown once when you add the webhook.

Home Assistant answers 200 to a webhook id it does not know, so a test that is "Delivered" does not prove an automation ran.

### You call ShelfKit

*Add an address for others* makes a secret address, shown once. Limit it to some tags if you can. Fields that follow something are refused.

```
curl -X POST http://<server>:8765/hook/<token> -H "Content-Type: application/json" \
     -d '{"tags": ["B0CD"], "values": {"title": "Milk", "price": 1.29}}'
```

`"urgent": true` skips the 15 minutes below, `"refresh": true` sends the picture again. A webhook for certain tags may leave out `tags`. The answer
says per tag whether it worked; the status is 400 when one did not. To reach it from outside, let your reverse proxy forward `/hook/` only, over https.

## How often a tag changes

Every picture costs battery. The first change from outside is drawn at once. After that a tag gets at most one picture per
**15 minutes** (a setting), with the newest values. Exceptions: 30 seconds after a tap, `"_urgent": true` in a message, and *Update the tag right away* on
a link. What you change in ShelfKit itself is never held back. The tag then shows it at its next check-in, up to about 5 minutes later.

## Topics

`shelfkit` is the prefix, a setting. `B0CD` is the tag's id.

| Topic | Holds |
|---|---|
| `shelfkit/status` | `online` / `offline` for the server |
| `shelfkit/tag/B0CD/availability` | `online` / `offline`; offline after two missed check-ins |
| `shelfkit/tag/B0CD/state` | JSON: `battery` (%), `voltage`, `rssi`, `temperature`, `last_seen`, `firmware`, `screen`, `picture` (`waiting`, `sent`, `shown`, `failed`) |
| `shelfkit/tag/B0CD/values` | JSON: the template's fields; yes/no as `ON` / `OFF` |
| `shelfkit/tag/B0CD/image` | PNG of the picture it was last sent |
| `shelfkit/tag/B0CD/event` | not retained: `{"event_type": "tap"}`, `{"event_type": "button", "button": "took"}` |
| `shelfkit/tag/B0CD/set` | **in:** JSON with field names, optional `"_urgent": true` |
| `shelfkit/tag/B0CD/set/title` | **in:** one field as plain text |
| `shelfkit/tag/B0CD/sensors` | JSON: what the shared app on this tag measures |
| `shelfkit/tag/B0CD/event/taken` | not retained: the app's event `taken`, `{"event_type": "taken", ...}` with the app's details |
| `shelfkit/tag/B0CD/do/take` | **in:** press the app's button `take`, or send a text to its text field |
| `shelfkit/tag/B0CD/refresh` | **in:** send the picture again (once a minute at most) |

Field names are the template's variable names. For a shared app `values` and `set` hold its settings. Retained messages on the **in** topics are ignored. A message that can't be used is in the Logs, with the reason.

A tag keeps its place in Home Assistant when you change its alias or its id. After a factory reset, or *Forget*, it is a new device.

## Privacy and safety

- **Apps are not shared** until you tick them: no name, picture, sensors, events, settings or buttons. **Templates are shared** until you untick them.
  Webhooks follow the same two lists. They do report a tag's id, name and state for every tag you chose.
- Nothing from outside can flash, update, wipe, rename or delete a tag, or change its radio. There is no code for it.
- Anyone who can write to the broker can set your template fields. Give ShelfKit its own broker account, with write access to `shelfkit/#` and
  `homeassistant/device/#`, and read access to `shelfkit/#` and `homeassistant/status`.
- The password, the tokens and the signing secrets are plain text in ShelfKit's database. The page never gets them back, and they are not sent to a changed address.
- TLS checks the broker's certificate, so a self-made one has to be trusted by the computer ShelfKit runs on.
- **Remove all tags from the smart home** clears everything ShelfKit put on the broker.

## In the code

`ShelfKit-Server/shelfkit/integrations/` (start at `service.py`), `static/integrations.js`, `tests/integrations_test.py`. The API is listed in `integrations/web.py`.
Why it is built this way, and what may follow: [the plan](plans/2026-12-25-integrations.md).

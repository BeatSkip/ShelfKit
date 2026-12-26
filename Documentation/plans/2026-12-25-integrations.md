# Smart home integrations: design and plan (2026-12-25)

**Status:** built in 1.2.0 (2026-12-25): step 1 (devices over MQTT), the Home Assistant part of step 3 (links), and step 4 (shared apps with
their sensors, events, buttons and settings). Built after it (2026-12-26): step 2 (webhooks) and the rest of step 3 (links to an MQTT topic or web
address), and a queue that survives a restart. How to use it: [integrations.md](../integrations.md). Not built: links for app settings. For [issue #4](https://github.com/BeatSkip/ShelfKit/issues/4).

**Goal:** tags show what happens in the house, and the house reacts to tags, without writing Python.
Covers MQTT, Home Assistant, Gladys and webhooks.

## What a user asked for

sagacis runs about 20 tags and does everything through Home Assistant
([issue #2](https://github.com/BeatSkip/ShelfKit/issues/2)). Today they poll the server for low-battery alerts.

| Request | Where it lands |
|---|---|
| A device per tag: battery voltage, last check-in, firmware, signal, the app it runs | Step 1 |
| NFC taps and button presses as events or device triggers | Step 1 |
| Refresh a tag, or set an app's settings or text | Refresh and template values: step 1. Apps: step 4 |
| An availability topic per tag | Step 1 |

## The idea: two directions, one core

1. **Devices: the house sees the tags.** Every tag appears in Home Assistant and Gladys by itself, through
   MQTT discovery. This is what sagacis asked for. Automations push values into tags.
2. **Links: a tag looks at the house.** In the template popout, press **Link** next to a field and pick
   `sensor.kitchen_temperature`. ShelfKit keeps the field up to date. No automation, no YAML.

Links are the simpler way for the common case, "show this value on that tag". With devices alone, each
value needs an automation written in another program. Devices stay the right way for reactions.

```
Template for B0CD, Kitchen                       Room climate
  Title         [ Kitchen                ]                 Link
  Temperature     21.4 °C  Home Assistant: Kitchen temp    Unlink
  Window open     no       MQTT: zigbee2mqtt/window        Unlink
  Note          [                        ]                 Link

  Link "Temperature" to
    (o) Home Assistant   [ search: kitchen t...            ]
    ( ) MQTT topic       ( ) Web address (JSON)
    Round to [ 1 decimal ]   [ ] Update right away
```

## Approaches considered

| Way | For | Against |
|---|---|---|
| **MQTT discovery + links, on one shared core** | Serves Home Assistant and Gladys with one publisher; links need no automation | Needs a broker for the device side |
| A custom Home Assistant integration (HACS) | No broker, a native setup screen | Second code base with its own releases; does nothing for Gladys. Could be added later on the same core |
| Webhooks only | Smallest | No devices, no availability; the user wires everything by hand |

**Recommended: the first.**

## One message for Home Assistant and Gladys

Gladys reads Home Assistant's discovery format, from 4.86 on according to its forum. Its current source also
accepts the bundled per-device message (`homeassistant/device/<id>/config`). So no separate Gladys code is
needed, but it understands less:

| | Home Assistant | Gladys |
|---|---|---|
| Battery, voltage, signal, temperature | yes | yes (numbers only) |
| Firmware, app name, last check-in | yes | no: text and time sensors are skipped |
| Refresh button, yes/no values | yes | yes |
| Text, number, choice, date values | yes | no. A scene can use *Send an MQTT message* |
| NFC tap | event entity | no. A scene can use *MQTT message received* |
| Tag offline | availability | not used, so we also publish a "Checking in" yes/no sensor |
| Adding a tag | by itself | the user accepts it in the discovery tab |

Gladys copies the setup when a device is added. A tag that gets another template needs adding again there.
Its templates only do `{{ value_json.x }}`, so ours use nothing fancier.

## How it fits the server

```
 hub line -> App.note() ----+                          +-> MQTT  -> Home Assistant, Gladys
 phone page -> AppHost -----+-> Bus (queue + thread) --+-> outgoing webhooks
 queue: sent / shown -------+                          +-> (later) alerts

 MQTT set topics ---+
 incoming webhook --+-> Inbox -> TemplateService.set_values() -> Pacer -> App.enqueue() -> tag
 links -------------+         -> AppHost (step 4)
```

New package `ShelfKit-Server/shelfkit/integrations/`:

| File | Does |
|---|---|
| `bus.py` | `publish(kind, tag, data)`. A bounded queue and one worker thread, so a slow broker never blocks the serial reader |
| `status.py` | online / late / silent, on the server. Today only `static/app.js` works this out; the page will read it from `/api/state` |
| `inbox.py` | the one door in: checks the tag, the names and the limits, then calls the services |
| `pacer.py` | how often a tag may get a picture from outside |
| `mqtt.py`, `discovery.py` | the connection; the device message as pure functions, easy to test |
| `webhooks.py` | out: signed POST with retries. In: `/hook/<token>` |
| `links.py`, `sources/{homeassistant,mqtt,url}.py` | linked fields and where they read from |
| `web.py`, `static/integrations.js` | `/api/integrations*`, and Settings › **Smart home** |

Changes to what exists:

| Where | Change |
|---|---|
| `app.py` `note()`, `_session_done()`, `_run_job()` | publish check-in, tap, installed, picture sent / shown / failed |
| `app.py` `set_tag()`, `_rename_tag` path, `forget_tags()` | rename or remove the device |
| `inkservices/host.py` `run_action()`, `bind()`, `unbind()` | publish button presses and app changes |
| `templates/service.py` | split storing a value from drawing it, so the pacer can wait. Manual edits still draw at once |
| `store.py` schema 15 | `tags.uid`; table `links`; both follow rename and forget |
| `shelfkit-server.py` | start after the apps, stop before the store closes |
| `mcp_server.py` | a read-only `shelfkit_integrations` tool |
| `requirements.txt` | `paho-mqtt>=2.1`: no dependencies of its own, reconnects by itself |

`tags.uid` is a random id that never changes. A tag's hex id can be reassigned, and Home Assistant would
otherwise see a new device and break the owner's automations. A factory reset still makes a new device.

## Battery comes first

A temperature that changes every minute must not mean a refresh at every check-in.

- **Pacer:** the first change draws at once. After that, at most one picture per tag per **15 minutes**
  (a setting). The newest value wins. The same picture is never sent twice, as now.
- **Rounding** on number links, so 21.41 → 21.43 changes nothing.
- **Exceptions:** *Update right away* on a link, `urgent` in a call, and the 30 seconds after a tap.
- The tag still only hears about it at its next check-in, up to about 5 minutes when idle.

**A tap is the fast path.** The tag polls at once and again about 5 seconds later. So: tap → Home Assistant
switches the light → the new value arrives in that second poll. If the house is too slow, it takes one more
check-in. This timing has to be tried on a real tag.

Taps come from Europa and Callisto only, and not in battery saver mode. I found no tap report in Ganymede's
firmware, so it gets no tap event. Buttons on a tag's phone page work for every tag that runs an app.

**After a restart** the queue is empty, but the values are stored. At startup every template tag is
compared with the picture it last got, and redrawn if it is behind.

## MQTT topics

The prefix is a setting, `shelfkit` by default.

| Topic | Holds |
|---|---|
| `shelfkit/status` | `online` / `offline` (last will) |
| `shelfkit/tag/B0CD/availability` | `online` / `offline`, from `status.py` |
| `shelfkit/tag/B0CD/state` | JSON: `battery`, `voltage`, `rssi`, `temperature`, `last_seen`, `firmware`, `screen`, `picture` (waiting, sent, shown, failed) |
| `shelfkit/tag/B0CD/values` | JSON: the template's current values |
| `shelfkit/tag/B0CD/image` | PNG of what the tag was last sent |
| `shelfkit/tag/B0CD/event` | not retained: `{"event_type": "tap"}`, `{"event_type": "button", "button": "took"}` |
| `shelfkit/tag/B0CD/set` | in: `{"title": "Milk", "price": 1.29}`, optional `"_urgent": true` |
| `shelfkit/tag/B0CD/set/title` | in: one value as plain text, for Gladys scenes and simple devices |
| `shelfkit/tag/B0CD/refresh` | in: draw and send again |

- State, availability and discovery are retained, because Gladys has no "I just started" message that I found.
  Discovery is also sent again on `homeassistant/status` = `online`. Forgetting a tag clears its retained topics.
- Retained messages on `set` and `refresh` are ignored, so a reconnect never replays an old command.
- Template fields become entities by type: text, number, switch, select, date. Home Assistant's text entity
  stops at 255 characters; the `set` topic takes the full 500.
- "Checking in" depends only on the server's status, so it can report a silent tag while the tag's
  other entities are unavailable.

## Webhooks

**Out:** Settings › Smart home › Add webhook: address, which events, which tags, **Send a test**.

```json
{"event": "tap", "tag": {"id": "B0CD", "name": "Kitchen", "shelf": "Pantry"}, "at": "2026-12-25T18:04:11+01:00", "data": {}}
```

Events: `tap`, `button`, `silent`, `back`, `battery_low`, `picture_shown`, `picture_failed`. Signed with
HMAC-SHA256 in `X-ShelfKit-Signature`; three tries. This gives alerts through ntfy, n8n or Home Assistant without a broker.
Home Assistant answers 200 to unknown webhook ids too, so the test can only say "delivered".

**In:** `POST /hook/<token>` with `{"tags": ["B0CD"], "values": {"title": "Milk"}}`. Its own path, like
`/tag/`, so a reverse proxy can forward it without the admin page. A token can be limited to certain tags.
The existing `/api/templates/values` stays; the Templates screen's "Connect" example switches to the new call.

## Links

| Source | How | Set up |
|---|---|---|
| Home Assistant | `GET /api/states` once a minute: all values and the search list in one call, no new package | address + long-lived access token |
| MQTT topic | subscribe, optional path into the JSON | the broker from step 1 |
| Web address | JSON over GET, every 15 minutes or slower, optional path and saved API token | per link |

- A linked field is read-only in the popout until unlinked. A set from outside is refused with that reason.
- If the source goes away the tag keeps the last value. After an hour Fleet says "Kitchen temp is not
  updating", because e-paper looks current forever.
- With several tags selected, one link applies to all of them.

## Safety

- **Never reachable from outside:** flashing, firmware updates, factory reset, id, radio settings, deleting. The inbox
  has no code for them.
- MQTT is off until set up. Broker password and tokens are kept like the AI keys: plain text in the state database, never sent
  back to the page. TLS is a tick box.
- **Apps share nothing until ticked** per app, since `meds` holds medicine names. Template values are
  shared, with a switch per template. The screen picture is left out for tags whose app is not shared.
- The admin page has no password and listens on the whole network. This plan does not fix that; it should be
  its own small task, ideally before step 2.

## Steps

Each step works by itself and can ship by itself.

1. **Devices over MQTT.** Bus, status, uid, pacer, inbox, MQTT, discovery, the Smart home tab with *Test connection*.
   *Done when* a tag shows up in Home Assistant with every item of the table above, a tap starts an automation, and
   setting a field changes the tag. Then the same tag in Gladys. Ask sagacis to try it.
2. **Webhooks**, both ways.
3. **Links**, Home Assistant first, then MQTT topic and web address.
4. **Apps.** Tick *Share with smart home*: buttons, text inputs and settings become entities, using what the SDK
   already declares. `set_config()` replaces all settings today, so a single-field update is added. New in the SDK:
   `tag.emit("pill_taken")`, and a `"link"` setting type so app settings get the same picker.
5. **Maybe later:** choose a tag's template from Home Assistant, `notify` as a message on a tag, a HACS integration, a Gladys
   external integration.

**Tests**, plain scripts as now: `integrations_test.py` with a fake MQTT client and a local HTTP server. Cases: the
discovery message, rename and forget, retained commands ignored, the pacer with a fake clock, a dead broker
not slowing `note()`, signatures, a refused token, a link losing its source. A Gladys check runs its parsing rules on our message.

**Docs:** a new `Documentation/integrations.md` with one page each for Home Assistant and Gladys, the README, both skills and
AGENTS.md.

## To decide

Decided: devices first plus Home Assistant links, 15 minutes, and a permanent id per tag.

1. **Order:** devices first (recommended, sagacis can test it) or links first (the nicer everyday feature)?
2. **15 minutes** between pictures from outside: right default?
3. **uid:** fine to add a permanent id per tag?

## Checked, and not checked

Read on 2026-12-25: Home Assistant's [MQTT](https://www.home-assistant.io/integrations/mqtt/),
[event](https://www.home-assistant.io/integrations/event.mqtt/), [text](https://www.home-assistant.io/integrations/text.mqtt/) and
[webhook trigger](https://www.home-assistant.io/triggers/webhook/) pages and its [REST API](https://contributors.home-assistant.io/core/internals/rest-api/);
Gladys's [discovery source](https://github.com/GladysAssistant/Gladys/tree/master/server/services/mqtt/lib/homeAssistant),
[forum announcement](https://community.gladysassistant.com/t/mqtt-integration-du-protocole-home-assistant-discovery/10344) and
[scenes](https://gladysassistant.com/docs/scenes/intro/); [paho-mqtt](https://pypi.org/project/paho-mqtt/).

The messages were checked with Home Assistant 2026.12.3's own validation code and Gladys's own parser, and sent through a real broker.
Not tried in a running Home Assistant or Gladys, or with a real tag. Older Gladys versions may read less than the current source does.

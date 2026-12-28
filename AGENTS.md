# ShelfKit: notes for AI agents

ShelfKit puts its own firmware on used e-paper shelf labels ("tags") and drives them from a small
Python web server. USB radio sticks or boards ("hubs") on the PC relay pictures, commands and firmware
updates. The owner runs it at home on Windows, with real hardware attached.

## Control the running server: the `shelfkit` MCP

Use the `shelfkit_*` tools to look at or control tags and hubs. Start with `shelfkit_status`.

| Tool | For |
|---|---|
| `shelfkit_status`, `shelfkit_tag_detail`, `shelfkit_fleet_power`, `shelfkit_hub_log`, `shelfkit_list_firmware`, `shelfkit_integrations` | looking; changes nothing |
| `shelfkit_tag_action` | service label, check-in interval, wireless firmware update (`ota`), NFC link, cancel queue |
| `shelfkit_hub_ping`, `shelfkit_hub_send` | talking to a hub |
| `shelfkit_flash_serial` | flashing an AX8052 board by cable |
| `shelfkit_restart_server` | loading changed server code |

- The server must be running (`start.cmd`, http://127.0.0.1:8765). The tools say so when it is not.
- A change reaches a tag at its next check-in, which can take minutes. Every picture costs battery.
- **Flashing, wiping, changing ids and pushing to tags touch real hardware: only when the user asks.**
- Tools missing? The server is `ShelfKit-Server/shelfkit/mcp_server.py` (stdio, standard library only).
  `.mcp.json` registers it for Claude Code; other clients need the same command in their own settings.

## Boards

| Name | What | Chip | Firmware (`ShelfKit-Firmware/`) | Talks to |
|---|---|---|---|---|
| **Europa** | tag, Vusion 2.6" black/white/red, 152×296 | AX8052F143 | `jupiter/europa` | Galileo |
| **Callisto** | tag, Vusion 2.2" (US, 915 MHz) black/white/red, 104×212 | AX8052F143 | `jupiter/callisto` (Europa's sources) | Galileo (US band) |
| **Ganymede** | tag, V300 7.4" + yellow, 800×480 | EFR32FG22 | `jupiter/ganymede` | Juno |
| **Io** | tag, G1 4.4" (no working driver yet) | CC2510 | `jupiter/io` | Voyager |
| **Saturn** | SoluM tags (skeleton) | ZBS243 | `saturn/zbs243` | Juno |
| **Galileo** | hub, 868 or 915 MHz (a setting) | AX8052F143 | `probes/galileo` | Europa, Callisto |
| **Juno** | hub, USB stick, 2.4 GHz 802.15.4 | CC2531 | `probes/juno` | Ganymede |
| **Voyager**, **Mariner** | hubs for Io, never run | RP2350, CC2510 | `probes/…` | Io |
| **Hubble** | USB power meter | CH552T | `telescopes/hubble` | measures any board |
| **AXSDB** | AX8052 debug/flash adapter, or a Raspberry Pi's own pins (`axsdb.py --gpio`) | RP2350 | `telescopes/axsdb` | AX8052 targets over the debug wire |

Planets are manufacturers, moons are tag models, probes are hubs, telescopes are tools. Status, pins and
how to flash each board: `Documentation/fleet/<name>.md`. Tags are named by a 4-digit hex id, like `B0CD`.

## Where things are

| Path | What |
|---|---|
| `ShelfKit-Server/shelfkit/` | the server: `app.py` (core), `webapp.py` (HTTP API, listed at the top), `static/` (web page) |
| `ShelfKit-Server/shelfkit/inkservices/`, `inklayout/` | the app system and its screen language |
| `ShelfKit-Server/shelfkit/integrations/` | Home Assistant and Gladys (MQTT), linked fields: `Documentation/integrations.md` |
| `ShelfKit-Server/inkapps/` | the apps themselves |
| `ShelfKit-Firmware/common/shelflink/`, `common/shelfkey/` | the radio protocol shared by all tags and hubs; a tag's lock: `Documentation/wireless-security.md` |
| `ShelfKit-Firmware/tooling/` | build, flash and update scripts |
| `install.sh`, `ShelfKit-Server/shelfkit/updates.py` | the installer for Linux, and updates from the page that use it |
| `ShelfKit-Server/shelfkit/hub_types.py` | the kinds of hub Add hub offers: `Documentation/hub/README.md` |
| `Demo/` | the demo in the browser, with simulated tags and hubs: `Demo/README.md` |
| `Release/` | built firmware, not in git |
| `Documentation/` | everything else; the index is at the end of `README.md` |

**Load the matching skill first** (`.agents/skills/<name>/SKILL.md`):
- `shelfkit-fleet`: anything about a board, or before building or flashing
- `axsem-expert`: any AX8052 firmware (Europa, Galileo)
- `shelfkit-apps`: apps, layouts and their screens

## Commands

```
setup.cmd                                                      check this PC; --install gets what is missing
.venv\Scripts\python.exe ShelfKit-Server\tests\smoke.py        server test; the others are tests\*_test.py
.venv\Scripts\python.exe ShelfKit-Firmware\tooling\build-all.py --targets ganymede --no-record --out <folder>
```

Tests are plain scripts, not pytest, and need no hardware. On Linux it is `.venv/bin/python`.

## Rules

- Test builds use `--no-record` and their own `--out` folder. Without them a build takes the next version
  number and replaces the files in `Release/`.
- An update must not break an install: keep what is stored, older firmware, open pages and apps working, or bring the step that
  converts them. The rules are in `README.md` (Making a release); `tests/upgrade_test.py` checks them against the last release.
- `version.json` on `main` is the only build counter: forks and branches build with `--no-record`.
- A recorded build gets a line in `Documentation/version-history.md`: what changed, made on which commit, in git with which.
- Never restore `version.json` or `build-log.md` from git: tags in use carry those numbers.
- Never send a `-full-` image over the air or through the serial bootloader. It is for a first flash only.
- A hub and its tags must keep the same radio settings (band and profile): change them together.
- Addresses in the page are relative (`api/state`, not `/api/state`): it also runs under `/shelfkit`.
- Commands to a tag go through `App._send_frame`/`_send_batch`: those seal them when the tag is locked. The key exchange must stay
  the same in `common/shelfkey/tagkey.c` and `shelfkit/tagkeys.py`.
- 868/915 MHz is a setting of Europa, Callisto and Galileo. `build-all.py --band eu|us` sets the default.
- The server parses the hub's log lines, so keep their format.
- `ShelfKit-Server/data/` is the owner's live database, with API keys in it. Never print its settings;
  use another database (`--db`) for tests.
- Update the docs and the skill when you change what they describe. Commit or push only when asked.

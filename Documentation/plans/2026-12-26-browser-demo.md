# Plan: a ShelfKit demo in the browser

**Status:** built and online, 2026-12-26; only trying it on real phones is left. It is at https://beatskip.github.io/ShelfKit/. Building it yourself: [Demo/README.md](../../Demo/README.md).

| Works in | First start | Second start | App on a tag, phone page |
|---|---|---|---|
| Chromium 160 | 5.8 s | 4.3 s | yes; also after the service worker was stopped |
| Firefox 162 | 6.3 s | 5.8 s | yes |
| WebKit 27.2 (Playwright's, on Windows) | 5.9 s | 4.2 s | yes |

On a PC, with the files on the same PC, so without download time. The server answers in about 4 ms.
**Still to try:** a real iPhone and Android phone over a mobile connection (the browser's own slow-down does not
reach the worker Python runs in), and how much GitHub Pages compresses: the site is 16.9 MB unpacked.

A public page on GitHub Pages where anybody can use ShelfKit without hardware: the real web page, a
shelf of simulated tags, and everything you do kept in your own browser.

## Goals

- Try it in one click: no install, account or hardware.
- The real thing, not a mock-up: the same page, apps, templates, layouts and queue as at home.
- Show what makes e-paper tags different: they check in now and then, a full refresh flashes, a small
  change doesn't.
- What you change is still there after a reload. **Reset demo** starts over.
- It keeps up with ShelfKit by itself. A demo that needs its own version of every feature goes stale.

Not goals: driving real tags from the browser, sharing a demo between people or devices, accounts,
simulating the radio itself.

## Approaches

| | What it is | For | Against |
|---|---|---|---|
| **A. The real server in the browser (chosen)** | ShelfKit's Python runs in WebAssembly (Pyodide) in a Web Worker, with simulated hubs and tags on its serial ports | One code base; apps, templates, the Develop editor and the phone pages really work; new features come along | About 9 MB on the first visit, and some seconds to start |
| B. The page with a made-up server in JavaScript | Answers for every `/api` request written again in JavaScript | Small and fast | Every feature built twice; apps and layouts are Python, so those would be fake or missing |
| C. Recorded | Screens and answers captured once | Least work | Nothing you do has a real effect, so no use for "persistence" |

## What the probe showed

The server of `19a34fe`, **unmodified**, in Pyodide 314.0.8 (Python 3.14, Pillow 12.2) under Node:

| | |
|---|---|
| Start Pyodide and Pillow | 2.3 s |
| Import the server; start `App` with its database and the apps | 1.4 s; 0.1 s |
| `GET /api/state`, `GET /api/inkapps` | 4 ms, 15 ms |
| Put the pill app on a tag, including drawing it | 0.5 s |
| Two pictures through the real queue to simulated Europas | both `done` |
| Templates, layout render, app preview, phone page, diagnostics | all 200 |
| Database after this | 0.9 MB |
| First download, compressed: Pyodide 6.3 MB, Pillow 1.0 MB, server and apps 1.7 MB (can be trimmed) | about 9 MB |

Times are from Node on a PC, without the download. **Not tried yet:** a real browser, a phone, Safari,
saving to browser storage, Ganymede and Callisto, and locking. The probe skipped the "are you locked?"
question, which a simulated tag has to answer.

**Threads** were the risk: the server starts them everywhere and Pyodide has none. The probe replaces
`Thread`, `Timer`, `Event`, `Condition` and `sleep` with versions that take turns: whoever waits lets the
others run. No special browser feature is needed for it.

## How it works

```
 page (the normal index.html, app.js ...)  +  the shelf (new)
      | fetch /api/...  <img src="/api/...">  /tag/<ID>
 service worker: passes those requests on, serves the files
      |
 Web Worker: Pyodide
      webapp.Handler, called without a socket
      App, AppHost, templates, integrations       <- the real code
      simulated hubs  <-> simulated tags          <- new
      SQLite files --- saved to IndexedDB
```

- **Requests.** A service worker catches `/api` and `/tag`, so the 150 or so addresses in the page's
  scripts stay as they are. The build only rewrites the links to files, because the site lives under
  `/ShelfKit/`.
- **Simulated hub.** Speaks the hub's line protocol (`P V Q U S B N O F`) and prints the same log lines, so
  the server's own parsing and the Logs screen are real.
- **Simulated tag.** Takes the frames, unpacks the planes and shows *exactly what arrived*. It keeps its
  battery, interval, power mode, radio profile, NFC link, firmware version and key, and reports them in its
  check-ins like the firmware does. Partial refresh follows the same checksum rule, and locking uses
  `tagcrypto.py`. The start is there: `FakeHub`, and the tags in `partial_test.py` and `tagkeys_test.py`.
- **Time.** The clock is the real one, so medicine times and dates are right. A simulated transfer takes no
  real time: the few seconds it "uses" are borrowed and paid back by holding the clock still.
- **Loops** that never end (heartbeat, app timers, linked fields) become ticks. That may need small changes
  in the server: the body of a loop as its own function. No other server changes are planned.

## What a visitor sees

A bar at the top: *"Demo: simulated tags, everything stays in this browser"*, with **Reset demo** and
**Get ShelfKit**. The normal page below it, plus a **shelf** that folds in and out:

```
+- Virtual shelf ------------------------- Speed: [demo] real --+
|  [ 21.4 C ]   [ Pills  ]   [ SALE 2.49 ]   [  Weather 7.4"  ]  |
|   B0CD 92%     4F97 lock    3BD7 US         6C87               |
|   next check-in in 12 s     [Tap] [Check in now] [Take away]   |
+----------------------------------------------------------------+
```

- **Tap** is a phone on the tag: it opens the phone page in a phone frame, as an NFC tap does.
- **Take away** puts a tag out of range, to see "not heard" and a waiting queue. **Bring back** ends it.
- A full refresh flashes, shortened to about 3 s; a partial one just changes.
- Speed *demo*: a check-in every 20 to 30 s instead of 5 minutes. *Real*: the tag's own interval.

## The standard setup

| Tag | Shows | There to show |
|---|---|---|
| Europa 2.6" "Kitchen" | temperature template | partial refresh, variables |
| Europa "Medicine" | meds app | a tap that changes the screen |
| Europa "Pills" | pill app | locked to this ShelfKit |
| Europa "Desk" | weather app | live data, app settings |
| Europa "Hallway" | hello app | battery almost empty |
| Europa "Shed" | an old picture | not heard for two days, a command waiting |
| Europa, older firmware | service label | a firmware update that really goes through |
| Callisto 2.2", 2x | price template | the US band, another size |
| Ganymede 7.4", 2x | week menu; meeting room | four colours |
| Europa, unknown | its start screen | the *Link / Not mine* card, then locking |

Three hubs: Galileo EU, Galileo US and Juno. Two shelves with names. Thirty days of made-up battery and
check-in history, so Diagnostics has something to show.

## Persistence

- The databases (the server's and each app's), edited apps and what the simulated tags hold, in IndexedDB.
  Saved shortly after a change and when the page is hidden.
- One tab at a time runs the demo (Web Locks). A second one says so and can take over; two would overwrite
  each other.
- A newer demo keeps your data: the database already upgrades itself. If that fails, it says so and offers
  a reset; it never wipes by itself.
- **Download / open a backup** as one file: Safari may delete a site's data after seven days without a visit,
  and any browser can when space runs out. The page asks the browser to keep it (`storage.persist()`).

## What can't work, and says so

| Part | In the demo |
|---|---|
| Weather | live from Open-Meteo, straight from the browser; sample data when that fails |
| MQTT, Home Assistant, Gladys, outgoing webhooks | screens visible, connecting is off, with a link to the docs |
| AI chats | off: the demo must not ask for API keys. Editing apps by hand works |
| Flashing by cable, GPIO, installing apps from git | off, with one line why |
| Restart server | reloads the demo |

Nothing you type leaves the browser; only the weather request goes out, with the place you set.

## Files

- `Demo/`: `build.py`, `sim/` (threads, hub, tags, the standard setup), the service worker, the
  worker, and the shelf's page parts.
- `.github/workflows/demo.yml`: build, test, publish. It publishes at a **release**, and by hand, so the demo
  is always a released ShelfKit.
- Pyodide in a fixed version, served from the site itself: no third party, and no surprise updates.

GitHub Pages has a soft limit of 100 GB a month: about 10,000 first visits. Returning visitors have it cached.

## Steps

Each ends with something that works.

1. **It runs in a browser.** Worker, service worker, the real page, one hub, two Europas. Check Chrome,
   Firefox, Safari and a phone. *This is where the plan can still fail; go on only when start time and
   Safari are acceptable.* **Done, except on real phones.**
2. **Tags that behave.** All models, battery, firmware updates, partial refresh, locking, the stray tag. **Done.**
3. **The shelf.** Tap, take away, check in now, speed, refresh animation, the phone frame. **Done.**
4. **Standard setup and persistence.** Example data, saving, reset, backup, one tab at a time. **Done.**
   The weather app is on the Desk tag (it is made for 2.6"), and a week menu on one Ganymede.
5. **Finish.** Notices for what is off, loading screen, small screens, keyboard use, trimming the download. **Done**;
   the first download is 9 MB.
6. **Publish.** Workflow, Pages switched on, link in the README and the repository's *Website* field. **Done.**

## Checks

- The simulation runs in normal Python too, so `ShelfKit-Server/tests/demo_test.py` can walk through the
  standard setup without a browser: every tag gets its screen, pixel for pixel what the server sent.
- A headless browser in the workflow: open, push a template, wait for the tag, reload, still there, reset.
  Publishing only happens when that passes.
- A server change that breaks the demo then fails at the next release, before it is online.

## Risks

| Risk | Answer |
|---|---|
| Start-up feels long, mostly on phones | loading screen that shows the seeded shelf as a picture straight away; trim fonts and unused modules; cached after the first time |
| A lock held across a wait stops everything, as there is only one thread | the test walk above; fix that spot in the server |
| Service workers are off in some private windows | say so; the page can't work without |
| Python or Pillow differs from a normal install | the workflow runs in the same Pyodide the visitor gets |
| Somebody takes the demo for a hosted service | the bar at the top, and nothing asks for a password or key |

## Open

- The repository has no licence. Not needed for the demo, but visitors who like it will ask what they may do
  with it.

Sources: [Pyodide's limits](https://pyodide.org/en/stable/usage/wasm-constraints.html),
[its file systems](https://pyodide.org/en/stable/usage/file-system.html),
[GitHub Pages limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits),
[browser storage and eviction](https://developer.mozilla.org/en-US/docs/Web/API/Storage_API/Storage_quotas_and_eviction_criteria),
[Open-Meteo's terms](https://open-meteo.com/en/terms) (free for non-commercial sites, with attribution).

# The browser demo

ShelfKit's own server, running in the visitor's browser (Pyodide) with simulated hubs and tags. Online at
https://beatskip.github.io/ShelfKit/. Why and how: [the plan](../Documentation/plans/2026-12-26-browser-demo.md).

```
python Demo/build.py --serve        build Demo/dist and serve it at http://127.0.0.1:8770/ShelfKit/
python ShelfKit-Server/tests/demo_test.py     the simulation in normal Python, without a browser
node Demo/check.cjs [url]           the demo in a headless browser; needs the playwright package
```

| | |
|---|---|
| `sim/world.py` | ties the simulated tags and hubs to the server; what a page or a test calls |
| `sim/tag.py`, `hub.py`, `lock.py` | a tag and a hub, as their firmware behaves; a tag's side of the key exchange |
| `sim/setup.py`, `release.py` | the standard setup: tags, shelves, templates and history; made-up firmware files to update to |
| `sim/turns.py` | threads that take turns, on a clock of their own |
| `web/` | service worker (passes requests on), worker (runs Python and saves), and the bar and shelf on the page |
| `build.py` | makes the site; takes only server files that are in git |
| `.github/workflows/demo.yml` | tests and publishes it: at each release, or by hand under *Actions* |

**What a visitor changes** is kept in their browser (IndexedDB `shelfkit-demo`): only files that differ from what
came with the demo, so a newer demo still brings its own apps. *Your demo* in the bar has a backup and a reset.

**Never let the simulation use the real `inkapps/` or `data/` folder**: apps keep their data there. `World` works on
the copy it is given, and `demo_test.py` fails when the owner's files change.

**A new command or log line** in the hub or tag firmware that the server depends on also needs a place in `hub.py` or
`tag.py`. When that is missing, the job stays in the queue and `demo_test.py` shows it.

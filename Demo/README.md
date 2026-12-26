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
| `sim/` | the simulated hubs and tags, threads that take turns, and `World`, which ties them to the server |
| `web/` | service worker (passes requests on), worker (runs Python), and the bar and shelf on the page |
| `build.py` | makes the site; takes only server files that are in git |
| `.github/workflows/demo.yml` | tests and publishes it: at each release, or by hand under *Actions* |

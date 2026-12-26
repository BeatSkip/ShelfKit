/* Starts the demo: the service worker, the web worker with ShelfKit's server in it, and then the
 * normal page's own scripts, which find a server as usual. Also the shelf at the bottom. */
"use strict";
(() => {
  const BASE = new URL(".", document.currentScript.src).pathname;
  const SCRIPTS = JSON.parse(document.currentScript.dataset.scripts);
  const OPEN_KEY = "shelfkit-demo-shelf";
  const make = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  // ── the bar at the top, and the start ─────────────────────────────────────
  const bar = make("div", "demo-bar");
  bar.append(make("strong", "", "Demo"), make("span", "", "Simulated tags. Everything stays in this browser."));
  const link = make("a", "", "Get ShelfKit");
  link.href = "https://github.com/BeatSkip/ShelfKit";
  const licenses = make("a", "", "Licences");
  licenses.href = `${BASE}licenses.txt`;
  bar.append(link, licenses);
  document.body.prepend(bar);

  const cover = make("div", "demo-cover");
  cover.setAttribute("role", "status");
  const step = make("p", "", "Starting");
  cover.append(make("h1", "", "ShelfKit demo"), step,
    make("p", "demo-small", "The first visit downloads about 9 MB. After that it starts from your browser's cache."));
  document.body.append(cover);
  const failed = (text) => {
    step.textContent = `The demo could not start: ${text}`;
    cover.classList.add("failed");
  };

  const worker = new Worker(`${BASE}worker.js`, { type: "module" });
  worker.onerror = (event) => failed(event.message || "this browser can't run it");
  worker.onmessage = async ({ data }) => {
    if (data.kind === "step") step.textContent = data.text;
    if (data.kind === "failed") failed(data.text);
    if (data.kind === "shelf") drawShelf(data.tags);
    if (data.kind === "ready") {
      for (const src of SCRIPTS) {
        await new Promise((done, fail) => {
          const script = make("script");
          script.src = src;
          script.onload = done;
          script.onerror = () => fail(new Error(`${src} did not load`));
          document.body.append(script);
        }).catch((err) => failed(err.message));
      }
      if (!cover.classList.contains("failed")) cover.remove();
    }
  };

  function connect() {
    const { port1, port2 } = new MessageChannel();
    worker.postMessage({ kind: "port" }, [port1]);
    navigator.serviceWorker.controller.postMessage("demo-port", [port2]);
  }

  async function start() {
    if (!navigator.serviceWorker) throw new Error("it needs service workers, which are off here (a private window?)");
    navigator.serviceWorker.addEventListener("message", (event) => {
      if (event.data === "demo-need-port") connect();
    });
    await navigator.serviceWorker.register(`${BASE}sw.js`);
    if (!navigator.serviceWorker.controller) {
      await Promise.race([
        new Promise((done) => navigator.serviceWorker.addEventListener("controllerchange", done, { once: true })),
        new Promise((done) => setTimeout(done, 4000)),
      ]);
    }
    if (!navigator.serviceWorker.controller) {      // a forced reload goes round the service worker
      if (sessionStorage.getItem("demo-reloaded")) throw new Error("the service worker did not take over");
      sessionStorage.setItem("demo-reloaded", "1");
      return location.reload();
    }
    sessionStorage.removeItem("demo-reloaded");
    navigator.serviceWorker.addEventListener("controllerchange", connect);
    connect();
    worker.postMessage({ kind: "start", base: location.origin + BASE });
  }
  start().catch((err) => failed(err.message));

  // ── the shelf ─────────────────────────────────────────────────────────────
  const shelf = make("details", "demo-shelf");
  shelf.open = (localStorage.getItem(OPEN_KEY) || (innerWidth < 700 ? "closed" : "open")) === "open";
  shelf.addEventListener("toggle", () => localStorage.setItem(OPEN_KEY, shelf.open ? "open" : "closed"));
  const row = make("div", "demo-tags");
  shelf.append(make("summary", "", "Virtual shelf"), row);
  document.body.append(shelf);
  const cards = new Map();

  function card(tag) {
    const box = make("section", "demo-tag"), glass = make("canvas"), name = make("strong"), text = make("span");
    const button = make("button", "", "Check in now");
    glass.width = tag.h;                // the label hangs sideways: the panel's top is on its right
    glass.height = tag.w;
    glass.setAttribute("role", "img");
    button.type = "button";
    button.addEventListener("click", () => worker.postMessage({ kind: "check-in", id: tag.id }));
    box.append(glass, name, text, button);
    row.append(box);
    return { glass, name, text, button, drawn: -1 };
  }

  function drawShelf(tags) {
    for (const tag of tags) {
      if (!cards.has(tag.id)) cards.set(tag.id, card(tag));
      const c = cards.get(tag.id);
      c.name.textContent = `${tag.name} (${tag.id})`;
      c.text.textContent = tag.next_s ? `checks in in ${tag.next_s} s` : "checking in";
      c.glass.setAttribute("aria-label", `The screen of ${tag.name}`);
      if (c.drawn === tag.drawn) continue;
      const first = c.drawn < 0;
      c.drawn = tag.drawn;
      paint(c.glass, tag);
      if (!first && tag.how === "full" && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
        c.glass.classList.remove("flash");
        void c.glass.offsetWidth;       // starts the animation again
        c.glass.classList.add("flash");
      }
    }
  }

  /* The planes as they came over the air: one bit per pixel, 0 = ink. */
  function paint(glass, { w, h, bw, red }) {
    const ctx = glass.getContext("2d"), image = ctx.createImageData(h, w), px = new Uint32Array(image.data.buffer);
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        const at = y * w + x, mask = 0x80 >> (at & 7);
        const ink = !(red[at >> 3] & mask) ? 0xff2a21b8 : !(bw[at >> 3] & mask) ? 0xff24211f : 0xffe3ebec;
        px[(w - 1 - x) * h + y] = ink;  // a quarter turn back
      }
    }
    ctx.putImageData(image, 0, 0);
  }
})();

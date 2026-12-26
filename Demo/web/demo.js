/* Starts the demo: the service worker, the web worker with ShelfKit's server in it, and then the
 * normal page's own scripts, which find a server as usual. Also the bar and the virtual shelf. */
"use strict";
(() => {
  const me = document.currentScript, BASE = new URL(".", me.src).pathname, VERSION = new URL(me.src).search;
  const SCRIPTS = JSON.parse(me.dataset.scripts);
  const OPEN_KEY = "shelfkit-demo-shelf", TAKE_KEY = "shelfkit-demo-take", LOCK = "shelfkit-demo";
  const root = document.documentElement;
  const make = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    if (tag === "button") node.type = "button";
    return node;
  };
  const button = (text, act, className) => {
    const node = make("button", className, text);
    node.addEventListener("click", act);
    return node;
  };
  const link = (text, href) => { const node = make("a", "", text); node.href = href; return node; };
  let worker = null;
  const tell = (kind, data, move) => worker?.postMessage({ kind, ...data }, move || []);

  // ── the bar at the top ────────────────────────────────────────────────────
  const bar = make("div", "demo-bar"), note = make("span", "", "Simulated tags. What you do stays in this browser.");
  note.setAttribute("role", "status");
  const menu = make("details", "demo-menu"), list = make("div");
  const pick = make("input");
  pick.type = "file";
  pick.accept = ".zip";
  pick.hidden = true;
  pick.addEventListener("change", async () => {
    const file = pick.files[0];
    pick.value = "";
    if (!file || !confirm("Open this backup? It replaces everything in the demo now. Only open a backup you made "
      + "yourself or trust: it can contain apps.")) return;
    const bytes = await file.arrayBuffer();
    tell("open", { bytes }, [bytes]);
  });
  list.append(
    button("Download a backup", () => tell("backup")),
    button("Open a backup", () => pick.click()),
    button("Reset demo", () => {
      if (confirm("Reset the demo? Your tags, templates, apps and settings go back to how they were at the start.")) tell("reset");
    }),
    link("Licences and credits", `${BASE}licenses.txt`), pick);
  menu.append(make("summary", "", "Your demo"), list);
  document.addEventListener("click", (event) => { if (!menu.contains(event.target) || event.target.closest(".demo-menu div")) menu.open = false; });
  menu.addEventListener("keydown", (event) => { if (event.key === "Escape") { menu.open = false; menu.firstChild.focus(); } });
  bar.append(make("strong", "", "Demo"), note, menu, link("Get ShelfKit", "https://github.com/BeatSkip/ShelfKit"));
  document.body.prepend(bar);

  // ── the cover: starting, failed, or open somewhere else ───────────────────
  const cover = make("div", "demo-cover"), title = make("h1", "", "ShelfKit demo"), step = make("p", "", "Starting");
  const small = make("p", "demo-small", "The first visit downloads about 9 MB. After that your browser has most of it.");
  const choices = make("div", "demo-choices");
  step.setAttribute("role", "status");
  cover.append(title, make("div", "demo-dots"), step, small, choices);
  document.body.append(cover);
  function stop(text, ...buttons) {
    step.textContent = text;
    small.hidden = true;
    choices.replaceChildren(...buttons);
    cover.classList.add("stopped");
    if (!cover.isConnected) document.body.append(cover);
  }
  const failed = (text) => {
    cover.classList.add("failed");
    stop(`The demo could not start: ${text}`, button("Try again", () => location.reload()),
      button("Reset demo", async () => {
        if (!confirm("Reset the demo? What you made in it is lost.")) return;
        worker?.terminate();
        await new Promise((done) => { const gone = indexedDB.deleteDatabase("shelfkit-demo"); gone.onsuccess = gone.onerror = gone.onblocked = done; });
        location.reload();
      }));
  };

  // ── ShelfKit's server ─────────────────────────────────────────────────────
  const heard = {
    step: ({ text }) => { step.textContent = text; },
    failed: ({ text }) => failed(text),
    shelf: ({ tags }) => drawShelf(tags),
    reload: () => location.reload(),
    stopped: () => stopped?.(),
    saved: ({ ok }) => {
      note.textContent = ok ? "Simulated tags. What you do stays in this browser."
        : "Your browser can't save this: it is gone when you close the page.";
      note.classList.toggle("bad", !ok);
    },
    backup({ bytes }) {
      const a = link("", URL.createObjectURL(new Blob([bytes], { type: "application/zip" })));
      a.download = `shelfkit-demo-${new Date().toISOString().slice(0, 10)}.zip`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    },
    "not-opened": () => alert("That file is not a backup of this demo. Nothing was changed."),
    async ready({ realPace }) {
      pace.value = realPace ? "real" : "demo";
      for (const src of SCRIPTS) {
        await new Promise((done, fail) => {
          const script = make("script");
          script.src = src;
          script.onload = done;
          script.onerror = () => fail(new Error(`${src} did not load`));
          document.body.append(script);
        }).catch((err) => failed(err.message));
      }
      if (!cover.classList.contains("stopped")) cover.remove();
      navigator.storage?.persist?.();
    },
  };
  let stopped = null;

  function connect() {
    if (!worker || !navigator.serviceWorker.controller) return;
    const { port1, port2 } = new MessageChannel();
    tell("port", {}, [port1]);
    navigator.serviceWorker.controller.postMessage("demo-port", [port2]);
  }

  async function start() {
    if (!navigator.serviceWorker) throw new Error("it needs service workers, which are off here (a private window?)");
    navigator.serviceWorker.addEventListener("message", (event) => { if (event.data === "demo-need-port") connect(); });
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
    worker = new Worker(`${BASE}worker.js${VERSION}`, { type: "module" });
    worker.onerror = (event) => failed(event.message || "this browser can't run it");
    worker.onmessage = ({ data }) => heard[data.kind](data);
    connect();
    tell("start", { base: location.origin + BASE });
    document.addEventListener("visibilitychange", () => { if (document.hidden) tell("save"); });
  }

  // ── one tab at a time: two would overwrite each other ─────────────────────
  const others = "BroadcastChannel" in window ? new BroadcastChannel(LOCK) : null;
  const here = () => { sessionStorage.setItem(TAKE_KEY, "1"); location.reload(); };
  let release = null;
  others?.addEventListener("message", async ({ data }) => {
    if (data !== "give-up" || !release) return;
    if (worker) {
      await Promise.race([new Promise((done) => { stopped = done; tell("stop"); }), new Promise((done) => setTimeout(done, 5000))]);
    }
    location.reload();      // that lets go of the lock, and stops ShelfKit's page from asking on
  });
  const hold = (options) => new Promise((got, no) => {
    navigator.locks.request(LOCK, options, (lock) => {
      got(!!lock);
      return lock ? new Promise((done) => { release = done; }) : undefined;
    }).catch(no);
  });
  async function begin() {
    if (navigator.locks) {
      let mine = await hold({ ifAvailable: true });
      if (!mine) {                          // a reload: the page before this one may still be going
        await new Promise((done) => setTimeout(done, 700));
        mine = await hold({ ifAvailable: true });
      }
      if (!mine && !sessionStorage.getItem(TAKE_KEY)) {
        return stop("The demo is already open in another tab.", button("Use it here", here));
      }
      sessionStorage.removeItem(TAKE_KEY);
      if (!mine) {
        others?.postMessage("give-up");
        await hold({ signal: AbortSignal.timeout(8000) }).catch(() => hold({ steal: true }));
      }
    }
    await start();
  }
  begin().catch((err) => failed(err.message));

  // ── the virtual shelf ─────────────────────────────────────────────────────
  const shelf = make("section", "demo-shelf"), head = make("div", "demo-shelf-head"), row = make("div", "demo-tags");
  shelf.setAttribute("aria-label", "Virtual shelf");
  const fold = button("Virtual shelf", () => setOpen(row.hidden), "demo-fold");
  const pace = make("select"), paceLabel = make("label", "demo-pace", "Check-ins ");
  for (const [value, text] of [["demo", "every 20 s"], ["real", "as set on each tag"]]) {
    const option = make("option", "", text);
    option.value = value;
    pace.append(option);
  }
  pace.addEventListener("change", () => tell("pace", { real: pace.value === "real" }));
  paceLabel.append(pace);
  function setOpen(open) {
    row.hidden = !open;
    paceLabel.hidden = !open;
    fold.setAttribute("aria-expanded", open);
    localStorage.setItem(OPEN_KEY, open ? "open" : "closed");
  }
  head.append(fold, paceLabel);
  shelf.append(head, row);
  setOpen((localStorage.getItem(OPEN_KEY) || (innerWidth < 700 ? "closed" : "open")) === "open");
  document.body.append(shelf);
  new ResizeObserver(() => root.style.setProperty("--demo-shelf", `${shelf.offsetHeight}px`)).observe(shelf);
  const cards = new Map();

  function card(id) {
    const c = { glass: make("canvas"), name: make("strong"), text: make("span", "demo-says"), drawn: -1, turn: -1 };
    const box = make("section", "demo-tag"), buttons = make("div", "demo-buttons");
    c.open = button("", () => showTag(id, false), "demo-glass");
    c.open.append(c.glass);
    c.carry = button("", () => tell("carry", { id, away: !c.tag.away }));
    c.now = button("Check in", () => tell("check-in", { id }));
    buttons.append(button("Tap", () => showTag(id, true)), c.now, c.carry);
    box.append(c.open, c.name, c.text, buttons);
    row.append(box);
    return c;
  }

  function drawShelf(tags) {
    for (const tag of tags) {
      if (!cards.has(tag.id)) cards.set(tag.id, card(tag.id));
      const c = cards.get(tag.id);
      c.tag = { ...c.tag, ...tag };             // the planes only come along when they are new
      c.name.textContent = tag.name;
      const when = tag.next_s > 90 ? `${Math.round(tag.next_s / 60)} min` : `${tag.next_s} s`;
      c.text.textContent = `${tag.id}, ` + (tag.away ? "out of reach" : tag.next_s ? `checks in in ${when}` : "checking in")
        + (tag.locked ? ", locked" : "");
      c.carry.textContent = tag.away ? "Bring back" : "Take away";
      c.now.disabled = tag.away;
      c.open.setAttribute("aria-label", `Look closer at ${tag.name} (${tag.model} ${tag.id})`);
      if (c.drawn !== tag.drawn || c.turn !== tag.turn) {
        const flash = c.drawn >= 0 && c.drawn !== tag.drawn && tag.how === "full";
        Object.assign(c, { drawn: tag.drawn, turn: tag.turn });
        for (const glass of looking === tag.id ? [c.glass, big] : [c.glass]) {
          paint(glass, c.tag);
          if (flash && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
            glass.classList.remove("flash");
            void glass.offsetWidth;             // starts the animation again
            glass.classList.add("flash");
          }
        }
      }
    }
    for (const [id, c] of cards) {              // a new id: another card
      if (!tags.some((t) => t.id === id)) { c.open.parentNode.remove(); cards.delete(id); }
    }
  }

  /* As it came over the air. Three colours: two planes, one bit per pixel, 0 = ink. Four colours:
   * one frame in two halves, two bits per pixel. */
  const BLACK = 0xff24211f, WHITE = 0xffe3ebec, RED = 0xff2a21b8, YELLOW = 0xff2fb9e8;
  const FOUR = [BLACK, WHITE, YELLOW, RED];
  function paint(glass, { w, h, colours, bw, red, turn }) {
    const wide = turn & 1 ? h : w;
    glass.width = wide;
    glass.height = turn & 1 ? w : h;
    const ctx = glass.getContext("2d"), image = ctx.createImageData(glass.width, glass.height);
    const px = new Uint32Array(image.data.buffer), half = bw.length;
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        const at = y * w + x;
        let ink;
        if (colours === 4) {
          const byte = at >> 2;
          ink = FOUR[((byte < half ? bw[byte] : red[byte - half]) >> (6 - 2 * (at & 3))) & 3];
        } else {
          const mask = 0x80 >> (at & 7);
          ink = !(red[at >> 3] & mask) ? RED : !(bw[at >> 3] & mask) ? BLACK : WHITE;
        }
        const to = turn === 0 ? at : turn === 1 ? (w - 1 - x) * wide + y
          : turn === 2 ? (h - 1 - y) * wide + (w - 1 - x) : x * wide + (h - 1 - y);
        px[to] = ink;
      }
    }
    ctx.putImageData(image, 0, 0);
  }

  // ── a closer look, with or without a phone on it ──────────────────────────
  const look = make("dialog", "demo-look"), big = make("canvas"), lookTitle = make("h2"), lookText = make("p");
  const phone = make("div", "demo-phone"), page = make("iframe");
  let looking = null;
  page.title = "The phone";
  phone.append(page);
  const side = make("div", "demo-look-side"), tap = button("Tap with a phone", () => showTag(looking, true));
  side.append(lookTitle, lookText, big, tap);
  look.append(button("Close", () => look.close(), "demo-close"), side, phone);
  look.setAttribute("aria-labelledby", lookTitle.id = "demo-look-title");
  look.addEventListener("close", () => { looking = null; page.removeAttribute("src"); });
  look.addEventListener("click", (event) => { if (event.target === look) look.close(); });
  document.body.append(look);
  function showTag(id, tapped) {
    const { tag } = cards.get(id);
    looking = id;
    lookTitle.textContent = tag.name;
    lookText.textContent = `${tag.model} ${id}, ${tag.colours === 4 ? "black, white, yellow and red" : "black, white and red"}`;
    paint(big, tag);
    phone.hidden = !tapped;
    tap.hidden = tapped;
    if (tapped) {
      if (!tag.away) tell("tap", { id });       // the tag itself reports the tap
      page.src = `${BASE}tag/${id}`;            // and the phone opens the link in its chip
    }
    if (!look.open) look.showModal();
  }
})();

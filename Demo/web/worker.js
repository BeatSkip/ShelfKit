/* Runs ShelfKit's Python server (Demo/sim/world.py) in Pyodide, and keeps its files in IndexedDB. */
const VERSION = self.location.search;
const say = (kind, data) => self.postMessage({ kind, ...data });
const plain = (proxy) => { const out = proxy.toJs({ dict_converter: Object.fromEntries }); proxy.destroy(); return out; };
let py = null, world = null, ask = null, seen = "", running = false;
const early = [];       // asked before the server runs
const drawn = new Map();                // tag -> what the page has of its glass

// ── the files between visits: path -> bytes, or null for one that was removed ──
const done = (request) => new Promise((ok, no) => {
  request.onsuccess = () => ok(request.result);
  request.onerror = () => no(request.error);
});
async function files(mode, use) {
  const open = indexedDB.open("shelfkit-demo", 1);
  open.onupgradeneeded = () => open.result.createObjectStore("files");
  const db = await done(open);
  try {
    const change = db.transaction("files", mode), out = await use(change.objectStore("files"));
    if (mode === "readwrite") {
      await new Promise((ok, no) => { change.oncomplete = ok; change.onabort = change.onerror = () => no(change.error); });
    }
    return out;
  } finally { db.close(); }
}
const saved = () => files("readonly", async (store) => {
  const [names, data] = await Promise.all([done(store.getAllKeys()), done(store.getAll())]);
  return names.map((name, i) => [name, data[i]]);
});

let unsaved = {}, saving = Promise.resolve(), saveAt = Infinity;
function save() {
  saveAt = Date.now() + 30000;          // the tags' check-ins alone: now and then is enough
  if (!running) return saving;
  Object.assign(unsaved, plain(world.changes()));
  saving = saving.then(async () => {
    const now = unsaved;
    unsaved = {};
    if (!Object.keys(now).length) return;
    try {
      await files("readwrite", (store) => { for (const name in now) store.put(now[name] ?? null, name); });
      say("saved", { ok: true });
    } catch (err) {
      unsaved = { ...now, ...unsaved };
      say("saved", { ok: false, text: String(err) });
    }
  });
  return saving;
}

// ── the start ──────────────────────────────────────────────────────────────
/* A web request of an app. In a worker it may wait for the answer, and Python has to. */
function get(url) {
  const request = new XMLHttpRequest();
  request.open("GET", url, false);
  request.timeout = 5000;
  request.send();
  if (request.status !== 200) throw new Error(`${request.status}`);
  return request.responseText;
}

async function start(base) {
  say("step", { text: "Loading Python" });
  const { loadPyodide } = await import(`./pyodide/pyodide.mjs${VERSION}`);
  py = await loadPyodide({ indexURL: new URL("./pyodide/", import.meta.url).href });
  const [zip, before] = await Promise.all([
    fetch(new URL(`./shelfkit.zip${VERSION}`, import.meta.url)).then((r) => r.arrayBuffer()),
    saved(),
    py.loadPackage("pillow", { messageCallback() {} }),
  ]);
  say("step", { text: before.length ? "Putting your tags back" : "Hanging up the tags" });
  py.unpackArchive(zip, "zip", { extractDir: "/srv" });
  py.globals.set("base", base);
  py.globals.set("get", get);
  const putBack = py.runPython(`
import json, sys, urllib.parse
sys.path[:0] = ["/srv", "/srv/ShelfKit-Server"]
from sim.world import World

def fetch(url, params=None, timeout=10.0):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    try:
        return json.loads(get(url))
    except Exception:
        if "open-meteo.com" in url:
            from sim.setup import forecast
            print("Open-Meteo can't be reached: the demo shows made-up weather")
            return forecast()
        raise ValueError(f"no answer from {url}") from None

lambda name, data: World.put_back("/srv", name, None if data is None else data.to_bytes())`);
  for (const [name, data] of before) putBack(name, data ?? undefined);
  world = py.runPython(`World(base, "/srv", fetch=fetch)`);
  py.globals.set("world", world);
  ask = py.runPython(`lambda method, path, headers, body: world.request(method, path, json.loads(headers), bytes(body.to_py()))`);
  running = true;
  for (const [event, port] of early.splice(0)) answer(event, port);
  saveAt = Date.now() + 1000;
  setInterval(tick, 250);
  say("ready", { realPace: world.real_pace });
}

function tick() {
  if (!running) return;
  world.tick();
  shelf();
  if (Date.now() >= saveAt) save();
}

function shelf() {
  const tags = plain(world.shelf()), now = JSON.stringify(tags);
  if (now === seen) return;
  seen = now;
  for (const tag of tags) {
    if (drawn.get(tag.id) === tag.drawn) continue;
    drawn.set(tag.id, tag.drawn);
    [tag.bw, tag.red] = plain(world.glass(parseInt(tag.id, 16)));
  }
  say("shelf", { tags });
}

// ── what the page asks ─────────────────────────────────────────────────────
function answer({ data }, port) {
  if (!running) return void early.push([{ data }, port]);
  const { id, method, path, headers, body } = data;
  if (path.startsWith("/api/admin/restart")) {        // here that is a reload
    save().then(() => say("reload"));
    return port.postMessage({ id, status: 200, headers: { "Content-Type": "application/json" }, body: '{"ok": true}' });
  }
  try {
    const [status, head, out] = plain(ask(method, path, JSON.stringify(headers), new Uint8Array(body)));
    port.postMessage({ id, status, headers: head, body: out });
  } catch (err) {
    console.error(path, err);
    port.postMessage({ id, status: 500, headers: { "Content-Type": "application/json" },
                       body: JSON.stringify({ error: String(err).trim().split("\n").pop() }) });
  }
  if (method === "POST") soon();
}
const soon = () => { saveAt = Math.min(saveAt, Date.now() + 1000); };

const actions = {
  "check-in": ({ id }) => world.check_in(parseInt(id, 16), false),
  tap: ({ id }) => world.check_in(parseInt(id, 16), true),
  carry: ({ id, away }) => world.carry(parseInt(id, 16), away),
  pace: ({ real }) => world.set_pace(real),
};

async function backup() {
  const bytes = py.runPython(`
import io, zipfile
def pack(names, blobs):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        gone = [n for n, b in zip(names, blobs) if b is None]
        z.writestr("shelfkit-demo.json", json.dumps({"v": 1, "gone": gone}))
        for n, b in zip(names, blobs):
            if b is not None:
                z.writestr(n, bytes(b))
    return out.getvalue()
lambda names, blobs: pack(names.to_py(), [None if b is None else b for b in blobs.to_py()])`);
  await save();
  const kept = await saved();
  return plain(bytes(kept.map(([name]) => name), kept.map(([, data]) => data ?? undefined)));
}

async function open(data) {
  const read = py.runPython(`
import io, zipfile
def unpack(data):
    from pathlib import PurePosixPath
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        gone = json.loads(z.read("shelfkit-demo.json"))["gone"]
        out = {n: z.read(n) for n in z.namelist() if n != "shelfkit-demo.json"} | {n: None for n in gone}
    if "ShelfKit-Server/data/tags.json" not in out or not all(
            n.startswith(("ShelfKit-Server/data/", "ShelfKit-Server/inkapps/")) and ".." not in PurePosixPath(n).parts
            for n in out):
        raise ValueError("not a backup of the demo")
    return out
lambda data: unpack(data.to_bytes())`);
  const all = plain(read(new Uint8Array(data)));
  running = false;
  await saving;
  await files("readwrite", (store) => { store.clear(); for (const name in all) store.put(all[name] ?? null, name); });
}

self.onmessage = async ({ data, ports }) => {
  if (data.kind === "start") {
    try {
      await start(data.base);
    } catch (err) {
      console.error(err);
      say("failed", { text: String(err).trim().split("\n").pop() });
    }
  } else if (data.kind === "port") {
    ports[0].onmessage = (event) => answer(event, ports[0]);
  } else if (data.kind === "save") {
    save();
  } else if (data.kind === "stop") {
    await save();
    running = false;
    say("stopped");
  } else if (data.kind === "reset") {
    running = false;
    await saving;
    await files("readwrite", (store) => store.clear());
    say("reload");
  } else if (data.kind === "backup") {
    say("backup", { bytes: await backup() });
  } else if (data.kind === "open") {
    try {
      await open(data.bytes);
      say("reload");
    } catch (err) {
      say("not-opened");
    }
  } else if (actions[data.kind] && running) {
    actions[data.kind](data);
    shelf();
    soon();
  }
};

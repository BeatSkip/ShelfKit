/* Runs ShelfKit's Python server (Demo/sim/world.py) in Pyodide. */
import { loadPyodide } from "./pyodide/pyodide.mjs";

const say = (kind, data) => self.postMessage({ kind, ...data });
let world = null, ask = null, seen = "";

async function start(base) {
  say("step", { text: "Loading Python" });
  const py = await loadPyodide({ indexURL: new URL("./pyodide/", import.meta.url).href });
  const [zip] = await Promise.all([
    fetch(new URL("./shelfkit.zip", import.meta.url)).then((r) => r.arrayBuffer()),
    py.loadPackage("pillow", { messageCallback() {} }),
  ]);
  say("step", { text: "Starting ShelfKit" });
  py.unpackArchive(zip, "zip", { extractDir: "/srv" });
  py.globals.set("base", base);
  world = py.runPython(`
import sys
sys.path[:0] = ["/srv", "/srv/ShelfKit-Server"]
from pathlib import Path
from sim.world import World
Path("/srv/ShelfKit-Server/data").mkdir(exist_ok=True)
World(base, "/srv/ShelfKit-Server/data/shelfkit.db")`);
  py.globals.set("world", world);
  ask = py.runPython(`
import json
lambda method, path, headers, body: world.request(method, path, json.loads(headers), bytes(body.to_py()))`);
  setInterval(tick, 250);
  say("ready", {});
}

function tick() {
  world.tick();
  shelf();
}

function shelf() {
  const list = world.shelf(), tags = list.toJs({ dict_converter: Object.fromEntries });
  list.destroy();
  const now = JSON.stringify(tags);
  if (now === seen) return;
  seen = now;
  for (const tag of tags) {
    const planes = world.glass(parseInt(tag.id, 16));
    [tag.bw, tag.red] = planes.toJs();
    planes.destroy();
  }
  say("shelf", { tags });
}

function answer({ data }, port) {
  const { id, method, path, headers, body } = data;
  try {
    const result = ask(method, path, JSON.stringify(headers), new Uint8Array(body));
    const [status, head, out] = result.toJs({ dict_converter: Object.fromEntries });
    result.destroy();
    port.postMessage({ id, status, headers: head, body: out });
  } catch (err) {
    console.error(path, err);
    port.postMessage({ id, status: 500, headers: { "Content-Type": "application/json" },
                       body: JSON.stringify({ error: String(err).trim().split("\n").pop() }) });
  }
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
  } else if (data.kind === "check-in") {
    world.check_in(parseInt(data.id, 16), true);
    shelf();
  }
};

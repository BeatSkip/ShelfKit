"use strict";

// Run with: node tests/bulk_firmware_test.js
// "Update firmware" for several tags: each gets the newest file for its own board.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const app = fs.readFileSync(path.join(__dirname, "..", "shelfkit", "static", "app.js"), "utf8");
const section = (from, to) => {
  const start = app.indexOf(from);
  const end = app.indexOf(to, start);
  assert.ok(start >= 0 && end > start, from);
  return app.slice(start, end);
};
const context = vm.createContext({ state: null });
vm.runInContext(section("function compareBuilds", "function renderInspectorSummary")
  + section("function isTagFirmware", "// Fill the inspector's"), context);

const file = (name, board, build, ok = true) => ({ name, path: name, board, build, ok });
const tag = (hex, board, build, band = "eu") => ({ hex, board, band,
  fw: build ? { version: build.split("-")[0], build: Number(build.split("-")[1]) } : null });
const plan = (rows, firmware, queue = []) => {
  context.state = { firmware, queue };
  const p = context.firmwarePlan(rows);
  return JSON.parse(JSON.stringify({ todo: p.todo.map((t) => [t.row.hex, t.file.name]),
    current: p.current.map((r) => r.hex), queued: p.queued.map((r) => r.hex),
    missing: p.missing.map((r) => r.hex) }));
};
const release = [
  file("shelfkit-galileo-latest.hex", 0xa1, "1.2.0-99"),
  file("shelfkit-europa-full-latest.hex", 0x11, "1.2.0-99", false),
  file("shelfkit-europa-1.2.0-9.hex", 0x11, "1.2.0-9"),        // newest by date, not by version
  file("shelfkit-europa-latest.hex", 0x11, "1.2.0-85"),
  file("shelfkit-europa-us-latest.hex", 0x11, "1.2.0-86"),
  file("shelfkit-callisto-latest.hex", 0x14, "1.2.0-85"),
  file("shelfkit-ganymede-latest.hex", 0x13, "1.1.1-72"),
];

const mixed = plan([tag("0101", 0x11, "1.1.1-83"), tag("0102", 0x13, "1.1.0-70"),
  tag("0103", 0x14, "1.2.0-84", "us"), tag("0104", 0x11, null), tag("0105", null, "1.1.0-63"),
  tag("0106", 0x11, "1.1.1-83", "us")], release);
assert.deepEqual(mixed.todo, [
  ["0101", "shelfkit-europa-latest.hex"], ["0102", "shelfkit-ganymede-latest.hex"],
  ["0103", "shelfkit-callisto-latest.hex"], ["0104", "shelfkit-europa-latest.hex"],
  ["0105", "shelfkit-europa-latest.hex"], ["0106", "shelfkit-europa-us-latest.hex"]]);

const rest = plan([tag("0201", 0x11, "1.2.0-85"), tag("0202", 0x11, "1.2.0-100"),
  tag("0203", 0x12, "1.0.0-1"), tag("0204", 0x11, "1.1.1-83"), tag("0205", 0x11, "1.1.1-83")], release,
[{ addr: "0204", kind: "firmware", state: "pending" }, { addr: "0205", kind: "firmware", state: "done" }]);
assert.deepEqual(rest, { todo: [["0205", "shelfkit-europa-latest.hex"]],
  current: ["0201", "0202"], queued: ["0204"], missing: ["0203"] });

console.log("bulk firmware: ok");

"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const staticDir = path.join(__dirname, "..", "shelfkit", "static");
const source = fs.readFileSync(path.join(staticDir, "app.js"), "utf8");
const start = source.indexOf("const KIND_TEXT");
const end = source.indexOf("async function refreshFlash");
assert.ok(start >= 0 && end > start, "flash method section exists");
const context = vm.createContext({});
vm.runInContext(source.slice(start, end) + `
this.usesPort = flashUsesPort;
this.prefersFull = flashPrefersFull;
this.labels = METHOD_LABEL;
this.text = METHOD_TEXT;
this.onDebugWire = flashOnDebugWire;
this.isAxsdb = flashIsAxsdbDescription;
`, context);

assert.equal(context.usesPort("serial"), true);
assert.equal(context.usesPort("rp2350"), true);
assert.equal(context.usesPort("debugger"), false);
assert.equal(context.usesPort("gpio"), false);
assert.equal(context.prefersFull("gpio"), true);
assert.equal(context.labels.gpio, "Raspberry Pi GPIO");
assert.match(context.text.gpio, /header/i);
assert.equal(context.prefersFull("serial"), false);
assert.equal(context.prefersFull("debugger"), true);
assert.equal(context.prefersFull("rp2350"), true);
assert.equal(context.labels.rp2350, "RP2350 AXSDB");
assert.match(context.text.rp2350, /page/i);
assert.deepEqual(["rp2350", "gpio", "serial", "debugger"].map(context.onDebugWire), [true, true, false, false]);
assert.equal(context.isAxsdb("AXSDB debug wire bridge (COM16)"), true);
assert.equal(context.isAxsdb("ShelfKit AXSDB (RP2350)"), true);
assert.equal(context.isAxsdb("Voyager (RP2350) (COM8)"), false);

const html = fs.readFileSync(path.join(staticDir, "index.html"), "utf8");
assert.match(html, /name="flash-method" value="rp2350"/);
assert.match(html, /RP2350 AXSDB/);
assert.match(html, /id="flash-check" type="button" hidden/);
assert.match(html, /id="flash-method-gpio" hidden/);
assert.match(html, /id="flash-method-debugger"/);
assert.match(source, /flash-method-debugger"\)\.hidden = !flash\.axsdb\.offered/);
console.log("Flash UI method tests passed.");

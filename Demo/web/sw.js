/* The demo's server lives in a web worker of the page. This service worker hands it every request
 * for the server: /api/..., and the phone pages under /tag/. Everything else is a file. */
"use strict";
const BASE = new URL(self.registration.scope).pathname;
const SERVER = /^(api|tag|t|hook)\//;
let port = null, count = 0;
const waiting = new Map();

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("message", (event) => {
  if (event.data !== "demo-port") return;
  port = event.ports[0];
  port.onmessage = ({ data }) => { waiting.get(data.id)?.(data); waiting.delete(data.id); };
});

/* The browser stops an idle service worker, and the port is lost with it: ask for a new one. */
async function serverPort() {
  if (port) return port;
  for (const client of await self.clients.matchAll({ includeUncontrolled: true })) client.postMessage("demo-need-port");
  for (let i = 0; i < 100 && !port; i++) await new Promise((done) => setTimeout(done, 50));
  return port;
}

async function ask(request, path) {
  const server = await serverPort();
  if (!server) return new Response("The demo is not running. Open its main page first.", { status: 503 });
  const body = request.method === "POST" ? await request.arrayBuffer() : new ArrayBuffer(0);
  const headers = {};
  const type = request.headers.get("Content-Type");
  if (type) headers["Content-Type"] = type;
  const id = ++count;
  const answer = await new Promise((done) => {
    waiting.set(id, done);
    server.postMessage({ id, method: request.method, path, headers, body });
  });
  const where = answer.headers.Location;
  if (where) return Response.redirect(new URL(where, request.url), answer.status);
  delete answer.headers["Content-Length"];
  return new Response(answer.body, { status: answer.status, headers: answer.headers });
}

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) return;
  const path = url.pathname.startsWith(BASE) ? url.pathname.slice(BASE.length) : url.pathname.slice(1);
  if (SERVER.test(path)) event.respondWith(ask(event.request, `/${path}${url.search}`));
});

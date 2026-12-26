/* Opens the demo in a headless browser, as a visitor would.
 *   node check.cjs [url]            BROWSER=firefox|webkit for another one; needs the playwright package */
"use strict";
const playwright = require("playwright");
const url = process.argv[2] || "http://127.0.0.1:8770/ShelfKit/";
const failures = [];
const check = (name, ok, detail) => {
  console.log(`  ${ok ? "PASS" : "FAIL"} ${name}${ok || detail === undefined ? "" : `  <<< ${JSON.stringify(detail)}`}`);
  if (!ok) failures.push(name);
};

(async () => {
  const browser = await playwright[process.env.BROWSER || "chromium"].launch(
    process.env.CHROME ? { executablePath: process.env.CHROME } : {});
  const context = await browser.newContext();
  const page = await context.newPage(), errors = [], elsewhere = new Set();
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text().slice(0, 300)); });
  page.on("pageerror", (e) => errors.push(String(e)));
  context.on("request", (r) => { if (!r.url().startsWith(new URL(url).origin) && /^http/.test(r.url())) elsewhere.add(r.url()); });
  const ready = async (what) => {
    const from = Date.now();
    await page.waitForFunction(() => {
      const cover = document.querySelector(".demo-cover");
      return document.querySelector(".demo-bar") && (!cover || cover.classList.contains("failed"));
    }, null, { timeout: 120000 });
    const cover = await page.locator(".demo-cover").allInnerTexts();
    check(`${what} (${((Date.now() - from) / 1000).toFixed(1)} s)`, !cover.length, cover);
  };
  const api = (path, body) => page.evaluate(async ([p, b]) => {
    const r = await fetch(p, b ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b) } : {});
    return [r.status, await r.json()];
  }, [path, body]);
  const glass = (id) => page.locator(".demo-tag", { hasText: id }).locator("canvas").evaluate((c) => c.toDataURL());

  await page.goto(url);
  await ready("it starts");
  check("the server answers", (await api("/api/state"))[0] === 200);
  const before = await glass("4F97");
  const bound = await api("/api/inkapps/bind", { tag: "4F97", app: "pill" });
  check("an app goes on a tag", bound[0] === 200 && bound[1].ok, bound);
  await page.locator(".demo-tag", { hasText: "4F97" }).getByRole("button", { name: "Check in now" }).click();
  await page.waitForTimeout(5000);
  check("the tag shows it", (await glass("4F97")) !== before);
  const phone = await context.newPage();
  await phone.goto(`${url}tag/4F97`);
  check("a tap opens the phone page", (await phone.locator("h1").count()) > 0 && phone.url().includes("view"), phone.url());
  await phone.close();
  await page.reload();
  await ready("it starts again");
  check("no errors in the page", !errors.length, errors);
  check("nothing goes to another site", !elsewhere.size, [...elsewhere]);
  await browser.close();
  console.log(failures.length ? `\n${failures.length} failed` : "\nall passed");
  process.exit(failures.length ? 1 : 0);
})().catch((err) => { console.error(err); process.exit(1); });

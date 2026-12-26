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
  const elsewhere = new Set(), errors = [];
  // Firefox says this of every request that a reload cuts off
  const cutOff = (text) => /ServiceWorker intercepted the request and encountered an unexpected error/.test(text);
  const visitor = async (visit) => {          // each with a browser profile of their own
    const context = await browser.newContext();
    const page = await context.newPage();
    page.on("console", (m) => { if (m.type() === "error" && !cutOff(m.text())) errors.push(m.text().slice(0, 300)); });
    page.on("pageerror", (e) => errors.push(String(e)));
    page.on("response", async (r) => {
      if (r.status() >= 500) errors.push(`${r.status()} ${r.url()} ${(await r.text().catch(() => "")).slice(0, 300)}`);
    });
    context.on("request", (r) => { if (!r.url().startsWith(new URL(url).origin) && /^http/.test(r.url())) elsewhere.add(r.url()); });
    const ready = async (what) => {
      const from = Date.now();
      await page.waitForFunction(() => {
        const cover = document.querySelector(".demo-cover");
        return document.querySelector(".demo-bar") && (!cover || cover.classList.contains("stopped"));
      }, null, { timeout: 60000 });
      const cover = await page.locator(".demo-cover").allInnerTexts();
      check(`${what} (${((Date.now() - from) / 1000).toFixed(1)} s)`, !cover.length, cover);
    };
    const api = (path, body) => page.evaluate(async ([p, b]) => {
      const r = await fetch(p, b ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(b) } : {});
      return [r.status, await r.json()];
    }, [path, body]);
    const glass = (id) => page.locator(".demo-tag", { hasText: id }).locator("canvas").evaluate((c) => c.toDataURL());

    const card = (id) => page.locator(".demo-tag", { hasText: id });
    const press = (id, name) => card(id).getByRole("button", { name, exact: true }).click();
    const becomes = async (what, ready, seconds = 20) => {
      const end = Date.now() + seconds * 1000;
      while (!(await ready()) && Date.now() < end) await page.waitForTimeout(250);
      check(what, await ready());
    };
    page.setDefaultTimeout(15000);
    page.on("dialog", (d) => d.accept());
    await visit({ context, page, ready, api, glass, card, press, becomes });
  };

  const everything = async ({ page, ready, api, glass, card, press, becomes }) => {
    await page.goto(url);
    await ready("it starts");
    const state = (await api("/api/state"))[1];
    check("the standard setup", state.tags.length === 11 && state.others.length === 1, [state.tags.length, state.others]);
    const heard = page.getByText("10 of 11 tags checking in");
    await heard.waitFor().catch(() => {});
    check("all but the shed are checking in", await heard.isVisible(), (await page.locator("main").innerText()).slice(0, 80));
    check("the shed has its picture", (await glass("18F3")) !== (await glass("D15C")));
    const before = await glass("2A31");
    const bound = await api("/api/inkapps/bind", { tag: "2A31", app: "slogan" });
    check("an app goes on a tag", bound[0] === 200 && bound[1].ok, bound);
    await press("2A31", "Check in");
    await becomes("the tag shows it", async () => (await glass("2A31")) !== before);
    const pills = await glass("4F97");
    await press("4F97", "Tap");
    await page.frameLocator(".demo-phone iframe").getByText("Pill tracker").waitFor();
    await page.getByRole("button", { name: "Close", exact: true }).click();
    await becomes("a tap shows the phone page and changes the screen", async () => (await glass("4F97")) !== pills);
    await press("18F3", "Bring back");
    const shed = await glass("18F3");
    await becomes("back in reach, the shed gets its picture", async () => (await glass("18F3")) !== shed);
    const refused = await api("/api/ai/account", { key: "x" }).catch((e) => String(e));
    check("no keys here", refused[0] === 400 && /demo/i.test(refused[1].error), refused);
    errors.splice(0, errors.length, ...errors.filter((e) => !e.includes("400")));      // that one

    // the next visit
    const kept = [await glass("4F97"), await glass("18F3")];
    await page.waitForTimeout(2500);
    const [download] = await Promise.all([page.waitForEvent("download"),
      page.locator(".demo-menu summary").click().then(() => page.getByRole("button", { name: "Download a backup" }).click())]);
    const backup = await download.path();
    await page.reload();
    await ready("it starts again");
    await page.locator(".demo-tag").first().waitFor();
    check("with everything as it was", kept[0] === await glass("4F97") && kept[1] === await glass("18F3"));

    // reset, and the backup
    const loaded = () => page.waitForEvent("load", { timeout: 30000 });
    const menu = async (name) => { await page.locator(".demo-menu summary").click(); await page.getByRole("button", { name }).click(); };
    await Promise.all([loaded(), menu("Reset demo")]);
    await ready("reset");
    await page.locator(".demo-tag").first().waitFor();
    check("as at the start", (await card("18F3").innerText()).includes("out of reach") && kept[0] !== await glass("4F97"));
    await Promise.all([loaded(), page.locator(".demo-menu input").setInputFiles({
      name: "backup.zip", mimeType: "application/zip", buffer: require("fs").readFileSync(backup) })]);
    await ready("a backup opens");
    await page.locator(".demo-tag").first().waitFor();
    check("and brings it all back", kept[0] === await glass("4F97") && kept[1] === await glass("18F3"));
  };

  const twoTabs = async ({ context, page, ready }) => {
    await page.goto(url);
    await ready("another visitor");
    // two tabs
    const second = await context.newPage();
    await second.goto(url);
    await second.getByText("already open in another tab").waitFor();
    await second.getByRole("button", { name: "Use it here" }).click();
    await page.getByText("already open in another tab").waitFor();
    await second.locator(".demo-cover").waitFor({ state: "detached", timeout: 60000 });
    await second.locator(".demo-tag").nth(11).waitFor();
    check("a second tab can take over", (await second.locator(".demo-tag").count()) === 12);
    await second.close();
    await page.getByRole("button", { name: "Use it here" }).click();
    await page.waitForTimeout(500);
    await ready("and back");
  };

  const phone = async ({ page, ready, press }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    await page.goto(url);
    await ready("on a phone");
    await page.locator(".demo-fold").click();
    const wide = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    check("nothing sticks out", wide <= 0, wide);
    const top = (await page.locator("main").boundingBox()).y;
    check("the page starts at the top", top < 260, top);
    await press("4F97", "Tap");
    await page.frameLocator(".demo-phone iframe").getByText("Pill tracker").waitFor();
    await page.keyboard.press("Escape");
    check("Escape closes the phone", !(await page.locator("dialog[open]").count()));
  };

  await Promise.all([visitor(everything), visitor(twoTabs), visitor(phone)]);
  check("no errors in the page", !errors.length, errors);
  const strange = [...elsewhere].filter((u) => !u.startsWith("https://api.open-meteo.com/"));
  check("only the weather goes to another site", !strange.length, strange);
  await browser.close();
  console.log(failures.length ? `\n${failures.length} failed` : "\nall passed");
  process.exit(failures.length ? 1 : 0);
})().catch((err) => { console.error(err); process.exit(1); });

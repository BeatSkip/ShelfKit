/* Settings > Updates: the version that runs, a newer release on GitHub, and installing it
 * (shelfkit/updates.py). The notice in the sidebar comes from state.update.
 * Shares app.js's helpers ($, el, setText, getJSON, prefs, savePref). */
"use strict";

const upUi = {
  notice: $("update-notice"), noticeText: $("update-notice-text"),
  now: $("up-now"), latest: $("up-latest"), notes: $("up-notes"), notesText: $("up-notes-text"),
  link: $("up-link"), install: $("up-install"), check: $("up-check"), state: $("up-state"),
  auto: $("up-auto"),
};
let upInfo = null;
let upBusy = false;             // a request of ours is under way
let upWatch = null;             // the version an install we follow goes to

const upWhen = (at) => at ? new Date(at).toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" }) : "";

function upDraw() {
  const i = upInfo;
  if (!i) return;
  const main = i.channel === "main";
  const running = i.job?.state === "running";
  setText(upUi.now, main ? `The newest code, from after ${i.current || "the last release"}.`
    : i.current ? `ShelfKit ${i.current}` : "Unknown: this copy has no version.");
  setText(upUi.latest, !i.latest ? "Not looked up yet."
    : i.available ? `${i.latest.name}, from ${upWhen(i.latest.at)}.`
      : `${i.latest.version}, from ${upWhen(i.latest.at)}.${i.current && !main ? " You have it." : ""}`);
  upUi.notes.hidden = !i.latest?.notes;
  setText(upUi.notesText, i.latest?.notes || "");
  upUi.link.hidden = !i.latest;
  if (i.latest) upUi.link.href = i.latest.url;
  const target = main ? "main" : i.available;
  upUi.install.hidden = !target || (!!i.why_not && !running);
  upUi.install.disabled = running || upBusy;
  upUi.install.dataset.version = target || "";
  setText(upUi.install, main ? "Get the newest code" : `Install ${i.available || ""}`);
  upUi.check.disabled = running || upBusy;
  const failed = i.job?.state === "failed" ? i.job.error : i.last?.state === "failed" ? i.last.error : null;
  setClass(upUi.state, failed || i.error ? "warning" : "hint");
  setText(upUi.state, running ? `${i.job.step}…`
    : failed ? `The last update did not work: ${failed}`
      : i.error ? i.error
        : target && i.why_not ? i.why_not
          : i.last?.state === "done" ? `Updated to ${i.last.to} on ${upWhen(i.last.at * 1000)}.`
            : i.checked_at ? `Looked ${ageText(Date.now() / 1000 - i.checked_at)} ago.` : "");
}

async function upLoad() {
  try {
    upInfo = await getJSON("api/updates");
  } catch (err) {
    if (!upWatch) setText(upUi.state, `Couldn't reach the server: ${err.message}`);
    return false;
  }
  upUi.auto.checked = prefs.update_check !== false;
  upDraw();
  if (upInfo.job?.state === "running" && !upWatch) upFollow(upInfo.job.to);
  return true;
}

async function upPost(path, body) {
  const response = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const answer = await response.json();
  return { ok: response.ok, answer };
}

/** Follow an install through the restart, then load the new page. */
async function upFollow(version) {
  upWatch = version;
  let away = false;
  while (upWatch) {
    await new Promise((done) => setTimeout(done, 1500));
    if (!await upLoad()) {
      away = true;
      setClass(upUi.state, "hint");
      setText(upUi.state, "ShelfKit is restarting…");
      continue;
    }
    if (upInfo.job?.state === "running") continue;
    if (upInfo.job?.state === "failed" || upInfo.last?.state === "failed") break;
    if (upInfo.last?.state === "done" || away) { location.reload(); return; }
  }
  upWatch = null;
  upDraw();
}

upUi.check.addEventListener("click", async () => {
  upBusy = true;
  upUi.check.disabled = true;
  setClass(upUi.state, "hint");
  setText(upUi.state, "Asking GitHub…");
  try {
    ({ answer: upInfo } = await upPost("api/updates/check", {}));
  } catch (err) {
    toast(`Couldn't check for updates: ${err.message}`, "bad");
  }
  upBusy = false;
  upDraw();
});

upUi.install.addEventListener("click", async () => {
  const version = upUi.install.dataset.version;
  upBusy = true;
  upUi.install.disabled = true;
  let error = null;
  try {
    const { ok, answer } = await upPost("api/updates/install", { version });
    if (!ok) error = answer.error;
  } catch (err) {
    error = err.message;
  }
  upBusy = false;
  if (error) {
    toast(`Not updated: ${error}`, "bad");
    upDraw();
    return;
  }
  upFollow(version);
});

upUi.auto.addEventListener("change", () => savePref({ update_check: upUi.auto.checked }));

window.updatesShown = upLoad;
window.updateNotice = (version) => {        // app.js, with every state
  upUi.notice.hidden = !version;
  if (version) setText(upUi.noticeText, `Update to ${version}`);
};
upUi.notice.addEventListener("click", () => showSettingsTab("updates"));
if (screen === "settings" && settingsTab === "updates") upLoad();     // open before this file loaded

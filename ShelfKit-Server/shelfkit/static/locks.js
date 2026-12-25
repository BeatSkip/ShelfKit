"use strict";

// Locking tags to this ShelfKit (server: shelfkit/tagkeys.py): the cards that pop up, one per
// tag, when a hub hears a tag that is not ours, while keys are exchanged (with the code to
// compare) and when that failed; a tag's Lock section in the inspector; the recovery code in Settings.
// Shares app.js's globals ($, el, state, postJSON, queueCommand, toast, arm, ...).

const lockUi = {
  cards: $("newtag-cards"),
  section: $("inspector-lock"), state: $("inspector-lock-state"), button: $("inspector-lock-btn"),
  saved: $("keys-saved"), show: $("keys-show"), shown: $("keys-code"),
  use: $("keys-use"), input: $("keys-input"), msg: $("keys-msg"),
};
const LATER_KEY = "shelfkit.link-later";       // for this browser window only
const linkLater = new Set(JSON.parse(sessionStorage.getItem(LATER_KEY) || "[]"));
const linkHidden = new Set();                  // "locking" cards the owner put away
const NEW_CARDS = 3;                           // cards for new tags at once; the rest is a number
const FAILED_FOR_S = 3600;                     // how long a failed lock keeps its card
const linkCards = new Map();                   // tag id -> {node, sig}
const locking = new Set();                     // tags that were being locked at the last state
const failedSeen = new Set();                  // failed lock jobs whose card was closed
let lockSig = "";

const LOCK_TEXT = {
  old: "Its firmware is too old for a lock: update it to 1.2.0-92 or later first. Until then any ShelfKit in range can change it.",
  open: "Not locked: any ShelfKit in range can change this tag.",
  locked: "Locked: it only does what this ShelfKit tells it.",
  other: "Locked by another ShelfKit. If that was yours, enter its recovery code in Settings.",
  damaged: "Its key is damaged, so it refuses every change. Flash it again by cable.",
  lost: "It says it is not locked any more. If you did not reset it, lock it again.",
};
const STEP_TEXT = {
  new: "Waiting for the tag's next check-in.",
  wait: "Waiting for the tag's next check-in. That can take a few minutes; a tap with a phone is quicker.",
  start: "The tag is making its key. This takes about half a minute.",
  agree: "The tag is working out the key. This takes about half a minute.",
  compare: "Does the tag show the same code?",
  store: "Storing the key on the tag.",
};

/** One entry per tag that has something to say: being locked, not locked after all, or new. */
function linkSubjects() {
  const list = [];
  const busy = new Set();
  for (const [addr, info] of Object.entries(state.tag_info || {})) {
    const key = info.key;
    const hex = hex4(addr);
    if (key?.step == null) {
      linkHidden.delete(hex);
      if (locking.delete(hex) && key?.state === "locked") toast(`${hex} is locked to this ShelfKit`);
      continue;
    }
    locking.add(hex);
    busy.add(hex);
    if (key.code || !linkHidden.has(hex)) list.push({ hex, key });     // a code always shows
  }
  const failed = new Map();
  for (const job of state.queue || []) {
    if (job.kind === "lock") failed.set(job.addr, job);                // its last one counts
  }
  for (const [hex, job] of failed) {
    const locked = state.tag_info?.[String(parseInt(hex, 16))]?.key?.state === "locked";
    if (job.state === "failed" && job.age < FAILED_FOR_S && !busy.has(hex) && !locked
        && !failedSeen.has(job.id)) list.push({ hex, failed: job });
  }
  const fresh = (state.others || []).filter((x) => !x.ignored && !linkLater.has(x.id));
  for (const other of fresh.slice(0, NEW_CARDS)) list.push({ hex: other.id, other });
  if (fresh.length > NEW_CARDS) list.push({ hex: "more", more: fresh.length - NEW_CARDS });
  return list;
}

function signalText(rssi) {
  if (rssi == null) return "signal unknown";
  return `${rssi >= -65 ? "strong" : rssi >= -85 ? "fair" : "weak"} signal (${rssi} dBm)`;
}

function linkButton(label, cls, action) {
  const button = el("button", cls, label);
  button.type = "button";
  button.addEventListener("click", async () => {
    for (const other of button.parentNode?.children || []) other.disabled = true;
    try {
      await action();
    } catch (err) {
      toast(err.message, "bad");
    }
    for (const card of linkCards.values()) if (card.node.contains(button)) card.sig = "";
    if (state) renderLocks();
  });
  return button;
}

async function linkTag(hex) {
  const reply = await postJSON("/api/tags/add", { id: hex, lock: true });
  if (!reply.queued) {
    toast(`${hex} is on your shelf, but not locked: its firmware is older than 1.2.0-92 or not known yet.`);
  }
  if (reply.state) render(reply.state);
}

async function compareCode(hex, match) {
  const reply = await postJSON(`/api/tags/${hex}/lock/code`, { match });
  if (!reply.result.ok) toast(reply.result.error, "bad");
  else if (!match) toast(`${hex} was not locked. Something else may be answering for it: try again closer to the hub.`, "bad");
  render(reply.state);
}

function putOff(...ids) {
  for (const id of ids) linkLater.add(id);
  sessionStorage.setItem(LATER_KEY, JSON.stringify([...linkLater]));
}

function fillCard(node, { hex, key, other, failed, more }) {
  const title = el("h2", "", more ? `${plural(more, "more new tag")} nearby` : `Locking ${hex}`);
  const text = el("p", "");
  const code = key?.code ? [el("p", "link-code", key.code)] : [];
  const actions = el("div", "row");
  if (more) {
    actions.append(linkButton("Later, all of them", "quiet", async () =>
      putOff(...state.others.filter((x) => !x.ignored).map((x) => x.id))));
  } else if (other) {
    title.textContent = `New tag: ${other.board_name || "unknown model"} ${hex}`;
    text.textContent = `A hub hears it with a ${signalText(other.rssi)}. Link it only if it is yours: `
      + "it could be your neighbour's."
      + (other.lockable ? " Linking also locks it to this ShelfKit." : "");
    actions.append(
      linkButton("Link", "primary", () => linkTag(hex)),
      linkButton("Not mine", "", async () => {
        const reply = await postJSON("/api/tags/ignore", { id: hex });
        render(reply.state);
      }),
      linkButton("Later", "quiet", async () => putOff(hex)));
  } else if (failed) {
    title.textContent = `${hex} is not locked`;
    text.textContent = `Locking it did not work: ${failed.error || "it stopped"}.`;
    actions.append(
      linkButton("Try again", "primary", async () => {
        const reply = await postJSON(`/api/tags/${hex}/lock`, {});
        if (reply.result && !reply.result.ok) throw new Error(reply.result.error);
        if (reply.state) render(reply.state);
      }),
      linkButton("Close", "quiet", async () => { failedSeen.add(failed.id); }));
  } else {
    text.textContent = STEP_TEXT[key.step] || "";
    if (key.code) {
      actions.append(
        linkButton("Yes, the same", "primary", () => compareCode(hex, true)),
        linkButton("No", "", () => compareCode(hex, false)));
    } else {
      actions.append(linkButton("Hide", "quiet", async () => { linkHidden.add(hex); }));
    }
  }
  node.classList.toggle("has-code", !!key?.code);
  node.setAttribute("aria-label", title.textContent);
  node.replaceChildren(title, ...(text.textContent ? [text] : []), ...code, actions);
}

/** A card per tag. A card keeps its place while others come and go, so that a "Yes" never
 *  slides under the pointer of another tag's; a new one is added at the end. */
function renderLinkCards() {
  const list = linkSubjects();
  const wanted = new Set(list.map((about) => about.hex));
  for (const [hex, card] of linkCards) {
    if (!wanted.has(hex)) {
      card.node.remove();
      linkCards.delete(hex);
    }
  }
  for (const about of list) {
    const { hex, key, other, failed, more } = about;
    const sig = JSON.stringify([key, failed?.id, more, other && [other.board, other.lockable,
      Math.round((other.rssi || 0) / 5)]]);
    let card = linkCards.get(hex);
    if (!card) {
      card = { node: el("section", "link-card"), sig: "" };
      linkCards.set(hex, card);
      lockUi.cards.append(card.node);
    }
    if (card.sig === sig) continue;
    const newCode = key?.code && !card.node.classList.contains("has-code");
    card.sig = sig;
    fillCard(card.node, about);
    if (newCode && !lockUi.cards.matches(":hover, :focus-within")) card.node.scrollIntoView({ block: "nearest" });
  }
  lockUi.cards.hidden = !linkCards.size;
}

function renderLockSection() {
  const key = inspected && (state.tag_info || {})[String(parseInt(inspected, 16))]?.key;
  if (!key) return;
  const jobs = (state.queue || []).filter((job) => job.addr === inspected && job.state === "pending");
  const leaving = jobs.some((job) => job.kind === "unlock");
  const sig = JSON.stringify([inspected, key, leaving]);
  if (sig === lockSig) return;
  lockSig = sig;
  setText(lockUi.state, leaving ? "Unlocks at its next check-in."
    : key.step ? `Being locked. ${STEP_TEXT[key.step] || ""}` : LOCK_TEXT[key.state] || "");
  const locked = key.state === "locked";
  lockUi.button.hidden = leaving || key.step != null || ["old", "damaged", "other"].includes(key.state);
  if (armed !== lockUi.button) setText(lockUi.button, locked ? "Unlock" : "Lock to this ShelfKit");
}

/** Called for every new state (app.js draw()). */
function renderLocks() {
  renderLinkCards();
  renderLockSection();
  const keys = state.keys || {};
  lockUi.saved.hidden = !keys.locked || keys.saved;
}
window.renderLocks = renderLocks;

lockUi.button.addEventListener("click", () => {
  const hex = inspected;
  const key = (state.tag_info || {})[String(parseInt(hex, 16))]?.key;
  if (key?.state === "locked") {
    arm(lockUi.button, "Press again to unlock", () =>
      queueCommand(hex, "unlock", {}, `${hex} unlocks at its next check-in`, lockUi.button));
  } else {
    linkHidden.delete(hex);
    queueCommand(hex, "lock", {}, `${hex} gets locked at its next check-in`, lockUi.button);
  }
});

lockUi.show.addEventListener("click", async () => {
  try {
    const { code } = await getJSON("/api/keys/recovery");
    setText(lockUi.shown, code);
    lockUi.shown.hidden = false;
  } catch (err) {
    setText(lockUi.msg, err.message.startsWith("403")
      ? "Only the computer ShelfKit runs on shows this code." : err.message);
  }
});

lockUi.use.addEventListener("click", async () => {
  try {
    const reply = await postJSON("/api/keys/recovery", { code: lockUi.input.value });
    setText(lockUi.msg, reply.ok
      ? "Accepted. Each locked tag is recognised at its next change." : reply.error);
    if (reply.ok) lockUi.input.value = "";
  } catch (err) {
    setText(lockUi.msg, err.message.startsWith("403")
      ? "Only the computer ShelfKit runs on takes this code." : err.message);
  }
});

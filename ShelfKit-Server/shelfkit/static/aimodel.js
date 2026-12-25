"use strict";

/* The model and effort picker in an AI chat box (Templates and Develop). Loaded after app.js.
 *
 *   aiModel(slot, ai)    show the picker in `slot`; ai is what the server says it uses:
 *                        {provider, label, model, effort} or {error}
 *   aiModel.set(ai)      it changed elsewhere (Settings): update every picker
 *
 * One choice for both chats, kept by the server (/api/ai/choose), so it is also what Settings
 * shows. The menu has a tab with the starred models (also kept by the server), one per service,
 * and a search through all of them; Ctrl+1 to Ctrl+9 pick from the list. Each change is announced as an "ai-choice" event on document, with `ai` as detail.
 */
(function () {
  const EFFORTS = { low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Max" };
  const svg = (cls, body, attrs) => `<svg class="${cls}" viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" ${attrs}>${body}</svg>`;
  const LINE = 'fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width=';
  const STAR = svg("ai-icon", '<path d="M12 3.6l2.6 5.3 5.8.8-4.2 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8-4.2-4.1 5.8-.8z"/>', `${LINE}"1.8"`);
  const CHECK = svg("ai-icon ai-check", '<path d="M5 12.5l4.5 4.5L19 7.5"/>', `${LINE}"2"`);
  const FIND = svg("ai-icon", '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>', `${LINE}"1.8"`);
  const CLAUDE = svg("ai-mark claude", '<path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6L5.6 18.4"/>', `${LINE}"2.2"`);
  const MISTRAL = svg("ai-mark mistral", '<path d="M3 4h4v4h4v4h2V8h4V4h4v16h-4v-8h-4v4h-2v-4H7v8H3z"/>', 'fill="currentColor"');
  const ANTIGRAVITY = svg("ai-mark antigravity", '<path d="M12 3.5L4.5 20.5l4-2.5 3.5-8 3.5 8 4 2.5z"/>', 'fill="currentColor"');
  const OTHER = svg("ai-mark", '<path d="M12 3.5l2.2 6.3 6.3 2.2-6.3 2.2L12 20.5l-2.2-6.3L3.5 12l6.3-2.2z"/>', `${LINE}"1.8"`);
  // a badge tells the services apart that share a mark: a plan has none, a key has API
  const MARKS = { "claude-code": [CLAUDE], anthropic: [CLAUDE, "API"], vibe: [MISTRAL], mistral: [MISTRAL, "API"],
    antigravity: [ANTIGRAVITY], openai: [OTHER, "OA"], deepseek: [OTHER, "DS"] };

  function mark(service) {
    const [icon, badge] = MARKS[service] || [OTHER];
    return `<span class="ai-badged">${icon}${badge ? `<span class="ai-badge" aria-hidden="true">${badge}</span>` : ""}</span>`;
  }

  const WORDS = { deepseek: "DeepSeek", glm: "GLM", zai: "Z.ai" };
  const slots = new Set();
  let menu = null;              // the open menu's element
  let opener = null;
  let data = null;              // /api/ai/choices

  async function api(path, body) {
    const response = await fetch(path, body === undefined ? { cache: "no-store" }
      : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const answer = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(answer.error || response.statusText);
    return answer;
  }

  /** "claude-opus-5-6" as people say it: "Opus 5.6". Unknown names stay as they are. */
  function modelName(id) {
    const m = /^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$/.exec(id);
    if (m) return `${m[1][0].toUpperCase()}${m[1].slice(1)} ${m[2]}${m[3] ? `.${m[3]}` : ""}`;
    if (id === "default") return "Default model";
    // Vibe's names: "deepseek-v4-1-flash" is "DeepSeek V4.1 Flash"
    if (/^(mistral|ministral|magistral|devstral|codestral|deepseek|zai|gemini)-/.test(id)) {
      return id.replace(/(\d)-(?=\d{1,2}(-|$))/g, "$1.").split("-")
        .map((w) => WORDS[w] || w[0].toUpperCase() + w.slice(1)).join(" ");
    }
    return id.replace(/^gpt-/, "GPT-");
  }

  function draw(slot) {
    const ai = slot._ai;
    const sig = JSON.stringify(ai);
    if (slot._sig === sig) return;         // a redraw would take the focus from the button
    slot._sig = sig;
    if (ai.error) {
      const link = el("a", null, "Set one up");
      link.href = "#settings";
      link.addEventListener("click", (event) => { event.preventDefault(); window.openAiSettings(); });
      const why = ai.error.replace(/: (add|switch) .*$/, "");
      const note = el("span", "hint", `${why[0].toUpperCase()}${why.slice(1)}. `);
      note.append(link);
      slot.replaceChildren(note);
      return;
    }
    const button = el("button", "quiet ai-model");
    button.type = "button";
    button.innerHTML = mark(ai.provider);
    button.append(el("span", "ai-model-name", modelName(ai.model)));
    if (ai.effort) button.append(el("span", "ai-model-effort", EFFORTS[ai.effort] || ai.effort));
    button.title = `${ai.label}, ${ai.model}`;
    button.setAttribute("aria-label", `Model: ${modelName(ai.model)}${ai.effort ? `, reasoning: ${EFFORTS[ai.effort]}` : ""}`);
    button.setAttribute("aria-haspopup", "dialog");
    button.setAttribute("aria-expanded", "false");
    button.addEventListener("click", () => (menu ? close() : open(button)));
    slot.replaceChildren(button);
  }

  function set(ai) {
    for (const slot of slots) {
      if (!slot.isConnected) { slots.delete(slot); continue; }
      slot._ai = ai;
      draw(slot);
    }
    document.dispatchEvent(new CustomEvent("ai-choice", { detail: ai }));
  }

  window.aiModel = function aiModel(slot, ai) {
    slots.add(slot);
    slot._ai = ai;
    draw(slot);
  };
  window.aiModel.set = set;

  // ── the menu: services on the left, models in the middle, reasoning on the right ──
  const STARRED = "*";
  let tab = null;               // a service's id, or STARRED
  let busy = "";                // the service whose list is loading
  let note = "";

  function close(refocus) {
    if (!menu) return;
    const [was, button] = [menu, opener];
    menu = opener = null;
    was.remove();
    if (button.isConnected) {
      button.setAttribute("aria-expanded", "false");
      if (refocus) button.focus();
    }
  }

  function place() {
    if (!menu) return;
    if (!opener.isConnected) { close(); return; }
    const at = opener.getBoundingClientRect();
    const above = at.top - 14;
    const below = window.innerHeight - at.bottom - 14;
    const up = above >= 380 || above > below;
    // one height for every tab, so nothing jumps while you look around
    menu.style.height = `${Math.max(200, Math.min(380, up ? above : below))}px`;
    const box = menu.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(at.right - box.width, document.documentElement.clientWidth - box.width - 8))}px`;
    menu.style.top = `${Math.max(8, up ? at.top - box.height - 6 : at.bottom + 6)}px`;
  }

  async function open(button) {
    opener = button;
    note = "";
    menu = el("div", "ai-menu");
    menu.setAttribute("role", "dialog");
    menu.setAttribute("aria-label", "Model and reasoning");
    menu.append(el("p", "hint", "Loading"));
    button.setAttribute("aria-expanded", "true");
    // inside an open dialog, or it would be behind it
    (button.closest("dialog") || document.body).append(menu);
    const mine = menu;
    place();
    try {
      data = await api("/api/ai/choices");
    } catch (err) {
      if (menu === mine) menu.replaceChildren(el("p", "warning", err.message));
      return;
    }
    if (menu !== mine) return;
    tab = data.favourites.length ? STARRED : data.current.provider || data.services[0]?.id || STARRED;
    build();
    fill();
    menu.querySelector(".ai-find input").focus();
  }

  /** The parts that stay while the menu is open; fill() draws what is in them. */
  function build() {
    const rail = el("div", "ai-rail");
    rail.setAttribute("role", "group");
    rail.setAttribute("aria-label", "Show");
    const find = el("label", "ai-find");
    find.innerHTML = FIND;
    const input = el("input");
    Object.assign(input, { type: "text", placeholder: "Search models...", spellcheck: false, autocomplete: "off" });
    input.setAttribute("aria-label", "Search the models of every service");
    input.addEventListener("input", fill);
    find.append(input);
    const middle = el("div", "ai-middle");
    middle.append(find, el("div", "ai-models"));
    menu.replaceChildren(rail, middle, el("div", "ai-reasoning"));
  }

  const shortLabel = (service) => service.label.replace(/ \((your|Anthropic).*\)$/, "");
  const starred = (service, model) => data.favourites.some((f) => f.provider === service && f.model === model);

  /** The models to list: [{service, id}]. A search looks in every service. */
  function listed() {
    const all = data.services.flatMap((service) => service.models.map((m) => ({ service, id: m.id })));
    const words = menu.querySelector(".ai-find input").value.toLowerCase().split(/\s+/).filter(Boolean);
    if (words.length) {
      return all.filter(({ service, id }) => {
        const text = `${id} ${fullName(id, service)} ${service.label}`.toLowerCase();
        return words.every((w) => text.includes(w));
      });
    }
    if (tab !== STARRED) return all.filter((m) => m.service.id === tab);
    return data.favourites.map((f) => all.find((m) => m.service.id === f.provider && m.id === f.model)).filter(Boolean);
  }

  /** The name in the list: there is no button beside it that says whose model it is. */
  function fullName(id, service) {
    if (id === "default") return `${shortLabel(service)}'s own choice`;
    return id.startsWith("claude-") ? `Claude ${modelName(id)}` : modelName(id);
  }

  function iconButton(cls, html, label, onClick) {
    const b = el("button", cls);
    b.type = "button";
    b.innerHTML = html;
    b.title = label;
    b.setAttribute("aria-label", label);
    b.addEventListener("click", onClick);
    return b;
  }

  function fill() {
    const now = data.current;
    // what has the focus is drawn again: find it back by its key
    const key = menu.contains(document.activeElement) ? document.activeElement.dataset.key : null;
    const searching = menu.querySelector(".ai-find input").value.trim() !== "";

    const show = (id) => () => {
      tab = id;
      note = "";
      menu.querySelector(".ai-find input").value = "";
      menu.querySelector(".ai-models").scrollTop = 0;
      fill();
    };
    const tabs = [iconButton("ai-tab", STAR, "Favourites", show(STARRED)),
      ...data.services.map((s) => iconButton("ai-tab", mark(s.id), s.label, show(s.id)))];
    [STARRED, ...data.services.map((s) => s.id)].forEach((id, i) => {
      tabs[i].dataset.key = `tab ${id}`;
      tabs[i].setAttribute("aria-pressed", String(!searching && tab === id));
    });
    menu.querySelector(".ai-rail").replaceChildren(...tabs);

    const models = listed();
    const rows = models.map(({ service, id }, i) => {
      const chosen = now.provider === service.id && now.model === id;
      const row = el("div", `ai-row${chosen ? " on" : ""}`);
      const pick = el("button", "ai-row-pick");
      pick.type = "button";
      pick.title = `${id}, ${service.label}`;
      pick.dataset.key = `pick ${service.id} ${id}`;
      pick.setAttribute("aria-pressed", String(chosen));
      pick.innerHTML = mark(service.id);
      pick.append(el("span", "ai-row-name", fullName(id, service)));
      if (chosen) pick.insertAdjacentHTML("beforeend", CHECK);
      pick.addEventListener("click", () => choose({ provider: service.id, model: id }));
      const on = starred(service.id, id);
      const star = iconButton(`ai-star${on ? " on" : ""}`, STAR,
        `${on ? "Remove from" : "Add to"} favourites: ${fullName(id, service)}`,
        () => update("/api/ai/favourite", { provider: service.id, model: id, on: !on }));
      star.dataset.key = `star ${service.id} ${id}`;
      row.append(pick, star);
      if (i < 9) row.append(el("kbd", null, `Ctrl+${i + 1}`));
      return row;
    });
    if (!rows.length) {
      rows.push(el("p", "hint", searching ? "No model has that name."
        : tab === STARRED ? "No favourites yet. Pick a service on the left and click the star next to a model." : "No models."));
    }
    // a search can only find what is loaded
    for (const service of data.services.filter((s) => !s.loaded && (searching || s.id === tab))) {
      const more = el("button", "link", busy === service.id ? "Loading" : `Load all models of ${shortLabel(service)}`);
      more.type = "button";
      more.disabled = Boolean(busy);
      more.dataset.key = `load ${service.id}`;
      more.addEventListener("click", () => load(service.id));
      rows.push(more);
    }
    if (note) rows.push(el("p", "warning", note));
    menu.querySelector(".ai-models").replaceChildren(...rows);

    const side = menu.querySelector(".ai-reasoning");
    const levels = data.services.find((s) => s.id === now.provider)?.models.find((m) => m.id === now.model)?.efforts || [];
    const head = el("div", "ai-reasoning-head");
    head.append(el("span", null, "Reasoning"), el("span", "ai-reasoning-model", now.error ? "" : modelName(now.model)));
    side.replaceChildren(head, ...levels.map((level) => {
      const b = el("button", "ai-level", EFFORTS[level] || level);
      b.type = "button";
      b.dataset.key = `effort ${level}`;
      b.setAttribute("aria-pressed", String(now.effort === level));
      if (now.effort === level) b.insertAdjacentHTML("beforeend", CHECK);
      b.addEventListener("click", () => choose({ effort: level }));
      return b;
    }));
    if (!levels.length) side.append(el("p", "hint", "This model has no reasoning setting."));

    if (key && !menu.contains(document.activeElement)) {
      const again = [...menu.querySelectorAll("[data-key]")].find((b) => b.dataset.key === key && !b.disabled);
      (again || menu.querySelector(".ai-find input")).focus();
    }
    place();
  }

  async function load(service) {
    busy = service;
    note = "";
    fill();
    try {
      await api("/api/ai/models", { provider: service });
      data = await api("/api/ai/choices");
    } catch (err) { note = err.message; }
    busy = "";
    if (menu?.querySelector(".ai-rail")) fill();
  }

  async function update(path, change) {
    note = "";
    try { data = await api(path, change); } catch (err) { note = err.message; }
    if (menu) fill();
  }

  async function choose(change) {
    note = "";
    try {
      data = await api("/api/ai/choose", change);
      set(data.current);
    } catch (err) { note = err.message; }
    if (!menu) return;
    // the slot was drawn again: the menu belongs to its new button
    if (!opener.isConnected) {
      opener = [...slots].map((s) => s.querySelector(".ai-model")).find((b) => b && b.offsetParent) || opener;
      opener.setAttribute("aria-expanded", "true");
    }
    fill();
  }

  /** Up and down through the models (or the levels), from the search box too. */
  function step(by) {
    const from = document.activeElement;
    const side = from.closest(".ai-reasoning");
    const list = [...menu.querySelectorAll(side ? ".ai-level" : ".ai-row-pick")];
    const at = list.indexOf(from.closest(".ai-row")?.querySelector(".ai-row-pick") || from);
    if (at + by < 0 && !side) menu.querySelector(".ai-find input").focus();
    else list[Math.max(0, Math.min(list.length - 1, at + by))]?.focus();
  }

  document.addEventListener("pointerdown", (event) => {
    if (menu && !menu.contains(event.target) && !opener.contains(event.target)) close();
  });
  document.addEventListener("keydown", (event) => {
    if (!menu) return;
    const nth = (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && /^[1-9]$/.test(event.key)
      ? menu.querySelectorAll(".ai-row-pick")[event.key - 1] : null;
    const inside = menu.querySelector(".ai-rail") && menu.contains(document.activeElement);
    if (event.key === "Escape") close(true);
    else if (nth) nth.click();
    else if (inside && event.key === "ArrowDown") step(1);
    else if (inside && event.key === "ArrowUp") step(-1);
    else if (event.key === "Enter" && event.target.closest?.(".ai-find")) menu.querySelector(".ai-row-pick")?.click();
    else return;
    event.preventDefault();
    event.stopPropagation();
  }, true);
  document.addEventListener("focusin", (event) => {
    if (menu && !menu.contains(event.target) && event.target !== opener) close();
  });
  window.addEventListener("resize", place);
  window.addEventListener("scroll", (event) => { if (!menu?.contains(event.target)) place(); }, true);
  window.addEventListener("hashchange", () => close());
}());

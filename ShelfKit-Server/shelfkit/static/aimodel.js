"use strict";

/* The model and effort picker in an AI chat box (Templates and Develop). Loaded after app.js.
 *
 *   aiModel(slot, ai)    show the picker in `slot`; ai is what the server says it uses:
 *                        {provider, label, model, effort} or {error}
 *   aiModel.set(ai)      it changed elsewhere (Settings): update every picker
 *
 * One choice for both chats, kept by the server (/api/ai/choose), so it is also what Settings
 * shows. Each change is announced as an "ai-choice" event on document, with `ai` as detail.
 */
(function () {
  const EFFORTS = { low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Max" };
  const CLAUDE = '<svg class="ai-mark claude" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6L5.6 18.4"/></svg>';
  const OTHER = '<svg class="ai-mark" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true"><path d="M12 3.5l2.2 6.3 6.3 2.2-6.3 2.2L12 20.5l-2.2-6.3L3.5 12l6.3-2.2z"/></svg>';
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

  /** "claude-opus-5-6" as people say it: "Opus 5.6". Other names stay as they are. */
  function modelName(id) {
    const m = /^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$/.exec(id);
    if (m) return `${m[1][0].toUpperCase()}${m[1].slice(1)} ${m[2]}${m[3] ? `.${m[3]}` : ""}`;
    if (id === "default") return "Default model";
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
      const why = ai.error.replace(/: (add|choose) .*$/, "");
      const note = el("span", "hint", `${why[0].toUpperCase()}${why.slice(1)}. `);
      note.append(link);
      slot.replaceChildren(note);
      return;
    }
    const button = el("button", "quiet ai-model");
    button.type = "button";
    button.innerHTML = ai.model.startsWith("claude-") ? CLAUDE : OTHER;
    button.append(el("span", "ai-model-name", modelName(ai.model)));
    if (ai.effort) button.append(el("span", "ai-model-effort", EFFORTS[ai.effort] || ai.effort));
    button.title = `${ai.label}, ${ai.model}`;
    button.setAttribute("aria-label", `Model: ${modelName(ai.model)}${ai.effort ? `, effort: ${EFFORTS[ai.effort]}` : ""}`);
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

  // ── the menu ─────────────────────────────────────────────────────────────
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
    const up = above >= 420 || above > below;
    menu.style.maxHeight = `${Math.max(160, Math.min(420, up ? above : below))}px`;
    const box = menu.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(at.right - box.width, window.innerWidth - box.width - 8))}px`;
    menu.style.top = `${up ? at.top - box.height - 6 : at.bottom + 6}px`;
  }

  async function open(button) {
    opener = button;
    menu = el("div", "ai-menu");
    menu.setAttribute("role", "dialog");
    menu.setAttribute("aria-label", "Model and effort");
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
    fill();
    (menu.querySelector("input:checked") || menu.querySelector("input"))?.focus();
  }

  function option(group, value, text, checked, onPick) {
    const label = el("label", "ai-option");
    const radio = el("input");
    Object.assign(radio, { type: "radio", name: group, value, checked });
    radio.addEventListener("change", onPick);
    label.append(radio, el("span", null, text));
    return label;
  }

  function fill(note) {
    const now = data.current;
    const list = el("div", "ai-models");
    for (const service of data.services) {
      const group = el("fieldset");
      group.append(el("legend", null, service.label));
      for (const model of service.models) {
        const row = option("ai-menu-model", `${service.id} ${model.id}`, modelName(model.id),
          now.provider === service.id && now.model === model.id,
          () => choose({ provider: service.id, model: model.id }));
        row.title = model.id;
        group.append(row);
      }
      if (!service.loaded) {
        const more = el("button", "link", "Load all its models");
        more.type = "button";
        more.addEventListener("click", async () => {
          more.disabled = true;
          more.textContent = "Loading";
          let failed = "";
          try {
            await api("/api/ai/models", { provider: service.id });
            data = await api("/api/ai/choices");
          } catch (err) { failed = err.message; }
          if (menu) fill(failed);
        });
        group.append(more);
      }
      list.append(group);
    }
    const parts = [list];
    const model = data.services.find((s) => s.id === now.provider)?.models.find((m) => m.id === now.model);
    if (model?.efforts.length) {
      const group = el("fieldset", "ai-efforts");
      group.append(el("legend", null, "Effort"));
      const row = el("div", "ai-effort-row");
      for (const level of model.efforts) {
        row.append(option("ai-menu-effort", level, EFFORTS[level] || level, now.effort === level,
          () => choose({ effort: level })));
      }
      group.append(row, el("p", "hint", "Higher thinks longer and uses more of your plan or credit."));
      parts.push(group);
    }
    if (note) parts.push(el("p", "warning", note));
    const scroll = menu.querySelector(".ai-models")?.scrollTop || 0;
    menu.replaceChildren(...parts);
    list.scrollTop = scroll;
    place();
  }

  async function choose(change) {
    const focused = document.activeElement;
    const at = focused?.name ? [focused.name, focused.value] : null;
    let note = "";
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
    fill(note);
    if (at) [...menu.querySelectorAll("input")].find((i) => i.name === at[0] && i.value === at[1])?.focus();
  }

  document.addEventListener("pointerdown", (event) => {
    if (menu && !menu.contains(event.target) && !opener.contains(event.target)) close();
  });
  document.addEventListener("keydown", (event) => {
    if (!menu || event.key !== "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    close(true);
  }, true);
  document.addEventListener("focusin", (event) => {
    if (menu && !menu.contains(event.target) && event.target !== opener) close();
  });
  window.addEventListener("resize", place);
  window.addEventListener("scroll", (event) => { if (!menu?.contains(event.target)) place(); }, true);
  window.addEventListener("hashchange", () => close());
}());

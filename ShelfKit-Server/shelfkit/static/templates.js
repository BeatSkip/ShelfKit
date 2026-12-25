"use strict";

/* The Templates screen, and the popout that puts a template on tags from Fleet. Loaded
 * after app.js (uses $, el, toast, plural, picked, tagRows, ageText).
 *
 * A template is a layout with named variables, made for one tag size. Saving one sends
 * nothing: its tags are marked out of date until "Update tags". The popout opens with a
 * double click on a tag on the shelf, or for a selection from the bar below the shelf. It
 * sends only the fields that were touched, so the other values stay as they are per tag.
 */
(function () {
  const TYPES = [["text", "Text"], ["number", "Number"], ["date", "Date"], ["bool", "Yes / no"],
    ["choice", "Choice"]];
  const T = {
    list: null,          // the last GET /api/templates
    draft: null,         // the template in the editor: {id, rev, name, display, layout, variables}
    saved: "",           // its JSON as saved, to know when it is dirty
    starter: false,      // a new template nobody has changed yet: the AI starts from nothing
    chat: [],            // [{role, content}] of this editing session
    pictures: [],        // the conversation's newest reference pictures, sent along each time
    undo: [],            // drafts from before each AI answer
    job: null,
    tab: "design",
    seq: 0,              // the newest preview asked for
    timer: 0,
  };
  const root = $("templates-root");

  async function api(path, body) {
    const response = await fetch(path, body === undefined ? { cache: "no-store" } : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || response.statusText);
    return data;
  }

  /** Run a button's request: disabled while it runs, a toast when it fails. */
  async function busy(button, work) {
    button.disabled = true;
    try {
      return await work();
    } catch (err) {
      toast(err.message, "bad");
      return null;
    } finally {
      button.disabled = false;
    }
  }

  const button = (text, cls, onClick) => {
    const node = el("button", cls, text);
    node.type = "button";
    if (onClick) node.addEventListener("click", () => onClick(node));
    return node;
  };
  const labelled = (text, control) => {
    const node = el("label", "inspector-field");     // label left, control right
    node.append(el("span", null, text), control);
    return node;
  };
  const option = (value, text) => {
    const node = el("option", null, text);
    node.value = value;
    return node;
  };
  const displayOf = (id) => T.list.displays.find((d) => d.id === id);
  const inches = (d) => (/[\d.]+"/.exec(d.name) || [d.name])[0];
  const sizeText = (d) => (d ? `${inches(d)}, ${d.width} × ${d.height}` : "Unknown size");
  const plain = (draft) => JSON.stringify([draft.name, draft.layout, draft.variables]);
  const dirty = () => Boolean(T.draft) && plain(T.draft) !== T.saved;

  async function load() {
    T.list = await api("/api/templates");
    return T.list;
  }

  /** Say what happened to a set of tags. True when every one worked. */
  function report(answer, done) {
    const all = Object.entries(answer.results);
    const failed = all.filter(([, r]) => !r.ok);
    const sent = all.filter(([, r]) => r.pushed).length;
    if (sent) toast(`${done} for ${plural(sent, "tag")}. ${sent === 1 ? "It shows" : "They show"} it after the next check-in.`);
    else if (!failed.length) toast("Saved. The picture is the same, so nothing was sent.");
    for (const [hex, r] of failed) toast(`${hex}: ${r.error}`, "bad");
    return !failed.length;
  }

  /** Draw a template into a glass element. `key` tells whether a newer request overtook it. */
  async function drawInto(glass, body, newest) {
    const r = await api("/api/templates/render", body);
    if (!newest()) return null;
    const img = el("img");
    img.alt = "Preview of the label";
    img.src = `data:image/png;base64,${r.png}`;
    glass._size = r.size;
    fit(glass);
    glass.replaceChildren(img);
    return r;
  }

  /**
   * Size a glass so that every panel pixel covers the same whole number of screen pixels
   * (also when Windows scales the page to 125 %): anything between blurs the text or makes
   * its strokes uneven. A panel too big for its place is shrunk smoothly instead, and a
   * click shows it at full size. `room`: [width, height] in CSS pixels.
   */
  function fit(glass, room) {
    if (!glass._size) return;
    const [w, h] = glass._size;
    const place = glass.parentElement?.parentElement;
    if (!room && !place?.clientWidth) return;              // hidden: the observer calls again
    const [maxW, maxH] = room || [place.clientWidth - 8, glass._tall()];
    const dpr = window.devicePixelRatio || 1;
    const steps = Math.floor(Math.min((maxW * dpr) / w, (maxH * dpr) / h));
    const scale = steps >= 1 ? steps / dpr : Math.min(maxW / w, maxH / h);
    glass.style.width = `${w * scale}px`;
    glass.style.height = `${h * scale}px`;
    glass.classList.toggle("shrunk", steps < 1);
  }
  const refit = new ResizeObserver((entries) => {
    for (const entry of entries) {
      const glass = entry.target.querySelector(".tpl-glass");
      if (glass) fit(glass);
    }
  });

  /** `tall()`: the height there is for it. Without `small`, a click shows it at full size. */
  function glassBox(tall, small) {
    const box = el(small ? "span" : "button", "tpl-shot");
    const glass = el("span", "tpl-glass");
    glass._tall = tall;
    box.append(glass);
    if (!small) {
      box.type = "button";
      box.title = "Show the label at full size";
      box.setAttribute("aria-label", box.title);
      box.addEventListener("click", () => zoom(glass));
    }
    return { box, glass };
  }

  const zoomBox = el("dialog", "shot-dialog");
  zoomBox.setAttribute("aria-label", "The label at full size");
  zoomBox.addEventListener("keydown", (event) => { if (event.key === "Escape") event.stopPropagation(); });
  document.body.append(zoomBox);
  function zoom(from) {
    const img = from.querySelector("img");
    if (!img) return;
    const glass = el("div", "tpl-glass");
    glass.append(img.cloneNode());
    glass._size = from._size;
    // at least one screen pixel per panel pixel: a small window scrolls
    const least = from._size.map((n) => n / (window.devicePixelRatio || 1) + 0.01);
    fit(glass, [Math.max(least[0], window.innerWidth - 90), Math.max(least[1], window.innerHeight - 140)]);
    const row = el("form");
    row.append(button("Close", "", () => zoomBox.close()));
    zoomBox.replaceChildren(glass, row);
    zoomBox.showModal();
  }

  // ── one input per variable type (the defaults, and the popout) ─────────────
  /** `value` undefined: the selected tags differ. `changed(value)` runs on every edit. */
  function valueInput(v, value, changed) {
    const mixed = value === undefined;
    if (v.type === "bool" || v.type === "choice") {
      const pick = el("select");
      if (mixed) {
        const differs = option("?", "Different per tag");
        differs.disabled = true;
        pick.append(differs);
      }
      if (v.type === "bool") pick.append(option("yes", "Yes"), option("no", "No"));
      else pick.append(option("", "(empty)"), ...v.options.map((o) => option(o, o)));
      pick.value = mixed ? "?" : v.type === "bool" ? (value ? "yes" : "no") : value;
      pick.addEventListener("change", () => changed(v.type === "bool" ? pick.value === "yes" : pick.value));
      return pick;
    }
    const input = el("input");
    input.type = v.type;
    if (v.type === "number") input.step = "any";
    if (v.type === "text") input.maxLength = 500;
    input.value = mixed ? "" : value;
    if (mixed) input.placeholder = "Different per tag";
    input.addEventListener("input", () => {
      if (input.validity.badInput) return;            // half a number or date: wait for the rest
      changed(input.value);
    });
    return input;
  }

  // ── the list ───────────────────────────────────────────────────────────────
  async function updateTags(t, node) {
    const r = await busy(node, () => api("/api/templates/update", { id: t.id }));
    if (r) report(r, `${t.name} queued`);
    await load().catch(() => {});
    return r;
  }

  function renderList() {
    T.draft = null;
    const head = el("div", "screen-head");
    const title = el("h1", null, "Templates");
    title.id = "templates-title";
    head.append(title, el("span", "grow"), button("New template", "primary", () => openNew()));
    const note = el("p", "screen-note", "Label layouts with variables, such as a name and a price. "
      + "Double-click a tag on the Fleet shelf to give it a template and fill the variables in.");
    root.replaceChildren(head, note);
    if (!T.list.templates.length) {
      const empty = el("div", "tpl-empty");
      empty.append(el("p", null, "No templates yet. Describe a label in your own words and the AI "
        + "draws it, or write the layout yourself."), button("New template", "", () => openNew()));
      root.append(empty);
      return;
    }
    const grid = el("div", "tpl-grid");
    for (const t of T.list.templates) {
      const card = el("article", "tpl-card");
      const open = button("", "tpl-open", () => openEditor(t));
      open.setAttribute("aria-label", `Edit ${t.name}`);
      const { box, glass } = glassBox(() => 190, true);
      open.append(box);
      refit.observe(open);
      drawInto(glass, t, () => glass.isConnected).catch(() => {});
      const used = t.tags.length ? `On ${plural(t.tags.length, "tag")}` : "Not on a tag";
      card.append(open, el("strong", null, t.name), el("span", "hint", sizeText(displayOf(t.display))),
        el("span", "hint", used));
      if (t.stale.length) {
        card.append(button(`Update ${plural(t.stale.length, "tag")}`, "", async (node) => {
          await updateTags(t, node);
          if (!T.draft) renderList();
        }));
      }
      grid.append(card);
    }
    root.append(grid);
  }

  // ── the editor ─────────────────────────────────────────────────────────────
  const starterLayout = (orientation) => `<screen orientation="${orientation}" padding="8">
  <col gap="6" h="fill" justify="center">
    <text size="24" bold="true" align="center" fit="wrap" lines="3">{{ data.title }}</text>
  </col>
</screen>`;
  const orientationOf = (layout) =>
    (/<screen\b[^>]*\borientation\s*=\s*["']landscape["']/.test(layout) ? "landscape" : "portrait");

  function openNew(display) {
    const d = displayOf(display) || T.list.displays[0];
    const draft = {
      id: null, rev: 0, name: "", display: d.id,
      layout: starterLayout(d.width > d.height ? "landscape" : "portrait"),
      variables: [{ name: "title", label: "Title", type: "text", default: "Title", options: [] }],
    };
    openEditor(draft);
    T.starter = true;
  }

  function openEditor(t) {
    T.draft = JSON.parse(JSON.stringify(t));
    T.saved = plain(T.draft);
    Object.assign(T, { tab: "design", starter: false, chat: [], pictures: [], undo: [], job: null });
    renderEditor();
    window.scrollTo(0, 0);
  }

  function leaveEditor() {
    if (dirty() && !confirm("Leave without saving? The changes to this template are lost.")) return;
    T.draft = null;
    load().then(renderList, (err) => toast(err.message, "bad"));
  }

  const E = {};          // the editor's live elements

  function renderEditor() {
    const d = T.draft;
    const head = el("div", "screen-head");
    const back = button("Templates", "quiet", leaveEditor);
    back.setAttribute("aria-label", "Back to all templates");
    const title = el("h1", null, d.id ? d.name : "New template");
    title.id = "templates-title";
    E.dirty = el("span", "tpl-dirty");
    E.dirty.setAttribute("role", "status");
    E.save = button("Save", "primary", save);
    head.append(back, title, E.dirty, el("span", "grow"));
    if (d.id) head.append(button("Delete", "danger", remove));
    head.append(E.save);

    // the preview and the key figures stay in view, the tabs change beside them
    const side = el("aside", "tpl-side");
    side.setAttribute("aria-label", "Preview");
    const shown = glassBox(() => Math.max(300, window.innerHeight - 250));
    E.glass = shown.glass;
    E.problems = el("ul", "dev-diags");
    E.tags = el("div", "tpl-tags");
    side.append(shown.box, E.tags, E.problems);
    refit.observe(side);

    const main = el("div", "tpl-main");
    const tabs = el("div", "tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "Template");
    const parts = [["design", "Design", designPart()], ["variables", "Variables", variablesPart()],
      ["layout", "Layout code", layoutPart()]];
    if (d.id) parts.push(["connect", "Connect", connectPart()]);
    if (!parts.some(([id]) => id === T.tab)) T.tab = "design";
    const pick = (id) => {
      T.tab = id;
      for (const node of tabs.children) {
        const on = node.dataset.tab === id;
        node.setAttribute("aria-selected", String(on));
        node.tabIndex = on ? 0 : -1;
      }
      for (const [key, , part] of parts) part.hidden = key !== id;
    };
    for (const [id, word, part] of parts) {
      const tab = button(word, "", () => pick(id));
      tab.id = `tpl-tab-${id}`;
      tab.dataset.tab = id;
      tab.setAttribute("role", "tab");
      part.setAttribute("role", "tabpanel");
      part.setAttribute("aria-labelledby", tab.id);
      tabs.append(tab);
    }
    tabs.addEventListener("keydown", (event) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      const at = parts.findIndex(([id]) => id === T.tab);
      pick(parts[(at + step + parts.length) % parts.length][0]);
      tabs.querySelector('[aria-selected="true"]').focus();
    });
    main.append(tabs, ...parts.map(([, , part]) => part));
    pick(T.tab);

    const body = el("div", "tpl-body");
    body.append(side, main);
    root.replaceChildren(head, body);
    renderTagsPart();
    changed(0);
  }

  /** Something in the draft changed: the save state now, the preview a moment later. */
  function changed(wait = 350) {
    if (wait) T.starter = false;
    const is = dirty();
    E.dirty.textContent = is ? "Not saved" : "";
    E.save.disabled = Boolean(T.draft.id) && !is;
    clearTimeout(T.timer);
    T.timer = setTimeout(preview, wait);
  }

  async function preview() {
    const mine = ++T.seq;
    const newest = () => mine === T.seq && Boolean(T.draft);
    let problems;
    try {
      const r = await drawInto(E.glass, T.draft, newest);
      if (!r) return;
      problems = r.diagnostics;
    } catch (err) {
      if (!newest()) return;
      problems = [{ level: "error", msg: err.message }];
    }
    E.problems.replaceChildren(...problems.filter((p) => p.level !== "info").map((p) => {
      const item = el("li", p.level === "error" ? "is-error" : "is-warning");
      item.append(el("span", null, p.level === "error" ? "Error" : "Warning"), ` ${p.msg}`);
      return item;
    }));
  }

  function designPart() {
    const part = el("div", "tpl-panel");
    part.append(aiPart(), setupPart());
    return part;
  }

  function setupPart() {
    const d = T.draft;
    const part = el("section");
    part.append(el("h3", null, "Label"));
    const name = el("input");
    name.maxLength = 60;
    name.value = d.name;
    name.placeholder = "Price label";
    name.addEventListener("input", () => { d.name = name.value; changed(); });
    E.name = name;
    const size = el("select");
    size.append(...T.list.displays.map((one) => option(one.id, sizeText(one))));
    size.value = d.display;
    size.disabled = Boolean(d.id);
    size.title = d.id ? "A template keeps its tag size. Make a new one for another size." : "";
    const way = el("select");
    way.append(option("portrait", "Portrait"), option("landscape", "Landscape"));
    way.value = orientationOf(d.layout);
    way.addEventListener("change", () => {
      const was = T.starter;
      const bare = d.layout.replace(/(<screen\b[^>]*?)\s+orientation\s*=\s*("[^"]*"|'[^']*')/, "$1");
      d.layout = bare.replace(/<screen\b/, `<screen orientation="${way.value}"`);
      E.layout.value = d.layout;
      changed();
      T.starter = was;
    });
    E.way = way;
    size.addEventListener("change", () => {
      const was = T.starter;
      d.display = size.value;
      renderTagsPart();
      const panel = displayOf(d.display);
      way.value = panel.width > panel.height ? "landscape" : "portrait";
      way.dispatchEvent(new Event("change"));
      T.starter = was;
    });
    part.append(labelled("Name", name), labelled("Tag size", size), labelled("Orientation", way));
    return part;
  }

  // ── the AI ─────────────────────────────────────────────────────────────────
  function aiPart() {
    const part = el("section");
    part.append(el("h3", null, "Describe the label"));
    E.chat = el("div", "tpl-chat");
    E.chat.setAttribute("aria-live", "polite");
    const form = el("form", "dev-prompt");
    E.ask = el("textarea");
    E.ask.rows = 2;
    E.ask.setAttribute("aria-label", "Describe the label or what to change");
    E.ask.placeholder = T.draft.id ? "Make the price bigger and add a red sale banner"
      : "A price label: the product name on top, a big price, and the price per kilo below it";
    E.send = el("button", "primary", "Send");
    E.send.type = "submit";
    E.undo = button("Undo the last AI change", "quiet", undoAi);
    const foot = el("div", "dev-prompt-foot");
    const who = el("span", "hint");
    if (T.list.ai.error) {
      const link = el("a", null, "Settings › AI services");
      link.href = "#settings";
      who.append("Needs an AI service: add a key under ", link, ".");
      E.send.disabled = true;
    } else {
      who.textContent = `${T.list.ai.label}, ${T.list.ai.model}`;
    }
    foot.append(who, el("span", "grow"), E.undo, E.send);
    form.append(E.ask, foot);
    E.refs = aiRefs(form, E.ask, foot);
    form.addEventListener("submit", (event) => { event.preventDefault(); askAi(); });
    E.ask.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); askAi(); }
    });
    part.append(E.chat, form);
    renderChat();
    return part;
  }

  function renderChat(status, bad) {
    E.chat.replaceChildren(...T.chat.slice(-6).map((m) => {
      const said = el("div", m.role === "user" ? "tpl-said" : "tpl-answer");
      if (m.pictures?.length) {
        const row = el("span", "ai-shown");
        for (const src of m.pictures) {
          const img = el("img");
          img.src = src;
          img.alt = "Reference picture";
          row.append(img);
        }
        said.append(row);
      }
      said.append(m.content);
      return said;
    }));
    if (status) E.chat.append(el("p", bad ? "warning" : "hint", status));
    E.undo.hidden = !T.undo.length || Boolean(T.job);
  }

  async function askAi() {
    const prompt = E.ask.value.trim();
    const d = T.draft;
    if (!prompt || T.job || T.list.ai.error) return;
    const mine = () => T.draft === d;                // still the template that was asked about
    const added = E.refs.images();
    const pictures = added.length ? added : T.pictures;    // a follow-up is about the same ones
    T.job = "starting";
    E.send.disabled = true;
    renderChat("Asking the AI");
    try {
      const { job } = await api("/api/templates/ai", {
        prompt, display: d.display, orientation: orientationOf(d.layout), history: T.chat.map(({ role, content }) => ({ role, content })),
        images: pictures, name: d.name,
        layout: T.starter ? "" : d.layout, variables: T.starter ? [] : d.variables,
      });
      let r;
      for (;;) {
        await new Promise((resolve) => { setTimeout(resolve, 900); });
        if (!mine()) return;
        r = await api(`/api/templates/ai?job=${encodeURIComponent(job)}`);
        if (!mine()) return;
        if (r.status !== "running") break;
        renderChat(`${r.step} (${r.seconds} s)`);
      }
      if (r.status === "error") throw new Error(r.error);
      T.undo.push({ name: d.name, layout: d.layout, variables: d.variables });
      T.pictures = pictures;
      T.chat.push({ role: "user", content: prompt, pictures: added },
        { role: "assistant", content: r.summary || "The label is ready." });
      T.job = null;
      T.starter = false;
      d.layout = r.draft.layout;
      d.variables = r.draft.variables;
      d.name = d.name || r.draft.name;
      renderEditor();
      E.ask.focus();
      for (const note of r.notes) toast(`Link not read. ${note}`, "bad");
    } catch (err) {
      if (!mine()) return;
      T.job = null;
      E.send.disabled = false;
      renderChat(err.message, true);
    }
  }

  function undoAi() {
    Object.assign(T.draft, T.undo.pop());
    T.chat.splice(-2);
    renderEditor();
  }

  // ── variables ──────────────────────────────────────────────────────────────
  function variablesPart() {
    const part = el("div", "tpl-panel");
    part.append(el("p", "hint",
      "What differs per tag. A tag shows the default until you fill in its own value."));
    E.vars = el("div", "tpl-vars");
    part.append(E.vars, button("Add variable", "", () => {
      const taken = new Set(T.draft.variables.map((v) => v.name));
      let n = T.draft.variables.length + 1;
      while (taken.has(`value_${n}`)) n += 1;
      T.draft.variables.push({ name: `value_${n}`, label: "", type: "text", default: "", options: [] });
      renderVariables();
      changed();
      E.vars.lastElementChild.querySelector("input").select();
    }));
    renderVariables();
    return part;
  }

  function renderVariables() {
    const list = T.draft.variables;
    E.vars.replaceChildren(...list.map((v) => {
      const row = el("section");
      const title = el("h3", null, v.label || v.name);
      const text = (key, places, max) => {
        const input = el("input");
        input.value = v[key];
        input.placeholder = places;
        input.maxLength = max;
        input.addEventListener("input", () => {
          v[key] = input.value;
          title.textContent = v.label || v.name;
          changed();
        });
        return input;
      };
      const name = text("name", "price", 32);
      name.className = "tpl-code";
      name.spellcheck = false;
      const type = el("select");
      type.append(...TYPES.map(([id, word]) => option(id, word)));
      type.value = v.type;
      type.addEventListener("change", () => {
        v.type = type.value;
        v.default = v.type === "bool" ? false : "";
        if (v.type === "choice" && !v.options.length) v.options = ["Option 1", "Option 2"];
        renderVariables();
        changed();
      });
      const drop = button("Remove", "quiet", () => {
        list.splice(list.indexOf(v), 1);
        renderVariables();
        changed();
      });
      drop.setAttribute("aria-label", `Remove the variable ${v.label || v.name}`);
      const top = el("div", "inspector-line");
      top.append(title, drop);
      const pair = el("div", "tpl-pair");
      name.setAttribute("aria-label", "Name in the layout");
      pair.append(text("label", "Price", 60), name);
      pair.firstChild.setAttribute("aria-label", "Label");
      const names = el("div", "inspector-field");
      names.append(el("span", null, "Label, name"), pair);
      name.title = "The name in the layout: data.price";
      row.append(top, names, labelled("Type", type));
      if (v.type === "choice") {
        const options = el("input");
        options.value = v.options.join(", ");
        options.addEventListener("change", () => {
          v.options = options.value.split(",").map((o) => o.trim()).filter(Boolean);
          if (!v.options.includes(v.default)) v.default = "";
          renderVariables();
          changed();
        });
        row.append(labelled("Options, with commas", options));
      }
      row.append(labelled("Default", valueInput(v, v.default, (value) => { v.default = value; changed(); })));
      return row;
    }));
  }

  function layoutPart() {
    const part = el("div", "tpl-panel");
    const hint = el("p", "hint", "Read a variable as {{ data.name }}. Every element and icon is in the ");
    const link = el("a", null, "layout reference");
    link.href = `/api/layout/skill?display=${encodeURIComponent(T.draft.display)}`;
    link.target = "_blank";
    hint.append(link, ".");
    E.layout = el("textarea", "tpl-layout");
    E.layout.spellcheck = false;
    E.layout.setAttribute("aria-label", "Layout");
    E.layout.value = T.draft.layout;
    E.layout.addEventListener("input", () => {
      T.draft.layout = E.layout.value;
      E.way.value = orientationOf(T.draft.layout);
      changed();
    });
    part.append(hint, E.layout);
    return part;
  }

  /** How another program sets the values: the same call the popout's fields end up in. */
  function connectPart() {
    const d = T.draft;
    const part = el("div", "tpl-panel");
    const values = Object.fromEntries(d.variables.slice(0, 3).map((v) => [v.name, v.default]));
    part.append(el("p", "hint", "Another program can set the values by sending this to the server. Only the tags whose picture changes are redrawn."), el("pre", "tpl-call", `POST ${location.origin}/api/templates/values\nContent-Type: application/json\n\n${
        JSON.stringify({ tags: [d.tags?.[0] || "0101"], values, source: "my-program" }, null, 2)}`));
    return part;
  }

  function renderTagsPart() {
    const now = T.list.templates.find((t) => t.id === T.draft.id);
    const stale = now?.stale.length || 0;
    const figures = el("div", "tpl-figures");
    const figure = (label, value, more) => {
      const box = el("div");
      box.append(el("span", null, label), el("strong", null, value), el("span", null, more));
      figures.append(box);
    };
    const d = displayOf(T.draft.display);
    figure("Tag size", inches(d), `${d.width} × ${d.height}`);
    figure("In use on", now?.tags.length ? plural(now.tags.length, "tag") : "No tags", (now?.tags || []).join(", "));
    E.tags.replaceChildren(figures);
    if (!stale) return;
    E.tags.append(el("p", "hint", `${plural(stale, "tag")} still ${stale === 1 ? "shows" : "show"} an older version. `
      + "Updating costs each a screen refresh."),
    button(`Update ${plural(stale, "tag")}`, "", async (node) => {
      const draft = T.draft;
      await updateTags(now, node);
      if (T.draft === draft) renderTagsPart();
    }));
  }

  async function save(node) {
    const d = T.draft;
    const sent = plain(d);
    const r = await busy(node, () => api("/api/templates/save", d));
    if (T.draft !== d) return;
    if (!r) { changed(0); return; }
    await load().catch(() => {});
    if (T.draft !== d) return;
    if (plain(d) !== sent) {                 // typed on while it was saving: keep that
      Object.assign(d, { id: r.template.id, rev: r.template.rev });
      T.saved = sent;
      changed(0);
    } else {
      const chat = { chat: T.chat, undo: T.undo, job: T.job };
      const kept = Object.assign(d, r.template);
      T.saved = plain(kept);
      Object.assign(T, chat, { starter: false });
      renderEditor();
      if (T.job) E.send.disabled = true;
    }
    const now = T.list.templates.find((t) => t.id === d.id);
    toast(now?.stale.length ? "Saved. Its tags change when you press Update." : "Saved");
  }

  async function remove(node) {
    const d = T.draft;
    const tags = T.list.templates.find((t) => t.id === d.id)?.tags.length || 0;
    if (!confirm(`Delete ${d.name}?${tags ? ` ${plural(tags, "tag")} will keep the picture but lose the values.` : ""}`)) return;
    const r = await busy(node, () => api("/api/templates/delete", { id: d.id }));
    if (!r) return;
    T.draft = null;
    await load().catch(() => {});
    renderList();
  }

  window.templatesShown = async function templatesShown() {
    if (T.draft) return;                     // an open editor stays as it was left
    try {
      await load();
      if (!T.draft) renderList();
    } catch (err) {
      root.replaceChildren(el("p", "warning", `Couldn't load the templates: ${err.message}`));
    }
  };
  window.addEventListener("beforeunload", (event) => { if (dirty()) event.preventDefault(); });

  // ── the popout: a template on one tag or a selection ───────────────────────
  const dialog = el("dialog", "add-hub tpl-dialog");
  dialog.setAttribute("aria-labelledby", "tpl-fill-title");
  document.body.append(dialog);
  // Escape closes the popout only, not also the tag's details behind it (app.js)
  dialog.addEventListener("keydown", (event) => { if (event.key === "Escape") event.stopPropagation(); });

  async function openFill(hexes) {
    if (!hexes.length || dialog.open) return;
    try {
      await load();
    } catch (err) {
      toast(`Couldn't load the templates: ${err.message}`, "bad");
      return;
    }
    if (dialog.open) return;
    const rows = tagRows().filter((row) => hexes.includes(row.hex));
    if (!rows.length) return;
    const fits = (t, row) => {
      const d = displayOf(t.display);
      return d && d.width === row.panel[0] && d.height === row.panel[1];
    };
    const usable = T.list.templates.filter((t) => rows.some((row) => fits(t, row)));
    const mine = new Set(rows.map((row) => T.list.tags[row.hex]?.template || ""));
    const F = { template: null, tags: [], touched: {}, seq: 0, timer: 0 };

    const one = rows.length === 1 ? rows[0] : null;
    const title = el("h2", null, one ? `Template for ${one.hex}${one.alias ? `, ${one.alias}` : ""}`
      : `Template for ${plural(rows.length, "tag")}`);
    title.id = "tpl-fill-title";
    const close = () => dialog.close();
    dialog.onclose = () => { clearTimeout(F.timer); F.seq += 1; };

    if (!usable.length) {
      const size = T.list.displays.find((d) => rows.some((r) => d.width === r.panel[0] && d.height === r.panel[1]));
      const actions = el("div", "row add-hub-actions");
      actions.append(button("Cancel", "", close));
      if (size) {
        actions.append(button("New template", "primary", () => {
          if (dirty() && !confirm("Leave the template you were editing? Its changes are lost.")) return;
          close();
          closeInspector();
          openNew(size.id);
          location.hash = "#templates";
        }));
      }
      dialog.replaceChildren(title, el("p", "hint", size
        ? `There is no template for this tag size yet (${sizeText(size)}).`
        : "This kind of tag can't be sent pictures yet."), actions);
      dialog.showModal();
      return;
    }

    const pick = el("select");
    pick.append(option("", "Choose a template"), ...usable.map((t) => option(t.id, t.name)));
    const fields = el("div", "tpl-fields");
    const note = el("p", "hint");
    const look = el("p", "tpl-dirty");
    look.setAttribute("role", "status");
    const problem = el("p", "warning");
    problem.setAttribute("role", "alert");
    const { box, glass } = glassBox(() => Math.max(296, window.innerHeight * 0.62));
    const caption = el("p", "hint");
    const ok = el("button", "primary", "Apply");
    ok.type = "submit";
    const actions = el("div", "row add-hub-actions");
    if (one && T.list.tags[one.hex]) {
      const stop = button("Stop using the template", "quiet", async (node) => {
        const r = await busy(node, () => api("/api/templates/release", { tag: one.hex }));
        if (!r) return;
        toast(`${one.hex} keeps its picture and no longer has a template`);
        close();
      });
      actions.append(stop, el("span", "grow"));
    }
    actions.append(button("Cancel", "", close), ok);

    const form = el("form");
    form.noValidate = true;
    const left = el("div", "tpl-fill-left");
    left.append(labelled("Template", pick), fields, look, note, problem);
    const right = el("div", "tpl-fill-right");
    right.append(box, caption);
    refit.observe(right);
    const columns = el("div", "tpl-fill");
    columns.append(right, left);
    form.append(title, columns, actions);

    /** The value a tag shows now: its own, else the default. */
    const own = (hex, v) => {
      const has = T.list.tags[hex];
      const stored = has?.template === F.template.id ? has.values[v.name] : null;
      return { value: stored ? stored.value : v.default, stored };
    };

    const draw = async () => {
      const seq = ++F.seq;
      const newest = () => seq === F.seq && dialog.open;
      try {
        const r = await drawInto(glass, { ...F.template, values: F.touched, tag: F.tags[0].hex }, newest);
        if (!r) return;
        problem.textContent = r.diagnostics.filter((p) => p.level === "error").map((p) => p.msg).join(" ");
        const cut = r.diagnostics.some((p) => p.level === "warn" && p.at !== "variables");
        look.textContent = cut ? "Some of the text does not fit and is cut off. Try a shorter one." : "";
      } catch (err) {
        if (!newest()) return;
        problem.textContent = err.message;
      }
      ok.disabled = Boolean(problem.textContent);
    };

    const choose = () => {
      F.template = usable.find((t) => t.id === pick.value) || null;
      F.touched = {};
      F.seq += 1;
      problem.textContent = "";
      look.textContent = "";
      fields.replaceChildren();
      ok.disabled = !F.template;
      right.hidden = !F.template;
      note.textContent = "";
      if (!F.template) return;
      F.tags = rows.filter((row) => fits(F.template, row));
      for (const v of F.template.variables) {
        const all = F.tags.map((row) => own(row.hex, v));
        const same = all.every((a) => a.value === all[0].value);
        const field = labelled(v.label, valueInput(v, same ? all[0].value : undefined, (value) => {
          F.touched[v.name] = value;
          clearTimeout(F.timer);
          F.timer = setTimeout(draw, 250);
        }));
        const from = F.tags.length === 1 ? all[0].stored : null;
        if (from && from.source !== "manual") {
          field.append(el("span", "hint", `Set by ${from.source}, ${ageText(Date.now() / 1000 - from.at)} ago`));
        }
        fields.append(field);
      }
      const notes = [];
      const out = rows.length - F.tags.length;
      if (out) notes.push(`${plural(out, "selected tag")} of another size ${out === 1 ? "is" : "are"} left out.`);
      const apps = F.tags.filter((row) => T.list.apps[row.hex]);
      if (apps.length) {
        notes.push(`This stops the app ${[...new Set(apps.map((r) => T.list.apps[r.hex]))].join(", ")} on ${
          one ? "this tag" : plural(apps.length, "tag")}.`);
      }
      if (rows.length > 1) notes.push("Fields you leave alone keep each tag's own value.");
      note.textContent = notes.join(" ");
      caption.textContent = `Preview of ${F.tags[0].hex}. The tag shows it after its next check-in.`;
      draw();
    };
    pick.addEventListener("change", choose);

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!F.template || ok.disabled) return;
      if ([...fields.querySelectorAll("input")].some((i) => i.validity.badInput)) {
        problem.textContent = "One of the numbers or dates is not complete.";
        return;
      }
      ok.disabled = true;
      try {
        const r = await api("/api/templates/apply",
          { id: F.template.id, tags: F.tags.map((row) => row.hex), values: F.touched });
        report(r, `${F.template.name} queued`);
        close();
      } catch (err) {
        problem.textContent = err.message;
        ok.disabled = false;
      }
    });

    dialog.replaceChildren(form);
    if (mine.size === 1 && usable.some((t) => mine.has(t.id))) pick.value = [...mine][0];
    else if (usable.length === 1) pick.value = usable[0].id;
    dialog.showModal();
    choose();
    (fields.querySelector("input, select") || pick).focus();
  }
  window.openTagTemplate = openFill;

  // The first click of a double click opens the tag's details, which narrows the shelf: by the
  // second click another tag, or the details, can be under the pointer. So the pair is matched
  // by time and place here, before anything else sees the second click.
  let first = null;
  document.addEventListener("click", (event) => {
    const was = first;
    first = null;
    if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || !event.detail) return;
    if (was && event.timeStamp - was.at < 500
        && Math.hypot(event.clientX - was.x, event.clientY - was.y) < 8) {
      event.preventDefault();
      event.stopPropagation();
      window.getSelection()?.removeAllRanges();
      openFill([was.hex]);
      return;
    }
    const slot = event.target.closest?.("#fleet-wall .slot");
    if (slot && !event.target.closest("input, a")) {
      first = { hex: slot.dataset.hex, at: event.timeStamp, x: event.clientX, y: event.clientY };
    }
  }, true);

  $("bulk-template").addEventListener("click", () => openFill([...picked]));
  $("inspector-template").addEventListener("click", () => { if (inspected) openFill([inspected]); });

  if (location.hash === "#templates") window.templatesShown();
}());

"use strict";

/* The Templates screen, and the popout that puts a template on tags from Fleet. Loaded
 * after app.js (uses $, el, toast, plural, picked, tagRows, ageText).
 *
 * A template is a layout with named variables, made for one tag size, with a layout of its own
 * for any other. In the editor draft.layout and draft.display are those of the size being
 * looked at (T.size); draft.sizes has them all. Saving one sends
 * nothing: its tags are marked out of date until "Update tags". The popout opens with a
 * double click on a tag on the shelf, or for a selection from the bar below the shelf. It
 * sends only the fields that were touched, so the other values stay as they are per tag.
 */
(function () {
  const TYPES = [["text", "Text"], ["number", "Number"], ["date", "Date"], ["bool", "Yes / no"],
    ["choice", "Choice"], ["list", "List"], ["calc", "Sum"], ["rule", "Rule"]];
  /** A sum or rule is worked out from the others: nobody fills it in. */
  const fillable = (v) => v.type !== "calc" && v.type !== "rule";
  const DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
  const STEP_ICON = {
    done: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    running: '<span class="dev-spin" aria-hidden="true"></span>',
    error: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M4.5 4.5l7 7M11.5 4.5l-7 7" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>',
    stopped: '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><rect x="4.5" y="4.5" width="7" height="7" rx="1" fill="currentColor"/></svg>',
  };
  const PENCIL_SVG = '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11.4 2.4a1.6 1.6 0 0 1 2.2 2.2L5.5 12.7 2.5 13.5l.8-3 8.1-8.1z"/></svg>';
  const STOP_SVG = '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><rect x="3" y="3" width="10" height="10" rx="1.8" fill="currentColor"/></svg>';
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const T = {
    list: null,          // the last GET /api/templates
    draft: null,         // the template in the editor: see draftOf()
    size: "",            // the display whose layout is being edited
    saved: "",           // its JSON as saved, to know when it is dirty
    starter: false,      // a new template nobody has changed yet: the AI starts from nothing
    chat: [],            // conversation turns of this editing session
    pictures: [],        // the conversation's newest reference pictures, sent along each time
    job: null,           // the running AI job: {id, status, step, steps, seconds, stopping}
    tab: "design",
    previewMode: "defaults", // "defaults" | "test" | "tag:<HEX>"
    testValues: {},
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
  const plain = (draft) => JSON.stringify([draft.name, draft.sizes, draft.variables, draft.pictures]);
  const copyOf = (value) => JSON.parse(JSON.stringify(value));

  /** A template as the editor holds it: {id, rev, name, main, sizes: {display: layout}, variables,
   *  pictures: {name: true when the server has it, else base64}}, and layout and display of T.size. */
  function draftOf(t) {
    const draft = { id: t.id || null, rev: t.rev || 0, name: t.name || "", main: t.display,
      sizes: { [t.display]: t.layout, ...copyOf(t.layouts || {}) }, variables: copyOf(t.variables || []),
      pictures: Array.isArray(t.pictures) ? Object.fromEntries(t.pictures.map((n) => [n, true])) : { ...t.pictures } };
    return Object.defineProperties(draft, {
      layout: { get() { return this.sizes[T.size]; }, set(text) { this.sizes[T.size] = text; } },
      display: { get() { return T.size; } },
    });
  }
  /** The draft for the server, seen from one size (the main one to save it). */
  const bodyOf = (d, display = T.size) => {
    const { [display]: layout, ...layouts } = d.sizes;
    return { id: d.id, rev: d.rev, name: d.name, display, layout, layouts, variables: d.variables, pictures: d.pictures };
  };
  const layoutFor = (t, display) => (t.display === display ? t.layout : t.layouts?.[display]);
  const dirty = () => Boolean(T.draft) && plain(T.draft) !== T.saved;

  async function load() {
    T.list = await api("api/templates");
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
    const r = await api("api/templates/render", body);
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

  /** A list as it is typed: a line per row, | between the columns. */
  const rowsText = (v, value) => (Array.isArray(value)
    ? value.map((row) => v.columns.map((c) => String(row[c.name] ?? "")).join(" | ").replace(/( \| *)+$/, "")).join("\n") : value || "");

  // ── one input per variable type (the defaults, and the popout) ─────────────
  /** `value` undefined: the selected tags differ. `changed(value)` runs on every edit. */
  function valueInput(v, value, changed) {
    const mixed = value === undefined;
    if (v.type === "list") {
      const area = el("textarea", "tpl-rows");
      area.rows = 4;
      area.spellcheck = false;
      area.value = mixed ? "" : rowsText(v, value);
      area.placeholder = mixed ? "Different per tag" : v.columns.map((c) => c.name).join(" | ");
      area.addEventListener("input", () => changed(area.value));
      return area;
    }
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
    const r = await busy(node, () => api("api/templates/update", { id: t.id }));
    if (r) report(r, `${t.name} queued`);
    await load().catch(() => {});
    return r;
  }

  function renderList() {
    T.draft = null;
    const head = el("div", "screen-head");
    const title = el("h1", null, "Templates");
    title.id = "templates-title";
    head.append(title, el("span", "grow"), button("Import", "", importFile),
      button("New template", "primary", () => openNew()));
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
      card.append(open, el("strong", null, t.name), el("span", "hint",
        [t.display, ...Object.keys(t.layouts)].map((id, _, all) => (all.length > 1 ? inches(displayOf(id)) : sizeText(displayOf(id)))).join(" and ")),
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
    T.size = t.display;
    T.draft = draftOf(t);
    T.saved = plain(T.draft);
    Object.assign(T, {
      tab: "design", starter: false, chat: [], pictures: [], job: null,
      previewMode: "defaults", testValues: {},
    });
    renderEditor();
    window.scrollTo(0, 0);
  }

  function leaveEditor() {
    if (dirty() && !confirm("Leave without saving? The changes to this template are lost.")) return;
    if (T.job && T.job.id) api("api/templates/ai/stop", { job: T.job.id }).catch(() => {});
    T.job = null;
    T.draft = null;
    load().then(renderList, (err) => toast(err.message, "bad"));
  }

  const E = {};          // the editor's live elements

  /** Names the layout reads. With the variables, its history, colour or icon counts as reading it. */
  function layoutVars(layout, variables = []) {
    const found = new Set();
    const reads = /\{\{([\s\S]*?)\}\}|\b(?:if|each|values|labels|mark)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;
    let m;
    while ((m = reads.exec(layout || ""))) {
      const expr = (m[1] ?? m[2] ?? m[3] ?? "").replace(/'[^']*'|"[^"]*"/g, "''");
      for (const hit of expr.matchAll(/(?<![\w.])data\.([A-Za-z_]\w*)/g)) found.add(hit[1]);
    }
    for (const v of [...variables].reverse()) {       // a rule or sum uses what stands above it
      if (["_history", "_times", "_color", "_icon"].some((end) => found.has(v.name + end))) found.add(v.name);
      if (!found.has(v.name)) continue;
      if (v.type === "rule") found.add(v.of);
      if (v.type === "calc") for (const word of (v.expr || "").match(/[A-Za-z_]\w*/g) || []) found.add(word);
    }
    return found;
  }

  function renderEditor() {
    const d = T.draft;
    const head = el("div", "screen-head tpl-head");
    const back = button("Templates", "quiet", leaveEditor);
    back.setAttribute("aria-label", "Back to all templates");

    // Click-to-edit template title right in the header
    const titleWrap = el("div", "tpl-title-wrap");
    const titleBtn = el("button", "tpl-title-btn");
    titleBtn.type = "button";
    titleBtn.title = "Click to rename this template";
    const titleText = el("h1");
    titleText.id = "templates-title";
    const titleEditIco = el("span", "tpl-title-ico");
    titleEditIco.innerHTML = PENCIL_SVG;
    titleBtn.append(titleText, titleEditIco);
    const titleInput = el("input", "tpl-title-input");
    titleInput.maxLength = 60;
    titleInput.placeholder = "Untitled template";
    titleInput.setAttribute("aria-label", "Template name");
    titleInput.hidden = true;
    let nameBeforeEdit = "";
    const openTitleEdit = (selectAll = true) => {
      nameBeforeEdit = T.draft.name;
      titleInput.value = T.draft.name;
      titleBtn.hidden = true;
      titleInput.hidden = false;
      titleInput.classList.remove("is-invalid");
      titleInput.focus();
      if (selectAll) titleInput.select();
    };
    const closeTitleEdit = (revert) => {
      if (titleInput.hidden) return;
      if (revert) {
        T.draft.name = nameBeforeEdit;
        markDirty();
      }
      titleInput.hidden = true;
      titleBtn.hidden = false;
      syncTitle();
    };
    titleBtn.addEventListener("click", () => openTitleEdit(true));
    titleInput.addEventListener("input", () => {
      T.draft.name = titleInput.value;
      titleInput.classList.remove("is-invalid");
      markDirty();
    });
    titleInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter") { event.preventDefault(); closeTitleEdit(false); titleBtn.focus(); }
      else if (event.key === "Escape") { event.preventDefault(); closeTitleEdit(true); titleBtn.focus(); }
    });
    titleInput.addEventListener("blur", () => closeTitleEdit(false));
    titleWrap.append(titleBtn, titleInput);
    E.titleBtn = titleBtn;
    E.titleText = titleText;
    E.titleInput = titleInput;
    E.openTitleEdit = openTitleEdit;

    E.dirty = el("span", "tpl-dirty");
    E.dirty.setAttribute("role", "status");
    E.del = button("Delete", "danger", remove);
    E.del.hidden = !d.id;
    E.save = button("Save", "primary", save);
    const out = button("Export", "", exportFile);
    out.title = "Save this template as a file, to share it or keep a copy";
    head.append(back, titleWrap, E.dirty, el("span", "grow"), out, E.del, E.save);

    // Left rail: preview glass, orientation + preview-values controls, diagnostics right below glass, then tag stats
    const side = el("aside", "tpl-side");
    side.setAttribute("aria-label", "Preview");
    const shown = glassBox(() => Math.max(280, window.innerHeight - 280));
    E.glass = shown.glass;

    const previewBar = el("div", "tpl-preview-bar");
    const orientGroup = el("div", "segmented tpl-orient");
    orientGroup.setAttribute("role", "group");
    orientGroup.setAttribute("aria-label", "Orientation");
    E.orientBtns = {};
    for (const [val, label] of [["portrait", "Portrait"], ["landscape", "Landscape"]]) {
      const b = button(label, "", () => setOrientation(val));
      b.dataset.orient = val;
      orientGroup.append(b);
      E.orientBtns[val] = b;
    }
    const modePick = el("select", "tpl-preview-pick");
    modePick.setAttribute("aria-label", "Preview values");
    modePick.addEventListener("change", () => {
      T.previewMode = modePick.value;
      renderTestValues();
      preview();
    });
    E.previewPick = modePick;
    previewBar.append(orientGroup, modePick);

    E.testBox = el("div", "tpl-test-box");
    E.testBox.hidden = true;
    E.problems = el("ul", "dev-diags");
    E.tags = el("div", "tpl-tags");
    side.append(shown.box, previewBar, E.testBox, E.problems, E.tags);
    refit.observe(side);

    const main = el("div", "tpl-main");
    const tabs = el("div", "tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "Template");
    const parts = [
      ["design", "Design", designPart()],
      ["variables", "Variables", variablesPart()],
      ["pictures", "Pictures", picturesPart()],
      ["layout", "Layout code", layoutPart()],
      ["connect", "Connect", connectPart()],
    ];
    E.tabBtns = {};
    E.parts = Object.fromEntries(parts.map(([id, , part]) => [id, part]));
    if (!d.id && T.tab === "connect") T.tab = "design";
    const pick = (id) => {
      if (id === "connect" && !T.draft.id) id = "design";
      T.tab = id;
      for (const node of tabs.children) {
        const on = node.dataset.tab === id;
        node.setAttribute("aria-selected", String(on));
        node.tabIndex = on ? 0 : -1;
      }
      for (const [key, , part] of parts) part.hidden = key !== id;
      if (id === "layout") syncLayoutEditor();
      if (id === "connect") renderConnectPart();
    };
    E.pickTab = pick;
    for (const [id, word, part] of parts) {
      const tab = button(word, "", () => pick(id));
      tab.id = `tpl-tab-${id}`;
      tab.dataset.tab = id;
      tab.setAttribute("role", "tab");
      if (id === "connect") tab.hidden = !d.id;
      part.setAttribute("role", "tabpanel");
      part.setAttribute("aria-labelledby", tab.id);
      tabs.append(tab);
      E.tabBtns[id] = tab;
    }
    tabs.addEventListener("keydown", (event) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      const visible = parts.filter(([id]) => !E.tabBtns[id].hidden);
      const at = visible.findIndex(([id]) => id === T.tab);
      pick(visible[(at + step + visible.length) % visible.length][0]);
      tabs.querySelector('[aria-selected="true"]').focus();
    });
    main.append(tabs, ...parts.map(([, , part]) => part));
    pick(T.tab);

    const body = el("div", "tpl-body");
    body.append(side, main);
    root.replaceChildren(head, body);
    syncTitle();
    syncOrientation();
    syncVarTabCount();
    renderTagsPart();
    renderPreviewModeOptions();
    renderTestValues();
    changed(0);
  }

  function syncTitle() {
    if (!E.titleText || !T.draft) return;
    const name = T.draft.name.trim();
    E.titleText.textContent = name || "Untitled template";
    E.titleBtn.classList.toggle("is-empty", !name);
    if (!E.titleInput.hidden && document.activeElement !== E.titleInput) E.titleInput.value = T.draft.name;
  }

  function syncOrientation() {
    if (!E.orientBtns || !T.draft) return;
    const way = orientationOf(T.draft.layout);
    for (const [val, btn] of Object.entries(E.orientBtns)) {
      btn.classList.toggle("on", val === way);
      btn.setAttribute("aria-pressed", String(val === way));
    }
  }

  function setOrientation(way) {
    const d = T.draft;
    if (!d || orientationOf(d.layout) === way) return;
    const was = T.starter;
    const bare = d.layout.replace(/(<screen\b[^>]*?)\s+orientation\s*=\s*("[^"]*"|'[^']*')/, "$1");
    d.layout = bare.replace(/<screen\b/, `<screen orientation="${way}"`);
    syncOrientation();
    syncLayoutEditor();
    changed();
    T.starter = was;
  }

  function syncVarTabCount() {
    if (!E.tabBtns?.variables || !T.draft) return;
    const n = T.draft.variables.length;
    E.tabBtns.variables.textContent = n ? `Variables (${n})` : "Variables";
  }

  /** Only update save/dirty state (no preview re-render, e.g. when editing the name). */
  function markDirty() {
    const is = dirty();
    E.dirty.textContent = is ? "Not saved" : "";
    E.save.disabled = Boolean(T.draft.id) && !is;
  }

  /** Something in the draft changed: the save state now, the preview a moment later. */
  function changed(wait = 350) {
    if (wait) T.starter = false;
    markDirty();
    clearTimeout(T.timer);
    T.timer = setTimeout(preview, wait);
  }

  function renderPreviewModeOptions() {
    if (!E.previewPick || !T.draft) return;
    const now = T.list.templates.find((t) => t.id === T.draft.id);
    const bound = now?.tags || [];
    const rowsByHex = Object.fromEntries((typeof tagRows === "function" ? tagRows() : []).map((r) => [r.hex, r]));
    const opts = [option("defaults", "Preview: Defaults"), option("test", "Preview: Test values…")];
    for (const hex of bound) {
      const alias = rowsByHex[hex]?.alias;
      opts.push(option(`tag:${hex}`, `Tag ${hex}${alias ? ` (${alias})` : ""}`));
    }
    E.previewPick.replaceChildren(...opts);
    if (![...E.previewPick.options].some((o) => o.value === T.previewMode)) T.previewMode = "defaults";
    E.previewPick.value = T.previewMode;
  }

  function renderTestValues() {
    if (!E.testBox || !T.draft) return;
    const on = T.previewMode === "test";
    E.testBox.hidden = !on;
    if (!on) return;
    const head = el("div", "tpl-test-head");
    head.append(el("span", "hint", "Preview overrides (not saved)"),
      button("Reset", "quiet", () => { T.testValues = {}; renderTestValues(); preview(); }));
    const fields = el("div", "tpl-test-fields");
    if (!T.draft.variables.length) {
      fields.append(el("p", "hint", "This template has no variables yet."));
    } else {
      for (const v of T.draft.variables.filter(fillable)) {
        const cur = v.name in T.testValues ? T.testValues[v.name] : v.default;
        fields.append(labelled(v.label || v.name, valueInput(v, cur, (value) => {
          T.testValues[v.name] = value;
          clearTimeout(T.timer);
          T.timer = setTimeout(preview, 200);
        })));
      }
    }
    E.testBox.replaceChildren(head, fields);
  }

  async function preview() {
    const mine = ++T.seq;
    const newest = () => mine === T.seq && Boolean(T.draft);
    let problems;
    const body = bodyOf(T.draft);
    if (T.previewMode === "test") {
      const valid = {};
      for (const v of T.draft.variables) {
        if (v.name in T.testValues) valid[v.name] = T.testValues[v.name];
      }
      body.values = valid;
    } else if (T.previewMode.startsWith("tag:")) {
      body.tag = T.previewMode.slice(4);
    }
    try {
      const r = await drawInto(E.glass, body, newest);
      if (!r) return;
      problems = r.diagnostics;
    } catch (err) {
      if (!newest()) return;
      problems = [{ level: "error", msg: err.message }];
    }
    E.problems.replaceChildren(...problems.filter((p) => p.level !== "info").map((p) => {
      const item = el("li", p.level === "error" ? "is-error" : "is-warning");
      item.append(el("span", null, p.level === "error" ? "Error" : "Warning"), " ");
      if (p.at === "variables") {
        const ref = button("variables", "code-ref", () => E.pickTab("variables"));
        ref.title = "Open the Variables tab";
        item.append(ref, " ");
      } else if (p.at) {
        const ref = button(p.at, "code-ref", () => {
          const ln = typeof CodeEdit !== "undefined" ? CodeEdit.xmlLine(T.draft.layout, p.at) : 1;
          gotoLayoutLine(ln || 1);
        });
        ref.title = "Jump to this element in Layout code";
        item.append(ref, " ");
      }
      item.append(p.msg);
      return item;
    }));
  }

  // ── the AI (Design tab) ────────────────────────────────────────────────────
  function designPart() {
    const part = el("div", "tpl-panel");
    const head = el("div", "tpl-ai-head");
    head.append(el("h3", null, "Describe the label"));
    E.aiStatus = el("span", "pill tpl-ai-pill");
    E.aiStatus.hidden = true;
    E.newChat = button("New conversation", "quiet", () => {
      if (T.job) return;
      T.chat = [];
      T.pictures = [];
      renderChat();
      syncPromptControls();
      E.ask.focus();
    });
    E.newChat.title = "Clear this chat so the AI starts a fresh conversation (your template stays as is)";
    head.append(E.aiStatus, el("span", "grow"), E.newChat);

    E.chat = el("div", "tpl-chat");
    E.liveTurn = el("div", "tpl-live");
    E.liveTurn.setAttribute("aria-live", "polite");
    E.liveTurn.hidden = true;

    const form = el("form", "dev-prompt");
    E.ask = el("textarea");
    E.ask.rows = 2;
    E.ask.setAttribute("aria-label", "Describe the label or what to change");
    E.ask.placeholder = T.draft.id ? "Make the price bigger and add a red sale banner"
      : "A price label: the product name on top, a big price, and the price per kilo below it";
    E.send = el("button", "primary", "Send");
    E.send.type = "submit";
    E.stop = el("button", "danger tpl-stop");
    E.stop.type = "button";
    E.stop.innerHTML = `${STOP_SVG}<span>Stop</span>`;
    E.stop.hidden = true;
    E.stop.addEventListener("click", stopAi);

    const foot = el("div", "dev-prompt-foot");
    const who = el("span");
    aiModel(who, T.list.ai);
    foot.append(el("span", "grow"), who, E.send, E.stop);
    form.append(E.ask, foot);
    E.refs = aiRefs(form, E.ask, foot);
    form.addEventListener("submit", (event) => { event.preventDefault(); askAi(); });
    E.ask.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        if (!T.job) askAi();
      }
    });
    part.append(head, E.chat, E.liveTurn, form);
    renderChat();
    renderLiveTurn();
    syncPromptControls();
    return part;
  }

  function syncPromptControls() {
    if (!E.send) return;
    const running = Boolean(T.job);
    const stopping = Boolean(T.job?.stopping);
    E.send.hidden = running;
    E.send.disabled = running || Boolean(T.list?.ai?.error);
    E.stop.hidden = !running;
    E.stop.disabled = stopping;
    E.stop.innerHTML = `${STOP_SVG}<span>${stopping ? "Stopping…" : "Stop"}</span>`;
    if (E.newChat) {
      E.newChat.hidden = !T.chat.length;
      E.newChat.disabled = running;
    }
    if (E.aiStatus) {
      E.aiStatus.hidden = !running;
      if (running) {
        const secs = T.job.seconds != null ? ` · ${Math.round(T.job.seconds)} s` : "";
        E.aiStatus.textContent = `${stopping ? "Stopping" : "Working"}${secs}`;
      }
    }
  }

  /** Line-level LCS diff between two layout XML strings. */
  function diffLayout(beforeText, afterText) {
    const x = String(beforeText || "").split("\n");
    const y = String(afterText || "").split("\n");
    if (x.length * y.length > 2e6) return { added: 0, removed: 0, html: '<p class="hint">Too large to compare here.</p>' };
    const n = x.length, m = y.length;
    const t = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
    for (let i = n - 1; i >= 0; i--) for (let k = m - 1; k >= 0; k--) {
      t[i][k] = x[i] === y[k] ? t[i + 1][k + 1] + 1 : Math.max(t[i + 1][k], t[i][k + 1]);
    }
    const out = [];
    let i = 0, k = 0, added = 0, removed = 0;
    while (i < n || k < m) {
      if (i < n && k < m && x[i] === y[k]) { out.push([" ", x[i], i + 1, k + 1]); i++; k++; }
      else if (i < n && (k >= m || t[i + 1][k] >= t[i][k + 1])) { out.push(["-", x[i], i + 1, null]); removed++; i++; }
      else { out.push(["+", y[k], null, k + 1]); added++; k++; }
    }
    const keep = out.map((_, idx) => out.slice(Math.max(0, idx - 2), idx + 3).some((l) => l[0] !== " "));
    let html = "", gap = false;
    const hl = (line) => (typeof CodeEdit !== "undefined" ? CodeEdit.highlight("xml", line).replace(/\n$/, "") : esc(line)) || " ";
    out.forEach((l, idx) => {
      if (!keep[idx]) { if (!gap) html += '<div class="dev-dl dev-gap">⋯</div>'; gap = true; return; }
      gap = false;
      const cls = l[0] === "+" ? "dev-dl-add" : l[0] === "-" ? "dev-dl-del" : "";
      html += `<div class="dev-dl ${cls}"><span class="dev-dl-n">${l[2] ?? ""}</span><span class="dev-dl-n">${l[3] ?? ""}</span><span class="dev-dl-sign">${l[0]}</span><span class="dev-dl-code">${hl(l[1])}</span></div>`;
    });
    return { added, removed, html: `<pre class="dev-diff-body">${html}</pre>` };
  }

  function summarizeChanges(before, after) {
    const beforeVars = Object.fromEntries((before.variables || []).map((v) => [v.name, v]));
    const afterVars = Object.fromEntries((after.variables || []).map((v) => [v.name, v]));
    const addedVars = Object.keys(afterVars).filter((k) => !(k in beforeVars));
    const removedVars = Object.keys(beforeVars).filter((k) => !(k in afterVars));
    const changedVars = Object.keys(afterVars).filter((k) => k in beforeVars
      && JSON.stringify(beforeVars[k]) !== JSON.stringify(afterVars[k]));
    const layoutChanged = before.layout !== after.layout;
    const diff = layoutChanged ? diffLayout(before.layout, after.layout) : null;
    const nameChanged = before.name !== after.name;
    return { nameChanged, addedVars, removedVars, changedVars, layoutChanged, diff };
  }

  function stepsListEl(steps, running) {
    const ol = el("ol", "dev-steps tpl-steps");
    const rows = (steps && steps.length) ? steps : (running ? [{ title: "Starting", detail: "", state: "running" }] : []);
    ol.innerHTML = rows.map((s) => `<li class="dev-step is-${esc(s.state || "done")}">
      <span class="dev-step-ico">${STEP_ICON[s.state] || STEP_ICON.done}</span>
      <span class="dev-step-text"><span class="dev-step-title">${esc(s.title)}</span>
      ${s.detail ? `<span class="dev-step-detail">${esc(s.detail)}</span>` : ""}</span></li>`).join("");
    return ol;
  }

  function formatRawEl(raw) {
    const pre = el("pre", "tpl-raw");
    let text = String(raw || "");
    let isJson = false;
    try {
      text = JSON.stringify(JSON.parse(text), null, 2);
      isJson = true;
    } catch {
      /* keep raw text as returned by the model */
    }
    if (typeof CodeEdit !== "undefined" && isJson) pre.innerHTML = CodeEdit.highlight("json", text);
    else pre.textContent = text;
    return pre;
  }

  function turnCard(m) {
    const card = el("div", `tpl-turn is-${m.status || "done"}`);
    if (m.status === "done") {
      card.append(el("p", "tpl-turn-summary", m.content || "The label is ready."));
    } else if (m.status === "stopped") {
      card.append(el("p", "tpl-turn-summary is-stopped", "Stopped before finishing. The template was not changed."));
    } else {
      card.append(el("p", "warning tpl-turn-summary", m.error || m.content || "Request failed."));
    }

    // Metadata line: model, effort, duration, tokens, repairs
    const metaBits = [];
    if (m.model) metaBits.push(m.model);
    if (m.effort) metaBits.push(m.effort);
    if (m.seconds != null) metaBits.push(`${m.seconds} s`);
    if (m.usage?.output) metaBits.push(`${Number(m.usage.output).toLocaleString()} tokens out`);
    if (m.usage?.cached) metaBits.push(`${Number(m.usage.cached).toLocaleString()} cached`);
    if (m.repairs) metaBits.push(`${plural(m.repairs, "repair")}`);
    if (metaBits.length) card.append(el("div", "tpl-turn-meta", metaBits.join(" · ")));

    // Changes summary badges
    if (m.changes) {
      const c = m.changes;
      const chips = el("div", "tpl-turn-changes");
      if (c.nameChanged && m.after?.name) chips.append(el("span", "tpl-chip", `Name → ${m.after.name}`));
      if (c.diff) {
        const chip = el("span", "tpl-chip");
        chip.innerHTML = `Layout <span class="dev-add">+${c.diff.added}</span> <span class="dev-del">−${c.diff.removed}</span>`;
        chips.append(chip);
      }
      if (c.addedVars.length) chips.append(el("span", "tpl-chip is-add", `+${c.addedVars.join(", +")}`));
      if (c.changedVars.length) chips.append(el("span", "tpl-chip", `~${c.changedVars.join(", ~")}`));
      if (c.removedVars.length) chips.append(el("span", "tpl-chip is-del", `−${c.removedVars.join(", −")}`));
      if (chips.childElementCount) card.append(chips);
    }

    // Expandable insight: Steps / Layout diff / Raw response
    const hasSteps = Boolean(m.steps?.length);
    const hasDiff = Boolean(m.changes?.diff);
    const hasRaw = Boolean(m.raw);
    const footer = el("div", "tpl-turn-foot");
    if (hasSteps || hasDiff || hasRaw) {
      const details = el("details", "tpl-turn-details");
      if (m.status === "error") details.open = true;
      const labels = [];
      if (hasSteps) labels.push(`${plural(m.steps.length, "step")}`);
      if (hasDiff) labels.push("diff");
      if (hasRaw) labels.push("response");
      details.append(el("summary", null, `Inspect (${labels.join(", ")})`));

      const panes = [];
      const bar = el("div", "tpl-inspect-tabs");
      const body = el("div", "tpl-inspect-body");
      const addPane = (id, label, build) => {
        const node = el("div", "tpl-inspect-pane");
        node.append(build());
        panes.push([id, label, node]);
      };
      if (hasSteps) addPane("steps", "Steps", () => stepsListEl(m.steps, false));
      if (hasDiff) {
        addPane("diff", "Layout diff", () => {
          const wrap = el("div", "dev-diff");
          wrap.innerHTML = m.changes.diff.html;
          return wrap;
        });
      }
      if (hasRaw) addPane("raw", "Raw response", () => formatRawEl(m.raw));
      const selectPane = (id) => {
        for (const b of bar.children) b.setAttribute("aria-pressed", String(b.dataset.pane === id));
        for (const [key, , node] of panes) node.hidden = key !== id;
      };
      for (const [id, label, node] of panes) {
        const b = button(label, "quiet", () => selectPane(id));
        b.dataset.pane = id;
        bar.append(b);
        body.append(node);
      }
      if (panes.length > 1) details.append(bar);
      details.append(body);
      selectPane(m.status === "error" && hasRaw ? "raw" : panes[0][0]);
      footer.append(details);
    }
    if (m.before) {
      const restore = button("Restore before this", "quiet tpl-restore", () => restoreSnapshot(m.before));
      restore.disabled = Boolean(T.job);
      footer.append(restore);
    }
    if (footer.childElementCount) card.append(footer);
    return card;
  }

  function renderChat() {
    if (!E.chat) return;
    const nodes = T.chat.map((m) => {
      if (m.role === "user") {
        const said = el("div", "tpl-said");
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
        said.append(el("span", "tpl-said-text", m.content));
        return said;
      }
      return turnCard(m);
    });
    E.chat.replaceChildren(...nodes);
    syncPromptControls();
  }

  function renderLiveTurn() {
    if (!E.liveTurn) return;
    if (!T.job) {
      E.liveTurn.hidden = true;
      E.liveTurn.replaceChildren();
      syncPromptControls();
      return;
    }
    const live = el("div", "tpl-turn is-running");
    const head = el("div", "tpl-turn-live-head");
    const secs = T.job.seconds != null ? `${Math.round(T.job.seconds)} s` : "0 s";
    head.append(el("strong", null, T.job.stopping ? "Stopping…" : (T.job.step || "Working")),
      el("span", "hint", secs));
    live.append(head, stepsListEl(T.job.steps, true));
    E.liveTurn.replaceChildren(live);
    E.liveTurn.hidden = false;
    syncPromptControls();
  }

  function restoreSnapshot(snap) {
    if (T.job || !T.draft) return;
    if (snap.size in T.draft.sizes) T.size = snap.size;
    T.draft.name = snap.name;
    T.draft.layout = snap.layout;
    T.draft.variables = JSON.parse(JSON.stringify(snap.variables));
    T.starter = false;
    applyDraftUpdate();
    toast("Restored the template to before that AI change");
  }

  function applyDraftUpdate() {
    syncTitle();
    syncOrientation();
    syncLayoutEditor();
    renderVariables();
    syncVarTabCount();
    renderTestValues();
    renderConnectPart();
    renderTagsPart();
    changed(0);
  }

  document.addEventListener("ai-choice", (event) => {
    if (T.list) T.list.ai = event.detail;
    syncPromptControls();
  });

  async function stopAi() {
    const job = T.job;
    if (!job || job.stopping) return;
    job.stopping = true;
    renderLiveTurn();
    if (!job.id) return;
    try {
      await api("api/templates/ai/stop", { job: job.id });
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  async function askAi() {
    const prompt = E.ask.value.trim();
    const d = T.draft;
    if (!prompt || T.job || T.list.ai.error) return;
    const mine = () => T.draft === d;                // still the template that was asked about
    const added = E.refs.images();
    const pictures = added.length ? added : T.pictures;    // a follow-up is about the same ones
    const history = [];
    for (let i = 0; i < T.chat.length; i++) {
      const m = T.chat[i];
      if (m.role === "user") {
        const next = T.chat[i + 1];
        if (next && next.role === "assistant" && next.status === "done") {
          history.push({ role: "user", content: m.content }, { role: "assistant", content: next.content });
        }
      }
    }
    const size = T.size, others = bodyOf(d).layouts;
    const before = {
      name: d.name, layout: d.layout, size,
      variables: JSON.parse(JSON.stringify(d.variables)),
    };

    T.chat.push({ role: "user", content: prompt, pictures: added });
    E.ask.value = "";
    E.refs.clear();
    T.job = { id: null, status: "running", step: "Starting", steps: [], seconds: 0, stopping: false };
    renderChat();
    renderLiveTurn();
    E.liveTurn.scrollIntoView({ block: "nearest" });

    try {
      const started = await api("api/templates/ai", {
        prompt, display: d.display, orientation: orientationOf(d.layout), history,
        images: pictures, name: d.name,
        layout: T.starter ? "" : d.layout, variables: T.starter ? [] : d.variables,
        id: d.id, layouts: others, pictures: d.pictures,
      });
      if (!mine()) return;
      T.job.id = started.job;
      if (T.job.stopping) await api("api/templates/ai/stop", { job: started.job }).catch(() => {});

      let r;
      for (;;) {
        await new Promise((resolve) => { setTimeout(resolve, 700); });
        if (!mine() || !T.job) return;
        r = await api(`api/templates/ai?job=${encodeURIComponent(started.job)}`);
        if (!mine() || !T.job) return;
        T.job.step = r.step;
        T.job.steps = r.steps || [];
        T.job.seconds = r.seconds;
        if (r.status !== "running") break;
        renderLiveTurn();
      }

      T.job = null;
      renderLiveTurn();
      if (r.status === "stopped") {
        T.chat.push({
          role: "assistant", status: "stopped", content: "Stopped",
          steps: r.steps || [], raw: r.raw || "", model: r.model, effort: r.effort,
          seconds: r.seconds, usage: r.usage, repairs: r.repairs,
        });
        renderChat();
        return;
      }
      if (r.status === "error") {
        T.chat.push({
          role: "assistant", status: "error", content: r.error || "Request failed", error: r.error,
          steps: r.steps || [], raw: r.raw || "", model: r.model, effort: r.effort,
          seconds: r.seconds, usage: r.usage, repairs: r.repairs,
        });
        renderChat();
        return;
      }

      T.pictures = pictures;
      T.starter = false;
      d.sizes[size] = r.draft.layout;
      d.variables = r.draft.variables;
      d.name = d.name || r.draft.name;
      const after = {
        name: d.name, layout: d.sizes[size],
        variables: JSON.parse(JSON.stringify(d.variables)),
      };
      T.chat.push({
        role: "assistant", status: "done", content: r.summary || "The label is ready.",
        steps: r.steps || [], raw: r.raw || "", model: r.model, effort: r.effort,
        seconds: r.seconds, usage: r.usage, repairs: r.repairs,
        changes: summarizeChanges(before, after), before, after,
      });
      applyDraftUpdate();
      renderChat();
      E.chat.lastElementChild?.scrollIntoView({ block: "nearest" });
      E.ask.focus();
      for (const note of r.notes || []) toast(`Link not read. ${note}`, "bad");
    } catch (err) {
      if (!mine()) return;
      T.job = null;
      renderLiveTurn();
      T.chat.push({ role: "assistant", status: "error", content: err.message, error: err.message, steps: [] });
      renderChat();
    }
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
      syncVarTabCount();
      renderTestValues();
      changed();
      E.vars.lastElementChild.querySelector("input").select();
    }));
    renderVariables();
    return part;
  }

  /** A number can remember its last values, for a <chart>. */
  function historyPart(v) {
    const part = el("div");
    const keep = el("select"), every = el("select");
    keep.append(option("0", "No"), ...[...new Set([12, 24, 48, 96, v.keep || 24])].sort((a, b) => a - b)
      .map((n) => option(String(n), `The last ${n}`)));
    keep.value = String(v.keep || 0);
    const words = { 15: "every 15 minutes", 30: "every 30 minutes", 60: "every hour", 120: "every 2 hours",
      180: "every 3 hours", 360: "every 6 hours", 720: "every 12 hours", 1440: "every day" };
    const now = v.every || 60;
    if (!words[now]) words[now] = `every ${now} minutes`;
    every.append(...Object.entries(words).map(([n, text]) => option(n, text)));
    every.value = String(now);
    every.setAttribute("aria-label", `How far apart the values of ${v.label || v.name} are`);
    const hint = el("p", "hint");
    const paint = () => {
      every.hidden = hint.hidden = !v.keep;
      if (!v.keep) return;
      const day = Math.round(1440 / v.every);
      const code = `<chart values="data.${v.name}_history" labels="data.${v.name}_times" h="60"/>`;
      const copy = button(code, "quiet tpl-var-token", () => navigator.clipboard?.writeText(code)
        .then(() => toast("Copied"), () => toast(code)));
      copy.title = "Copy the layout code";
      hint.replaceChildren(copy, el("br"), day > 1
        ? `The chart moves on ${words[v.every]}: up to ${day} pictures a day, and each costs battery.`
        : "The chart moves on once a day or less.", " Until a tag has its own values, the preview shows made-up ones.");
    };
    const change = () => {
      if (Number(keep.value)) Object.assign(v, { keep: Number(keep.value), every: Number(every.value) });
      else { delete v.keep; delete v.every; }
      paint();
      changed();
    };
    keep.addEventListener("change", change);
    every.addEventListener("change", change);
    const pair = el("div", "tpl-pair");
    pair.append(keep, every);
    part.append(labelled("Remember values", pair), hint);
    paint();
    return part;
  }

  // ── lists, sums and rules ──────────────────────────────────────────────────
  const above = (v) => T.draft.variables.slice(0, T.draft.variables.indexOf(v))
    .filter((one) => one.type !== "rule" && one.type !== "list");

  function copyLine(code) {
    const copy = button(code, "quiet tpl-var-token", () => navigator.clipboard?.writeText(code)
      .then(() => toast("Copied"), () => toast(code)));
    copy.title = "Copy the layout code";
    return copy;
  }

  function columnsPart(v) {
    const part = el("div");
    const input = el("input", "tpl-code");
    input.spellcheck = false;
    input.value = v.columns.map((c) => (c.from && c.from !== c.name ? `${c.name}=${c.from}` : c.name)).join(", ");
    input.addEventListener("change", () => {
      const was = v.columns.map((c) => c.name);
      v.columns = input.value.split(",").map((one) => one.trim()).filter(Boolean).map((one) => {
        const [name, from] = one.split("=").map((side) => side.trim());
        return { name, from: from || name };
      });
      if (Array.isArray(v.default)) {               // a renamed column keeps its place
        v.default = v.default.map((row) => Object.fromEntries(v.columns.map((c, i) => [c.name, row[c.name] ?? row[was[i]] ?? ""])));
      }
      renderVariables();
      changed();
    });
    const hint = el("p", "hint");
    hint.append(copyLine(`<repeat each="data.${v.name}" as="row"><text>{{ row.${v.columns[0]?.name || "name"} }}</text></repeat>`),
      el("br"), "One row per line, with | between the columns. For a linked list, title=summary fills title from the field summary.");
    part.append(labelled("Columns, with commas", input), hint);
    return part;
  }

  function sumPart(v) {
    const part = el("div");
    const input = el("input", "tpl-code");
    input.spellcheck = false;
    input.value = v.expr || "";
    input.placeholder = "price / grams * 1000";
    input.addEventListener("input", () => { v.expr = input.value; changed(); });
    const names = above(v).map((one) => one.name).join(", ");
    part.append(labelled("Sum", input), el("p", "hint", names ? `Can use: ${names}. Round it in the layout: {{ data.${v.name} | fixed:2 }}`
      : "Put the variables it uses above it."));
    return part;
  }

  const OPS = [["<", "is below"], ["<=", "is at most"], [">", "is above"], [">=", "is at least"], ["=", "is"],
    ["!=", "is not"], ["contains", "contains"], ["empty", "is empty"]];

  function rulePart(v) {
    const part = el("div", "tpl-rule");
    const choices = above(v);
    const of = el("select");
    of.append(...choices.map((one) => option(one.name, one.label || one.name)));
    of.value = v.of;
    of.addEventListener("change", () => { v.of = of.value; renderVariables(); changed(); });
    part.append(labelled("Looks at", of));
    if (!choices.length) {
      part.append(el("p", "hint", "Put the variable it looks at above it."));
      return part;
    }
    const kind = choices.find((one) => one.name === v.of)?.type;
    const looks = (at, name) => {                  // the words, colour and icon of one case
      const text = el("input");
      text.value = at.text || "";
      text.maxLength = 80;
      text.placeholder = "Words to show";
      text.setAttribute("aria-label", `${name}: words`);
      text.addEventListener("input", () => { at.text = text.value; changed(); });
      const color = el("select");
      color.append(option("black", "Black"), option("red", "Red"), option("yellow/red", "Yellow, else red"), option("white", "White"));
      color.value = at.color || "black";
      color.setAttribute("aria-label", `${name}: colour`);
      color.addEventListener("change", () => { at.color = color.value; changed(); });
      const icon = el("select");
      icon.append(option("", "No icon"), ...T.list.icons.map((one) => option(one, one)));
      icon.value = at.icon || "";
      icon.setAttribute("aria-label", `${name}: icon`);
      icon.addEventListener("change", () => { at.icon = icon.value; changed(); });
      return [text, color, icon];
    };
    v.cases.forEach((one, n) => {
      const name = `Rule ${n + 1}`;
      const line = el("div", "tpl-case");
      const op = el("select");
      op.append(...OPS.filter(([id]) => (kind === "bool" ? id === "=" : kind !== "date" || id !== "contains")).map(([id, words]) => option(id, words)));
      op.value = one.op;
      op.setAttribute("aria-label", `${name}: compare`);
      op.addEventListener("change", () => { one.op = op.value; renderVariables(); changed(); });
      let value;
      if (kind === "bool") {
        value = el("select");
        value.append(option("yes", "yes"), option("no", "no"));
        value.value = ["yes", "true"].includes(String(one.value)) ? "yes" : "no";
        if (one.op !== "=" || !["yes", "no"].includes(one.value)) Object.assign(one, { op: "=", value: value.value });
      } else {
        value = el("input");
        value.value = one.value ?? "";
        value.placeholder = kind === "date" ? "days from today" : "10";
      }
      value.hidden = one.op === "empty";
      value.setAttribute("aria-label", `${name}: value`);
      value.addEventListener("input", () => { one.value = value.value; changed(); });
      const drop = button("Remove", "quiet", () => { v.cases.splice(n, 1); renderVariables(); changed(); });
      drop.setAttribute("aria-label", `Remove rule ${n + 1}`);
      drop.disabled = v.cases.length < 2;
      line.append(el("span", "tpl-case-word", n ? "or if it" : "If it"), op, value, el("span", "tpl-case-word", "show"), ...looks(one, name), drop);
      part.append(line);
    });
    const rest = el("div", "tpl-case");
    rest.append(el("span", "tpl-case-word", "Otherwise show"), ...looks(v.else, "Otherwise"));
    const hint = el("p", "hint");
    hint.append(copyLine(`<text color="{{ data.${v.name}_color }}">{{ data.${v.name} }}</text>`), el("br"),
      "The first rule that fits counts.", kind === "date" ? " A date is compared in days from today: 0 is today, below 0 is past." : "",
      ` The icon is data.${v.name}_icon.`);
    part.append(rest, button("Add rule", "", () => {
      v.cases.push({ op: "<", value: "", text: "", color: "black", icon: "" });
      renderVariables();
    }), hint);
    return part;
  }

  // ── pictures ───────────────────────────────────────────────────────────────
  function picturesPart() {
    E.pictures = el("div", "tpl-panel");
    renderPictures();
    return E.pictures;
  }

  /** A picture file as a PNG no larger than any panel. */
  async function smallPng(file) {
    const bitmap = await createImageBitmap(file);
    const k = Math.min(1, 800 / Math.max(bitmap.width, bitmap.height));
    for (let scale = k; ; scale *= 0.75) {
      const canvas = el("canvas");
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      const pen = canvas.getContext("2d");
      pen.imageSmoothingQuality = "high";
      pen.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      const data = canvas.toDataURL("image/png").split(",")[1];
      if (data.length < 390000 || canvas.width < 64) return data;     // 300 KB before base64
    }
  }

  function renderPictures() {
    if (!E.pictures || !T.draft) return;
    const d = T.draft;
    const file = el("input");
    file.type = "file";
    file.accept = "image/*";
    file.multiple = true;
    file.hidden = true;
    file.addEventListener("change", async () => {
      for (const one of file.files) {
        const base = one.name.replace(/\.[^.]*$/, "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 36) || "picture";
        try {
          d.pictures[`${base}.png`] = await smallPng(one);
        } catch {
          toast(`${one.name} is not a picture this browser can read`, "bad");
        }
      }
      if (T.draft !== d) return;
      renderPictures();
      changed();
    });
    const grid = el("div", "tpl-pics");
    for (const [name, data] of Object.entries(d.pictures)) {
      const card = el("figure");
      const img = el("img");
      img.alt = name;
      img.src = data === true ? `api/templates/picture?id=${encodeURIComponent(d.id)}&name=${encodeURIComponent(name)}` : `data:image/png;base64,${data}`;
      const line = el("figcaption");
      const drop = button("Remove", "quiet", () => { delete d.pictures[name]; renderPictures(); changed(); });
      drop.setAttribute("aria-label", `Remove ${name}`);
      line.append(el("span", "tpl-pic-name", name), drop);
      card.append(img, line, copyLine(`<image src="${name}" w="fill" h="80" fit="contain"/>`));
      grid.append(card);
    }
    E.pictures.replaceChildren(
      el("p", "hint", "Logos and photos for this template. The panel has no greys: add dither=\"true\" to a photo to draw them as dots. "
        + "For another picture per tag, make a Choice variable with the file names and use src=\"{{ data.name }}\"."),
      grid, button("Add picture", "", () => file.click()), file);
  }

  // ── a template as a file ───────────────────────────────────────────────────
  async function exportFile(node) {
    const d = T.draft;
    await busy(node, async () => {
      const { id, rev, ...body } = bodyOf(d, d.main);
      body.pictures = { ...body.pictures };
      for (const [name, data] of Object.entries(body.pictures)) {
        if (data !== true) continue;
        const answer = await fetch(`api/templates/picture?id=${encodeURIComponent(d.id)}&name=${encodeURIComponent(name)}`);
        if (!answer.ok) throw new Error(`${name} could not be read`);
        const bytes = new Uint8Array(await answer.arrayBuffer());
        let text = "";
        for (let i = 0; i < bytes.length; i += 8192) text += String.fromCharCode(...bytes.subarray(i, i + 8192));
        body.pictures[name] = btoa(text);
      }
      const link = el("a");
      link.href = URL.createObjectURL(new Blob([JSON.stringify({ shelfkit_template: 1, ...body }, null, 2)], { type: "application/json" }));
      link.download = `${(d.name.trim() || "template").toLowerCase().replace(/[^a-z0-9]+/g, "-")}.shelfkit.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    });
  }

  function importFile() {
    const file = el("input");
    file.type = "file";
    file.accept = ".json,application/json";
    file.addEventListener("change", async () => {
      let t;
      try {
        t = JSON.parse(await file.files[0].text());
      } catch {
        t = null;
      }
      if (!t || !t.shelfkit_template || typeof t.layout !== "string" || !Array.isArray(t.variables)) {
        toast("That is not a template exported by ShelfKit", "bad");
        return;
      }
      if (!displayOf(t.display)) {
        toast("That template is for a tag size this server does not know", "bad");
        return;
      }
      const layouts = Object.fromEntries(Object.entries(t.layouts || {}).filter(([id]) => displayOf(id)));
      openEditor({ ...t, id: null, rev: 0, layouts });
      T.saved = "";                          // not here yet: ask before it is lost
      markDirty();
      toast("Look it over and press Save to keep it");
    });
    file.click();
  }

  function renderVariables() {
    if (!E.vars || !T.draft) return;
    const list = T.draft.variables;
    const used = layoutVars(T.draft.layout, list);
    E.vars.replaceChildren(...list.map((v) => {
      const row = el("section");
      const title = el("h3", null, v.label || v.name);
      const tokenBtn = button(`{{ data.${v.name} }}`, "quiet tpl-var-token", () => {
        const snippet = `{{ data.${v.name} }}`;
        navigator.clipboard?.writeText(snippet).then(
          () => toast(`Copied ${snippet}`),
          () => toast(snippet),
        );
      });
      tokenBtn.title = "Copy layout expression";
      const unused = el("span", "pill tpl-var-unused", "Unused");
      unused.title = "This variable is not referenced in Layout code yet";
      unused.hidden = used.has(v.name);

      const text = (key, places, max) => {
        const input = el("input");
        input.value = v[key];
        input.placeholder = places;
        input.maxLength = max;
        input.addEventListener("input", () => {
          v[key] = input.value;
          title.textContent = v.label || v.name;
          if (key === "name") {
            tokenBtn.textContent = `{{ data.${v.name} }}`;
            unused.hidden = layoutVars(T.draft.layout, list).has(v.name);
          }
          renderTestValues();
          changed();
        });
        return input;
      };
      const name = text("name", "price", 32);
      name.className = "tpl-code";
      name.spellcheck = false;
      const type = el("select");
      type.className = "tpl-type";
      type.append(...TYPES.map(([id, word]) => option(id, word)));
      type.value = v.type;
      type.addEventListener("change", () => {
        v.type = type.value;
        v.default = v.type === "bool" ? false : "";
        for (const key of ["keep", "every", "columns", "expr", "of", "cases", "else"]) delete v[key];
        if (v.type === "list") v.columns = [{ name: "name", from: "name" }, { name: "value", from: "value" }];
        if (v.type === "calc") v.expr = "";
        if (v.type === "rule") {
          v.of = (above(v).at(-1) || { name: "" }).name;
          v.cases = [{ op: "<", value: 10, text: "Low", color: "red", icon: "" }];
          v.else = { text: "Fine", color: "black", icon: "" };
        }
        if (v.type === "choice" && !v.options.length) v.options = ["Option 1", "Option 2"];
        renderVariables();
        renderTestValues();
        changed();
      });
      const drop = button("Remove", "quiet", () => {
        list.splice(list.indexOf(v), 1);
        renderVariables();
        syncVarTabCount();
        renderTestValues();
        changed();
      });
      drop.setAttribute("aria-label", `Remove the variable ${v.label || v.name}`);
      const top = el("div", "inspector-line tpl-var-head");
      top.append(title, tokenBtn, unused, el("span", "grow"), drop);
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
          renderTestValues();
          changed();
        });
        row.append(labelled("Options, with commas", options));
      }
      if (v.type === "number") row.append(historyPart(v));
      if (v.type === "list") row.append(columnsPart(v));
      if (v.type === "calc") row.append(sumPart(v));
      if (v.type === "rule") row.append(rulePart(v));
      if (fillable(v)) row.append(labelled("Default", valueInput(v, v.default, (value) => { v.default = value; changed(); })));
      return row;
    }));
  }

  // ── layout code (with CodeEdit XML highlighting & line gutter) ─────────────
  const CODE_PAD = 12;
  const CODE_LINE_H = 20;

  function layoutPart() {
    const part = el("div", "tpl-panel");
    const hint = el("p", "hint", "Read a variable as {{ data.name }}. Every element and icon is in the ");
    const link = el("a", null, "layout reference");
    link.href = `api/layout/skill?display=${encodeURIComponent(T.draft.display)}`;
    link.target = "_blank";
    hint.append(link, ".");

    const ide = el("div", "ide tpl-code-box");
    const code = el("div", "ide-code");
    const gutter = el("pre", "ide-gutter");
    gutter.setAttribute("aria-hidden", "true");
    const area = el("div", "ide-area");
    const curline = el("div", "ide-curline");
    const hl = el("pre", "ide-hl");
    hl.setAttribute("aria-hidden", "true");
    const input = el("textarea", "ide-input");
    input.spellcheck = false;
    input.setAttribute("aria-label", "Layout code");
    input.value = T.draft.layout;
    area.append(curline, hl, input);
    code.append(gutter, area);
    ide.append(code);

    E.layout = input;
    E.layoutHl = hl;
    E.layoutGutter = gutter;
    E.layoutCurline = curline;
    E.layoutRefLink = link;

    const syncScroll = () => {
      hl.style.transform = `translate(${-input.scrollLeft}px, ${-input.scrollTop}px)`;
      gutter.style.transform = `translateY(${-input.scrollTop}px)`;
      const ln = input.value.slice(0, input.selectionStart).split("\n").length;
      curline.style.transform = `translateY(${CODE_PAD + (ln - 1) * CODE_LINE_H - input.scrollTop}px)`;
    };
    E.syncLayoutScroll = syncScroll;

    input.addEventListener("input", () => {
      T.draft.layout = input.value;
      syncOrientation();
      paintLayoutEditor();
      renderVariables();
      changed();
    });
    input.addEventListener("scroll", syncScroll);
    input.addEventListener("click", syncScroll);
    input.addEventListener("keyup", syncScroll);
    input.addEventListener("keydown", (event) => {
      if (event.key !== "Tab") return;
      event.preventDefault();
      const s = input.selectionStart, e = input.selectionEnd;
      input.value = `${input.value.slice(0, s)}  ${input.value.slice(e)}`;
      input.setSelectionRange(s + 2, s + 2);
      input.dispatchEvent(new Event("input"));
    });

    part.append(hint, ide);
    paintLayoutEditor();
    return part;
  }

  function paintLayoutEditor() {
    if (!E.layout) return;
    const text = E.layout.value;
    if (typeof CodeEdit !== "undefined") E.layoutHl.innerHTML = CodeEdit.highlight("xml", text);
    else E.layoutHl.textContent = text;
    const lines = text.split("\n").length;
    if (Number(E.layoutGutter.dataset.lines) !== lines) {
      E.layoutGutter.textContent = `${Array.from({ length: lines }, (_, k) => k + 1).join("\n")}\n`;
      E.layoutGutter.dataset.lines = String(lines);
    }
    E.syncLayoutScroll?.();
  }

  function syncLayoutEditor() {
    if (!E.layout || !T.draft) return;
    if (E.layout.value !== T.draft.layout) E.layout.value = T.draft.layout;
    if (E.layoutRefLink) E.layoutRefLink.href = `api/layout/skill?display=${encodeURIComponent(T.draft.display)}`;
    paintLayoutEditor();
  }

  function gotoLayoutLine(line) {
    E.pickTab("layout");
    const input = E.layout;
    if (!input) return;
    const lines = input.value.split("\n");
    const ln = Math.max(1, Math.min(lines.length, Number(line) || 1));
    let pos = 0;
    for (let k = 0; k < ln - 1; k++) pos += lines[k].length + 1;
    input.focus({ preventScroll: true });
    input.setSelectionRange(pos, pos);
    input.scrollTop = Math.max(0, (ln - 1) * CODE_LINE_H - input.clientHeight / 3);
    E.syncLayoutScroll?.();
    E.layoutCurline.classList.remove("flash");
    void E.layoutCurline.offsetWidth;
    E.layoutCurline.classList.add("flash");
  }

  /** How another program sets the values: the same call the popout's fields end up in. */
  function connectPart() {
    const part = el("div", "tpl-panel");
    E.connect = part;
    renderConnectPart();
    return part;
  }

  function renderConnectPart() {
    if (!E.connect || !T.draft) return;
    const d = T.draft;
    const now = T.list.templates.find((t) => t.id === d.id);
    const values = Object.fromEntries(d.variables.filter(fillable).slice(0, 3).map((v) => [v.name, v.default]));
    E.connect.replaceChildren(
      el("p", "hint", "Another program can set the values by sending this to the server. Only the tags whose picture changes are redrawn."),
      el("pre", "tpl-call", `POST ${new URL("api/templates/values", location.href).href}\nContent-Type: application/json\n\n${
        JSON.stringify({ tags: [now?.tags?.[0] || "0101"], values, source: "my-program" }, null, 2)}`),
    );
  }

  /** Edit the layout of another size. */
  function showSize(id) {
    T.size = id;
    syncOrientation();
    syncLayoutEditor();
    renderVariables();
    renderTagsPart();
    const was = T.starter;
    changed(0);
    T.starter = was;
  }

  function renderTagsPart() {
    const now = T.list.templates.find((t) => t.id === T.draft.id);
    const stale = now?.stale.length || 0;
    const figures = el("div", "tpl-figures");
    const sizeBox = el("div");
    const sizes = Object.keys(T.draft.sizes);
    sizeBox.append(el("span", null, sizes.length > 1 ? "Tag sizes" : "Tag size"));
    const d = displayOf(T.draft.display);
    if (!T.draft.id && sizes.length === 1) {
      const size = el("select", "tpl-size-pick");
      size.setAttribute("aria-label", "Tag size");
      size.append(...T.list.displays.map((one) => option(one.id, sizeText(one))));
      size.value = T.draft.display;
      size.addEventListener("change", () => {
        const was = T.starter;
        T.draft.sizes = { [size.value]: T.draft.layout };
        T.draft.main = T.size = size.value;
        const panel = displayOf(T.draft.display);
        setOrientation(panel.width > panel.height ? "landscape" : "portrait");
        syncLayoutEditor();
        renderTagsPart();
        T.starter = was;
      });
      sizeBox.append(size);
    } else if (sizes.length > 1) {
      const row = el("div", "segmented");
      row.setAttribute("role", "group");
      row.setAttribute("aria-label", "The size being edited");
      for (const id of sizes) {
        const one = button(inches(displayOf(id)), id === T.size ? "on" : "", () => showSize(id));
        one.setAttribute("aria-pressed", String(id === T.size));
        row.append(one);
      }
      sizeBox.append(row, el("span", null, `${d.width} × ${d.height}`));
      if (T.size !== T.draft.main) {
        sizeBox.append(button("Remove this size", "quiet", () => {
          delete T.draft.sizes[T.size];
          showSize(T.draft.main);
          changed();
        }));
      }
    } else {
      sizeBox.append(el("strong", null, inches(d)), el("span", null, `${d.width} × ${d.height}`));
    }
    const usedBox = el("div");
    usedBox.append(
      el("span", null, "In use on"),
      el("strong", null, now?.tags.length ? plural(now.tags.length, "tag") : "No tags"),
      el("span", null, (now?.tags || []).join(", ")),
    );
    const missing = T.list.displays.filter((one) => !(one.id in T.draft.sizes));
    if (missing.length) {
      const add = el("select", "tpl-size-pick");
      add.setAttribute("aria-label", "Add a tag size");
      add.append(option("", "Add a size…"), ...missing.map((one) => option(one.id, sizeText(one))));
      add.addEventListener("change", () => {
        T.draft.sizes[add.value] = T.draft.layout;    // to start from; the AI or the owner fits it
        showSize(add.value);
        const panel = displayOf(T.size);
        if (panel.width > panel.height) setOrientation("landscape");
        changed();
        toast("This size starts as a copy. Change it here, or ask the AI to fit it to this size.");
      });
      sizeBox.append(add);
    }
    figures.append(sizeBox, usedBox);
    E.tags.replaceChildren(figures);
    if (!stale) return;
    E.tags.append(el("p", "hint", `${plural(stale, "tag")} still ${stale === 1 ? "shows" : "show"} an older version. `
      + "Updating costs each a screen refresh."),
    button(`Update ${plural(stale, "tag")}`, "", async (node) => {
      const draft = T.draft;
      await updateTags(now, node);
      if (T.draft === draft) { renderTagsPart(); renderPreviewModeOptions(); }
    }));
  }

  async function save(node) {
    const d = T.draft;
    if (!d.name.trim()) {
      E.openTitleEdit(false);
      E.titleInput.classList.add("is-invalid");
      toast("Give the template a name", "bad");
      return;
    }
    const sent = plain(d);
    const r = await busy(node, () => api("api/templates/save", bodyOf(d, d.main)));
    if (T.draft !== d) return;
    if (!r) { markDirty(); return; }
    await load().catch(() => {});
    if (T.draft !== d) return;
    if (plain(d) !== sent) {                 // typed on while it was saving: keep that
      Object.assign(d, { id: r.template.id, rev: r.template.rev });
      T.saved = sent;
    } else {
      const { id, rev, name, sizes, variables, pictures } = draftOf(r.template);
      Object.assign(d, { id, rev, name, sizes, variables, pictures });
      T.saved = plain(d);
      renderVariables();
      renderPictures();
      T.starter = false;
    }
    E.del.hidden = !d.id;
    E.tabBtns.connect.hidden = !d.id;
    syncTitle();
    renderTagsPart();
    renderPreviewModeOptions();
    renderConnectPart();
    markDirty();
    const now = T.list.templates.find((t) => t.id === d.id);
    toast(now?.stale.length ? "Saved. Its tags change when you press Update." : "Saved");
  }

  async function remove(node) {
    const d = T.draft;
    const tags = T.list.templates.find((t) => t.id === d.id)?.tags.length || 0;
    if (!confirm(`Delete ${d.name}?${tags ? ` ${plural(tags, "tag")} will keep the picture but lose the values.` : ""}`)) return;
    const r = await busy(node, () => api("api/templates/delete", { id: d.id }));
    if (!r) return;
    T.draft = null;
    await load().catch(() => {});
    renderList();
  }

  window.templatesShown = async function templatesShown() {
    if (T.draft) return;                     // an open editor stays as it was left
    if (!T.list) root.replaceChildren(el("p", "screen-loading", "Loading templates…"));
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
    const panelOf = (row) => T.list.displays.find((d) => d.width === row.panel[0] && d.height === row.panel[1])?.id;
    const fits = (t, row) => layoutFor(t, panelOf(row)) !== undefined;
    const usable = T.list.templates.filter((t) => rows.some((row) => fits(t, row)));
    const mine = new Set(rows.map((row) => T.list.tags[row.hex]?.template || ""));
    // links: {field: {link, title, value}, or null to unlink}, saved together with the values
    const F = { template: null, tags: [], touched: {}, links: {}, seq: 0, timer: 0 };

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
        const r = await busy(node, () => api("api/templates/release", { tag: one.hex }));
        if (!r) return;
        toast(`${one.hex} keeps its picture and no longer has a template`);
        close();
      });
      actions.append(stop, el("span", "grow"));
    }
    const plan = one ? T.list.schedules[one.hex] : null;
    if (!actions.childElementCount) actions.append(el("span", "grow"));
    actions.prepend(button(plan ? "Change schedule" : "Schedule", "quiet", () => { close(); openSchedule(rows, usable.filter((t) => rows.every((row) => fits(t, row)))); }));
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
      const stored = (has?.template === F.template.id ? has.values : T.list.kept[hex]?.[F.template.id])?.[v.name] || null;
      return { value: stored ? stored.value : v.default, stored };
    };

    const draw = async () => {
      const seq = ++F.seq;
      const newest = () => seq === F.seq && dialog.open;
      try {
        const display = panelOf(F.tags[0]);
        const r = await drawInto(glass, { ...F.template, display, layout: layoutFor(F.template, display), layouts: {},
          values: F.touched, tag: F.tags[0].hex }, newest);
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
      F.links = {};
      F.seq += 1;
      problem.textContent = "";
      look.textContent = "";
      fields.replaceChildren();
      ok.disabled = !F.template;
      right.hidden = !F.template;
      note.textContent = "";
      if (!F.template) return;
      F.tags = rows.filter((row) => fits(F.template, row));
      for (const v of F.template.variables.filter(fillable)) {
        const all = F.tags.map((row) => own(row.hex, v));
        const same = all.every((a) => JSON.stringify(a.value) === JSON.stringify(all[0].value));
        const later = () => { clearTimeout(F.timer); F.timer = setTimeout(draw, 250); };
        const field = labelled(v.label, valueInput(v, same ? all[0].value : undefined, (value) => {
          F.touched[v.name] = value;
          later();
        }));
        const holder = el("div", "tpl-link-row");
        const paintLink = () => {
          const saved = F.tags.map((row) => T.list.tags[row.hex]?.template === F.template.id
            && T.list.links?.[row.hex]?.[v.name]).find(Boolean);
          const now = v.name in F.links ? F.links[v.name] : saved;
          for (const input of field.querySelectorAll("input, select, textarea")) input.disabled = Boolean(now);
          const what = el("span", `hint${now?.error ? " dev-bad" : ""}`, now
            ? `Follows ${now.title}${now.error ? `, but not now: ${now.error}` : ""}` : "");
          holder.replaceChildren(what, now
            ? button("Unlink", "quiet", () => {
              if (saved) F.links[v.name] = null;
              else delete F.links[v.name];
              paintLink();
            })
            : button("Link", "quiet", async () => {
              const found = await window.pickLink(F.template.id, v);
              if (!found) return;
              F.links[v.name] = found;
              if (found.value !== null) {     // null: a topic that said nothing yet
                F.touched[v.name] = found.value;
                field.querySelector("input, select, textarea").value = v.type === "bool" ? (found.value ? "yes" : "no")
                  : v.type === "list" ? rowsText(v, found.value) : String(found.value);
              }
              paintLink();
              later();
            }));
          holder.querySelector("button").setAttribute("aria-label", `${now ? "Unlink" : "Link"} ${v.label}`);
        };
        const from = F.tags.length === 1 ? all[0].stored : null;
        if (from && from.source !== "manual") {
          field.append(el("span", "hint", `Set by ${from.source}, ${ageText(Date.now() / 1000 - from.at)} ago`));
        }
        fields.append(field, holder);
        paintLink();
      }
      const notes = [];
      if (plan?.next) notes.push(`This tag has a schedule: it changes again ${momentText(plan.next)}.`);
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
        const r = await api("api/templates/apply",
          { id: F.template.id, tags: F.tags.map((row) => row.hex), values: F.touched });
        const tags = F.tags.map((row) => row.hex).filter((hex) => r.results[hex]?.ok);
        for (const [name, found] of Object.entries(F.links)) {
          if (!tags.length) break;
          await window.integrationsApi(found ? "/link" : "/unlink", { tags, name, ...(found ? found.link : {}) });
        }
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

  // ── a schedule: another template or app by day and time ────────────────────
  const momentText = (iso) => new Date(iso).toLocaleString([], { weekday: "long", hour: "2-digit", minute: "2-digit" });

  function openSchedule(rows, usable) {
    const mine = rows.map((row) => T.list.schedules[row.hex]);
    const steps = copyOf(mine.find(Boolean)?.steps || []);
    const title = el("h2", null, rows.length === 1 ? `Schedule for ${rows[0].hex}${rows[0].alias ? `, ${rows[0].alias}` : ""}`
      : `Schedule for ${plural(rows.length, "tag")}`);
    title.id = "tpl-fill-title";
    const lines = el("div", "tpl-steps-list");
    const problem = el("p", "warning");
    problem.setAttribute("role", "alert");
    const shows = [...usable.map((t) => [t.id, t.name]), ...Object.entries(T.list.app_names).map(([id, name]) => [`app:${id}`, `${name} (app)`])];
    const hex = rows[0].hex;           // the first step starts as what the tag shows now
    const shown = T.list.tags[hex]?.template || (T.list.apps[hex] && `app:${T.list.apps[hex]}`);
    const now = shows.some(([id]) => id === shown) ? shown : shows[0][0];
    const paint = () => {
      lines.replaceChildren(...steps.map((step, n) => {
        const line = el("div", "tpl-step");
        const at = el("input");
        at.type = "time";
        at.value = step.at;
        at.required = true;
        at.setAttribute("aria-label", `Step ${n + 1}: time`);
        at.addEventListener("input", () => { step.at = at.value; });
        const days = el("div", "tpl-days");
        days.setAttribute("role", "group");
        days.setAttribute("aria-label", `Step ${n + 1}: days`);
        DAYS.forEach((day, d) => {
          const one = button(day, step.days.includes(d) ? "on" : "", () => {
            const on = !step.days.includes(d);
            step.days = on ? [...step.days, d].sort() : step.days.filter((x) => x !== d);
            one.classList.toggle("on", on);
            one.setAttribute("aria-pressed", String(on));
          });
          one.setAttribute("aria-pressed", String(step.days.includes(d)));
          days.append(one);
        });
        const show = el("select");
        show.append(...shows.map(([id, name]) => option(id, name)));
        show.value = step.show;
        show.setAttribute("aria-label", `Step ${n + 1}: what it shows`);
        show.addEventListener("change", () => { step.show = show.value; });
        const drop = button("Remove", "quiet", () => { steps.splice(n, 1); paint(); });
        drop.setAttribute("aria-label", `Remove step ${n + 1}`);
        line.append(days, at, show, drop);
        return line;
      }));
      if (!steps.length) lines.append(el("p", "hint", "No steps: the tag keeps what it shows."));
    };
    const add = button("Add step", "", () => {
      const last = steps.at(-1);
      steps.push({ days: last ? [...last.days] : [0, 1, 2, 3, 4, 5, 6], at: last ? "17:00" : "07:00", show: steps.length ? shows[steps.length % shows.length][0] : now });
      paint();
    });
    add.disabled = !shows.length;
    const ok = el("button", "primary", "Save schedule");
    ok.type = "submit";
    const actions = el("div", "row add-hub-actions");
    actions.append(el("span", "grow"), button("Cancel", "", () => dialog.close()), ok);
    const form = el("form");
    const failed = mine.find((p) => p?.error);
    form.append(title, el("p", "hint", "At each time the tag changes to that template or app and stays there until the next step. "
      + "What you put on it by hand also stays until then. Every change is a picture, and costs battery."
      + (failed ? ` The last change did not work: ${failed.error}.` : "")), lines, add, problem, actions);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      ok.disabled = true;
      try {
        const r = await api("api/templates/schedule", { tags: rows.map((row) => row.hex), steps });
        const bad = Object.entries(r.results).filter(([, one]) => !one.ok);
        for (const [hex, one] of bad) toast(`${hex}: ${one.error}`, "bad");
        if (!bad.length) toast(steps.length ? "Schedule saved. The tag now shows what fits this moment." : "Schedule removed");
        dialog.close();
      } catch (err) {
        problem.textContent = err.message;
        ok.disabled = false;
      }
    });
    paint();
    dialog.onclose = null;
    dialog.replaceChildren(form);
    dialog.showModal();
  }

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

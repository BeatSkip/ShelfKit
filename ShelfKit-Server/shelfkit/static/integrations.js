// Settings › Smart home (MQTT for Home Assistant and Gladys, the Home Assistant address, webhooks), and
// the Link picker that the template popout (templates.js) opens.
"use strict";

(function () {
  const root = $("smarthome-root");
  const S = { data: null, notes: {}, timer: 0 };

  async function api(path, body) {
    const response = await fetch(`api/integrations${path}`, body === undefined ? { cache: "no-store" } : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || response.statusText);
    return data;
  }

  const button = (text, cls, onClick) => {
    const node = el("button", cls, text);
    node.type = onClick ? "button" : "submit";
    if (onClick) node.addEventListener("click", () => onClick(node));
    return node;
  };
  const field = (text, name, value, more = {}) => {
    const node = el("label", null, text);
    const input = el("input");
    Object.assign(input, { type: "text", name, value: value ?? "", spellcheck: false, autocomplete: "off" }, more);
    node.append(input);
    return node;
  };
  const tick = (text, name, checked) => {
    const node = el("label", "check");
    const input = el("input");
    Object.assign(input, { type: "checkbox", name, checked });
    node.append(input, el("span", null, text));
    return node;
  };
  const note = (key) => {
    const node = el("p", `hint sh-note${S.notes[key]?.bad ? " dev-bad" : ""}`, S.notes[key]?.text || "");
    node.setAttribute("role", "status");
    node.dataset.note = key;
    return node;
  };
  function say(key, text, bad) {
    S.notes[key] = { text, bad };
    const node = root.querySelector(`[data-note="${key}"]`);
    if (node) node.replaceWith(note(key));
  }

  /** One request from a form's button: disabled while it runs, the outcome in the form's note. */
  async function run(key, node, work, done) {
    node.disabled = true;
    say(key, "One moment…");
    try {
      const r = await work();
      if (r && r.mqtt) S.data = r;
      say(key, (typeof done === "function" ? done(r) : done) || "", r?.ok === false);
      return true;
    } catch (err) {
      say(key, err.message, true);
      return false;
    } finally {
      node.disabled = false;
    }
  }

  const PILL = { up: ["ok", "Connected"], down: ["bad", "Not connected"], off: ["", "Off"], missing: ["bad", "Not installed"] };

  function head(title, pill) {
    const node = el("div", "ai-card-head");
    const state = el("span", `pill ${pill[0]}`, pill[1]);
    state.dataset.pill = title;
    node.append(el("h3", null, title), state);
    return node;
  }

  function mqttCard() {
    const m = S.data.mqtt;
    const form = el("form", "ai-card");
    form.autocomplete = "off";
    const read = () => {
      const f = form.elements;
      const body = { host: f.host.value, port: f.port.value, username: f.username.value, tls: f.tls.checked,
        prefix: f.prefix.value, discovery_prefix: f.discovery_prefix.value };
      if (f.password.value) body.password = f.password.value;
      return body;
    };
    const fields = el("div", "setting-fields");
    fields.append(
      field("Address of the broker", "host", m.host, { placeholder: "192.168.1.10" }),
      field("Port", "port", m.port, { type: "number", min: 1, max: 65535 }),
      field("User name", "username", m.username),
      field("Password", "password", "", { type: "password", autocomplete: "new-password",
        placeholder: m.has_password ? "saved: type to replace" : "" }),
    );
    const more = el("details");
    const extra = el("div", "setting-fields");
    extra.append(field("Topic prefix", "prefix", m.prefix),
      field("Home Assistant discovery prefix", "discovery_prefix", m.discovery_prefix));
    more.append(el("summary", null, "Topics"), extra);
    const actions = el("div", "row ai-actions");
    actions.append(
      button(m.enabled ? "Save" : "Save and connect", "primary"),
      button("Test connection", "", (node) => run("mqtt", node, () => api("/mqtt/test", read()), (r) => r.text)),
    );
    if (m.enabled) {
      actions.append(button("Disconnect", "", async (node) => {
        if (await run("mqtt", node, () => api("/mqtt", { enabled: false }), "Disconnected. The tags stay in the smart home as unavailable.")) render();
      }));
    }
    if (m.enabled && m.devices) {
      actions.append(button("Remove all tags from the smart home", "quiet", async (node) => {
        if (!confirm("Remove every tag from Home Assistant, and disconnect? Automations that use them stop working.")) return;
        if (await run("mqtt", node, () => api("/mqtt/remove", {}), "Removed and disconnected.")) render();
      }));
    }
    form.append(
      head("Tags in Home Assistant and Gladys", PILL[m.status]),
      el("p", "hint", "Every tag appears there by itself, through an MQTT broker: battery, signal, last check-in, taps, "
        + "and the fields of its template, which you can set from an automation. In Gladys you accept each tag once under MQTT."),
      fields, tick("Secure connection (TLS)", "tls", m.tls), more, actions, note("mqtt"),
    );
    if (m.text) form.append(el("p", "hint dev-bad", m.text));
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const ok = await run("mqtt", event.submitter || form.querySelector(".primary"),
        () => api("/mqtt", { ...read(), enabled: true }), "Saved.");
      if (ok) { render(); refreshSoon(); }
    });
    return form;
  }

  function haCard() {
    const h = S.data.ha;
    const form = el("form", "ai-card");
    form.autocomplete = "off";
    const read = () => {
      const body = { url: form.elements.url.value };
      if (form.elements.token.value) body.token = form.elements.token.value;
      return body;
    };
    const fields = el("div", "setting-fields");
    fields.append(
      field("Address", "url", h.url, { placeholder: "http://homeassistant.local:8123" }),
      field("Long-lived access token", "token", "", { type: "password", autocomplete: "new-password",
        placeholder: h.has_token ? "saved: paste to replace" : "paste the token" }),
    );
    const actions = el("div", "row ai-actions");
    actions.append(button("Save", "primary"),
      button("Test", "", (node) => run("ha", node, () => api("/ha/test", read()), (r) => r.text)));
    if (h.has_token) {
      actions.append(button("Remove", "", async (node) => {
        if (!confirm("Remove the address and token? Linked fields keep their last value.")) return;
        if (await run("ha", node, () => api("/ha", { url: "", token: "" }), "Removed.")) render();
      }));
    }
    form.append(
      head("Values from Home Assistant on a tag", h.error ? ["bad", "Not working"] : h.ready ? ["ok", "Set up"] : ["", "Not set up"]),
      el("p", "hint", "With this, each field in a tag's template, and each setting of its app, gets a Link button: pick a sensor and the tag follows it. "
        + "No broker or automation needed. Make the token in Home Assistant under your profile, Security. "
        + "ShelfKit only reads, but a token can do whatever its user can: a separate user that is no administrator is safest."),
      fields, actions, note("ha"),
    );
    if (h.error) form.append(el("p", "hint dev-bad", h.error));
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (await run("ha", event.submitter || form.querySelector(".primary"), () => api("/ha", read()), "Saved.")) render();
    });
    return form;
  }

  function optionsCard() {
    const d = S.data;
    const form = el("form", "ai-card");
    const minutes = el("div", "setting-fields");
    minutes.append(field("Minutes between two pictures", "interval_min", d.interval_min, { type: "number", min: 0, max: 1440 }));
    const group = (title, hint, items, name) => {
      const set = el("fieldset");
      set.append(el("legend", null, title), el("p", "hint", hint));
      for (const item of items) {
        const row = tick(item.name, name, item.shared);
        row.querySelector("input").value = item.id;
        set.append(row);
      }
      if (!items.length) set.append(el("p", "hint", "None yet."));
      return set;
    };
    form.append(
      el("h3", null, "Battery and privacy"),
      minutes,
      el("p", "hint", "Every picture costs battery. The first change is drawn at once; after that a tag gets at most one "
        + "picture in this time, with the newest values. A tap on the tag skips the wait. What you change here in ShelfKit is not held back."),
      group("Templates shared with the smart home", "Everyone on the broker can see their values and picture. The broker and webhooks can set the values.", d.templates, "template"),
      group("Apps shared with the smart home", "Webhooks can change their settings. Everyone on the broker can see their name, picture, values and settings, press their buttons and change their settings. Off until you tick one.", d.apps, "app"),
    );
    const actions = el("div", "row ai-actions");
    actions.append(button("Save", "primary"));
    form.append(actions, note("options"));
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const boxes = (name, on) => [...form.querySelectorAll(`input[name="${name}"]`)].filter((i) => i.checked === on).map((i) => i.value);
      await run("options", form.querySelector(".primary"), () => api("/options", {
        interval_min: form.elements.interval_min.value, share_apps: boxes("app", true), hide_templates: boxes("template", false),
      }), "Saved.");
    });
    return form;
  }

  function linksCard() {
    const links = Object.entries(S.data.links);
    if (!links.length) return null;
    const card = el("div", "ai-card");
    const list = el("ul", "ai-token-list");
    for (const [tag, byName] of links) {
      for (const [name, link] of Object.entries(byName)) {
        const item = el("li");
        item.append(el("code", null, tag), el("span", null, `${name} follows ${link.title}`));
        if (link.error) item.append(el("span", "hint dev-bad", link.error));
        item.append(el("span", "spacer"), button("Unlink", "", async (node) => {
          if (await run("links", node, () => api("/unlink", { tags: [tag], name }), "Unlinked. The field keeps its last value.")) render();
        }));
        list.append(item);
      }
    }
    card.append(el("h3", null, "Linked fields"), list, note("links"));
    return card;
  }

  const splitTags = (text) => text.split(/[\s,;]+/).filter(Boolean);

  function hookList(hooks, describe, extra) {
    const list = el("ul", "ai-token-list");
    for (const h of hooks) {
      const item = el("li");
      item.append(el("strong", null, h.name), el("span", null, describe(h)),
        el("span", "hint", h.tags.length ? `only ${h.tags.join(", ")}` : "all tags"));
      if (h.error) item.append(el("span", "hint dev-bad", h.error));
      else if (h.at) item.append(el("span", "hint", `last used ${ageText(Date.now() / 1000 - h.at)} ago`));
      item.append(el("span", "spacer"), ...(extra ? [extra(h)] : []), button("Remove", "", async (node) => {
        if (!confirm(`Remove the webhook ${h.name}?`)) return;
        S.fresh = null;
        if (await run("hooks", node, () => api("/hooks/remove", { id: h.id }), "Removed.")) render();
      }));
      list.append(item);
    }
    return list;
  }

  /** A secret or address that is shown this once, with a Copy button. */
  function freshBox() {
    const box = el("div", "sh-fresh");
    const code = el("code", "keys-code", S.fresh.value);
    box.append(el("strong", null, S.fresh.title), code, button("Copy", "", async (node) => {
      try { await navigator.clipboard.writeText(S.fresh.value); node.textContent = "Copied"; }
      catch { getSelection().selectAllChildren(code); }      // no clipboard over plain http
    }), el("p", "hint", S.fresh.hint));
    return box;
  }

  function hooksCard() {
    const d = S.data;
    const card = el("div", "ai-card");
    const out = el("form"), into = el("form");
    out.autocomplete = into.autocomplete = "off";
    const outFields = el("div", "setting-fields"), inFields = el("div", "setting-fields");
    outFields.append(field("Name", "name", "", { maxLength: 60, placeholder: "n8n" }),
      field("Address", "url", "", { placeholder: "https://example.com/webhook/shelfkit" }),
      field("Only these tags", "tags", "", { placeholder: "empty: all tags" }));
    const events = el("fieldset");
    events.append(el("legend", null, "Send it when"));
    for (const event of d.hook_events) {
      const row = tick(event.label, "event", false);
      row.querySelector("input").value = event.id;
      events.append(row);
    }
    const outActions = el("div", "row ai-actions"), inActions = el("div", "row ai-actions");
    outActions.append(button("Add", "primary"));
    inActions.append(button("Add", "primary"));
    out.append(outFields, events, outActions);
    inFields.append(field("Name", "name", "", { maxLength: 60, placeholder: "shop" }),
      field("Only these tags", "tags", "", { placeholder: "empty: all tags" }));
    into.append(inFields, inActions);
    const add = (form, path, read, fresh) => form.addEventListener("submit", async (event) => {
      event.preventDefault();
      let answer = null;
      const body = { name: form.elements.name.value, tags: splitTags(form.elements.tags.value), ...read(form) };
      if (await run("hooks", form.querySelector(".primary"), async () => (answer = await api(path, body)), "Added.")) {
        S.fresh = fresh(answer.new);
        render();
        root.querySelector(".sh-fresh")?.scrollIntoView({ block: "nearest" });
      }
    });
    add(out, "/hooks/out", (form) => ({ url: form.elements.url.value,
      events: [...form.querySelectorAll("[name=event]")].filter((i) => i.checked).map((i) => i.value) }), (made) => ({
      title: "Signing secret", value: made.secret,
      hint: "Shown this once. The receiver can check with it that a message is from ShelfKit. Not needed otherwise." }));
    add(into, "/hooks/in", () => ({}), (made) => ({
      title: "Address of the new webhook", value: new URL(`.${made.path}`, location.href).href,
      hint: "Shown this once. Whoever has it can set the fields of these tags, so treat it as a password. "
        + 'Send a POST with JSON: {"tags": ["B0CD"], "values": {"title": "Milk"}}' }));
    const more = (title, form) => { const node = el("details"); node.append(el("summary", null, title), form); return node; };
    card.append(
      el("h3", null, "Webhooks"),
      el("p", "hint", "Without a broker: ShelfKit calls an address when something happens to a tag, or another program calls ShelfKit to set a tag's fields."),
      ...(S.fresh ? [freshBox()] : []),
      el("strong", null, "ShelfKit calls"),
      ...(d.hooks_out.length ? [hookList(d.hooks_out, (h) => h.events.join(", "),
        (h) => button("Send a test", "", (node) => run("hooks", node, () => api("/hooks/test", { id: h.id }), (r) => `${h.name}: ${r.text}`)))] : []),
      more("Add an address to call", out),
      el("strong", null, "Others call ShelfKit"),
      ...(d.hooks_in.length ? [hookList(d.hooks_in, () => "sets fields")] : []),
      more("Add an address for others", into),
      note("hooks"),
    );
    return card;
  }

  function render() {
    root.replaceChildren(...[mqttCard(), haCard(), linksCard(), hooksCard(), optionsCard()].filter(Boolean));
  }

  /** Connecting takes a moment: look again and only touch the state pill, not what is being typed. */
  function refreshSoon(tries = 6) {
    clearTimeout(S.timer);
    S.timer = setTimeout(async () => {
      try { S.data = await api(""); } catch { return; }
      const pill = root.querySelector(".pill");
      const now = PILL[S.data.mqtt.status];
      if (pill) { pill.className = `pill ${now[0]}`; pill.textContent = now[1]; }
      if (S.data.mqtt.status === "down") {
        say("mqtt", S.data.mqtt.text, true);
        if (tries > 1) refreshSoon(tries - 1);
      } else if (S.data.mqtt.status === "up") say("mqtt", "Connected. The tags are in the smart home now.");
    }, 1500);
  }

  window.smartHomeShown = async function () {
    try {
      S.data = await api("");
      S.notes = {};
      S.fresh = null;
      render();
    } catch (err) {
      root.replaceChildren(el("p", "warning", `Couldn't load this: ${err.message}`));
    }
  };

  // ── the Link picker ──────────────────────────────────────────────────────
  const dialog = el("dialog", "add-hub sh-picker");
  dialog.setAttribute("aria-labelledby", "sh-picker-title");
  document.body.append(dialog);
  dialog.addEventListener("keydown", (event) => { if (event.key === "Escape") event.stopPropagation(); });

  /** Choose what field `v` of template `template` follows. Saves nothing itself.
   *  -> {link: {entity | kind, ...}, title, value} or null. value null: the topic said nothing yet */
  window.pickLink = async function (template, v) {
    let home;
    try { home = await api(""); } catch (err) { toast(err.message, "bad"); return null; }
    const ready = { ha: home.ha.ready, mqtt: home.mqtt.status === "up", url: true };
    return new Promise((resolve) => {
      let answer = null, chosen = null, seq = 0, timer = 0;
      const title = el("h2", null, `Link ${v.label}`);
      title.id = "sh-picker-title";
      dialog.onclose = () => { clearTimeout(timer); seq += 1; resolve(answer); };
      const kind = el("select");
      for (const [value, label] of [["ha", "Home Assistant"], ["mqtt", "MQTT topic"], ["url", "Web address"]]) {
        const o = el("option", null, label);
        o.value = value;
        kind.append(o);
      }
      kind.value = ready.ha ? "ha" : ready.mqtt ? "mqtt" : "url";
      const row = (text, node) => { const l = el("label", "inspector-field"); l.append(el("span", null, text), node); return l; };
      const where = el("div");
      const list = el("ul", "sh-results");
      const options = el("div", "sh-options");
      const status = el("p", "hint");
      status.setAttribute("role", "status");
      const ok = button("Link", "primary");
      ok.disabled = true;
      const tell = (text, bad) => { status.className = `hint${bad ? " dev-bad" : ""}`; status.textContent = text; };
      const input = (type, placeholder) => Object.assign(el("input"), { type, placeholder, autocomplete: "off", spellcheck: false });
      const pickOne = (text, name, items) => {
        const select = el("select");
        select.name = name;
        for (const [value, label] of items) {
          const o = el("option", null, label);
          o.value = value;
          select.append(o);
        }
        options.append(row(text, select));
        return select;
      };

      let place = () => ({});                    // the fields above the list, as part of the link
      const read = () => {
        const get = (name) => options.querySelector(`[name=${name}]`);
        return { name: v.name, ...place(), ...(kind.value === "ha" ? { entity: chosen.entity, attribute: get("attribute")?.value || null }
          : { path: get("path") ? get("path").value : chosen.path }),
        round: get("round")?.value || null, unit: Boolean(get("unit")?.checked), urgent: Boolean(get("urgent")?.checked) };
      };
      const look = async () => {
        const mine = ++seq;
        ok.disabled = true;
        tell("");
        const link = read();
        try {
          const r = await api("/look", { ...link, template });
          if (mine !== seq) return;
          ok.found = { link, title: r.title, value: r.value };
          tell(r.value === null ? "This topic said nothing yet. The tag follows it from its first message on."
            : v.type === "list" ? listText(r.value) : `The tag would show: ${r.value === true ? "yes" : r.value === false ? "no" : r.value}`);
          ok.disabled = false;
        } catch (err) {
          if (mine === seq) tell(err.message, true);
        }
      };
      /** What a list gives, and what its rows have when the template's columns find nothing in them. */
      const listText = (rows) => {
        const fields = chosen?.keys?.length ? ` Each row has: ${chosen.keys.join(", ")}. The template's columns choose from these, as name=field.` : "";
        return rows.length ? `${rows.length} rows, the first: ${Object.values(rows[0]).join(" | ")}.${fields}` : `No rows for the columns of ${v.label}.${fields}`;
      };
      const choose = (found, node) => {
        chosen = found;
        for (const b of list.querySelectorAll("button")) b.setAttribute("aria-pressed", String(b === node));
        options.replaceChildren();
        const value = found.state ?? found.value;
        if (found.attributes?.length) pickOne("Use", "attribute", [["", "its state"], ...found.attributes.map((a) => [a, a.replaceAll("_", " ")])]);
        if (found.silent) {
          const path = input("text", "empty: the whole message. JSON: temperature");
          path.name = "path";
          options.append(row("Value in it", path));
        }
        if (v.type === "number" || v.type === "text") {
          const round = pickOne("Round to", "round", [["", "as it is"], ["0", "whole numbers"], ["1", "1 decimal"], ["2", "2 decimals"], ["3", "3 decimals"]]);
          if (value !== undefined && value !== "" && !Number.isNaN(Number(value)) && !Number.isInteger(Number(value))) round.value = "1";
        }
        if (v.type === "text" && found.unit) options.append(tick(`Add ${found.unit}`, "unit", true));
        options.append(tick("Update the tag right away, every time (costs battery)", "urgent", false));
        look();
      };
      options.addEventListener("change", look);
      const fill = (items, empty) => {
        chosen = null;
        ok.disabled = true;
        options.replaceChildren();
        tell(items.length ? "" : empty);
        list.replaceChildren(...items.map(({ found, name, state, code }) => {
          const item = el("li");
          const b = button("", "sh-result", () => choose(found, b));
          b.setAttribute("aria-pressed", "false");
          b.append(el("span", null, name), el("span", "sh-state", state), ...(code ? [el("code", null, code)] : []));
          item.append(b);
          return item;
        }));
      };
      /** One question to the server; an older one that answers late is ignored. */
      const ask = async (work, show) => {
        const mine = ++seq;
        try {
          const r = await work();
          if (mine === seq) show(r);
        } catch (err) {
          if (mine === seq) { fill([], ""); tell(err.message, true); }
        }
      };

      const homeAssistant = () => {
        const search = input("search", "kitchen temperature");
        where.replaceChildren(row("Search", search));
        place = () => ({});
        const find = () => ask(() => api(`/entities?q=${encodeURIComponent(search.value)}`), ({ entities }) => fill(entities.map((found) => ({
          found, name: found.title, state: `${found.state}${found.unit ? ` ${found.unit}` : ""}`, code: found.entity })), "Nothing found."));
        search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(find, 250); });
        find();
        return search;
      };
      const message = () => {
        const mqtt = kind.value === "mqtt";
        const main = mqtt ? input("text", "zigbee2mqtt/kitchen") : input("url", "https://example.com/data.json");
        const token = input("password", "only if it needs one");
        token.autocomplete = "new-password";
        const every = el("select");
        for (const [value, label] of [["15", "15 minutes"], ["60", "hour"], ["360", "6 hours"], ["1440", "day"]]) {
          const o = el("option", null, label);
          o.value = value;
          every.append(o);
        }
        every.value = "60";
        place = () => (mqtt ? { kind: "mqtt", topic: main.value } : { kind: "url", url: main.value, token: token.value || null, every_min: every.value });
        const look2 = button("Read it", "", () => {
          fill([], "");
          tell("One moment…");
          ask(() => api("/explore", { ...place(), list: v.type === "list" }), (r) => {
            fill(r.choices.map((found) => ({ found, name: found.label, state: found.value })), r.silent ? "" : "There is no value in it.");
            if (r.silent) choose({ silent: true });
          });
        });
        const changed = () => { seq += 1; fill([], ""); };      // what was read belongs to another address
        main.addEventListener("input", changed);
        token.addEventListener("input", changed);
        every.addEventListener("change", () => { if (chosen) look(); });
        main.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); look2.click(); } });
        where.replaceChildren(row(mqtt ? "Topic" : "Address", main), ...(mqtt ? [] : [row("Access token", token), row("Read it every", every)]), look2);
        fill([], "");
        return main;
      };
      const setup = () => {
        const mqtt = kind.value === "mqtt";
        place = () => ({});
        fill([], "");
        where.replaceChildren(el("p", "hint", mqtt
          ? "ShelfKit is not connected to an MQTT broker. Set it up first, under Settings, Smart home."
          : "Enter the address of Home Assistant and a token first, under Settings, Smart home."),
        button("Open Settings", "", () => {
          dialog.close();
          document.querySelector(".tpl-dialog")?.close();
          location.hash = "#settings";
          document.querySelector('#settings-tabs [data-tab="smarthome"]')?.click();
        }));
        return kind;
      };
      const show = () => {
        clearTimeout(timer);
        seq += 1;
        list.hidden = !ready[kind.value];
        return (!ready[kind.value] ? setup : kind.value === "ha" ? homeAssistant : message)();
      };
      kind.addEventListener("change", show);

      const actions = el("div", "row add-hub-actions");
      actions.append(button("Cancel", "", () => dialog.close()), ok);
      const form = el("form");
      form.noValidate = true;
      form.append(title, row("Follow", kind), where, list, options, status, actions);
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        if (ok.disabled) return;
        answer = ok.found;
        dialog.close();
      });
      dialog.replaceChildren(form);
      const first = show();
      dialog.showModal();
      first.focus();
    });
  };
  window.integrationsApi = api;

  if (!document.querySelector('section[data-tab="smarthome"]').hidden) window.smartHomeShown();
}());

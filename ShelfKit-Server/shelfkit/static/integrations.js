// Settings › Smart home (MQTT for Home Assistant and Gladys, the Home Assistant address), and
// the Link picker that the template popout (templates.js) opens.
"use strict";

(function () {
  const root = $("smarthome-root");
  const S = { data: null, notes: {}, timer: 0 };

  async function api(path, body) {
    const response = await fetch(`/api/integrations${path}`, body === undefined ? { cache: "no-store" } : {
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
      el("p", "hint", "With this, each field in a tag's template gets a Link button: pick a sensor and the tag follows it. "
        + "No broker or automation needed. Make the token in Home Assistant under your profile, Security. "
        + "ShelfKit only reads, but a token can do whatever its user can: a separate user that is no administrator is safest."),
      fields, actions, note("ha"),
    );
    if (h.error) form.append(el("p", "hint dev-bad", h.error));
    const links = Object.entries(S.data.links);
    if (links.length) {
      const list = el("ul", "ai-token-list");
      for (const [tag, byName] of links) {
        for (const [name, link] of Object.entries(byName)) {
          const item = el("li");
          item.append(el("code", null, tag), el("span", null, `${name} follows ${link.title}`));
          if (link.error) item.append(el("span", "hint dev-bad", link.error));
          item.append(el("span", "spacer"), button("Unlink", "", async (node) => {
            if (await run("ha", node, () => api("/unlink", { tags: [tag], name }), "Unlinked. The field keeps its last value.")) render();
          }));
          list.append(item);
        }
      }
      form.append(el("strong", null, "Linked fields"), list);
    }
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
      group("Templates shared over MQTT", "Their values and picture can be seen, and the values set, by everyone on the broker.", d.templates, "template"),
      group("Apps shared over MQTT", "Everyone on the broker can see their name, picture, values and settings, press their buttons and change their settings. Off until you tick one.", d.apps, "app"),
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

  function render() {
    root.replaceChildren(mqttCard(), haCard(), optionsCard());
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
   *  -> {link: {entity, ...}, title, value} or null */
  window.pickLink = async function (template, v) {
    let ready = false;
    try { ready = (await api("")).ha.ready; } catch (err) { toast(err.message, "bad"); return null; }
    return new Promise((resolve) => {
      let answer = null, chosen = null, seq = 0, timer = 0;
      const title = el("h2", null, `Link ${v.label}`);
      title.id = "sh-picker-title";
      const actions = el("div", "row add-hub-actions");
      const cancel = button("Cancel", "", () => dialog.close());
      dialog.onclose = () => { clearTimeout(timer); seq += 1; resolve(answer); };
      if (!ready) {
        actions.append(cancel, button("Open Settings", "primary", () => {
          dialog.close();
          document.querySelector(".tpl-dialog")?.close();
          location.hash = "#settings";
          document.querySelector('#settings-tabs [data-tab="smarthome"]')?.click();
        }));
        dialog.replaceChildren(title, el("p", "hint", "A field can follow a value in Home Assistant. Enter its address and a token first, under Settings, Smart home."), actions);
        dialog.showModal();
        return;
      }
      const search = el("input");
      Object.assign(search, { type: "search", placeholder: "kitchen temperature", autocomplete: "off" });
      const searchLabel = el("label", "inspector-field");
      searchLabel.append(el("span", null, "Search"), search);
      const list = el("ul", "sh-results");
      const options = el("div", "sh-options");
      const status = el("p", "hint");
      status.setAttribute("role", "status");
      const ok = button("Link", "primary");
      ok.disabled = true;

      const read = () => ({ name: v.name, entity: chosen.entity, attribute: options.querySelector("[name=attribute]")?.value || null,
        round: options.querySelector("[name=round]")?.value || null, unit: Boolean(options.querySelector("[name=unit]")?.checked),
        urgent: Boolean(options.querySelector("[name=urgent]")?.checked) });
      const look = async () => {
        const mine = ++seq;
        ok.disabled = true;
        status.className = "hint";
        status.textContent = "";
        try {
          const r = await api("/look", { ...read(), template });
          if (mine !== seq) return;
          answer = null;
          ok.found = { link: read(), title: r.title, value: r.value };
          status.textContent = `The tag would show: ${r.value === true ? "yes" : r.value === false ? "no" : r.value}`;
          ok.disabled = false;
        } catch (err) {
          if (mine !== seq) return;
          status.className = "hint dev-bad";
          status.textContent = err.message;
        }
      };
      const choose = (found, node) => {
        chosen = found;
        for (const b of list.querySelectorAll("button")) b.setAttribute("aria-pressed", String(b === node));
        options.replaceChildren();
        const pick = (text, name, items) => {
          const select = el("select");
          select.name = name;
          for (const [value, label] of items) {
            const o = el("option", null, label);
            o.value = value;
            select.append(o);
          }
          const row = el("label", "inspector-field");
          row.append(el("span", null, text), select);
          options.append(row);
        };
        if (found.attributes.length) pick("Use", "attribute", [["", "its state"], ...found.attributes.map((a) => [a, a.replaceAll("_", " ")])]);
        if (v.type === "number" || v.type === "text") {
          pick("Round to", "round", [["", "as it is"], ["0", "whole numbers"], ["1", "1 decimal"], ["2", "2 decimals"], ["3", "3 decimals"]]);
          if (!Number.isNaN(Number(found.state)) && found.state !== "") options.querySelector("[name=round]").value = "1";
        }
        if (v.type === "text" && found.unit) options.append(tick(`Add ${found.unit}`, "unit", true));
        options.append(tick("Update the tag right away, every time (costs battery)", "urgent", false));
        look();
      };
      options.addEventListener("change", look);
      const find = async () => {
        const mine = ++seq;
        try {
          const { entities } = await api(`/entities?q=${encodeURIComponent(search.value)}`);
          if (mine !== seq) return;
          chosen = null;
          ok.disabled = true;
          options.replaceChildren();
          status.className = "hint";
          status.textContent = entities.length ? "" : "Nothing found.";
          list.replaceChildren(...entities.map((found) => {
            const item = el("li");
            const b = button("", "sh-result", () => choose(found, b));
            b.setAttribute("aria-pressed", "false");
            b.append(el("span", null, found.title), el("span", "sh-state", `${found.state}${found.unit ? ` ${found.unit}` : ""}`),
              el("code", null, found.entity));
            item.append(b);
            return item;
          }));
        } catch (err) {
          if (mine !== seq) return;
          status.className = "hint dev-bad";
          status.textContent = err.message;
        }
      };
      search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(find, 250); });
      const form = el("form");
      form.noValidate = true;
      form.append(title, searchLabel, list, options, status, actions);
      actions.append(cancel, ok);
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        if (ok.disabled) return;
        answer = ok.found;
        dialog.close();
      });
      dialog.replaceChildren(form);
      dialog.showModal();
      search.focus();
      find();
    });
  };
  window.integrationsApi = api;

  if (!document.querySelector('section[data-tab="smarthome"]').hidden) window.smartHomeShown();
}());

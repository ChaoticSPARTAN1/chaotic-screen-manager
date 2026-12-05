// SPDX-License-Identifier: GPL-3.0-or-later
// Chaotic Screen Manager, created by ChaoticSPARTAN1.
// Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
// Chaotic Pixel web UI: a thin client of the op registry (POST /v1/op/<name>), PUT /v1/upload/<name>
// and the fixed GET routes. No UI-only functions, no external requests, no framework.
// Fully keyboard navigable (spatial focus) = the controller path in Desktop Mode; the Gamepad API is
// used in addition under the Gaming-Mode shortcut.
"use strict";

// ---------------------------------------------------------------- api
async function op(name, params = {}) {
  let body;
  try {
    const r = await fetch("/v1/op/" + name, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(params),
    });
    body = await r.json();
  } catch (e) { body = { ok: false, error: "unreachable", message: `${name}: ${e}` }; }
  if (!body.ok) toast((body.error || "error") + ": " + (body.message || ""), true);
  return body;
}

async function upload(file) {
  const r = await fetch("/v1/upload/" + encodeURIComponent(file.name), { method: "PUT", body: file,
    headers: { "Content-Type": "application/octet-stream" } });
  return r.json();
}

// ---------------------------------------------------------------- helpers
const $ = (sel, root = document) => root.querySelector(sel);
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return el;
}
let toastTimer;
function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg; t.classList.remove("hidden"); t.classList.toggle("bad", bad);
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add("hidden"), 3500);
}
const fmtJSON = (o) => h("pre", {}, JSON.stringify(o, null, 2));

// ---------------------------------------------------------------- look (dark | light | system)
// theme.js already applied ?theme= (from the app launcher) or the last stored look before paint. Without
// ?theme= the ui_theme setting (the look shared by every Chaotic app) is read at start; saving it on the
// Settings page applies it at once and rewrites ?theme= so a reload keeps it.
// ?gaming=1 (launcher under gamescope) keeps the dark look whatever the setting says, and the Look
// control is locked there: a change made in a dark-only window must not restyle the desktop apps.
const THEMES = ["dark", "light", "system"];
const QUERY = new URLSearchParams(location.search);
const GAMING = QUERY.get("gaming") === "1";
let shownTheme = null;   // the look the Settings page was drawn with; ui_theme is only sent when it changes
function applyTheme(t) {
  if (!THEMES.includes(t)) t = "dark";
  if (GAMING) t = "dark";
  else {
    try { localStorage.setItem("chaotic-pixel-theme", t); } catch (e) { /* private mode */ }
    const url = new URL(location.href);
    if (url.searchParams.has("theme") && url.searchParams.get("theme") !== t) {
      url.searchParams.set("theme", t);
      try { history.replaceState(history.state, "", url); } catch (e) { /* keeps the old URL */ }
    }
  }
  document.documentElement.setAttribute("data-theme", t);
}
async function loadTheme() {
  if (GAMING || THEMES.includes(QUERY.get("theme"))) return;   // the launcher already resolved it
  const r = await op("get_settings");
  if (r.ok) applyTheme((r.settings || {}).ui_theme);
}

// ---------------------------------------------------------------- pages
const PAGES = [
  ["home", "Home"], ["screens", "Screens"], ["timers", "Timers"], ["personalize", "Personalize"],
  ["agents", "Agents"], ["automation", "Automation"], ["settings", "Settings"], ["system", "System"],
];
let current = "home";
let status = {};

function renderTabs() {
  const nav = $("#tabs"); nav.textContent = "";
  for (const [id, label] of PAGES) {
    nav.append(h("button", { role: "tab", "aria-selected": id === current ? "true" : "false",
      onclick: () => show(id) }, label));
  }
}

async function show(id) {
  current = id; renderTabs();
  if (location.hash !== "#" + id) history.replaceState(null, "", "#" + id);
  const main = $("#page"); main.textContent = "";
  try { await PAGE_RENDER[id](main); } catch (e) { main.append(h("p", { class: "bad" }, String(e))); }
  const first = main.querySelector("button, input, select, textarea, a[href]");
  if (first) first.focus();
}

function previewImg() {
  return h("img", { class: "preview", id: "preview", alt: "live preview of the panel",
    src: "/v1/preview.png?scale=8&t=" + Date.now() });
}
function refreshPreview() { const p = $("#preview"); if (p) p.src = "/v1/preview.png?scale=8&t=" + Date.now(); }

const PAGE_RENDER = {
  async home(main) {
    status = await op("get_status");
    const bright = h("input", { type: "range", min: 0, max: 100, value: status.brightness ?? 100, id: "brightness",
      "aria-label": "Brightness", onchange: async (e) => { const r = await op("set_brightness", { percent: +e.target.value });
        if (r.ok) toast(`Brightness ${r.percent}% (hardware byte ${r.hw_brightness})`); } });
    main.append(h("div", { class: "two" },
      h("div", { class: "card" }, h("h2", {}, "Panel"), previewImg(),
        h("div", { class: "row muted" }, `Screen: ${status.screen}`, status.view && status.view.badge ?
          ` · agent ${status.view.badge.source}: ${status.view.badge.state}` : "")),
      h("div", { class: "card" }, h("h2", {}, "Control"),
        h("div", { class: "row" },
          h("button", { class: status.power ? "primary" : "", id: "power-btn", onclick: togglePower },
            status.power ? "Power: on" : "Power: off"),
          h("button", { onclick: () => op("screen_cycle", { direction: "prev" }).then(refreshSoon) }, "◀ Prev screen"),
          h("button", { onclick: () => op("screen_cycle", { direction: "next" }).then(refreshSoon) }, "Next screen ▶")),
        h("label", {}, "Brightness", bright),
        h("h3", {}, "Connection"),
        h("p", {}, `Owner: ${status.owner} · ${status.connected ? "connected to " + status.port : "not connected"}`
          + (status.shadow_reason ? ` (${status.shadow_reason})` : "")),
        h("p", { class: "muted" }, `Supply ${status.supply_mode}, hardware brightness byte ${status.hw_brightness}`),
        h("button", { onclick: () => show("system") }, "Ownership & health →"))));
  },

  async screens(main) {
    const r = await op("list_screens");
    main.append(h("h2", {}, "Screens"));
    const grid = h("div", { class: "grid" });
    for (const s of r.screens || []) {
      grid.append(h("button", { class: "tile" + (s.active ? " active" : ""), onclick: async () => {
        await op("set_screen", { id: s.id }); refreshSoon(); show("screens"); } },
        h("span", { class: "t" }, s.name + (s.active ? " ●" : "")), h("span", { class: "d" }, s.description)));
    }
    main.append(grid);
    const withParams = (r.screens || []).filter((s) => Object.keys(s.params_schema.properties || {}).length);
    for (const s of withParams) main.append(paramsForm(s));
  },

  async timers(main) {
    const cd = await op("countdown_get"), sw = await op("stopwatch_get");
    const mins = h("input", { type: "number", min: 0, max: 5999, value: 15, id: "cd-min", "aria-label": "minutes" });
    const secs = h("input", { type: "number", min: 0, max: 59, value: 0, id: "cd-sec", "aria-label": "seconds" });
    const scale = h("input", { type: "number", min: 1, max: 5999, value: Math.round((sw.scale || 1800) / 60),
      "aria-label": "stopwatch scale in minutes" });
    main.append(h("div", { class: "two" },
      h("div", { class: "card" }, h("h2", {}, "Countdown"),
        h("p", { class: "muted" }, cd.running ? `running: ${cd.remaining}s of ${cd.total}s` : "stopped"),
        h("div", { class: "row" }, ...["5m", "10m", "20m", "30m"].map((p) =>
          h("button", { onclick: () => op("countdown_start", { preset: p }).then(() => show("timers")) },
            p.replace("m", " MIN")))),
        h("div", { class: "row" }, h("label", {}, "Minutes", mins), h("label", {}, "Seconds", secs),
          h("button", { class: "primary", onclick: () => op("countdown_start", { minutes: +mins.value,
            seconds: +secs.value }).then(() => show("timers")) }, "Start")),
        h("button", { onclick: () => op("countdown_stop").then(() => show("timers")) }, "Stop")),
      h("div", { class: "card" }, h("h2", {}, "Stopwatch"),
        h("p", { class: "muted" }, `${sw.running ? "running" : "paused"}: ${sw.elapsed}s`),
        h("label", {}, "Scale (minutes)", scale),
        h("div", { class: "row" },
          h("button", { class: "primary", onclick: () => op("stopwatch_start", { total_seconds: +scale.value * 60 })
            .then(() => show("timers")) }, "Start / resume"),
          h("button", { onclick: () => op("stopwatch_stop").then(() => show("timers")) }, "Pause"),
          h("button", { onclick: () => op("stopwatch_reset").then(() => show("timers")) }, "Reset")))));
  },

  async personalize(main) {
    const r = await op("asset_list");
    main.append(h("h2", {}, "Personalize"));
    const grid = h("div", { class: "thumbs" });
    for (const a of r.assets || []) {
      grid.append(h("button", { class: a.selected ? "primary" : "", onclick: async () => {
        await op("asset_select", { name: a.name }); refreshSoon(); show("personalize"); } },
        h("img", { alt: "", src: "" , "data-asset": a.name }), a.name, a.type === "builtin" ? h("span", { class: "muted" }, "built-in") : null));
    }
    main.append(grid);
    for (const img of grid.querySelectorAll("img[data-asset]")) {
      op("asset_preview", { name: img.dataset.asset, scale: 2 }).then((p) => { if (p.ok) img.src = "data:image/png;base64," + p.png_base64; });
    }
    const userAssets = (r.assets || []).filter((a) => a.deletable);
    if (userAssets.length) {
      const sel = h("select", { "aria-label": "asset to delete" }, ...userAssets.map((a) => h("option", { value: a.name }, a.name)));
      main.append(h("div", { class: "row" }, sel, h("button", { class: "danger", onclick: async () => {
        await op("asset_delete", { name: sel.value }); show("personalize"); } }, "Delete")));
    }
    main.append(h("h3", {}, "Add an image or animation"));
    const fit = h("select", { "aria-label": "fit" }, ...["stretch", "contain", "cover"].map((f) => h("option", { value: f }, f)));
    const path = h("input", { type: "text", placeholder: "/home/deck/Pictures/…", "aria-label": "file path", size: 40 });
    const file = h("input", { type: "file", accept: "image/*,video/*", "aria-label": "choose a file" });
    main.append(h("div", { class: "row" }, h("label", {}, "Fit", fit), h("label", {}, "Path", path),
      h("button", { onclick: () => importPath(path.value, fit.value) }, "Import path"),
      h("label", {}, "Upload", file),
      h("button", { onclick: async () => { if (!file.files[0]) return; const u = await upload(file.files[0]);
        if (u.ok) importPath(u.path, fit.value); } }, "Upload & import")));
    main.append(h("h3", {}, "Browse (controller friendly)"), h("div", { id: "browser", class: "card" }));
    browse(null, fit);
  },

  async agents(main) {
    const st = await op("agent_status_get"), hs = await op("hooks_status"), reg = await op("mcp_register_status");
    main.append(h("h2", {}, "Agents"));
    main.append(h("div", { class: "two" },
      h("div", { class: "card" }, h("h3", {}, "Live sessions (badge on the panel)"), fmtJSON(st.sources || {}),
        h("button", { onclick: () => op("set_screen", { id: "agent_status" }).then(refreshSoon) }, "Show the Agents screen"),
        h("button", { onclick: () => op("agent_clear").then(() => show("agents")) }, "Clear sessions")),
      h("div", { class: "card" }, h("h3", {}, "Codex quota"), h("div", { id: "quota" }, "loading…"),
        h("div", { class: "row" },
          h("button", { onclick: () => op("set_screen", { id: "codex_quota" }).then(refreshSoon) }, "Show AI Agent screen"),
          h("button", { onclick: loginCodex }, "Log in to Codex")))));
    main.append(h("div", { class: "card" }, h("h3", {}, "Hooks and MCP registration (read-only here)"),
      h("p", { class: "muted" }, "Installing hooks or registering the MCP server edits shared files; that is done once "
        + "with `chaotic-pixel hooks install` / `chaotic-pixel register` (run it yourself or ask your agent)."),
      fmtJSON({ hooks: hs, mcp: reg })));
    op("agent_quota_get").then((q) => { const el = $("#quota"); if (!el) return; el.textContent = "";
      el.append(fmtJSON({ payload: q.payload, windows: q.windows, status: q.status, tokens: q.tokens })); });
  },

  async automation(main) {
    const a = await op("automation_get"), scr = await op("list_screens"), apps = await op("steam_apps_list");
    const cfg = a.automation || {};
    const ids = (scr.screens || []).map((s) => s.id);
    const enabled = h("input", { type: "checkbox", checked: !!cfg.enabled });
    const startSel = h("select", { "aria-label": "screen on game start" }, h("option", { value: "" }, "(no change)"),
      ...ids.map((i) => h("option", { value: i, selected: cfg.on_game_start && cfg.on_game_start.screen === i }, i)));
    const exitSel = h("select", { "aria-label": "on game exit" },
      h("option", { value: "restore_previous" }, "restore previous screen"), h("option", { value: "none" }, "leave as is"));
    main.append(h("h2", {}, "Automation"), h("div", { class: "card" },
      h("label", { class: "inline" }, enabled, "Change the panel when a game starts / exits"),
      h("div", { class: "row" }, h("label", {}, "On game start", startSel), h("label", {}, "On game exit", exitSel)),
      h("button", { class: "primary", onclick: async () => {
        const patch = { enabled: enabled.checked, on_game_start: startSel.value ? { screen: startSel.value } : null,
          on_game_exit: { action: exitSel.value } };
        const r = await op("automation_set", { patch }); if (r.ok) toast("Saved"); } }, "Save")));
    const game = h("select", { "aria-label": "game" }, ...(apps.apps || []).map((g) => h("option", { value: g.app_id }, g.title)));
    const gscr = h("select", { "aria-label": "screen for this game" }, ...ids.map((i) => h("option", { value: i }, i)));
    main.append(h("div", { class: "card" }, h("h3", {}, "Per-game rules"), fmtJSON(cfg.per_app || {}),
      h("div", { class: "row" }, h("label", {}, "Game", game), h("label", {}, "Screen", gscr),
        h("button", { onclick: async () => { const per = { ...(cfg.per_app || {}) }; per[game.value] = { screen: gscr.value };
          await op("automation_set", { patch: { per_app: per } }); show("automation"); } }, "Add rule"),
        h("button", { onclick: async () => { const per = { ...(cfg.per_app || {}) }; delete per[game.value];
          await op("automation_set", { patch: { per_app: per } }); show("automation"); } }, "Remove rule"))));
  },

  async settings(main) {
    const r = await op("get_settings"), caps = await op("get_capabilities");
    const s = r.settings || {};
    const sel = (key, values, cur) => h("select", { "data-key": key, "aria-label": key },
      ...values.map((v) => h("option", { value: v, selected: v === cur }, v)));
    const tz = h("select", { "data-key": "timezone", "aria-label": "time zone" },
      ...(caps.time_zones || []).map((z) => h("option", { value: z, selected: z === s.timezone }, z)));
    const loc = h("input", { type: "text", value: s.weather_location || "Local", "data-key": "weather_location",
      "aria-label": "weather location" });
    const results = h("div", { class: "row" });
    const dnd = h("input", { type: "checkbox", checked: !!s.do_not_disturb, "data-key": "do_not_disturb" });
    const amb = h("input", { type: "checkbox", checked: !!(s.ambient || {}).enabled, "data-key": "ambient.enabled" });
    main.append(h("h2", {}, "Settings"), h("div", { class: "card" },
      h("div", { class: "row" }, h("label", {}, "Look (system follows the desktop, else dark)",
        lookSelect(sel("ui_theme", THEMES, (shownTheme = s.ui_theme || "dark")))),
        GAMING ? h("span", { class: "muted" }, "Gaming Mode always uses the dark look; change it on the desktop") : null),
      h("div", { class: "row" }, h("label", {}, "Time format", sel("time_format", ["12h", "24h"], s.time_format)),
        h("label", {}, "Temperature", sel("temperature_unit", ["celsius", "fahrenheit"], s.temperature_unit)),
        h("label", {}, "Units", sel("measurement_system", ["metric", "imperial"], s.measurement_system)),
        h("label", {}, "Time zone", tz)),
      h("div", { class: "row" }, h("label", {}, "Weather location (Local = by IP)", loc),
        h("button", { onclick: async () => { const q = await op("weather_search", { query: loc.value, limit: 6 });
          results.textContent = ""; for (const c of q.results || []) results.append(h("button", { onclick: () => {
            loc.value = c.name; results.textContent = ""; } }, `${c.name}, ${c.admin1 || ""} ${c.country || ""}`)); } }, "Search"),
        h("button", { onclick: () => { loc.value = "Local"; } }, "Use Local")), results,
      h("label", { class: "inline" }, dnd, "Do Not Disturb (hold CPU/GPU/RAM unless they move 6 points)"),
      h("label", { class: "inline" }, amb, "Ambient border (steady)"),
      h("div", { class: "row" }, h("label", {}, "Agent badge", sel("agent.overlay", ["badge", "off"], (s.agent || {}).overlay)),
        h("label", {}, "Supply mode", h("select", { id: "supply", "aria-label": "supply" },
          ...["auto", "weak", "strong"].map((v) => h("option", { value: v, selected: v === r.supply_mode }, v)))),
        h("label", {}, "Brightness range", h("select", { "data-key": "brightness_range" },
          h("option", { value: "port", selected: s.brightness_range !== "full" }, "USB port range"),
          h("option", { value: "full", selected: s.brightness_range === "full" }, "Full panel range (0–100)"))),
        h("label", {}, "Refresh rate shown with no game (0 = auto)", h("input", { type: "number", id: "hz", min: 0, max: 360,
          value: r.refresh_rate_override || 0 }))),
      h("button", { class: "primary", onclick: saveSettings }, "Save")));
  },

  async system(main) {
    const o = await op("owner_status"), v = await op("version");
    main.append(h("h2", {}, "System"), h("div", { class: "two" },
      h("div", { class: "card" }, h("h3", {}, "Who drives the panel"),
        h("p", {}, `Owner: ${o.owner}${o.conflict ? " · conflict: " + o.conflict : ""} · stock unit ${o.stock && o.stock.active}/${o.stock && o.stock.enabled}`),
        h("p", { class: "muted" }, "Never both at once: while Chaotic Pixel owns the panel the stock JSAUX app and its "
          + "Decky panel cannot reach their daemon."),
        h("div", { class: "row" },
          h("button", { class: "primary", onclick: () => confirmThen("Take the panel over from JSAUX?", () =>
            op("takeover", { confirm: true })) }, "Take over from JSAUX"),
          h("button", { class: "danger", onclick: () => confirmThen("Give the panel back to the stock JSAUX daemon?", () =>
            op("handback", { confirm: true })) }, "Hand back to JSAUX")),
        h("div", { class: "row" },
          h("button", { onclick: async () => { const r = await op("import_stock_settings", { dry_run: true });
            if (r.ok) $("#import-preview").replaceChildren(fmtJSON(r.patch)); } }, "Preview stock settings import"),
          h("button", { onclick: () => confirmThen("Apply the stock JSAUX settings (units, time, weather, screen, brightness)?",
            () => op("import_stock_settings", { dry_run: false })) }, "Import stock settings")),
        h("div", { id: "import-preview" })),
      h("div", { class: "card" }, h("h3", {}, "Version"), fmtJSON(v))),
      h("div", { class: "card" }, h("h3", {}, "Health"), h("div", { id: "doctor" }, "running doctor…")),
      h("div", { class: "card" }, h("h3", {}, "Logs"), h("div", { id: "logs" })),
      h("div", { class: "card" }, h("h3", {}, "Upstream"), h("div", { id: "upstream" })));
    op("doctor", { full: true }).then((d) => { const el = $("#doctor"); if (!el) return; el.textContent = "";
      el.append(h("p", { class: d.ok ? "ok" : "bad" }, d.summary || ""), h("table", {}, ...(d.checks || [])
        .filter((c) => c.level !== "ok").map((c) => h("tr", {}, h("td", { class: c.level === "critical" ? "bad" : c.level === "warning" ? "warn" : "muted" }, c.level),
          h("td", {}, c.id), h("td", {}, c.message))))); });
    op("logs_tail", { lines: 40 }).then((l) => { const el = $("#logs"); if (el) el.append(h("pre", {}, (l.lines || []).join("\n"))); });
    op("upstream_status").then((u) => { const el = $("#upstream"); if (el) el.append(fmtJSON(u)); });
  },
};

// ---------------------------------------------------------------- actions
async function togglePower() {
  const st = await op("get_status");
  await op("set_power", { on: !st.power });
  if (current === "home") show("home");
}
let refreshTimer;
function refreshSoon() { clearTimeout(refreshTimer); refreshTimer = setTimeout(refreshPreview, 600); }
async function confirmThen(question, fn) {
  if (!window.confirm(question)) return;
  const r = await fn();
  if (r && r.ok) toast("Done"); show(current);
}
async function importPath(path, fit) {
  if (!path) return;
  toast("Importing…");
  const r = await op("asset_import", { path, fit });
  if (r.ok && r.name) { toast(`Imported ${r.name}`); await op("asset_select", { name: r.name }); show("personalize"); }
  else if (r.ok && r.job_id) toast("Still converting; it will appear in the list");
}
async function loginCodex() {
  const r = await op("codex_login_start", { confirm: true });
  if (r.ok) toast(r.url ? "Open: " + r.url : "Login started; check the browser");
}
function lookSelect(el) {
  if (GAMING) el.disabled = true;
  return el;
}
async function saveSettings() {
  const patch = {};
  for (const el of document.querySelectorAll("[data-key]")) {
    if (el.disabled) continue;
    if (el.dataset.key === "ui_theme" && el.value === shownTheme) continue;   // unchanged: leave the shared look alone
    patch[el.dataset.key] = el.type === "checkbox" ? el.checked : el.value;
  }
  const r = await op("update_settings", { patch });
  await op("set_supply_mode", { mode: $("#supply").value });
  await op("set_refresh_rate_override", { hz: +$("#hz").value });
  if (r.ok) { shownTheme = (r.settings || {}).ui_theme; applyTheme(shownTheme); toast("Settings saved"); refreshSoon(); }
}
const COLOR_NAMES = { "#ffffff": "white", "#000000": "black", "#ff3b30": "red", "#ff9500": "orange", "#ffcc00": "yellow",
  "#34c759": "green", "#00c7be": "teal", "#0a84ff": "blue", "#5e5ce6": "indigo", "#bf5af2": "purple", "#ff2d55": "pink",
  "#8e8e93": "grey" };
function optionLabel(v) {
  if (v === "") return "(default)";
  const name = COLOR_NAMES[String(v).toLowerCase()];
  return name ? `${name} (${v})` : String(v).replace(/_/g, " ");
}
function paramsForm(screen) {
  const props = screen.params_schema.properties || {};
  const form = h("div", { class: "card" }, h("h3", {}, `${screen.name} options`));
  const inputs = {};
  for (const [k, sch] of Object.entries(props)) {
    const cur = (screen.params || {})[k] ?? sch.default ?? "";
    inputs[k] = sch.enum ? h("select", { "aria-label": k }, ...sch.enum.map((v) => h("option", { value: v, selected: v === cur }, optionLabel(v))))
      : h("input", { type: sch.type === "number" || sch.type === "integer" ? "number" : "text", value: cur, "aria-label": k });
    form.append(h("label", {}, k, inputs[k]));
  }
  form.append(h("button", { onclick: async () => {
    const params = {};
    for (const [k, el] of Object.entries(inputs)) {
      if (el.value === "") continue;
      params[k] = (props[k].type === "number" || props[k].type === "integer") ? +el.value : el.value;
    }
    await op("set_screen", { id: screen.id, params }); refreshSoon();
  } }, `Show ${screen.name}`));
  return form;
}

// ---------------------------------------------------------------- folder browser (replaces Decky's openFilePicker)
let browserPath = null;
async function browse(path, fitSel) {
  const box = $("#browser"); if (!box) return;
  const r = await op("fs_browse", path ? { path } : {});
  if (!r.ok) return;
  browserPath = r.path;
  box.textContent = "";
  box.append(h("div", { class: "row" }, ...r.roots.map((q) => h("button", { onclick: () => browse(q.path, fitSel) }, q.label))),
    h("p", { class: "browser-path" }, r.path));
  const grid = h("div", { class: "thumbs", id: "browser-grid" });
  if (r.parent) grid.append(h("button", { "data-up": "1", onclick: () => browse(r.parent, fitSel) }, "⬆", ".."));
  for (const d of r.dirs) grid.append(h("button", { onclick: () => browse(d.path, fitSel) }, "📁", d.name));
  const files = r.files.slice(0, 60);
  for (const f of files) {
    grid.append(h("button", { disabled: !f.importable, "data-path": f.path,
      onclick: () => importPath(f.path, fitSel.value) }, h("img", { alt: "" }), f.name,
      f.importable ? null : h("span", { class: "muted" }, "preview only")));
  }
  box.append(grid);
  for (let i = 0; i < files.length; i += 12) {
    const chunk = files.slice(i, i + 12).map((f) => f.path);
    op("asset_thumbnails", { paths: chunk, size: 96 }).then((t) => {
      for (const th of t.thumbnails || []) {
        const b = grid.querySelector(`[data-path="${CSS.escape(th.path)}"] img`);
        if (b && th.png_base64) b.src = "data:image/png;base64," + th.png_base64;
      }
    });
  }
}
function browserBack() {
  const up = document.querySelector("#browser-grid [data-up]");
  if (up) { up.click(); return true; }
  return false;
}

// ---------------------------------------------------------------- spatial navigation
function focusables() {
  return [...document.querySelectorAll("button:not([disabled]), input, select, textarea, a[href]")]
    .filter((el) => el.offsetParent !== null);
}
function moveFocus(dir) {
  const cur = document.activeElement;
  const els = focusables();
  if (!cur || !els.includes(cur)) { if (els[0]) els[0].focus(); return; }
  const a = cur.getBoundingClientRect();
  const ax = a.left + a.width / 2, ay = a.top + a.height / 2;
  let best = null, bestScore = Infinity;
  for (const el of els) {
    if (el === cur) continue;
    const b = el.getBoundingClientRect();
    const bx = b.left + b.width / 2, by = b.top + b.height / 2;
    const dx = bx - ax, dy = by - ay;
    const ok = { left: dx < -4, right: dx > 4, up: dy < -4, down: dy > 4 }[dir];
    if (!ok) continue;
    const primary = dir === "left" || dir === "right" ? Math.abs(dx) : Math.abs(dy);
    const secondary = dir === "left" || dir === "right" ? Math.abs(dy) : Math.abs(dx);
    const score = primary + secondary * 2.5;
    if (score < bestScore) { bestScore = score; best = el; }
  }
  if (best) { best.focus(); best.scrollIntoView({ block: "nearest", inline: "nearest" }); }
}
function switchPage(step) {
  const i = PAGES.findIndex((p) => p[0] === current);
  show(PAGES[(i + step + PAGES.length) % PAGES.length][0]);
}
function goBack() {
  if (current === "personalize" && browserBack()) return;
  if (current !== "home") show("home");
}
document.addEventListener("keydown", (e) => {
  const t = e.target;
  const typing = t && (t.tagName === "TEXTAREA" || (t.tagName === "INPUT" && !["checkbox", "range", "button", "file"].includes(t.type)));
  const map = { ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down" };
  if (map[e.key] && !(typing && (e.key === "ArrowLeft" || e.key === "ArrowRight")) && !(t && t.tagName === "SELECT" && (e.key === "ArrowUp" || e.key === "ArrowDown"))
      && !(t && t.type === "range" && (e.key === "ArrowLeft" || e.key === "ArrowRight"))) {
    e.preventDefault(); moveFocus(map[e.key]);
  } else if (e.key === "Escape") { e.preventDefault(); goBack(); }
  else if (e.key === "PageDown") { e.preventDefault(); switchPage(1); }
  else if (e.key === "PageUp") { e.preventDefault(); switchPage(-1); }
  else if (e.key === "Enter" && t && t.type === "checkbox") { e.preventDefault(); t.click(); }
});

// ---------------------------------------------------------------- gamepad (Gaming-Mode shortcut under Steam Input)
const PAD = { A: 0, B: 1, X: 2, Y: 3, LB: 4, RB: 5, UP: 12, DOWN: 13, LEFT: 14, RIGHT: 15 };
const padPrev = {};
let padRepeatAt = 0;
function padAction(btn) {
  switch (btn) {
    case PAD.UP: return moveFocus("up");
    case PAD.DOWN: return moveFocus("down");
    case PAD.LEFT: return nudge(document.activeElement, -1) || moveFocus("left");
    case PAD.RIGHT: return nudge(document.activeElement, 1) || moveFocus("right");
    case PAD.A: {
      const el = document.activeElement;
      if (!el || el === document.body) return moveFocus("down");
      if (el.tagName === "SELECT") return nudge(el, 1);              // native pop-up lists can't be driven
      if (isTyping(el)) return askKeyboard(el);
      return el.click();
    }
    case PAD.B: {
      const el = document.activeElement;
      if (isTyping(el)) return el.blur();
      return goBack();
    }
    case PAD.LB: return switchPage(-1);
    case PAD.RB: return switchPage(1);
    case PAD.X: return togglePower();
    case PAD.Y: { if (current !== "home") return show("home").then(() => $("#brightness") && $("#brightness").focus());
      return $("#brightness") && $("#brightness").focus(); }
  }
}
// controller on a control: left/right change a slider, number or list; A on a text field asks Steam for
// its on-screen keyboard (Gaming Mode does not open it by itself)
function isTyping(el) {
  return !!el && (el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && ["text", "search", "url", ""].includes(el.type)));
}
let nudgeTimer = null;
function nudge(el, dir) {
  if (!el) return false;
  if (el.tagName === "SELECT") {
    if (!el.options.length) return false;
    el.selectedIndex = (el.selectedIndex + dir + el.options.length) % el.options.length;
    el.dispatchEvent(new Event("input", { bubbles: true })); el.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }
  if (el.tagName === "INPUT" && (el.type === "range" || el.type === "number")) {
    const step = +el.step || 1, min = el.min === "" ? -Infinity : +el.min, max = el.max === "" ? Infinity : +el.max;
    const span = isFinite(max - min) ? max - min : 100;
    const n = el.type === "range" ? Math.max(1, Math.round(span / step / 50)) : 1;
    el.value = Math.min(max, Math.max(min, (+el.value || 0) + dir * n * step));
    el.dispatchEvent(new Event("input", { bubbles: true }));
    clearTimeout(nudgeTimer); nudgeTimer = setTimeout(() => el.dispatchEvent(new Event("change", { bubbles: true })), 500);
    return true;
  }
  return false;
}
async function askKeyboard(el) {
  el.focus();
  await op("ui_keyboard", {});
}
function pollPads() {
  const pads = navigator.getGamepads ? navigator.getGamepads() : [];
  const now = performance.now();
  for (const p of pads) {
    if (!p) continue;
    const ax = p.axes || [];
    const stick = { [PAD.LEFT]: ax[0] < -0.6, [PAD.RIGHT]: ax[0] > 0.6, [PAD.UP]: ax[1] < -0.6, [PAD.DOWN]: ax[1] > 0.6 };
    for (const b of Object.values(PAD)) {
      const down = (p.buttons[b] && p.buttons[b].pressed) || !!stick[b];
      const key = p.index + ":" + b;
      if (down && !padPrev[key]) { padAction(b); padRepeatAt = now + 400; }
      else if (down && [PAD.UP, PAD.DOWN, PAD.LEFT, PAD.RIGHT].includes(b) && now > padRepeatAt) {
        padAction(b); padRepeatAt = now + 140; }
      padPrev[key] = down;
    }
  }
  requestAnimationFrame(pollPads);
}

// ---------------------------------------------------------------- live updates
function connectEvents() {
  const es = new EventSource("/v1/events");
  es.addEventListener("hw_upload", refreshPreview);
  es.addEventListener("owner_conflict", (e) => { const d = JSON.parse(e.data).data; lastConflict = d.conflict; banner(d.conflict); });
  es.addEventListener("doctor", (e) => { lastHealth = JSON.parse(e.data).data; banner(lastConflict); });
  es.onerror = () => { setConn("reconnecting…", "warn"); };
  es.onopen = () => { updateConn(); };
}
function setConn(text, cls) { const c = $("#conn"); c.textContent = text; c.className = "pill " + (cls || ""); }
async function updateConn() {
  const st = await op("get_status");
  if (!st.ok) return setConn("daemon unreachable", "bad");
  setConn(st.connected ? `panel connected (${st.owner})` : `shadow mode (${st.owner})`, st.connected ? "ok" : "warn");
  lastConflict = st.conflict; lastHealth = st.health;
  banner(st.conflict);
}
let lastConflict = null, lastHealth = null;
function banner(conflict) {
  const b = $("#banner");
  const text = { stock_reenabled: "A JSAUX install or update re-enabled the stock daemon. Chaotic Pixel still owns the panel. Take over again or hand back on the System page.",
    stock_holds_port_while_owner_chaotic: "The stock JSAUX daemon holds the panel although Chaotic Pixel is the owner. Use \"Take over from JSAUX\" on the System page.",
    owner_chaotic_marker_invalid: "Chaotic Pixel's take-over marker is invalid, so the panel is not driven. Use \"Take over from JSAUX\" on the System page." }[conflict];
  // critical doctor rows (in-service check at start / after an OS update) show when no conflict does
  const crit = (lastHealth && lastHealth.critical) || [];
  const msg = text || (crit.length ? "Health check: " + crit.map((c) => c.message).join(" · ") : "");
  b.textContent = msg; b.classList.toggle("hidden", !msg);
}

window.addEventListener("error", (e) => toast("UI error: " + e.message, true));
window.addEventListener("unhandledrejection", (e) => toast("UI error: " + (e.reason && e.reason.message || e.reason), true));

renderTabs();
loadTheme();
show(PAGES.some((p) => p[0] === location.hash.slice(1)) ? location.hash.slice(1) : "home");
updateConn();
if (!location.search.includes("nosse")) connectEvents();   // ?nosse: for headless screenshots/tests
requestAnimationFrame(pollPads);
// ?pad=RIGHT,DOWN,A : replay controller buttons after load (screenshots / tests); "@id" focuses an element.
// Only when the daemon runs in test mode (CHAOTIC_PIXEL_PAD_TEST=1): otherwise any web page could open
// this URL and press buttons.
(async () => {
  const seq = new URLSearchParams(location.search).get("pad"); if (!seq) return;
  const mode = await fetch("/v1/pad-test").then((r) => r.json()).catch(() => ({}));
  if (mode.enabled !== true) return;
  for (const b of seq.split(",")) {
    await new Promise((r) => setTimeout(r, 500));
    const t = b.trim();
    if (t.startsWith("@")) { const el = document.getElementById(t.slice(1)); if (el) el.focus(); }
    else padAction(PAD[t] ?? +t);
  }
  const el = document.activeElement;           // for tests: what the controller ended on
  document.body.setAttribute("data-pad-focus", `${el.tagName}:${el.getAttribute("aria-label") || el.id || el.textContent.trim().slice(0, 30)}=${el.value ?? ""}`);
})();

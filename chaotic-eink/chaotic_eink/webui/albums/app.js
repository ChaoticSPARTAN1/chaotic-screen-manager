// SPDX-License-Identifier: GPL-3.0-or-later
// Chaotic Screen Manager, created by ChaoticSPARTAN1.
// Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
// Chaotic Photo Albums: album list, drag-and-drop/folder import, per-photo E-Ink editor.
// Talks only to the local E-Ink daemon (same origin): /v1/rpc/chaotic_album_* and /v1/chaotic/albums/*.
"use strict";
const $ = (id) => document.getElementById(id);
const state = { albums: [], album: null, data: null, photo: null };
const IMAGE_RE = /\.(jpe?g|png|webp|bmp|gif|tiff?|heic|heif)$/i;
const SLIDERS = [
  ["brightness", "Brightness", -100, 100, 1], ["contrast", "Contrast", -100, 100, 1],
  ["gamma", "Mid-tones", 0.3, 3, 0.05], ["shadows", "Lift shadows", 0, 100, 1],
  ["clarity", "Clarity", 0, 100, 1], ["black", "Black point", 0, 254, 1], ["white", "White point", 1, 255, 1],
  ["sharpen", "Sharpen", 0, 100, 1], ["threshold", "Threshold", 1, 254, 1],
  ["zoom", "Zoom (<1 = out)", 0.5, 4, 0.01],
  ["trim_t", "Trim top", 0, 0.45, 0.01], ["trim_b", "Trim bottom", 0, 0.45, 0.01],
  ["trim_l", "Trim left", 0, 0.45, 0.01], ["trim_r", "Trim right", 0, 0.45, 0.01],
];
const FRAME_KEYS = ["focus_x", "focus_y", "zoom"];
// framing is saved as all three keys together, starting from the framing in use (auto or hand)
const framing = (change) => ({ focus_x: state.photo.frame.focus_x, focus_y: state.photo.frame.focus_y,
  zoom: state.photo.frame.zoom, ...change });

async function rpc(method, args = [], kwargs = {}) {
  const r = await fetch(`/v1/rpc/${method}`, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ args, kwargs }) });
  const j = await r.json().catch(() => ({ ok: false, error: `HTTP ${r.status}` }));
  if (!j.ok) throw new Error(j.error || `HTTP ${r.status}`);
  return j.result;
}
function toast(msg) { const t = $("toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.remove("show"), 2600); }
function q(params) { return new URLSearchParams(params).toString(); }

// theme: the daemon writes data-theme into the markup (first paint is right); ?theme= (the
// window's choice, dark in Gaming Mode) wins; a page served without either asks the setting.
const THEMES = ["dark", "light", "system"];
function applyTheme() {
  const root = document.documentElement;
  const wanted = new URLSearchParams(location.search).get("theme");
  if (THEMES.includes(wanted)) { root.dataset.theme = wanted; return; }
  if (THEMES.includes(root.dataset.theme)) return;
  rpc("chaotic_get_config").then((c) => {
    const t = c && c.ui && c.ui.theme;
    root.dataset.theme = THEMES.includes(t) ? t : "dark";
  }).catch(() => { root.dataset.theme = "dark"; });
}
applyTheme();
const img = (kind, photo, extra = {}) =>
  `/v1/chaotic/albums/${kind}?${q({ album: state.album, photo, t: photo + (state.bust || ""), ...extra })}`;
function show(section) { for (const s of ["empty", "album", "editor"]) $(s).classList.toggle("hidden", s !== section); }

// ---------------- albums ----------------
async function loadAlbums(select) {
  state.albums = await rpc("chaotic_album_list");
  const nav = $("album-list"); nav.innerHTML = "";
  for (const a of state.albums) {
    const b = document.createElement("button");
    b.innerHTML = '<span></span><span class="count"></span>';
    b.firstChild.textContent = a.name;
    b.lastChild.textContent = String(a.visible);
    b.onclick = () => openAlbum(a.folder);
    if (a.folder === (select || state.album)) b.classList.add("active");
    nav.append(b);
  }
  if (!state.albums.length) { state.album = null; show("empty"); return; }
  const want = select || state.album || state.albums[0].folder;
  await openAlbum(state.albums.some((a) => a.folder === want) ? want : state.albums[0].folder);
}

async function openAlbum(folder) {
  state.album = folder;
  for (const b of $("album-list").children) b.classList.toggle("active", b.firstChild.textContent ===
    (state.albums.find((a) => a.folder === folder) || {}).name);
  state.data = await rpc("chaotic_album_get", [folder]);
  const d = state.data;
  $("album-name").textContent = d.name;
  const vis = d.photos.filter((p) => !p.hidden).length;
  $("album-meta").textContent = `${d.photos.length} photo${d.photos.length === 1 ? "" : "s"}` +
    (vis !== d.photos.length ? ` · ${d.photos.length - vis} hidden` : "") +
    (d.outdated ? ` · ${d.outdated} tuned with an older auto-tune (Re-tune all)` : "") + ` · ${d.path}`;
  for (const k of ["interval", "order", "caption"]) $(k).value = String(d.settings[k === "interval" ? "interval_sec" : k]);
  renderGrid();
  show("album");
  history.replaceState(null, "", `#${encodeURIComponent(folder)}`);
  const act = document.activeElement;
  if (padUsed && (!act || act === document.body || act.offsetParent === null))
    setFocus($("grid").querySelector(".card") || $("show-eink"));
}

function renderGrid() {
  const grid = $("grid"); grid.innerHTML = "";
  for (const p of state.data.photos) {
    const c = document.createElement("div");
    c.className = "card" + (p.hidden ? " hidden-photo" : ""); c.tabIndex = 0;
    c.innerHTML = '<div class="tags"></div><img loading="lazy" alt=""><div class="label"></div>';
    const tags = c.querySelector(".tags");
    const tag = (text, extra) => {   // photo data is text only, never HTML
      const t = document.createElement("span"); t.className = "tag" + (extra ? " " + extra : "");
      t.textContent = text; tags.append(t);
    };
    if (state.data.cover === p.id) tag("Cover", "cover");
    if (p.hidden) tag("Hidden");
    if (p.reviewed) tag("✓ " + String(p.reviewed).split(":")[0]);
    c.querySelector("img").src = img("eink.png", p.id);
    c.querySelector(".label").textContent = p.caption || p.file;
    c.onclick = () => openPhoto(p.id);
    c.onkeydown = (e) => { if (e.key === "Enter") openPhoto(p.id); };
    grid.append(c);
  }
}

async function saveSettings() {
  await rpc("chaotic_album_settings", [state.album, { interval_sec: +$("interval").value,
    order: $("order").value, caption: $("caption").value }]);
  toast("Album settings saved");
}

// ---------------- import ----------------
async function filesFromDrop(items) {
  const out = [];
  async function walk(entry) {
    if (entry.isFile) { await new Promise((ok) => entry.file((f) => { out.push(f); ok(); }, ok)); return; }
    if (!entry.isDirectory) return;
    const reader = entry.createReader();
    for (;;) {
      const batch = await new Promise((ok) => reader.readEntries(ok, () => ok([])));
      if (!batch.length) break;
      for (const e of batch) if (!e.name.startsWith(".")) await walk(e);
    }
  }
  for (const it of items) { const e = it.webkitGetAsEntry && it.webkitGetAsEntry(); if (e) await walk(e); }
  return out;
}

async function upload(files) {
  const imgs = [...files].filter((f) => IMAGE_RE.test(f.name));
  if (!state.album) { toast("Create an album first"); return; }
  if (!imgs.length) { toast("No images found there"); return; }
  let added = 0, skipped = 0; const errors = [];
  for (const [i, f] of imgs.entries()) {
    $("progress").textContent = `Adding ${i + 1} of ${imgs.length}: ${f.name}`;
    const r = await fetch(`/v1/chaotic/albums/upload?${q({ album: state.album, name: f.name })}`,
      { method: "POST", headers: { "X-Chaotic-Upload": "1", "Content-Type": f.type || "application/octet-stream" }, body: f });
    const j = await r.json().catch(() => ({ ok: false, error: `HTTP ${r.status}` }));
    if (!j.ok) { errors.push(`${f.name}: ${j.error}`); continue; }
    added += j.result.added.length; skipped += j.result.skipped.length; errors.push(...j.result.errors);
  }
  $("progress").textContent = `Added ${added}` + (skipped ? ` · ${skipped} already there` : "") +
    (errors.length ? ` · ${errors.length} problem(s): ${errors.slice(0, 2).join("; ")}` : "");
  state.bust = Date.now();
  await loadAlbums(state.album);
}

// ---------------- editor ----------------
function buildSliders() {
  const box = $("sliders");
  for (const [key, label, min, max, step] of SLIDERS) {
    const row = document.createElement("label"); row.className = "slider";
    row.innerHTML = `<span>${label}</span><input type="range" min="${min}" max="${max}" step="${step}" id="s-${key}"><output id="o-${key}"></output>`;
    box.append(row);
    const input = row.querySelector("input");
    const change = () => (key === "zoom" ? framing({ zoom: +input.value }) : { [key]: +input.value });
    input.oninput = () => { $(`o-${key}`).textContent = input.value; previewSoon(change()); };
    input.onchange = () => saveAdjust(change());
  }
}

let pending = {}, previewTimer;
function previewSoon(change) {
  Object.assign(pending, change); clearTimeout(previewTimer);
  previewTimer = setTimeout(() => {
    $("busy").textContent = "· rendering…";
    $("eink").src = img("eink.png", state.photo.id, { adjust: JSON.stringify(pending), n: Date.now() });
  }, 180);
}
async function saveAdjust(change) {
  const p = await rpc("chaotic_album_photo", [state.album, state.photo.id], { adjust: change });
  pending = {}; Object.assign(state.photo, p); fillControls(); refreshPreviews();
}

function fillControls() {
  const e = state.photo.effective;
  const f = state.photo.frame || e;
  for (const [key] of SLIDERS) { const v = key === "zoom" ? f.zoom : e[key];
    $(`s-${key}`).value = v; $(`o-${key}`).textContent = v; }
  $("dither").value = e.dither; $("fit").value = e.fit; $("pad").value = e.pad; $("invert").checked = !!e.invert;
  $("auto-frame").disabled = !state.photo.manual?.some((k) => FRAME_KEYS.includes(k));
  $("frame-note").textContent = state.photo.manual?.some((k) => FRAME_KEYS.includes(k)) ?
    "Framing set by hand." : "Auto framing (click the original to set the centre yourself).";
  $("s-threshold").disabled = e.dither !== "threshold";
  $("s-zoom").disabled = e.fit !== "cover";
  $("photo-caption").value = state.photo.caption || "";
  $("hide").textContent = state.photo.hidden ? "Show in slideshow" : "Hide";
  $("reviewed").textContent = state.photo.reviewed ? `Fine-tuned by ${state.photo.reviewed}.` :
    "Auto-tuned for E-Ink. Your changes are saved as you go; the original file is never changed.";
  const dot = $("focus-dot"); dot.style.left = `${f.focus_x * 100}%`; dot.style.top = `${f.focus_y * 100}%`;
  dot.style.display = e.fit === "cover" ? "block" : "none";
}
function refreshPreviews() {
  const n = Date.now();
  $("eink").src = img("eink.png", state.photo.id, { n });
  $("pixel").src = img("pixel.png", state.photo.id, { n });
}

async function openPhoto(id) {
  state.photo = state.data.photos.find((p) => p.id === id);
  $("photo-name").textContent = state.photo.caption || state.photo.file;
  $("orig").src = img("thumb.jpg", id, { w: 900 });
  fillControls(); refreshPreviews(); show("editor");
  history.replaceState(null, "", `#${encodeURIComponent(state.album)}/${id}`);
  if (padUsed && !$("editor").contains(document.activeElement)) setFocus($("s-brightness"));
}

// ---------------- wiring ----------------
async function newAlbum() {
  const name = await ask({ title: "New album", text: "Name for the new album:", input: "" , ok: "Create" });
  if (!name) return;
  try { const a = await rpc("chaotic_album_create", [name]);
    const listed = await rpc("chaotic_album_list");
    await loadAlbums(listed.find((x) => x.name === a.name)?.folder); toast(`Album “${a.name}” created`); }
  catch (e) { toast(e.message); }
}
function wire() {
  buildSliders();
  $("new-album").onclick = newAlbum; $("empty-new").onclick = newAlbum;
  for (const k of ["interval", "order", "caption"]) $(k).onchange = saveSettings;
  $("show-eink").onclick = async () => { toast("Sending to the E-Ink…");
    try { await rpc("chaotic_album_show", [state.album]); toast("The E-Ink is now showing this album"); }
    catch (e) { toast(e.message); } };
  $("show-pixel").onclick = async () => { toast("Sending to the Pixel…");
    try { await rpc("chaotic_album_show_pixel", [state.album]); toast("The Pixel is now showing this album"); }
    catch (e) { toast(e.message); } };
  $("rename").onclick = async () => { const n = await ask({ title: "Rename album", input: state.data.name, ok: "Rename" });
    if (!n) return;
    try { await rpc("chaotic_album_rename", [state.album, n]); await loadAlbums(n); } catch (e) { toast(e.message); } };
  $("delete").onclick = async () => {
    if (!await ask({ title: "Delete album", text: `Move the album “${state.data.name}” and its photos to the Trash?`,
      ok: "Move to Trash", danger: true })) return;
    try { await rpc("chaotic_album_delete", [state.album], { confirm: true }); state.album = null; await loadAlbums(); toast("Moved to Trash"); }
    catch (e) { toast(e.message); } };
  $("pick-files").onchange = (e) => upload(e.target.files);
  $("pick-folder").onchange = (e) => upload(e.target.files);
  const drop = $("drop");
  for (const ev of ["dragenter", "dragover"]) document.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); });
  document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) drop.classList.remove("over"); });
  document.addEventListener("drop", async (e) => { e.preventDefault(); drop.classList.remove("over");
    const files = e.dataTransfer.items ? await filesFromDrop(e.dataTransfer.items) : e.dataTransfer.files;
    if ($("editor").classList.contains("hidden")) upload(files); });

  $("back").onclick = () => openAlbum(state.album);
  $("eink").onload = () => { $("busy").textContent = ""; };
  $("dither").onchange = () => saveAdjust({ dither: $("dither").value });
  $("fit").onchange = () => saveAdjust({ fit: $("fit").value });
  $("pad").onchange = () => saveAdjust({ pad: $("pad").value });
  $("auto-frame").onclick = async () => { Object.assign(state.photo, await rpc("chaotic_album_photo",
    [state.album, state.photo.id], { clear: FRAME_KEYS })); fillControls(); refreshPreviews(); toast("Auto framing"); };
  $("retune-all").onclick = async () => {
    if (!await ask({ title: "Re-tune all", text: "Re-tune every photo from its untouched original? Your manual " +
      "adjustments are kept (use “Reset to auto” on a photo to drop them).", ok: "Re-tune all" })) return;
    toast("Re-tuning from the originals…");
    try { const r = await rpc("chaotic_album_retune_all", [state.album], { keep_manual: true });
      state.bust = Date.now(); await openAlbum(state.album);
      toast(`Re-tuned ${r.retuned.length} photo(s)` + (r.errors.length ? ` · ${r.errors.length} problem(s)` : "")); }
    catch (e) { toast(e.message); } };
  $("invert").onchange = () => saveAdjust({ invert: $("invert").checked });
  $("rot-left").onclick = () => saveAdjust({ rotate: (state.photo.effective.rotate + 270) % 360 });
  $("rot-right").onclick = () => saveAdjust({ rotate: (state.photo.effective.rotate + 90) % 360 });
  $("orig").onclick = (e) => { const r = e.target.getBoundingClientRect();
    saveAdjust(framing({ focus_x: +((e.clientX - r.left) / r.width).toFixed(3),
                         focus_y: +((e.clientY - r.top) / r.height).toFixed(3) })); };
  $("photo-caption").onchange = async () => { await rpc("chaotic_album_photo", [state.album, state.photo.id],
    { caption: $("photo-caption").value }); state.photo.caption = $("photo-caption").value; toast("Caption saved"); };
  $("auto").onclick = async () => { Object.assign(state.photo, await rpc("chaotic_album_retune", [state.album, state.photo.id],
    { keep_manual: true })); fillControls(); refreshPreviews(); toast("Auto values recomputed from the original (your changes kept)"); };
  $("reset").onclick = async () => { Object.assign(state.photo, await rpc("chaotic_album_photo", [state.album, state.photo.id],
    { adjust: {}, replace: true })); fillControls(); refreshPreviews(); toast("Back to the auto settings"); };
  $("hide").onclick = async () => { Object.assign(state.photo, await rpc("chaotic_album_photo", [state.album, state.photo.id],
    { hidden: !state.photo.hidden })); fillControls(); toast(state.photo.hidden ? "Hidden from the slideshow" : "Back in the slideshow"); };
  $("cover").onclick = async () => { await rpc("chaotic_album_settings", [state.album, { cover: state.photo.id }]);
    state.data.cover = state.photo.id; toast("Set as the album cover"); };
  $("remove").onclick = async () => {
    if (!await ask({ title: "Remove photo", text: "Remove this photo from the album? (The file moves to the Trash.)",
      ok: "Remove", danger: true })) return;
    await rpc("chaotic_album_remove_photo", [state.album, state.photo.id], { delete_file: true });
    await openAlbum(state.album); toast("Removed"); };
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (modalOpen()) { e.preventDefault(); closeTopModal(); return; }
    if (!$("editor").classList.contains("hidden")) openAlbum(state.album); });
  $("browse").onclick = () => openBrowser();
  wireBrowser(); wireModal();
}

// ---------------- in-page dialogs (browser pop-ups don't work well in Gaming Mode) ----------------
let modalResolve = null, modalReturn = null;
function ask({ title, text = "", input, ok = "OK", danger = false }) {
  $("modal-title").textContent = title; $("modal-text").textContent = text;
  $("modal-text").classList.toggle("hidden", !text);
  const field = $("modal-input"); field.classList.toggle("hidden", input === undefined);
  if (input !== undefined) field.value = input;
  $("modal-ok").textContent = ok; $("modal-ok").className = danger ? "danger" : "primary";
  modalReturn = document.activeElement;
  $("modal").classList.remove("hidden");
  setFocus(input !== undefined ? field : $("modal-ok"));
  return new Promise((resolve) => { modalResolve = resolve; });
}
function endModal(value) {
  $("modal").classList.add("hidden");
  const r = modalResolve; modalResolve = null; if (r) r(value);
  if (modalReturn && document.contains(modalReturn)) setFocus(modalReturn);
}
function wireModal() {
  $("modal-ok").onclick = () => endModal($("modal-input").classList.contains("hidden") ? true : $("modal-input").value.trim() || null);
  $("modal-cancel").onclick = () => endModal(null);
  $("modal-input").onkeydown = (e) => { if (e.key === "Enter") $("modal-ok").click(); };
}
const modalOpen = () => !$("modal").classList.contains("hidden") || !$("browser").classList.contains("hidden");
function closeTopModal() {
  if (!$("modal").classList.contains("hidden")) return endModal(null);
  if (!$("browser").classList.contains("hidden")) return closeBrowser();
}

// ---------------- folder browser (no file dialogs in Gaming Mode) ----------------
const br = { path: null, parent: null, picked: new Set() };
async function openBrowser(path) {
  if (!state.album) { toast("Create an album first"); return; }
  $("br-album").textContent = state.data.name;
  $("browser").classList.remove("hidden");
  await browseTo(path || br.path || null);
}
function closeBrowser() { $("browser").classList.add("hidden"); setFocus($("browse")); }
async function browseTo(path) {
  const r = await fetch(`/v1/chaotic/albums/browse?${q({ path: path || "" })}`);
  const j = await r.json().catch(() => ({ ok: false, error: `HTTP ${r.status}` }));
  if (!j.ok) { toast(j.error); return; }
  const d = j.result; br.path = d.path; br.parent = d.parent; br.picked.clear();
  $("br-path").textContent = d.path || "Choose a place";
  $("br-up").disabled = !d.path; $("br-folder").disabled = !d.path || !d.files.length;
  const list = $("br-list"); list.innerHTML = "";
  for (const dir of d.dirs) {
    const b = document.createElement("button"); b.className = "br-item dir";
    b.innerHTML = '<span class="icon">📁</span><span class="dn"></span><span class="nm"></span>';
    b.querySelector(".dn").textContent = dir.name;
    b.querySelector(".nm").textContent = dir.images == null ? "" : `${dir.images} photo${dir.images === 1 ? "" : "s"}`;
    b.onclick = () => browseTo(dir.path);
    list.append(b);
  }
  for (const f of d.files) {
    const b = document.createElement("button"); b.className = "br-item";
    b.innerHTML = '<img loading="lazy" alt=""><span class="nm"></span>';
    b.querySelector("img").src = `/v1/chaotic/albums/browse-thumb?${q({ path: f.path })}`;
    b.querySelector(".nm").textContent = f.name;
    b.onclick = () => { br.picked.has(f.path) ? br.picked.delete(f.path) : br.picked.add(f.path);
      b.classList.toggle("picked", br.picked.has(f.path)); updatePicked(); };
    list.append(b);
  }
  if (!d.dirs.length && !d.files.length) list.innerHTML = '<p class="muted">Nothing here.</p>';
  updatePicked();
  setFocus(list.querySelector(".br-item") || $("br-close"));
}
function updatePicked() { $("br-add").textContent = `Add selected (${br.picked.size})`; $("br-add").disabled = !br.picked.size; }
async function addFromBrowser(paths) {
  toast(`Adding ${paths.length === 1 && !IMAGE_RE.test(paths[0]) ? "the folder" : paths.length + " photo(s)"}…`);
  try { const r = await rpc("chaotic_album_add", [state.album, paths], { source: "browser" });
    closeBrowser(); state.bust = Date.now(); await loadAlbums(state.album);
    toast(`Added ${r.added.length}` + (r.skipped.length ? ` · ${r.skipped.length} already there` : "") +
      (r.errors.length ? ` · ${r.errors.length} problem(s)` : "")); }
  catch (e) { toast(e.message); }
}
function wireBrowser() {
  $("br-up").onclick = () => browseTo(br.parent);
  $("br-close").onclick = closeBrowser;
  $("br-folder").onclick = () => br.path && addFromBrowser([br.path]);
  $("br-add").onclick = () => br.picked.size && addFromBrowser([...br.picked]);
}

// ---------------- controller (Gaming Mode: Steam Input presents the controller as a gamepad) ----------------
// D-pad / left stick move between controls · A select · B back (and close the window from the album page)
// LB/RB previous/next album (photo in the editor) · X show on E-Ink · Y show on Pixel · Menu add photos
// editor: right stick moves the crop, LT/RT zoom out/in, left/right change the focused slider or list
const PAD = { A: 0, B: 1, X: 2, Y: 3, LB: 4, RB: 5, LT: 6, RT: 7, VIEW: 8, MENU: 9, UP: 12, DOWN: 13, LEFT: 14, RIGHT: 15 };
const padPrev = {};
let padRepeatAt = 0, padUsed = false, panTimer = null, rangeTimer = null;
const FOCUSABLE = "button:not([disabled]), select, input[type=range]:not([disabled]), input[type=text], " +
  "input[type=checkbox], .card, label.button";
function setFocus(el) {
  if (!el) return;
  document.querySelectorAll(".pad-focus").forEach((e) => e.classList.remove("pad-focus"));
  if (!el.matches("label.button") && el.tabIndex < 0 && !el.matches(FOCUSABLE)) el.tabIndex = 0;
  el.focus({ preventScroll: true });
  if (padUsed) el.classList.add("pad-focus");
  el.scrollIntoView({ block: "nearest", inline: "nearest" });
}
function scope() {
  if (!$("modal").classList.contains("hidden")) return $("modal");
  if (!$("browser").classList.contains("hidden")) return $("browser");
  return document.body;
}
function focusables() {
  return [...scope().querySelectorAll(FOCUSABLE)].filter((e) => e.offsetParent !== null && !e.closest(".hidden")
    && !(padUsed && e.matches("label.button")));                // file pickers are desktop-only
}
function moveFocus(dir) {
  const all = focusables(); if (!all.length) return;
  const cur = document.activeElement;
  if (!all.includes(cur)) return setFocus(all[0]);
  const a = cur.getBoundingClientRect(), ax = a.left + a.width / 2, ay = a.top + a.height / 2;
  let best = null, bestScore = Infinity;
  for (const el of all) {
    if (el === cur) continue;
    const b = el.getBoundingClientRect(), bx = b.left + b.width / 2, by = b.top + b.height / 2;
    const dx = bx - ax, dy = by - ay;
    const along = { up: -dy, down: dy, left: -dx, right: dx }[dir];
    const across = dir === "up" || dir === "down" ? Math.abs(dx) : Math.abs(dy);
    if (along <= 4) continue;
    const score = along + across * 2.2;
    if (score < bestScore) { bestScore = score; best = el; }
  }
  if (best) setFocus(best);
}
function nudge(el, dir) {                         // left/right on a slider or a list changes it
  if (el.matches("input[type=range]")) {
    const min = +el.min, max = +el.max, step = +el.step || 1;
    const n = Math.max(1, Math.round((max - min) / step / 60));
    el.value = Math.min(max, Math.max(min, +el.value + dir * n * step));
    el.dispatchEvent(new Event("input"));
    clearTimeout(rangeTimer); rangeTimer = setTimeout(() => el.dispatchEvent(new Event("change")), 600);
    return true;
  }
  if (el.matches("select")) {
    el.selectedIndex = (el.selectedIndex + dir + el.options.length) % el.options.length;
    el.dispatchEvent(new Event("change"));
    return true;
  }
  return false;
}
async function keyboardFor(el) {
  setFocus(el);
  try { await fetch("/v1/chaotic/albums/keyboard", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }); }
  catch (e) { /* the Steam button + X still opens it */ }
}
function goBack() {
  if (modalOpen()) return closeTopModal();
  if (document.activeElement && document.activeElement.matches("input[type=text]")) return document.activeElement.blur();
  if (!$("editor").classList.contains("hidden")) return openAlbum(state.album).then(() => setFocus($("grid").querySelector(".card")));
  window.close();                                   // the album page: B leaves (back to the launcher)
}
function cycleAlbum(step) {
  if (!state.albums.length) return;
  const i = state.albums.findIndex((a) => a.folder === state.album);
  openAlbum(state.albums[(i + step + state.albums.length) % state.albums.length].folder);
}
function cyclePhoto(step) {
  const ps = state.data.photos; const i = ps.findIndex((p) => p.id === state.photo.id);
  openPhoto(ps[(i + step + ps.length) % ps.length].id);
}
function inEditor() { return !$("editor").classList.contains("hidden") && !modalOpen(); }
function padAction(btn) {
  const el = document.activeElement;
  switch (btn) {
    case PAD.UP: return moveFocus("up");
    case PAD.DOWN: return moveFocus("down");
    case PAD.LEFT: if (el && !modalOpen() && nudge(el, -1)) return; return moveFocus("left");
    case PAD.RIGHT: if (el && !modalOpen() && nudge(el, 1)) return; return moveFocus("right");
    case PAD.A:
      if (!el || el === document.body) return moveFocus("down");
      if (el.matches("input[type=text]")) return keyboardFor(el);
      if (el.matches("select")) return nudge(el, 1);
      return el.click();
    case PAD.B: return goBack();
    case PAD.LB: if (modalOpen()) return; return inEditor() ? cyclePhoto(-1) : cycleAlbum(-1);
    case PAD.RB: if (modalOpen()) return; return inEditor() ? cyclePhoto(1) : cycleAlbum(1);
    case PAD.LT: if (inEditor()) return zoomBy(-0.05); return;
    case PAD.RT: if (inEditor()) return zoomBy(0.05); return;
    case PAD.X: if (!modalOpen() && state.album) $("show-eink").click(); return;
    case PAD.Y: if (!modalOpen() && state.album) $("show-pixel").click(); return;
    case PAD.MENU: if (!modalOpen() && state.album) openBrowser(); return;
    case PAD.VIEW: $("padhints").classList.toggle("hidden"); return;
  }
}
function zoomBy(d) {
  const z = Math.min(4, Math.max(0.5, +((state.photo.frame.zoom || 1) + d).toFixed(2)));
  state.photo.frame = { ...state.photo.frame, zoom: z };
  $("s-zoom").value = z; $("o-zoom").textContent = z; previewSoon(framing({ zoom: z }));
  clearTimeout(panTimer); panTimer = setTimeout(() => saveAdjust(framing({})), 700);
}
function panBy(dx, dy) {
  const f = state.photo.frame;
  state.photo.frame = { ...f, focus_x: +Math.min(1, Math.max(0, f.focus_x + dx)).toFixed(3),
    focus_y: +Math.min(1, Math.max(0, f.focus_y + dy)).toFixed(3) };
  const dot = $("focus-dot"); dot.style.left = `${state.photo.frame.focus_x * 100}%`; dot.style.top = `${state.photo.frame.focus_y * 100}%`;
  previewSoon(framing({}));
  clearTimeout(panTimer); panTimer = setTimeout(() => saveAdjust(framing({})), 700);
}
function hints() {
  const h = $("padhints"); if (!padUsed) return;
  const parts = modalOpen() ? [["A", "select"], ["B", "back / close"]] : inEditor()
    ? [["A", "select"], ["B", "back"], ["◀ ▶", "change"], ["R-stick", "move crop"], ["LT/RT", "zoom"], ["LB/RB", "photo"], ["X", "E-Ink"], ["Y", "Pixel"]]
    : [["A", "select / open"], ["B", "close"], ["LB/RB", "album"], ["☰", "add photos"], ["X", "show on E-Ink"], ["Y", "show on Pixel"]];
  h.innerHTML = parts.map(([k, t]) => `<span><b>${k}</b>${t}</span>`).join("");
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
      if (down && !padPrev[key]) {
        if (!padUsed) padActivate();                  // the first press only shows where focus is
        else padAction(b);
        padRepeatAt = now + 400; }
      else if (down && [PAD.UP, PAD.DOWN, PAD.LEFT, PAD.RIGHT].includes(b) && now > padRepeatAt) {
        padAction(b); padRepeatAt = now + 120; }
      padPrev[key] = down;
    }
    const rx = ax[2] || 0, ry = ax[3] || 0;              // right stick: move the crop in the editor
    if (inEditor() && (Math.abs(rx) > 0.25 || Math.abs(ry) > 0.25)) { padActivate(); panBy(rx * 0.006, ry * 0.006); }
  }
  hints();
  requestAnimationFrame(pollPads);
}
function defaultFocus() {
  if (!$("modal").classList.contains("hidden")) return $("modal-ok");
  if (!$("browser").classList.contains("hidden")) return $("br-list").querySelector(".br-item") || $("br-close");
  if (!$("editor").classList.contains("hidden")) return $("s-brightness");
  if (!$("album").classList.contains("hidden")) return $("grid").querySelector(".card") || $("show-eink");
  return $("empty-new");
}
function padActivate() {
  if (padUsed) return;
  padUsed = true; document.body.classList.add("pad"); $("padhints").classList.remove("hidden");
  const act = document.activeElement;
  setFocus(act && act !== document.body && act.offsetParent !== null ? act : defaultFocus());
}
document.addEventListener("mousedown", () => document.querySelectorAll(".pad-focus").forEach((e) => e.classList.remove("pad-focus")));
const padTest = (btn) => { if (!padUsed) return padActivate(); padAction(PAD[btn] ?? btn); };   // one controller button
requestAnimationFrame(pollPads);
// ?pad=DOWN,DOWN,A : replay controller buttons after load (screenshots / tests).  Only when the
// daemon runs in test mode: otherwise any web page could open this URL and press buttons.
async function padScript() {
  const seq = new URLSearchParams(location.search).get("pad"); if (!seq) return;
  const mode = await fetch("/v1/chaotic/albums/pad-test").then((r) => r.json()).catch(() => ({}));
  if (mode.enabled !== true) return;
  for (const b of seq.split(",")) {
    await new Promise((r) => setTimeout(r, 450));
    const t = b.trim();
    if (t.startsWith("@")) { padActivate(); setFocus($(t.slice(1))); } else padTest(t);
  }
}

// deep link: #<album folder>[/<photo id>] (the window remembers where you were; tools can point at a photo)
const [linkAlbum, linkPhoto] = location.hash.slice(1).split("/").map((x) => decodeURIComponent(x || ""));
wire();
$("controls").addEventListener("submit", (e) => e.preventDefault());
loadAlbums(linkAlbum || undefined)
  .then(() => { if (linkPhoto && state.data?.photos.some((p) => p.id === linkPhoto)) return openPhoto(linkPhoto); })
  .then(padScript)
  .catch((e) => { show("empty"); toast(`Cannot reach the E-Ink service: ${e.message}`); });

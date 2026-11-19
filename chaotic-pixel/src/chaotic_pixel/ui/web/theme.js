// SPDX-License-Identifier: GPL-3.0-or-later
// Chaotic Screen Manager, created by ChaoticSPARTAN1.
// Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
// Chaotic Pixel look, set before the page paints (loaded in <head>; CSP script-src 'self' forbids inline).
// ?gaming=1 (the app launcher under gamescope) is always dark.  Else ?theme=dark|light|system from the
// launcher (app.js rewrites it when the look is changed on the Settings page, so a reload keeps the new
// look); else the last look this browser saw (app.js stores it after reading the shared setting); else
// nothing, which is the default dark look.
"use strict";
(() => {
  const ok = ["dark", "light", "system"];
  const query = new URLSearchParams(location.search);
  let t = query.get("gaming") === "1" ? "dark" : query.get("theme");
  if (!ok.includes(t)) { try { t = localStorage.getItem("chaotic-pixel-theme"); } catch (e) { t = null; } }
  if (ok.includes(t)) document.documentElement.setAttribute("data-theme", t);
})();

# Changelog

## 0.1.5 (2026-12-05)

* In **Settings → Brightness range**, choose **Full panel range (0–100)** to send the slider value directly to the Pixel. The default USB port range still scales to level 30 on weak ports or 80 on strong ports.
* System Monitor displays the GPU, CPU, RAM and Hz/FPS labels in white.
* The guided installer and `install.sh --enable` restart the Pixel service after installation so upgrades take effect immediately. Saved brightness and screen preferences carry over.

## 0.1.4 (2026-11-29)

* New configurations enable Do Not Disturb with a six-percentage-point threshold for CPU, GPU and RAM. Existing saved preferences still apply. FPS and display refresh-rate changes continue to update.
* Do Not Disturb compares incoming readings with the last rendered readings. A spike that passes between dashboard updates can no longer trigger a redraw by itself.
* On System Monitor, activity badges use a still icon with a colored status pixel. This keeps the whole dashboard on the single-frame encoding when an agent is active.
* A changed reading still requires a whole-image transfer and may blink during the swap.

## 0.1.3 (2026-11-29)

* System Monitor sends standalone stills with independent rows of palette indices. This addresses misplaced and broken pixels seen on a physical panel with earlier GIF encodings.
* System Monitor automatically redraws changing readings at most once every ten seconds, using the latest sample. Badges, warnings, manual refresh and screen changes remain responsive.
* The default 32 KiB GIF limit accommodates these stills. A smaller custom byte limit can cause the driver to use the previous compact encoding.
* Restart an existing daemon after updating with `systemctl --user restart chaotic-pixel.service`.

## 0.1.2 (2026-11-29)

* System Monitor uses fixed-width GIF codes for still readings to mitigate shifted rows during idle operation. The configured byte limit still applies.
* An explicit refresh, wake or reconnect resends image data when the panel reports a cache hit. Split serial reply headers are reassembled, and a GIF acknowledgment must contain a status byte.
* After updating an existing installation, run `systemctl --user restart chaotic-pixel.service` to load the new driver. Use `chaotic-pixel refresh_now` to request a repaint in place.

## Unreleased (2026-11-15)

* FPS in Gaming Mode: new `gamescope_control` source (gamescope's per-app frame time over its Wayland
  socket; Vulkan/DXVK/VKD3D games present to gamescope directly, so X Present saw nothing and the panels
  showed `--`). Game detection also takes the app id from an ancestor or the `app-steam-app<id>` cgroup and
  prefers the rendering process (Vulkan over GL; GL that only Steam's overlay pulls in does not count;
  the bare `app-steam-<n>` scope of a KDE-launched Steam is not taken as a game). When the game tree's
  environment is unreadable in a gamescope session, the socket name comes from
  `$XDG_RUNTIME_DIR/gamescope-environment`. X Present walks the window tree when there is no `_NET_CLIENT_LIST` and
  tries each display in turn. Off-switches: config `fps_sources` (op `set_fps_sources`) and
  `CHAOTIC_PIXEL_FPS_SOURCES` / `CHAOTIC_PIXEL_FPS_NO_GAMESCOPE` for one process. `fps_debug` is extended.
  The mangoapp queue and gamescope stats FIFO are still never opened.

* Dark mode everywhere by default: new setting `ui_theme` = `dark` | `light` | `system` (invalid values
  fall back to dark). The web UI palette is CSS tokens with a completed light look (focus, good, warn
  and bad meet WCAG AA there too) and visible control borders in both looks; the app window
  (`ui/launch.py`, `ui/theme.py`) resolves `system` through the portal and forces dark under gamescope,
  passing `?theme=` (and `gaming=1`) plus a matching window colour so nothing flashes. LED previews keep
  their black background and are never filtered; they get a neutral frame.
* Security: ops that change which program runs (`codex_set_path`, `config_import`, `app_install`,
  `app_rollback`, `runtime_bootstrap`, `adopt_codex`, `mcp_register`, `hooks_install`) need a per-boot
  admin token over HTTP (`X-Chaotic-Token`, from a 0600 file in `$XDG_RUNTIME_DIR/chaotic-pixel`);
  the CLI and MCP server send it. `codex_set_path` is a daemon op now (it failed over MCP);
  `config_import` keeps the current `agent.codex_path`. Requests with `Sec-Fetch-Site: cross-site` or
  `same-site` are refused, `/ui/` is served with `X-Frame-Options: DENY` and a strict CSP, and `?pad=`
  replays buttons only when the daemon runs with `CHAOTIC_PIXEL_PAD_TEST=1`. The PNG decoder refuses
  images over 4096x4096 pixels and bounds decompression. The Steam shortcut refuses to restart Steam
  inside a Gaming Mode session. The conversation-title request uses an honest User-Agent.
* Security: asset names and upload paths are resolved before any delete (no path traversal);
  `agent.codex_path` is set only through the guarded `codex_set_path`; installer-type operations ask
  first under the new default MCP permission level `prompt_destructive`; listing ChatGPT conversation
  titles is opt-in (`agent.codex_web_conversations`).
* Dashboard: FPS label and number together top-right; weather icon + temperature on the time row
  (keeps the clock's font; the icon steps aside for 3-digit temperatures); AM/PM follows the time.
* Temperature defaults to Fahrenheit. Splash on connect; agent badges with the Claude and Codex logos;
  heat-gradient bars.

## 0.1.1 (2026-11-14)

* Steam shortcut: the real Steam is stopped/started only by a production instance editing the real
  user's Steam root (passwd home, not `$HOME`); scratch roots and dev instances never touch it; a dev
  instance refuses the real root. Once `steam -shutdown` is sent, Steam is always restarted; a slow exit
  reports `steam_shutdown_sent`. Dry-run diffs are a readable text rendering plus `new_sha256`.
* Installer installs the pinned private CPython by default (`--no-runtime` opt-out; offline -> system
  Python + doctor warning); bootstrap stamps the version; installer/`runtime_bootstrap` drop the
  interpreter cache so the launcher picks the private runtime.
* Daemon runs the in-service doctor at start (full pass when os-release changed) and re-checks every
  60 s for an OS change; report in state/doctor.json, `get_status.health`, UI banner for critical rows.
  `doctor --heal` deletes stale interpreter caches and a stale BROKEN marker and re-runs the bootstrap.
* Launcher removes BROKEN when an interpreter passes the probe; doctor reports a stale BROKEN.
* `get_status`/`owner_status`: unknown tty holders as count + 5 examples, kernel threads excluded
  (`owner_status full=true` lists all).
* Codex config.toml: register + unregister now restores the file byte for byte.
* HTTP client closes every response and HTTPError (no ResourceWarning under 3.12 or 3.14).
* Unit `Documentation=` points at the installed `app/current/README.md`.
* `get_preview` waits (up to 2 s) for a just-requested view change and returns `pending` + `view`.
* Tests clean up after themselves: one per-run `TMPDIR` removed at exit, `_util.mkdtemp(self)` with
  `addCleanup`, a hygiene test against bare `tempfile.mkdtemp(`; new test that Steam is restarted when the
  vdf write fails after `steam -shutdown`.

## 0.1.0 (2026-11-14)

First complete version: every stock screen and setting, daemon, ownership hand-off, HTTP/CLI/MCP
operations, Claude Code and Codex hooks, web UI and Gaming Mode app.

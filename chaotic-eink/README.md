# Chaotic E-Ink

A Decky-free, SteamOS-update-proof host for the JSAUX E-Ink faceplate (5.83" 648x480, BLE).
It runs the unmodified JSAUX E-INK V1.3 renderers and BLE code from `upstream/` under its
own daemon, so every stock screen and RPC works, and adds what the stock app lacks:

- **No Decky at runtime**: user systemd service, own settings dir, own per-ABI runtime.
- **Survives SteamOS/Python updates**: per-ABI runtime sites built from vendored wheels,
  probed (imports *and* real renders) before use; pure-Python fallbacks for six packages;
  PyPI only for what is missing (normally Pillow); a pinned private CPython 3.14 as the
  last rung (`chaotic_eink/runtime.py`).
- **Agent activity as a small badge** (working / needs input / done) on whatever screen
  you chose — never a takeover. The agent screen stays selectable.
- **User-controllable refresh rate**: stock cadence by default; any live interval
  10–3600 s; a separate in-game interval; and a **fast mode** that streams a new frame as
  soon as the previous transfer finished (identical frames skipped; a static screen backs
  off 2 s → 4 s → … up to 60 s and wakes at every new wall-clock minute, so it costs about
  one or two renders a minute). The
  transport layer is the seam for a future persistent-connection frame stream (E-Ink games).
  Controls: CLI `refresh-rate`, MCP `eink_set_refresh`, and the *Chaotic menu* (presets
  15 s – 1 h, in-game presets, fast toggle, fast-mode minimum gap). **On the desktop the
  refresh controls live in the Chaotic menu** (the `.desktop` entry's *Chaotic menu* action,
  or `chaotic-eink-app --menu`); the retitled full upstream app has no refresh-rate control.
- **Claude Code + Codex**: a stdlib MCP server with about 100 tools (agents must ask before
  anything destructive by default, jobs for anything slow, previews as images), hooks that
  drive the badge.
- **Photo albums**: an album manager window (`chaotic-eink-app --albums`, or the launcher's
  *Photo Albums* tile) and an album slideshow screen. Each photo is auto-tuned for the panel
  from its untouched original; framing, trims, contrast, clarity and dithering can be adjusted
  per photo. Albums live in `~/Pictures/Chaotic Albums`. CLI `chaotic-eink album`, MCP
  `eink_album_*`.
- **Gaming Mode**: the controller-navigable *Chaotic menu* re-homes every Decky page
  (screens, connection, game-time mode, rotation, photo frame + file browser, custom
  images, photo albums, timezone/DST/weather city by list, refresh rate).
- **Theme**: the Chaotic menu, the album manager page and its window are dark by default.
  One look for every Chaotic app: the shared file `~/.config/chaotic/theme.json`
  (`{"theme": "dark" | "light" | "system"}`). Setting `ui.theme` here (menu *Settings → Theme*,
  or `chaotic-eink config ui.theme=light`) writes through to it, so the launcher, the Pixel app
  and the installer change too; `ui.theme` in `chaotic.json` is only used while the shared file
  is missing, else dark. `system` follows the desktop colour scheme (freedesktop portal, then
  KDE), dark when unknown. Gaming Mode (a gamescope session) is always dark, and the menu does
  not save a look change made there.
  `light` on the menu is the original paper look. Panel previews (E-Ink frames, Pixel LEDs)
  are never recoloured; only the frame around them follows the theme (`chaotic_eink/theme.py`,
  `webui/albums/style.css` tokens).

## Layout

| Path | What |
|---|---|
| `upstream/` | JSAUX E-INK V1.3 host files, filled at setup from your zip, + `UPSTREAM.json` (hashes, exclusions, license flags) |
| `vendor/` | per-ABI native wheels (cp311–cp314), pure packages, fonts, `wheels.lock.json`, `python-runtime.lock` |
| `chaotic_eink/` | all Chaotic code (stdlib-only except the daemon/app roles) |
| `templates/` | wrapper, units, timer, stock-unit drop-in, `.desktop`, icon (single source for install + doctor) |
| `tests/` | hardware-free test suite (`./run_tests.sh`) |
| `docs/` | `OPERATIONS.md`, `UPSTREAM-TRACKING.md` |

## Commands

```
./install.sh [--prefix DIR] [--no-units] [--dry-run]   # copies only; enables nothing
./run_tests.sh [unittest args]                         # scratch install + offline site + tests, private HOME, no network
chaotic-eink status | doctor | handoff status|chaotic|stock | show clock | push text --title T --body B
chaotic-eink refresh-rate show | fast | scheduled --interval 120 --in-game 300
chaotic-eink screens show note title=Hi body=There | preview dashboard -o /tmp/x.png
chaotic-eink-app            # full upstream desktop app, retitled
chaotic-eink-app --menu     # the Chaotic menu (Gaming Mode shortcut target)
```

Never uninstalls, stops or disables Decky Loader; `decky-preflight` only reports readiness.
Full setup steps: `../SETUP.md`.

## Not affiliated

An independent project, **not affiliated with, endorsed by, sponsored by or supported by JSAUX,
Valve, Anthropic or OpenAI**. Their names are used only to say what this works with. Provided as
is, with no promise of support or updates. See the main [README](../README.md#not-affiliated).

License: GPL-3.0-or-later with additional terms (author credit required): see the main
[NOTICE.md](../NOTICE.md#additional-terms-gpl-30-section-7).

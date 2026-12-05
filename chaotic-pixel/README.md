# Chaotic Pixel

An open, Decky-free driver for the **JSAUX PIXEL** 64x54 RGB LED faceplate (CH340, `1a86:7523`) on
SteamOS. It replaces the stock JSAUX PIXEL daemon, Studio and Decky panel with one small
standard-library Python service, a web UI that works with a controller, a CLI, and an MCP server
for Claude Code and Codex. Everything lives under `$HOME`, so SteamOS updates and a Decky uninstall
do not touch it.

![screens](docs/screenshots/contact-sheet.png)

## What it does

* Drives the panel over the DY serial protocol (forked from the MIT JSAUX-PIXEL 1.2.0 codec) with
  `termios` + `TIOCEXCL` (no pyserial). By default the brightness slider scales to level 30 on a
  weak USB port or 80 on a strong one. Select **Settings → Brightness range → Full panel range**
  to use levels 0–100 directly. Bright scenes at full brightness can cause a panel on a low-power
  port to disconnect. Bright animations run at most at 8 fps.
* Stock screens: Game Session (dashboard), System Monitor, Weather, Clock, Playtime, Countdown,
  Stopwatch, Personalize (your images/GIFs/videos or built-ins), AI Agent (Codex quota). Plus Agents,
  Text, Blank, and user plugin screens/providers (`docs/SCREENS.md`, `docs/PROVIDERS.md`).
* Album: a colour slideshow of the photo albums in `~/Pictures/Chaotic Albums`, with a short
  crossfade between photos. The albums are made and edited in the E-Ink app's album manager; the
  Pixel only reads them and shows the same photo as the E-Ink at the same moment
  (`chaotic-pixel set_screen --id album --params '{"album": "Holidays"}'`).
* Agent activity from Claude Code and Codex hooks shows as a **small badge** on whatever screen is up
  (working / needs input / done / error); it never takes over the panel.
* Automation: change the screen (and brightness) when a game starts and restore it when it exits,
  per game if you like; `screen_cycle` from any terminal or agent.
* Ownership is explicit and verified: `takeover` disables the stock daemon and opens the port;
  `handback` gives the panel back only after stock is seen connected, otherwise Chaotic keeps it.

## Use it

```sh
chaotic-pixel get_status
chaotic-pixel set_screen --id weather
chaotic-pixel notify --text "build finished" --duration-s 8
chaotic-pixel countdown_start --preset 10m
chaotic-pixel asset_import --path ~/Pictures/cat.gif && chaotic-pixel asset_select --name cat
chaotic-pixel screen_cycle
chaotic-pixel doctor
```

Desktop / Gaming Mode: the **Chaotic Screen Manager** (one Steam shortcut and app for both
faceplates, made by `chaotic-launcher`) opens the Pixel UI through `chaotic-pixel-app`, which loads
`http://127.0.0.1:39152/ui/`. Arrows/Enter/Escape (Steam's Desktop Layout maps the D-pad and A/B to
these), PageUp/PageDown or LB/RB switch pages, X toggles power, Y jumps to brightness.

Look: dark by default. Settings → Look (or `chaotic-pixel update_settings --patch '{"ui_theme":"light"}'`)
picks `dark`, `light` or `system` (follows the desktop colour scheme via the freedesktop portal, else
KDE's window colour, else dark). The look is shared by every Chaotic app in `~/.config/chaotic/theme.json`:
it is read from there first and a change here is written there, so the launcher, the E-Ink app and the
installer follow it (and a change in them shows here). Gaming Mode (a gamescope session) always uses dark
and the Look control is locked there. `chaotic-pixel-app --theme=light` changes one window only. The LED
previews are never recoloured; only their frame follows the look.

Claude Code and Codex: every op is an MCP tool of the `chaotic-pixel` server (`docs/API.md`, 101 ops).

Local access: the API listens on 127.0.0.1 only and refuses requests started by other web sites.
The few ops that change which program runs (`codex_set_path`, `config_import`, `app_install`,
`app_rollback`, `runtime_bootstrap`, `adopt_codex`, `mcp_register`, `hooks_install`) also need a
per-boot token over HTTP; the `chaotic-pixel` CLI and the MCP server pass it for you, so just run
them from a terminal or an agent.

## Network requests

Everything runs locally. The daemon's own outgoing requests (all through one helper that honours
`CHAOTIC_PIXEL_NO_NETWORK`) are:

* Weather: Open-Meteo (city search and forecast) and wttr.in (for the `Local` location it
  locates you by IP); only while a weather screen or op needs it.
* Codex quota (AI Agent screen, `agent_quota_get`): when you are logged in to Codex, it reads
  `https://chatgpt.com/backend-api/wham/usage` with your Codex login token, the same endpoint the
  Codex CLI uses. It is only polled while the AI Agent screen (or the op) needs it; to stop it, leave
  `codex_quota` out of your screens (`cycle_list`) or log Codex out.
* Codex conversation titles: when `agent.codex_web_conversations` is on, it also lists your recent
  ChatGPT conversations from `https://chatgpt.com/backend-api/conversations` (an undocumented
  ChatGPT web endpoint) to count active sessions. The request identifies itself as
  `chaotic-pixel/<version>`; titles stay in memory and are never logged. Turn it off with
  `chaotic-pixel update_settings --patch '{"agent.codex_web_conversations": false}'`.
* `CHAOTIC_PIXEL_NO_NETWORK=1` in the service environment blocks all of the above.

Explicit commands also go online when you run them: `runtime_bootstrap` / `app_install` (the pinned
Python download), `doctor --heal` and `upstream_status --check`.

## Install (once; `../SETUP.md` has the full steps)

```sh
./install.sh --dry-run        # show every file and command
./install.sh                  # install into ~/.local (unit not enabled)
./install.sh --enable         # enable the service and start it with the installed build
chaotic-pixel takeover --confirm
```

The install never edits stock JSAUX files, Decky, or shared configuration. MCP registration and
agent hooks are separate commands with `--dry-run`: `chaotic-pixel register`,
`chaotic-pixel hooks install`. The Steam shortcut for Gaming Mode is the single
**Chaotic Screen Manager** entry made by `chaotic-launcher`; the older Pixel-only "Chaotic Pixel"
shortcut (`chaotic-pixel steam-shortcut install`) is optional and kept only for setups without
the launcher.

Going back: `chaotic-pixel handback --confirm`; if Chaotic itself will not start:
`systemctl --user disable --now chaotic-pixel; systemctl --user enable --now jsaux-matrix-hub`.

## Develop

```sh
./run_tests.sh                                       # ~320 tests, ~65 s, no hardware, no network
CHAOTIC_PIXEL_HOME=/tmp/dev CHAOTIC_PIXEL_PORT=39157 python3 tools/dev_daemon.py --seconds 600
python3 tools/contact_sheet.py /tmp/sheet.png         # every screen at 8x
```

Every suite (`*/run_tests.sh`) runs through `tools/hermetic/run.sh`: a private HOME (no real
Codex/Claude login, desktop keyring, admin token, X display or live daemon is reachable) inside its
own network and mount namespaces, plus an in-process guard that fails the run on any attempt to reach
another host or a Unix socket outside the test sandbox.

A dev instance (`CHAOTIC_PIXEL_HOME` set) uses a virtual panel on a pty, an in-memory systemd and
its own port; it refuses real tty paths and never touches the stock unit.

Layout: `src/chaotic_pixel/` (`protocol/`, `gfx/`, `core/`, `data/`, `screens/`, `ops/`, `api/`,
`mcp/`, `hooks/`, `integrations/`, `ui/`), `tests/`, `tools/`, `upstream/` (stock fingerprints and
coverage map), `install/`, `docs/`.

Licence: GPL-3.0-or-later (see `LICENSE`) with additional terms (author credit required: see the
main [NOTICE.md](../NOTICE.md#additional-terms-gpl-30-section-7)); the two JSAUX-derived protocol
files also keep JSAUX's MIT notice (see `NOTICE`).

## Not affiliated

An independent project, **not affiliated with, endorsed by, sponsored by or supported by JSAUX,
Valve, Anthropic or OpenAI**. Their names are used only to say what this works with. Provided as
is, with no promise of support or updates. See the main [README](../README.md#not-affiliated).

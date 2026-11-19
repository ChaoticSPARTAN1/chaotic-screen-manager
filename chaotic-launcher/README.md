# Chaotic Screen Manager (chaotic-launcher)

One app — and one Gaming Mode shortcut — for every faceplate screen. It shows one tile per screen
with a live preview of what that screen displays right now and a status line (connected, who owns
the panel, what Claude/Codex is doing). Pick a tile and that screen's own app opens: the E-Ink
controller menu, the Pixel UI or the photo album manager. Close that app and you are back on the launcher.

```
◀ ▶ (▲ ▼)  choose      Ⓐ / Enter  open      Ⓑ / Esc  quit
```

* Stdlib Python + tkinter only, installed under `$HOME`, so SteamOS updates do not touch it.
* Each faceplate app still works on its own (`chaotic-eink-app --menu`, `chaotic-pixel-app`).
* Fullscreen when started from Steam / Gaming Mode, a 1280×800 window from the desktop
  (`--fullscreen` / `--windowed` force one).
* Dark by default, with a light look and a `system` setting that follows the desktop (the
  freedesktop portal's colour scheme, then KDE's; dark when unknown). Gaming Mode (a gamescope
  session) always uses dark. Press **T** to cycle dark → light → system, or run
  `chaotic-launcher --set-theme light`. The choice is shared by every Chaotic app in
  `~/.config/chaotic/theme.json` (`{"theme": "dark"}`), so changing it in any of them changes it
  everywhere; **T** in Gaming Mode is not saved (the window stays dark there);
  `--theme=light` or `CHAOTIC_THEME=light` changes one run only. Previews are never recoloured:
  they show exactly what the panel shows, in a neutral frame.
* Read-only: it never sends anything to a panel; the previews are the frames the daemons already
  have.
* The faceplate apps it opens get no Steam app ids and no overlay preload, so neither panel shows
  the launcher as a game. The Steam shortcut also adds its app id to the E-Ink exclusion list.

## Install

```sh
./install.sh                                      # ~/.local/bin/chaotic-launcher, menu entry, icon
chaotic-launcher steam-shortcut install --dry-run # what the Steam step would do
chaotic-launcher steam-shortcut install           # Desktop Mode, no game running: restarts Steam
chaotic-launcher steam-shortcut status
```

The shortcut is named **Chaotic Screen Manager** and comes with library art: a cover, a wide capsule, a hero, a
logo and an icon. The tool parses `shortcuts.vdf`, refuses to write it unless it re-serialises
byte for byte, backs it up first, stops Steam (Steam rewrites the file on exit), writes the file
atomically and starts Steam again. It refuses to run inside a gamescope session or while a game
is running.

Uninstall: `chaotic-launcher steam-shortcut uninstall`, then `./uninstall.sh`.

## More screens later

Screens come from a list, so a new faceplate (for example a PVM/CRT screen) is one JSON file and
needs no change to the launcher. Put it in `~/.config/chaotic-launcher/faceplates.d/<id>.json`:

```json
{"id": "pvm", "title": "PVM", "exec": ["chaotic-pvm-app", "--menu"],
 "status_url": "http://127.0.0.1:39172/v1/status",
 "preview_url": "http://127.0.0.1:39172/v1/preview.png",
 "screen_bg": "#000000", "order": 40}
```

The fields:

* `exec` is a program name in `~/.local/bin` or an absolute path, followed by its arguments.
* The status JSON may contain `connected`, `owner` and `status_text`.
* `order` sets the tile position: E-Ink is 10, Pixel is 20 and Photo Albums is 30.
* `"hidden": true` on a built-in id hides that tile.

Tiles go in one row for up to three screens, then a 2×2 grid, then rows of three or four.
A screen without an installed app shows "Not installed".

## Tests

`./run_tests.sh`. The tests use only scratch Steam roots and never contact the running Steam.

## Not affiliated

An independent project, **not affiliated with, endorsed by, sponsored by or supported by JSAUX,
Valve, Anthropic or OpenAI**. Their names are used only to say what this works with. Provided as
is, with no promise of support or updates. See the main [README](../README.md#not-affiliated).

License: GPL-3.0-or-later with additional terms (author credit required): see the main
[NOTICE.md](../NOTICE.md#additional-terms-gpl-30-section-7).

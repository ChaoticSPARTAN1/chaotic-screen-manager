<p align="center"><img src="art/steam-wide-920x430.png" alt="Chaotic Screen Manager" width="640"></p>

# Chaotic Screen Manager

> An independent project. **Not affiliated with, endorsed by or supported by JSAUX, Valve,
> Anthropic or OpenAI.** Provided as is. See [Not affiliated](#not-affiliated).

Decky-free, update-proof control for the **JSAUX faceplate screens** on SteamOS:

| Part | Hardware | What it does |
|---|---|---|
| `chaotic-eink/` | JSAUX **E-Ink** faceplate (648×480, Bluetooth LE) | Runs the stock dashboard and screens without Decky, plus a live CPU/GPU/RAM screen, a controller menu, an adjustable refresh rate and a small Claude Code / Codex activity badge. |
| `chaotic-pixel/` | JSAUX **PIXEL** LED matrix (64×54 RGB, USB-C) | Its own Python implementation: clock, dashboard with heat bars, weather, timers, media, game automation, web UI, and animated Claude / Codex badges. |
| `chaotic-launcher/` | – | **Chaotic Screen Manager**: one app (and one Gaming Mode shortcut with library art) showing a live preview of every screen and opening each screen's own controls. |

**Photo albums.** The *Photo Albums* tile opens an album manager: add photos or whole folders
(from Pictures, Downloads, the Desktop, an SD card or a USB drive), and each one is auto-tuned
for E-Ink, with framing, contrast and dithering you can adjust. An album plays as a slideshow on
the E-Ink and as a crossfading one on the Pixel. Albums are kept in `~/Pictures/Chaotic Albums`,
your originals are never changed, and photos never leave your machine (see [SECURITY.md](SECURITY.md#photos)).

**Controller and Gaming Mode.** Everything can be driven with a controller: the launcher, the
E-Ink menu, the Pixel app and the album manager. Text fields ask Steam for its on-screen
keyboard.

Everything installs under your home folder (no root), so SteamOS updates leave it alone, and
it works with Decky Loader removed. Each screen's app also works on its own. More screen types
can be added later as a small JSON file (see `chaotic-launcher/README.md`).

## Watch the faceplates

Watch the 31-second *Magnetic Reveal* film in 1080p or 4K, or download a copy for your phone. [Watch the videos](https://chaoticspartan1.github.io/chaotic-screen-manager/)

## Setup

**Easiest: the guided installer.** In Desktop Mode, download the official **JSAUX E-Ink installer
zip** into Downloads (only needed for the E-Ink part): on JSAUX's
[Steam Machine faceplate app page](https://jsaux.com/pages/steam-machine-faceplate-app-installation-guide), get
**"JSAUX E-INK Program Package - Steam OS (V1.3)"** (`JSAUX-E-INK-V1.3-Installer.zip`). Then open this folder and
double-click **Install Chaotic** (or run `./install-gui.sh`). It checks your machine, finds the
zip, lets you pick your screens and options, shows exactly what will happen, then installs
everything: the Steam (Gaming Mode) shortcut and its artwork included.

<p align="center"><img src="docs/installer-screens.png" alt="Chaotic Installer" width="720"></p>

- **One command:** `./setup.sh --dry-run`, then `./setup.sh --agents --steam-shortcut`.
- **By hand:** [SETUP.md](SETUP.md) has every step and what each one changes.
- **With an AI agent** (Claude Code, Codex, …): paste the prompt from [AI-SETUP-PROMPT.md](AI-SETUP-PROMPT.md).
- **Remove:** `./uninstall.sh`. It gives the panels back to the stock JSAUX apps where they are installed.

Tested versions (SteamOS and JSAUX packages): [COMPATIBILITY.md](COMPATIBILITY.md).

## Why the JSAUX zip?

Chaotic E-Ink runs on JSAUX's own E-Ink daemon code. Part of that code is not in JSAUX's public
MIT-licensed release, so this repository does **not** include any of it. Setup copies exactly
the files it needs out of *your* official installer zip, after checking each one against the
fingerprints of the version Chaotic was tested with. A zip that does not match is refused.

## Safety

- Chaotic never uninstalls, stops or disables Decky Loader.
- It never edits Steam or agent configuration without a preview (`--dry-run`) and your OK.
- Your photos stay on your machine. Albums are never uploaded, and uninstalling leaves them alone.
- The stock JSAUX apps keep working, and you can hand each panel back to them at any time.
- See [SECURITY.md](SECURITY.md) for what runs, which local ports are used, and how to report a problem.

## Support and updates

This is a personal hobby project, shared **as is**. There is no warranty and no promise of
support, fixes or future updates, and it may stop working after a SteamOS or JSAUX update.
You use it at your own risk. Issues and pull requests are welcome, but they may not get a reply.

## Not affiliated

Chaotic Screen Manager is an independent project. It is **not affiliated with, endorsed by,
sponsored by or supported by JSAUX, Valve, Anthropic or OpenAI**. "JSAUX", "Steam", "Steam Deck",
"Claude", "Claude Code", "Codex" and "OpenAI" are trademarks of their respective owners and are
used here only to name the hardware and software this project works with. Don't contact those
companies for help with this project.

## License and credits

**Chaotic Screen Manager, created by ChaoticSPARTAN1 (https://github.com/ChaoticSPARTAN1)**

Licensed under the GNU General Public License v3.0 or later (GPL-3.0-or-later), see
[LICENSE](LICENSE), with the additional terms in [NOTICE.md](NOTICE.md):

- You may use, change and share it. Anything you share that is built from it must stay under the
  GPL with its source available.
- **Credit is required:** copies and forks must keep "Chaotic Screen Manager, created by
  ChaoticSPARTAN1 (https://github.com/ChaoticSPARTAN1)" in their README and NOTICE, and the
  "by ChaoticSPARTAN1" credit in the app.
- Modified versions must say they were changed and must not pass themselves off as the original.

Third-party parts keep their own licenses, listed in [NOTICE.md](NOTICE.md).

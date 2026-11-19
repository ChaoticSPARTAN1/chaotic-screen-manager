# NOTICE

Chaotic Screen Manager is © 2026 ChaoticSPARTAN1 and is licensed under the GNU General Public
License, version 3 or (at your option) any later version (GPL-3.0-or-later, see `LICENSE`). It
includes or works with the third-party material listed below, which keeps its own license.

## Additional terms (GPL-3.0 section 7)

These terms are added under section 7 of the GNU GPL v3 and apply to all of Chaotic Screen
Manager: every file in this repository not marked as third-party, except the agent logo pixel art
described at the end of this file. Each source file points here with a header such as:

    # SPDX-License-Identifier: GPL-3.0-or-later
    # Chaotic Screen Manager, created by ChaoticSPARTAN1.
    # Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.

Keep that header in every file you copy, alone or with the rest of the project.

1. **Author attribution (section 7(b)).** If you convey this program or a work based on it, you
   must keep the attribution **"Chaotic Screen Manager, created by ChaoticSPARTAN1
   (https://github.com/ChaoticSPARTAN1)"**:
   - in this NOTICE file and in the README of your copy, and
   - in the Appropriate Legal Notices shown by its user interfaces: the "by ChaoticSPARTAN1"
     credit in the launcher and in the installer. If your version has a different interface,
     show an equivalent credit where its users can see it (an About or credits screen is fine).
2. **Marking modified versions (section 7(c)).** A modified version must say that it was changed,
   and must not claim to be the original Chaotic Screen Manager or to be made or endorsed by
   ChaoticSPARTAN1.

## Additional permission (GPL-3.0 section 7)

Chaotic E-Ink runs together with JSAUX's E-INK daemon code, which users import from their own
JSAUX installer zip and which is not covered by the GPL. As the copyright holder, ChaoticSPARTAN1
grants this additional permission:

> If you modify this Program, or any covered work, by linking or combining it with the JSAUX
> E-INK daemon code (or a modified version of that code), containing parts covered by the terms of
> JSAUX's license, the licensors of this Program grant you additional permission to convey the
> resulting work.

This permission does not let anyone redistribute JSAUX's code itself; that is governed by JSAUX's
own terms, and this repository does not include it.

## JSAUX

- **JSAUX E-INK** daemon code is **not distributed** in this repository. Setup imports it from the
  user's own official installer zip (`chaotic-eink/tools/import_jsaux_zip.py`); the reasons and the
  JSAUX MIT license text are in `chaotic-eink/NOTICE.md`. A few short fragments in
  `chaotic-eink/chaotic_eink/` (fonts.py, game.py, core.py) are adapted from the public
  JSAUX-E-INK 1.2 repository (MIT, © 2026 JSAUX, commit deaac85); they are listed there and keep
  JSAUX's MIT notice.
- **JSAUX-PIXEL** 1.2.0 (MIT, © 2026 JSAUX): two protocol modules are derived from it. The details
  and the license text are in `chaotic-pixel/NOTICE` and `chaotic-pixel/upstream/JSAUX-LICENSE.txt`.
  The Gaming Mode FPS reader follows the approach of the closed JSAUX PIXEL V1.3 package without
  including any of its code. The Codex usage reader is an independent implementation written from
  the public Codex formats (openai/codex, Apache-2.0); it shares only the panel's own payload field
  names with V1.3. Both are described in `chaotic-pixel/NOTICE`.

## Bundled Python packages (`chaotic-eink/vendor/`)

These are unmodified wheels and packages, each with its license file in its `.dist-info` folder:

| Packages | License |
|---|---|
| bleak, dbus-fast, anyio, attrs, h11 | MIT |
| sniffio | MIT OR Apache-2.0 |
| aiohttp | Apache-2.0 AND MIT |
| aiosignal, frozenlist, multidict, propcache, yarl | Apache-2.0 |
| httpx, httpcore, idna | BSD-3-Clause |
| Pillow | MIT-CMU (plus the licenses of its bundled libraries, inside the wheel; the FreeType and IJG acknowledgments are in `chaotic-eink/NOTICE.md`) |
| certifi | MPL-2.0 (CA bundle unmodified) |
| aiohappyeyeballs, typing_extensions | PSF-2.0 |

## Fonts (`chaotic-eink/vendor/fonts/`)

- DejaVu Sans: Bitstream Vera / Arev license (`LICENSE-DejaVu.txt`).
- Noto Sans: SIL Open Font License 1.1 (`LICENSE-NotoSans-OFL.txt`).

## Python runtime

Chaotic Pixel downloads a pinned CPython build from python-build-standalone at install time
(PSF-2.0 and the licenses of its bundled libraries). It is not stored in this repository.

## Online services used at runtime

| Service | Used for | Notes |
|---|---|---|
| Open-Meteo | weather forecasts and city search | CC BY 4.0 data; the free tier is for non-commercial use |
| ipwho.is / wttr.in | approximate location when the weather location is "auto" | Sends your public IP address. Choose a city by hand to turn this off. |
| wttr.in | weather fallback | |
| chatgpt.com | Codex usage on the agent badges (when logged in to Codex) | Sends your Codex login token to OpenAI over HTTPS |
| Steam CDN | E-Ink "now playing" game art | Public Steam app ids only |
| PyPI / python.org / GitHub (python-build-standalone) | Python runtime and packages, at install and after a SteamOS Python change | Downloads are checked by SHA-256 |

## Not affiliated, provided as is

This project is **not affiliated with, endorsed by, sponsored by or supported by JSAUX, Valve,
Anthropic or OpenAI**. "JSAUX", "Steam", "Claude", "Claude Code", "Codex" and "OpenAI" are
trademarks of their respective owners.

It is provided **as is**, without warranty of any kind (see LICENSE), and with no promise of
support or future updates.

The agent activity badges include small pixel versions of the Claude Code and Codex logos. They
are there only to identify which agent is working, remain the property of Anthropic and
OpenAI respectively, and are not covered by this project's GPL license or its additional terms.
They are these bitmaps: `_CRAB_BLOCKS`, `CLAUDE_ICON` and `CODEX_ICON` in
`chaotic-eink/chaotic_eink/frames.py`; `CLAUDE_LOGO` and `CODEX_LOGO` in
`chaotic-pixel/src/chaotic_pixel/gfx/icons.py`; `CRAB_FRAMES` and `CODEX_LOGO_8` in
`chaotic-pixel/src/chaotic_pixel/screens/content.py`. The header of each of those files says so. The rest of each file is GPL-3.0-or-later.

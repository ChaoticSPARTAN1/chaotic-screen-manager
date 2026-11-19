# NOTICE

Chaotic E-Ink is © 2026 ChaoticSPARTAN1, licensed under GPL-3.0-or-later (see `LICENSE`), with the
additional terms (author credit required) in the main [NOTICE.md](../NOTICE.md#additional-terms-gpl-30-section-7).

Chaotic E-Ink runs on unmodified portions of **JSAUX E-INK V1.3** (c) 2026 JSAUX. **This repository
does not distribute them.** At setup, `tools/import_jsaux_zip.py` copies them into `upstream/` out of
the user's own official installer zip, and checks each file against the fingerprints in
`upstream/UPSTREAM.json`. Most of that code is MIT (license below), but `agent_codex.py` and the
`/v1/agent/events` + agent-token code in `eink_daemon.py` are not in JSAUX's public MIT tree, so
nothing from the package is ever committed here.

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

**One deliberate deviation from the stock dependency set:** h11 0.16.0 (from PyPI, sha256
`63cf8bbe7522de3bf65932fda1d9c2772064ffb3dae62d55932da54b31cb6c86`) replaces the bundled 0.14.0,
because httpcore 1.0.9 requires `h11>=0.16`.

Vendored fonts (`vendor/fonts/`): DejaVu Sans (Bitstream Vera / Arev licence, `LICENSE-DejaVu.txt`) and
Noto Sans (SIL OFL 1.1, `LICENSE-NotoSans-OFL.txt`), unmodified, copied from ttf-dejavu 2.37 and noto-fonts 2026.07.01.

Chaotic's app, units, binaries and MCP server are named Chaotic; "JSAUX E-INK" appears only as
the hardware name.

## Not affiliated

Not affiliated: this project is independent and is not affiliated with, endorsed by, sponsored
by or supported by JSAUX, Valve, Anthropic or OpenAI. "JSAUX", "Steam", "Claude", "Claude Code",
"Codex" and "OpenAI" are trademarks of their respective owners, used here only to name the
hardware and software this project works with; no trademark rights are granted.

## Code derived from JSAUX-E-INK 1.2

A few short fragments of Chaotic E-Ink are adapted from JSAUX's public JSAUX-E-INK 1.2 repository
(https://github.com/JSAUX-Open-Source/JSAUX-E-INK, commit deaac85, MIT licensed). Each of these files
says so in a line under its licence header:

  chaotic_eink/fonts.py  `_get_agent_font`: the CJK face index per language and the try-each-font loop
                         (from `_get_agent_font` in main.py)
  chaotic_eink/game.py   `find_running_game`: the three detection stages (`SteamLaunch AppId=`,
                         `steamapps/common/`, `gameprocess_log.txt`) and their patterns (from
                         `_find_running_steam_game` in main.py)
  chaotic_eink/core.py   `store_agent_status`: the system-language default for agent events (from
                         `EInkCore.set_agent_status`); `rerender_current`: the per-target dispatch
                         (from `EInkCore._refresh_active_display`)

These fragments come from the public MIT release only, not from the V1.3 package. They keep
JSAUX's copyright and the MIT permission notice below; the files that contain them are distributed
under the GPL, which the MIT licence allows.

## Licence of the imported JSAUX code and the derived fragments

The JSAUX E-INK code that setup imports from the user's zip is not part of this repository. JSAUX
publishes its public JSAUX-E-INK repository under the MIT licence below; that text is JSAUX's and
is reproduced unchanged. It covers JSAUX's code and the derived fragments listed above, not the
rest of Chaotic E-Ink.

```
MIT License

Copyright (c) 2026 JSAUX

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Bundled packages: acknowledgments

What this component ships under `vendor/` (unmodified wheels in `vendor/wheelhouse/`, pure-Python
packages in `vendor/pure/`, fonts in `vendor/fonts/`) and the licence of each is listed in the main
[NOTICE.md](../NOTICE.md#bundled-python-packages-chaotic-einkvendor). Each wheel keeps its own
licence files in its `.dist-info` folder.

The Pillow 11.3.0 wheels include FreeType and libjpeg-turbo, whose licences ask for these
acknowledgments (the full texts are in `pillow-11.3.0.dist-info/licenses/LICENSE` inside each
wheel):

- Portions of this software are copyright © 2024 The FreeType Project (www.freetype.org).
  All rights reserved.
- This software is based in part on the work of the Independent JPEG Group.

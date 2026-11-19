# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Portions derived from JSAUX-E-INK 1.2 (deaac85), MIT, Copyright (c) 2026 JSAUX; licence text in chaotic-eink/NOTICE.md
"""Vendored-font replacements for upstream's three font getters.

Upstream hard-codes system font paths and falls back to ``ImageFont.load_default()``
(a ~10 px bitmap face that ignores the requested size and wrecks every layout).  We
rebind the module-level getters so each candidate list starts with our vendored copy;
upstream resolves ``_get_font`` etc. through module globals at call time.
"""
from __future__ import annotations

from pathlib import Path

from . import paths

DEJAVU = "DejaVuSans.ttf"
DEJAVU_BOLD = "DejaVuSans-Bold.ttf"
NOTO = "NotoSans-Regular.ttf"
NOTO_BOLD = "NotoSans-Bold.ttf"
SYSTEM_DEJAVU = ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/TTF")
SYSTEM_NOTO = "/usr/share/fonts/noto"
SYSTEM_CJK = "/usr/share/fonts/noto-cjk"


def font_dir() -> Path:
    import os
    override = os.environ.get("CHAOTIC_EINK_FONTS_DIR", "").strip()
    return Path(override) if override else paths.fonts_dir()


def candidates(bold: bool) -> list[str]:
    vendored = font_dir()
    primary, secondary = (DEJAVU_BOLD, DEJAVU) if bold else (DEJAVU, DEJAVU_BOLD)
    out = [str(vendored / primary)]
    out += [f"{base}/{primary}" for base in SYSTEM_DEJAVU]
    out += [str(vendored / secondary)] + [f"{base}/{secondary}" for base in SYSTEM_DEJAVU]
    return out


def agent_candidates(bold: bool, cjk_index: int) -> list[tuple[str, int]]:
    vendored = font_dir()
    cjk = f"{SYSTEM_CJK}/NotoSansCJK-{'Bold' if bold else 'Regular'}.ttc"
    noto = NOTO_BOLD if bold else NOTO
    dejavu = DEJAVU_BOLD if bold else DEJAVU
    return [(cjk, cjk_index), (str(vendored / noto), 0), (str(vendored / dejavu), 0),
            (f"{SYSTEM_NOTO}/{noto}", 0)] + [(f"{base}/{dejavu}", 0) for base in SYSTEM_DEJAVU]


def install(main) -> None:
    """Rebind ``main._get_font``, ``main._get_font_regular`` and ``main._get_agent_font``."""

    def _load(cache: dict, size: int, paths_: list[str]):
        main._ensure_pillow()
        if size in cache:
            return cache[size]
        for path in paths_:
            try:
                cache[size] = main.ImageFont.truetype(path, size)
                return cache[size]
            except Exception:  # noqa: BLE001 -- PIL raises OSError/ValueError variants
                continue
        cache[size] = main.ImageFont.load_default()
        return cache[size]

    def _get_font(size: int):
        return _load(main._F, size, candidates(bold=True))

    def _get_font_regular(size: int):
        return _load(main._FR, size, candidates(bold=False))

    def _get_agent_font(size: int, bold: bool = False):
        main._ensure_pillow()
        language = str(getattr(main, "_AGENT_RENDER_LANGUAGE", "en")).split("-", 1)[0]
        cjk_index = {"ja": 0, "ko": 1, "zh": 2}.get(language, 0)
        for path, index in agent_candidates(bold, cjk_index):
            try:
                return main.ImageFont.truetype(path, size, index=index)
            except Exception:  # noqa: BLE001
                continue
        return main.ImageFont.load_default()

    _get_font.__chaotic__ = True
    main._get_font = _get_font
    main._get_font_regular = _get_font_regular
    main._get_agent_font = _get_agent_font
    main._F.clear()
    main._FR.clear()


def status() -> dict:
    vendored = font_dir()
    return {
        "vendored_dir": str(vendored),
        "vendored": {name: (vendored / name).is_file() for name in (DEJAVU, DEJAVU_BOLD, NOTO, NOTO_BOLD)},
        "system_cjk": Path(f"{SYSTEM_CJK}/NotoSansCJK-Regular.ttc").is_file(),
    }

# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""An image file, fitted to the panel."""
from __future__ import annotations

from pathlib import Path

from . import ScreenError

ID = "image"
TITLE = "Image"
REFRESH_SECONDS = None
OPTIONS = {"path": {"type": "string", "default": "", "required": True},
           "fit": {"type": "string", "default": "contain"}}
FITS = ("contain", "cover", "stretch")


def fit_image(main, source, fit: str = "contain"):
    """Return a 648x480 RGB image of ``source`` (a PIL image) fitted per ``fit``."""
    main._ensure_pillow()
    Image = main.Image
    if fit not in FITS:
        raise ScreenError(f"fit must be one of {', '.join(FITS)}")
    source = source.convert("RGBA") if source.mode in ("P", "LA", "RGBA") else source.convert("RGB")
    if source.mode == "RGBA":
        background = Image.new("RGB", source.size, (255, 255, 255))
        background.paste(source, mask=source.split()[3])
        source = background
    target = (main.SCREEN_W, main.SCREEN_H)
    if fit == "stretch":
        return source.resize(target, Image.Resampling.LANCZOS)
    ratio = (max if fit == "cover" else min)(target[0] / source.width, target[1] / source.height)
    size = (max(1, round(source.width * ratio)), max(1, round(source.height * ratio)))
    resized = source.resize(size, Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", target, (255, 255, 255))
    canvas.paste(resized, ((target[0] - size[0]) // 2, (target[1] - size[1]) // 2))
    return canvas


def render(ctx):
    path = Path(str(ctx.options.get("path") or "")).expanduser()
    if not path.is_file():
        raise ScreenError(f"image not found: {path}")
    with ctx.main.Image.open(path) as source:
        source.load()
        return fit_image(ctx.main, source, ctx.options.get("fit") or "contain")

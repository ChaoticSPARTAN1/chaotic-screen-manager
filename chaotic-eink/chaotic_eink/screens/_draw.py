# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Drawing helpers shared by the built-in Chaotic screens."""
from __future__ import annotations

W, H = 648, 480


def canvas(main):
    main._ensure_pillow()
    image = main.Image.new("RGB", (W, H), (255, 255, 255))
    return image, main.ImageDraw.Draw(image)


def wrap(main, draw, text: str, font, max_width: int, max_lines: int) -> list[str]:
    lines: list[str] = []
    for paragraph in str(text or "").splitlines() or [""]:
        words = paragraph.split()
        current = ""
        if not words:
            lines.append("")
        for word in words:
            trial = f"{current} {word}".strip()
            if draw.textlength(trial, font=font) <= max_width or not current:
                current = trial
            else:
                lines.append(current)
                current = word
        if words:
            lines.append(current)
        if len(lines) >= max_lines:
            break
    if len(lines) > max_lines:
        lines = lines[:max_lines]
    if lines and len(lines) == max_lines:
        last = lines[-1]
        while last and draw.textlength(last + "…", font=font) > max_width:
            last = last[:-1]
        if last != lines[-1]:
            lines[-1] = last + "…"
    return lines


def header(main, draw, title: str) -> int:
    font = main.F(34)
    draw.text((28, 22), title, fill="black", font=font)
    draw.line((28, 74, W - 28, 74), fill="black", width=3)
    return 92

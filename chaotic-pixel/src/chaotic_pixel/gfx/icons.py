# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Exception: the Claude Code / Codex logo pixel art in this file (CLAUDE_LOGO, CODEX_LOGO)
# belongs to Anthropic / OpenAI and is not covered by the GPL or the additional terms (NOTICE.md).
"""Small pixel-art icons drawn with :meth:`Canvas.bitmap`."""

from __future__ import annotations

from .canvas import Canvas

PALETTE = {
    "Y": (255, 200, 40), "O": (255, 140, 20), "W": (235, 235, 235), "G": (150, 150, 160),
    "D": (80, 80, 92), "B": (70, 140, 255), "C": (90, 220, 255), "R": (240, 60, 60),
    "P": (180, 110, 255), "g": (60, 220, 120), "w": (255, 255, 255),
}

WEATHER_KINDS = ("clear", "partly-cloudy", "cloudy", "fog", "rain", "snow", "sleet", "thunder", "unknown")

WEATHER_SMALL = {  # 7x7
    "clear": ["...Y...", ".Y...Y.", "..YYY..", "YYYYYYY", "..YYY..", ".Y...Y.", "...Y..."],
    "partly-cloudy": [".Y.....", "YYY....", ".YWWW..", "WWWWWW.", "WWWWWWW", ".......", "......."],
    "cloudy": [".......", "..WWW..", ".WWWWW.", "WWWWWWW", "GGGGGGG", ".......", "......."],
    "fog": [".......", "GGGGGG.", ".......", ".GGGGGG", ".......", "GGGGGG.", "......."],
    "rain": ["..WWW..", ".WWWWW.", "WWWWWWW", ".......", ".B.B.B.", "B.B.B..", "......."],
    "snow": ["..WWW..", ".WWWWW.", "WWWWWWW", ".......", ".W.W.W.", "..W.W..", ".W.W.W."],
    "sleet": ["..WWW..", ".WWWWW.", "WWWWWWW", ".......", ".B.W.B.", "W.B.W..", "......."],
    "thunder": ["..WWW..", ".WWWWW.", "WWWWWWW", "...Y...", "..YY...", "...YY..", "...Y..."],
    "unknown": [".GGGG..", "G....G.", "....G..", "...G...", "...G...", ".......", "...G..."],
}

WEATHER_LARGE = {  # 16x12
    "clear": [
        ".......Y........", "...Y...Y...Y....", "....Y.....Y.....", "......YYY.......",
        ".....YYYYY......", "YY..YYYYYYY..YY.", ".....YYYYY......", "......YYY.......",
        "....Y.....Y.....", "...Y...Y...Y....", ".......Y........", "................"],
    "partly-cloudy": [
        "...Y............", ".Y...Y..........", "...YYY..........", "..YYYYYWWW......",
        "...YYYWWWWW.....", ".Y..WWWWWWWWW...", "...WWWWWWWWWWW..", "..WWWWWWWWWWWWW.",
        "..WWWWWWWWWWWWW.", "...GGGGGGGGGGG..", "................", "................"],
    "cloudy": [
        "................", "......WWWW......", "....WWWWWWWW....", "...WWWWWWWWWWW..",
        ".WWWWWWWWWWWWWW.", "WWWWWWWWWWWWWWWW", "WWWWWWWWWWWWWWWW", ".GGGGGGGGGGGGGG.",
        "................", "................", "................", "................"],
    "fog": [
        "................", "GGGGGGGGGGGGG...", "................", "...GGGGGGGGGGGGG",
        "................", "GGGGGGGGGGGGG...", "................", "...GGGGGGGGGGGGG",
        "................", "GGGGGGGGGGGGG...", "................", "................"],
    "rain": [
        "......WWWW......", "....WWWWWWWW....", "..WWWWWWWWWWWW..", ".WWWWWWWWWWWWWW.",
        ".GGGGGGGGGGGGGG.", "................", "..B...B...B.....", ".B...B...B......",
        "................", "....B...B...B...", "...B...B...B....", "................"],
    "snow": [
        "......WWWW......", "....WWWWWWWW....", "..WWWWWWWWWWWW..", ".WWWWWWWWWWWWWW.",
        ".GGGGGGGGGGGGGG.", "................", "..W....W....W...", ".WWW..WWW..WWW..",
        "..W....W....W...", "................", "....W....W......", "...WWW..WWW.....", ],
    "sleet": [
        "......WWWW......", "....WWWWWWWW....", "..WWWWWWWWWWWW..", ".WWWWWWWWWWWWWW.",
        ".GGGGGGGGGGGGGG.", "................", "..B....W....B...", ".B....WWW..B....",
        ".......W........", "....W....B......", "...WWW..B.......", "....W..........."],
    "thunder": [
        "......WWWW......", "....WWWWWWWW....", "..WWWWWWWWWWWW..", ".WWWWWWWWWWWWWW.",
        ".GGGGGGGGGGGGGG.", ".......YY.......", "......YY........", ".....YYYYY......",
        ".......YY.......", "......YY........", ".....Y..........", "................"],
    "unknown": [
        "....GGGGGG......", "...GG....GG.....", "..........GG....", ".........GG.....",
        "........GG......", ".......GG.......", ".......GG.......", "................",
        ".......GG.......", ".......GG.......", "................", "................"],
}

GAMEPAD = ["..GGGGGGGG..", ".GWGGGGGGRG.", "GWWWGGGGBGRG", ".GWGGGGGGBG.", "GGGG....GGGG", "GGG......GGG"]
TROPHY = ["YYYYYYY", "YYYYYYY", ".YYYYY.", "..YYY..", "...Y...", "..YYY.."]
HOURGLASS = ["WWWWW", ".YYY.", "..Y..", ".W.W.", "WYYYW"]
STOPWATCH = ["..W..", ".WWW.", "W.W.W", "W.WWW", "W...W", ".WWW."]
CODEX_LOGO = [".CCCCC.", "CC...CC", "C.C....", "C..C...", "C.C..CC", "CC...CC", ".CCCCC."]
CLAUDE_LOGO = ["...O...", ".O.O.O.", "..OOO..", "OOOOOOO", "..OOO..", ".O.O.O.", "...O..."]


def draw_weather(canvas: Canvas, kind: str, x: int, y: int, large: bool = False) -> None:
    table = WEATHER_LARGE if large else WEATHER_SMALL
    canvas.bitmap(table.get(kind, table["unknown"]), x, y, PALETTE)


def draw(canvas: Canvas, rows: list[str], x: int, y: int, scale: int = 1) -> None:
    canvas.bitmap(rows, x, y, PALETTE, scale)

# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Bitmap fonts: ``tiny`` 3x5, ``small`` 5x7 (full printable ASCII), ``big`` 10x14 digits.

Glyphs are written as rows of '#' (ink) and '.' (blank); widths can vary per
glyph. Characters that are missing are folded with NFKD (accents stripped),
then upper-cased (tiny), then replaced by '?'.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Glyph:
    width: int
    rows: tuple[int, ...]


def _compile(table: dict[str, str]) -> dict[str, Glyph]:
    out: dict[str, Glyph] = {}
    for ch, spec in table.items():
        rows = spec.split()
        width = max(len(r) for r in rows)
        out[ch] = Glyph(width, tuple(int(r.ljust(width, ".").replace("#", "1").replace(".", "0"), 2) for r in rows))
    return out


class Font:
    def __init__(self, name: str, height: int, table: dict[str, str], spacing: int = 1,
                 upper_only: bool = False) -> None:
        self.name = name
        self.height = height
        self.spacing = spacing
        self.upper_only = upper_only
        self.glyphs = _compile(table)

    def glyph(self, ch: str) -> Glyph:
        g = self.glyphs.get(ch)
        if g is not None:
            return g
        if self.upper_only and ch.upper() in self.glyphs:
            return self.glyphs[ch.upper()]
        folded = unicodedata.normalize("NFKD", ch)
        base = "".join(c for c in folded if not unicodedata.combining(c))
        if base and base != ch:
            if len(base) == 1:
                return self.glyph(base)
        return self.glyphs.get("?") or next(iter(self.glyphs.values()))

    def fold(self, text: str) -> str:
        """Map text onto the glyph set: NFKD-fold what is missing ('é' -> 'e', '™' -> 'TM')."""
        out = []
        for ch in text:
            if self.has(ch):
                out.append(ch)
                continue
            folded = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
            out.append(folded if folded and all(self.has(c) for c in folded) else "?")
        return "".join(out)

    def has(self, ch: str) -> bool:
        return ch in self.glyphs or (self.upper_only and ch.upper() in self.glyphs)

    def measure(self, text: str) -> int:
        text = self.fold(text)
        if not text:
            return 0
        return sum(self.glyph(c).width for c in text) + self.spacing * (len(text) - 1)

    def elide(self, text: str, max_width: int) -> str:
        """Qt::ElideRight-like: drop trailing characters and append an ellipsis."""
        text = self.fold(text)
        if self.measure(text) <= max_width:
            return text
        ell = "…" if "…" in self.glyphs else ".."
        while text and self.measure(text.rstrip() + ell) > max_width:
            text = text[:-1]
        return (text.rstrip() + ell) if text else ""

    def wrap(self, text: str, max_width: int, max_lines: int = 2) -> list[str]:
        words = text.split()
        lines: list[str] = []
        cur = ""
        for i, word in enumerate(words):
            cand = (cur + " " + word).strip()
            if self.measure(cand) <= max_width:
                cur = cand
                continue
            if cur:
                lines.append(cur)
            cur = word
            if len(lines) == max_lines - 1:
                rest = " ".join([cur] + words[i + 1 :])
                lines.append(self.elide(rest, max_width))
                return lines
        if cur:
            lines.append(self.elide(cur, max_width))
        return lines[:max_lines]


_SMALL = {
    " ": "... ... ... ... ... ... ...",
    "0": ".###. #...# #..## #.#.# ##..# #...# .###.",
    "1": "..#.. .##.. ..#.. ..#.. ..#.. ..#.. .###.",
    "2": ".###. #...# ....# ...#. ..#.. .#... #####",
    "3": "##### ...#. ..#.. ...#. ....# #...# .###.",
    "4": "...#. ..##. .#.#. #..#. ##### ...#. ...#.",
    "5": "##### #.... ####. ....# ....# #...# .###.",
    "6": "..##. .#... #.... ####. #...# #...# .###.",
    "7": "##### ....# ...#. ..#.. .#... .#... .#...",
    "8": ".###. #...# #...# .###. #...# #...# .###.",
    "9": ".###. #...# #...# .#### ....# ...#. .##..",
    "A": ".###. #...# #...# ##### #...# #...# #...#",
    "B": "####. #...# #...# ####. #...# #...# ####.",
    "C": ".###. #...# #.... #.... #.... #...# .###.",
    "D": "###.. #..#. #...# #...# #...# #..#. ###..",
    "E": "##### #.... #.... ####. #.... #.... #####",
    "F": "##### #.... #.... ####. #.... #.... #....",
    "G": ".###. #...# #.... #.### #...# #...# .####",
    "H": "#...# #...# #...# ##### #...# #...# #...#",
    "I": "### .#. .#. .#. .#. .#. ###",
    "J": "..### ...#. ...#. ...#. ...#. #..#. .##..",
    "K": "#...# #..#. #.#.. ##... #.#.. #..#. #...#",
    "L": "#.... #.... #.... #.... #.... #.... #####",
    "M": "#...# ##.## #.#.# #.#.# #...# #...# #...#",
    "N": "#...# #...# ##..# #.#.# #..## #...# #...#",
    "O": ".###. #...# #...# #...# #...# #...# .###.",
    "P": "####. #...# #...# ####. #.... #.... #....",
    "Q": ".###. #...# #...# #...# #.#.# #..#. .##.#",
    "R": "####. #...# #...# ####. #.#.. #..#. #...#",
    "S": ".#### #.... #.... .###. ....# ....# ####.",
    "T": "##### ..#.. ..#.. ..#.. ..#.. ..#.. ..#..",
    "U": "#...# #...# #...# #...# #...# #...# .###.",
    "V": "#...# #...# #...# #...# #...# .#.#. ..#..",
    "W": "#...# #...# #...# #.#.# #.#.# #.#.# .#.#.",
    "X": "#...# #...# .#.#. ..#.. .#.#. #...# #...#",
    "Y": "#...# #...# .#.#. ..#.. ..#.. ..#.. ..#..",
    "Z": "##### ....# ...#. ..#.. .#... #.... #####",
    "a": "..... ..... .###. ....# .#### #...# .####",
    "b": "#.... #.... #.##. ##..# #...# #...# ####.",
    "c": "..... ..... .###. #.... #.... #...# .###.",
    "d": "....# ....# .##.# #..## #...# #...# .####",
    "e": "..... ..... .###. #...# ##### #.... .###.",
    "f": "..##. .#..# .#... ###.. .#... .#... .#...",
    "g": "..... .#### #...# #...# .#### ....# .###.",
    "h": "#.... #.... #.##. ##..# #...# #...# #...#",
    "i": ".#. ... ##. .#. .#. .#. ###",
    "j": "...#. ..... ..##. ...#. ...#. #..#. .##..",
    "k": "#... #... #..# #.#. ##.. #.#. #..#",
    "l": "##. .#. .#. .#. .#. .#. ###",
    "m": "..... ..... ##.#. #.#.# #.#.# #...# #...#",
    "n": "..... ..... #.##. ##..# #...# #...# #...#",
    "o": "..... ..... .###. #...# #...# #...# .###.",
    "p": "..... ..... ####. #...# ####. #.... #....",
    "q": "..... ..... .##.# #..## .#### ....# ....#",
    "r": "..... ..... #.##. ##..# #.... #.... #....",
    "s": "..... ..... .###. #.... .###. ....# ####.",
    "t": ".#.. .#.. ###. .#.. .#.. .#.# ..#.",
    "u": "..... ..... #...# #...# #...# #..## .##.#",
    "v": "..... ..... #...# #...# #...# .#.#. ..#..",
    "w": "..... ..... #...# #...# #.#.# #.#.# .#.#.",
    "x": "..... ..... #...# .#.#. ..#.. .#.#. #...#",
    "y": "..... ..... #...# #...# .#### ....# .###.",
    "z": "..... ..... ##### ...#. ..#.. .#... #####",
    "!": "# # # # # . #",
    '"': "#.# #.# ... ... ... ... ...",
    "#": ".#.#. .#.#. ##### .#.#. ##### .#.#. .#.#.",
    "$": "..#.. .#### #.#.. .###. ..#.# ####. ..#..",
    "%": "##..# ##..# ...#. ..#.. .#... #..## #..##",
    "&": ".##.. #..#. #.#.. .#... #.#.# #..#. .##.#",
    "'": "# # . . . . .",
    "(": ".# #. #. #. #. #. .#",
    ")": "#. .# .# .# .# .# #.",
    "*": "..... ..#.. #.#.# .###. #.#.# ..#.. .....",
    "+": "..... ..#.. ..#.. ##### ..#.. ..#.. .....",
    ",": ".. .. .. .. .. .# #.",
    "-": ".... .... .... #### .... .... ....",
    ".": ". . . . . . #",
    "/": "....# ....# ...#. ..#.. .#... #.... #....",
    ":": ". . # . # . .",
    ";": ".. .. .# .. .# .# #.",
    "<": "...#. ..#.. .#... #.... .#... ..#.. ...#.",
    "=": "..... ..... ##### ..... ##### ..... .....",
    ">": ".#... ..#.. ...#. ....# ...#. ..#.. .#...",
    "?": ".###. #...# ....# ...#. ..#.. ..... ..#..",
    "@": ".###. #...# #.### #.#.# #.### #.... .###.",
    "[": "## #. #. #. #. #. ##",
    "\\": "#.... #.... .#... ..#.. ...#. ....# ....#",
    "]": "## .# .# .# .# .# ##",
    "^": "..#.. .#.#. #...# ..... ..... ..... .....",
    "_": "..... ..... ..... ..... ..... ..... #####",
    "`": "#. .# .. .. .. .. ..",
    "{": "..# .#. .#. #.. .#. .#. ..#",
    "|": "# # # # # # #",
    "}": "#.. .#. .#. ..# .#. .#. #..",
    "~": "..... ..... .#... #.#.# ...#. ..... .....",
    "°": ".#. #.# .#. ... ... ... ...",
    "…": "..... ..... ..... ..... ..... ..... #.#.#",
}

_TINY = {
    " ": ".. .. .. .. ..",
    "0": "### #.# #.# #.# ###",
    "1": ".#. ##. .#. .#. ###",
    "2": "### ..# ### #.. ###",
    "3": "### ..# .## ..# ###",
    "4": "#.# #.# ### ..# ..#",
    "5": "### #.. ### ..# ###",
    "6": "### #.. ### #.# ###",
    "7": "### ..# ..# .#. .#.",
    "8": "### #.# ### #.# ###",
    "9": "### #.# ### ..# ###",
    "A": ".#. #.# ### #.# #.#",
    "B": "##. #.# ##. #.# ##.",
    "C": ".## #.. #.. #.. .##",
    "D": "##. #.# #.# #.# ##.",
    "E": "### #.. ##. #.. ###",
    "F": "### #.. ##. #.. #..",
    "G": ".## #.. #.# #.# .##",
    "H": "#.# #.# ### #.# #.#",
    "I": "### .#. .#. .#. ###",
    "J": "..# ..# ..# #.# .#.",
    "K": "#.# #.# ##. #.# #.#",
    "L": "#.. #.. #.. #.. ###",
    "M": "#...# ##.## #.#.# #...# #...#",
    "N": "#..# ##.# #.## #..# #..#",
    "O": ".#. #.# #.# #.# .#.",
    "P": "##. #.# ##. #.. #..",
    "Q": ".#. #.# #.# ##. .##",
    "R": "##. #.# ##. #.# #.#",
    "S": ".## #.. .#. ..# ##.",
    "T": "### .#. .#. .#. .#.",
    "U": "#.# #.# #.# #.# ###",
    "V": "#.# #.# #.# #.# .#.",
    "W": "#...# #...# #.#.# ##.## #...#",
    "X": "#.# #.# .#. #.# #.#",
    "Y": "#.# #.# .#. .#. .#.",
    "Z": "### ..# .#. #.. ###",
    ".": ". . . . #",
    ",": ". . . # #",
    ":": ". # . # .",
    "-": "... ... ### ... ...",
    "+": "... .#. ### .#. ...",
    "/": "..# ..# .#. #.. #..",
    "%": "#.# ..# .#. #.. #.#",
    "'": "# # . . .",
    "!": "# # # . #",
    "?": "##. ..# .#. ... .#.",
    "(": ".# #. #. #. .#",
    ")": "#. .# .# .# #.",
    "°": "## ## .. .. ..",
    "_": "... ... ... ... ###",
    "=": "... ### ... ### ...",
    "*": "... #.# .#. #.# ...",
    "<": "..# .#. #.. .#. ..#",
    ">": "#.. .#. ..# .#. #..",
    "#": "#.# ### #.# ### #.#",
    "…": "..... ..... ..... ..... #.#.#",
}


def _scaled_digits(src: dict[str, str], factor: int) -> dict[str, str]:
    out = {}
    for ch in "0123456789 -:":
        rows = src[ch].split()
        big = []
        for r in rows:
            wide = "".join(c * factor for c in r)
            big.extend([wide] * factor)
        out[ch] = " ".join(big)
    return out


SMALL = Font("small", 7, _SMALL)
TINY = Font("tiny", 5, _TINY, upper_only=True)
BIG = Font("big", 14, _scaled_digits(_SMALL, 2), spacing=2)

FONTS = {"tiny": TINY, "small": SMALL, "big": BIG}


def get_font(name: str | None) -> Font:
    return FONTS.get(name or "small", SMALL)

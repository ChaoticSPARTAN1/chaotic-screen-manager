# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Exception: the Claude Code / Codex logo pixel art in this file (CRAB_FRAMES, CODEX_LOGO_8)
# belongs to Anthropic / OpenAI and is not covered by the GPL or the additional terms (NOTICE.md).
"""Personalize (custom assets + built-ins + ambient border), agent screens, text, blank, cards."""

from __future__ import annotations

import colorsys

from ..core.hw import Content
from ..core.schema import obj, s_enum, s_num, s_str
from ..gfx import icons
from ..gfx.canvas import Canvas, parse_color, scale_color
from ..gfx.fonts import SMALL, TINY, get_font
from . import widgets as w
from .base import Screen

# ---------------------------------------------------------------- built-in assets
BUILTINS = ("rainbow_scroll", "timer", "smiley", "heart")

_SMILEY = [
    "....YYYYYY....", "..YYYYYYYYYY..", ".YYYYYYYYYYYY.", ".YYYDYYYYDYYY.", "YYYYDYYYYDYYYY",
    "YYYYYYYYYYYYYY", "YYYYYYYYYYYYYY", "YDYYYYYYYYYYDY", ".YDYYYYYYYYDY.", ".YYDDYYYYDDYY.",
    "..YYYDDDDYYY..", "....YYYYYY....",
]
_HEART = [
    ".RRR...RRR.", "RRRRR.RRRRR", "RRRRRRRRRRR", "RRRRRRRRRRR", ".RRRRRRRRR.", "..RRRRRRR..",
    "...RRRRR...", "....RRR....", ".....R.....",
]


def builtin_content(name: str) -> Content:
    if name == "rainbow_scroll":
        frames = []
        for f in range(16):
            c = Canvas()
            for x in range(64):
                r, g, b = colorsys.hsv_to_rgb(((x + f * 4) % 64) / 64.0, 1.0, 0.55)
                c.rect(x, 0, 1, 54, (int(r * 255), int(g * 255), int(b * 255)))
            frames.append(c)
        return Content(frames, [120] * 16, "rainbow_scroll")
    c = Canvas()
    if name == "smiley":
        c.bitmap(_SMILEY, 11, 3, icons.PALETTE, scale=3)
    elif name == "heart":
        c.bitmap(_HEART, 10, 4, icons.PALETTE, scale=4)
    elif name == "timer":
        icons.draw(c, icons.HOURGLASS, 22, 12, scale=4)
    return Content.still(c, name)


def draw_ambient_steady(c: Canvas, settings: dict) -> None:
    amb = settings.get("ambient") or {}
    color = scale_color(parse_color(amb.get("primary_color", "#60a5fa")), amb.get("intensity", 85) / 100.0)
    c.rect(0, 0, c.w, c.h, color, fill=False)


class CustomScreen(Screen):
    id = "custom"
    name = "Personalize"
    description = "A user image/animation or a built-in asset, with the optional ambient border (stock 'custom')"
    params_schema = obj({"asset": s_str("asset name (default: the selected one)")})
    badge_slot = (55, 1, 8, 5)
    parity = True
    stock_module = "custom"

    def _asset(self, ctx) -> str:
        return ctx.params.get("asset") or (ctx.app.config.get("custom.asset") if ctx.app else None) or "rainbow_scroll"

    def tick_key(self, ctx):
        name = self._asset(ctx)
        store = getattr(ctx.app, "assets", None)
        version = store.version(name) if store else 0
        amb = ctx.settings.get("ambient") or {}
        return (name, version, amb.get("enabled"), amb.get("effect"), amb.get("primary_color"), amb.get("intensity"))

    def render(self, ctx):
        name = self._asset(ctx)
        store = getattr(ctx.app, "assets", None)
        content = None
        if name in BUILTINS:
            content = builtin_content(name)
        elif store is not None:
            content = store.load_content(name)
        if content is None:
            content = builtin_content("rainbow_scroll")
        amb = ctx.settings.get("ambient") or {}
        if amb.get("enabled") and amb.get("effect", "steady") == "steady":
            frames = []
            for f in content.frames:
                f = f.copy()
                draw_ambient_steady(f, ctx.settings)
                frames.append(f)
            content = Content(frames, content.delays_ms, content.label)
        return content


# ---------------------------------------------------------------- agents
STATE_COLORS = {"working": (70, 140, 255), "needs_input": (255, 176, 32), "done": (60, 220, 120),
                "error": (240, 60, 60), "idle": (110, 110, 125)}
STATE_WORDS = {"working": "WORKING", "needs_input": "INPUT", "done": "DONE", "error": "ERROR", "idle": "IDLE"}


# ---- agent indicator --------------------------------------------------
# An 8x5 sprite in the screen's badge slot, in the agent's own brand look:
#   Claude = the crab from Claude Code's banner, in Claude orange
#   Codex  = the Codex cloud logo (white ">_" on a lavender -> blue gradient)
# State is shown by MOTION so the logos keep their colours:
#   working -> crab dances / Codex "_" cursor blinks   needs_input -> logo blinks full/dim
#   done    -> still                                     error       -> drawn in red
BADGE_W, BADGE_H = 8, 5
CLAUDE_ORANGE = (215, 119, 87)          # Claude Code's crab colour
# Reference: #AEA7F7 top -> #3D44F7 bottom; a little deeper on LEDs so ">_" pops
CODEX_TOP, CODEX_BOTTOM = (132, 122, 242), (44, 52, 232)
CODEX_GLYPH = (250, 250, 255)
ERROR_RED = (240, 60, 60)
BADGE_FRAME_MS = {"claude": 220, "codex": 450}
BLINK_MS = 450

CRAB_FRAMES = [
    [".######.", ".#.##.#.", "########", ".######.", ".#.##.#."],   # rest (Claude Code banner)
    ["#......#", "########", ".#.##.#.", ".######.", "#.#..#.#"],   # claws up
    [".######.", "##.##.##", ".######.", ".######.", ".#.##.#."],   # claws in
    ["#.......", "#######.", ".#.##.##", ".######.", "#.#..#.#"],   # left claw up
    [".......#", ".#######", "##.##.#.", ".######.", "#.#..#.#"],   # right claw up
]
CODEX_LOGO_8 = [".BBBBBB.",
                "BWBBBBBB",
                "BBWBBBBB",
                "BWBBWWWB",
                ".BBBBBB."]


def _mix(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def _dim(c, k=0.35):
    return tuple(int(v * k) for v in c)


def _crab_pixels(rows):
    return [(x, y, CLAUDE_ORANGE) for y, row in enumerate(rows) for x, ch in enumerate(row) if ch == "#"]


def _codex_pixels(cursor: bool = True):
    px = []
    for y, row in enumerate(CODEX_LOGO_8):
        cloud = _mix(CODEX_TOP, CODEX_BOTTOM, y / (BADGE_H - 1))
        for x, ch in enumerate(row):
            if ch == "B" or (ch == "W" and not cursor and y == 3 and x >= 4):
                px.append((x, y, cloud))
            elif ch == "W":
                px.append((x, y, CODEX_GLYPH))
    return px


def badge_sprite(state: str, source: str) -> tuple[list[list[tuple[int, int, tuple]]], int]:
    """(frames as pixel lists relative to the slot, frame duration ms) for this state."""
    codex = source == "codex"
    if codex:
        still = _codex_pixels(True)
        working = [_codex_pixels(True), _codex_pixels(False)]          # "_" cursor blinks
    else:
        still = _crab_pixels(CRAB_FRAMES[0])
        working = [_crab_pixels(CRAB_FRAMES[i]) for i in (1, 0, 2, 0, 3, 0, 4, 0)]   # dance
    if state == "working":
        return working, BADGE_FRAME_MS["codex" if codex else "claude"]
    if state == "needs_input":
        return [still, [(x, y, _dim(c)) for x, y, c in still]], BLINK_MS
    if state == "error":
        return [[(x, y, CODEX_GLYPH if (codex and c == CODEX_GLYPH) else ERROR_RED) for x, y, c in still]], 0
    return [still], 0                                # done / other: still logo


def draw_badge(c: Canvas, slot: tuple[int, int, int, int], state: str, source: str, phase: int = 0) -> None:
    x, y, bw, bh = slot
    if bw < BADGE_W or bh < BADGE_H:               # suppressed / legacy tiny slots: a status dot
        c.rect(x, y, bw, bh, STATE_COLORS.get(state, (200, 200, 200)))
        return
    frames, _ = badge_sprite(state, source)
    c.rect(x, y, BADGE_W, BADGE_H, (0, 0, 0))      # plate: legible on full-bleed images too
    for px, py, col in frames[phase % len(frames)]:
        c.pixel(x + px, y + py, col)


MAX_BADGE_FRAMES = 96


def composite_badge(content: Content, slot, state: str, source: str) -> Content:
    """Overlay the (possibly animated) indicator on every frame of ``content``.

    A still screen becomes a short loop of the sprite's frames.  An animated screen keeps its
    own timing; each of its frames is split at sprite-frame boundaries (bounded by
    MAX_BADGE_FRAMES, else the sprite phase just follows the frame start time)."""
    if content.label == "system" and not content.animated:
        # Keep telemetry on the panel's standalone still decoder. A corner
        # pixel communicates status without animating the whole dashboard.
        frame = content.frames[0].copy()
        draw_badge(frame, slot, state, source)
        x, y, width, height = slot
        frame.pixel(x + width - 1, y + height - 1, STATE_COLORS.get(state, CODEX_GLYPH))
        return Content.still(frame, content.label)
    sprite, ms = badge_sprite(state, source)
    n = len(sprite)
    if n == 1 or ms <= 0:
        out = []
        for f in content.frames:
            f = f.copy(); draw_badge(f, slot, state, source, 0); out.append(f)
        return Content(out, list(content.delays_ms), content.label, content.loop)
    if not content.animated:
        out = []
        for i in range(n):
            f = content.frames[0].copy(); draw_badge(f, slot, state, source, i); out.append(f)
        return Content(out, [ms] * n, content.label, True)
    pieces, t = [], 0
    for f, d in zip(content.frames, content.delays_ms):
        d = max(int(d), 20)
        end = t + d
        while t < end:
            cut = min(end, (t // ms + 1) * ms)
            pieces.append((f, (t // ms) % n, cut - t))
            t = cut
    if len(pieces) > MAX_BADGE_FRAMES:
        pieces, t = [], 0
        for f, d in zip(content.frames, content.delays_ms):
            pieces.append((f, (t // ms) % n, max(int(d), 20)))
            t += max(int(d), 20)
    out, delays = [], []
    for f, phase, d in pieces:
        g = f.copy(); draw_badge(g, slot, state, source, phase); out.append(g); delays.append(d)
    return Content(out, delays, content.label, content.loop)


class CodexQuotaScreen(Screen):
    id = "codex_quota"
    name = "AI Agent"
    description = "Codex conversations, 5-hour and 7-day quota remaining, token totals (stock 'ai_agent')"
    needs = ("codex_quota",)
    badge_slot = (55, 47, 8, 5)
    parity = True
    stock_module = "ai_agent"

    def tick_key(self, ctx):
        return repr(ctx.get("codex_quota").get("payload"))

    def render_still(self, ctx):
        p = ctx.get("codex_quota").get("payload") or {}
        c = Canvas()
        icons.draw(c, icons.CODEX_LOGO, 1, 1)
        c.text(TINY, 10, 2, "CODEX", w.DIM)
        conv = p.get("conversations")
        c.text(SMALL, 63, 1, "--" if conv is None else str(conv), w.FG, align="right")
        for i, (label, key) in enumerate((("5H", "primaryPercent"), ("7D", "secondaryPercent"))):
            y = 12 + i * 12
            v = p.get(key, -1)
            c.text(TINY, 1, y, label, w.DIM)
            c.text(TINY, 63, y, "--" if v is None or v < 0 else f"{v}%", w.FG, align="right")
            w.bar(c, 1, y + 6, 62, 3, None if v is None or v < 0 else v,
                  w.GOOD if (v or 0) > 30 else w.WARN if (v or 0) > 10 else w.BAD)
        c.text(TINY, 1, 38, "TOKENS", w.DIM)
        c.text(TINY, 1, 45, f"5H {p.get('tokensPrimary', '--')}", w.FG)
        c.text(TINY, 30, 45, f"7D {p.get('tokensSecondary', '--')}", w.FG)
        return c


class AgentStatusScreen(Screen):
    id = "agent_status"
    name = "Agents"
    description = "Live Claude Code and Codex state from hooks: state, session count, last tool"
    badge_slot = (58, 1, 1, 1)   # this screen *is* the agent display; badge is suppressed

    def _rows(self, ctx):
        store = getattr(ctx.app, "agents", None)
        data = store.by_source() if store else {}
        rows = []
        for src in ("claude", "codex"):
            sessions = data.get(src, [])
            prio = ["needs_input", "error", "working", "done", "idle"]
            state = min((s["state"] for s in sessions), key=prio.index, default="idle")
            latest = max(sessions, key=lambda s: s["updated"], default=None)
            rows.append((src, state, len(sessions), (latest or {}).get("tool") or (latest or {}).get("title") or ""))
        return rows

    def tick_key(self, ctx):
        return tuple(self._rows(ctx))

    def render_still(self, ctx):
        c = Canvas()
        for i, (src, state, n, detail) in enumerate(self._rows(ctx)):
            y = 1 + i * 27
            icons.draw(c, icons.CLAUDE_LOGO if src == "claude" else icons.CODEX_LOGO, 1, y)
            c.text(TINY, 10, y + 1, src.upper(), w.DIM)
            c.text(TINY, 63, y + 1, str(n), w.DIM, align="right")
            col = STATE_COLORS.get(state, w.FG)
            c.text(SMALL, 1, y + 9, STATE_WORDS.get(state, state.upper()), col)
            if detail:
                c.text(TINY, 1, y + 18, detail.upper(), w.DIM, max_width=62)
        return c


# ---------------------------------------------------------------- text / blank / cards
def _text_frames(text: str, font_name: str, fg, bg, align: str, scroll: str, speed: float) -> Content:
    # "big" is the 5x7 font at 2x, so it covers all printable ASCII
    font, scale = (SMALL, 2) if font_name == "big" else (get_font(font_name), 1)
    lh = (font.height + 2) * scale
    lines = text.split("\n")
    width = max(font.measure(l) for l in lines) * scale if lines else 0
    needs_scroll = scroll == "always" or (scroll == "auto" and (width > 62 or len(lines) * lh > 54))
    if not needs_scroll:
        c = Canvas(fill=bg)
        y0 = max(0, (54 - len(lines) * lh) // 2 + scale)
        for i, line in enumerate(lines[: max(1, 54 // lh)]):
            x = {"left": 1, "center": 32, "right": 63}[align]
            c.text(font, x, y0 + i * lh, line, fg, align=align, scale=scale)
        return Content.still(c, "text")
    line = " ".join(lines)
    total = font.measure(line) * scale + 64
    step = 2
    delay = max(40, int(1000 * step / max(1.0, speed)))
    frames = []
    for off in range(0, total, step):
        c = Canvas(fill=bg)
        c.text(font, 64 - off, (54 - font.height * scale) // 2, line, fg, scale=scale)
        frames.append(c)
        if len(frames) >= 200:
            break
    return Content(frames, [delay] * len(frames), "text")


class TextScreen(Screen):
    id = "text"
    name = "Text"
    description = "Static or scrolling text"
    params_schema = obj({
        "text": s_str(default="HELLO"), "color": s_str(default="#ffffff"), "background": s_str(default="#000000"),
        "font": s_enum(["tiny", "small", "big"], default="small"),
        "align": s_enum(["left", "center", "right"], default="center"),
        "scroll": s_enum(["auto", "always", "never"], default="auto"),
        "speed_px_s": s_num(minimum=2, maximum=60, default=20),
    })
    badge_slot = (58, 1, 1, 1)

    def tick_key(self, ctx):
        return repr(sorted(ctx.params.items()))

    def render(self, ctx):
        p = {**{k: v.get("default") for k, v in self.params_schema["properties"].items()}, **ctx.params}
        return _text_frames(str(p["text"]), p["font"], parse_color(p["color"]), parse_color(p["background"], (0, 0, 0)),
                            p["align"], p["scroll"], float(p["speed_px_s"]))


class BlankScreen(Screen):
    id = "blank"
    name = "Blank"
    description = "All pixels off (the panel stays powered)"
    badge_slot = (55, 1, 8, 5)

    def tick_key(self, ctx):
        return 0


NOTIFY_ICONS = {"info": ("i", (96, 165, 250)), "ok": ("+", (60, 220, 120)), "warn": ("!", (255, 176, 32)),
                "error": ("x", (240, 60, 60)), "claude": ("C", (255, 140, 20)), "codex": ("X", (90, 220, 255))}


def notify_card(text: str, title: str = "", color: str | None = None, icon: str = "info") -> Content:
    glyph, icon_color = NOTIFY_ICONS.get(icon, NOTIFY_ICONS["info"])
    accent = parse_color(color, icon_color) if color else icon_color
    c = Canvas()
    c.rect(0, 0, 64, 54, accent, fill=False)
    c.rect(2, 2, 9, 9, accent)
    c.text(SMALL, 4, 3, glyph.upper(), (0, 0, 0))
    c.text(TINY, 13, 4, (title or icon).upper(), accent, max_width=49)
    lines = SMALL.wrap(text, 60, 4)
    for i, line in enumerate(lines):
        c.text(SMALL, 2, 14 + i * 9, line, (235, 235, 235))
    return Content.still(c, "notify")



def splash_content() -> Content:
    """Chaotic splash: shown briefly each time the daemon connects,
    so it is obvious that Chaotic, not the stock JSAUX app, drives the panel.
    Text uses the fonts' own spacing (no manual tracking) and nothing overlaps."""
    c = Canvas()
    word = "CHAOTIC"
    c.text(SMALL, 32, 13, word, (240, 240, 240), align="center")
    wx = SMALL.measure(SMALL.fold(word))
    x0, x1, y = 32 - wx // 2, 32 + (wx + 1) // 2, 26
    accent = (245, 158, 11)
    # zig-zag "chaos" rule, 2 px peaks, under the wordmark (gap >= 4 px to both texts)
    for x in range(x0, x1):
        dy = (x - x0) % 4
        c.rect(x, y + (dy if dy <= 2 else 4 - dy), 1, 1, accent)
    c.text(TINY, 32, 35, "PIXEL", (140, 140, 150), align="center")
    return Content.still(c, "splash")

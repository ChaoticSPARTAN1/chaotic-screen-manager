# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Chaotic Screen Manager (the launcher): one window (and one Gaming Mode shortcut) for every faceplate screen.

One big tile per screen (built in: E-Ink and Pixel; more via drop-ins, see ``faceplates``), each
with a live preview of what that screen shows right now and a one-line status.  The tiles form a
grid (one row up to three screens).  D-pad / stick / arrow keys choose, A/Enter opens that faceplate's
own app, B/Escape quits, T switches the look (dark / light / system, see ``theme``).  While a faceplate app is open the launcher hides; when you close that
app you land back here.  Each faceplate app stays launchable on its own (by design).

Stdlib + tkinter only.  Controller input: Steam's desktop layout sends arrow keys/Enter/Escape;
when the E-Ink app is installed its upstream raw-gamepad reader is borrowed as well (the same one
the Chaotic E-Ink menu uses), gated on focus and de-duplicated against the keyboard path.
"""
from __future__ import annotations

import base64
import fcntl
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import VERSION, faceplates, placeholder, theme

CREDIT = "by ChaoticSPARTAN1"
from .faceplates import Tile

STEAM_ENV = ("SteamAppId", "SteamGameId", "SteamOverlayGameId")
SCRUB_ENV = ("LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP") + STEAM_ENV
STALE_MS = 250.0
POLL_STATUS_SEC = 3.0

# colours: theme.PALETTES (dark is the default; Gaming Mode is always dark)


def default_tiles() -> list[Tile]:
    return faceplates.builtins()


def state_file(home: Path) -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state")
    return base / "chaotic-launcher" / "state.json"


class HubModel:
    """Pure navigation logic (no tk): which tile is focused and what an action means.

    Tiles sit in a grid (``faceplates.grid``): left/right step through them in order, up/down move
    a whole row (in a single row they act like left/right, so the D-pad always does something)."""

    def __init__(self, tiles: list[Tile], focus: int = 0):
        self.tiles = tiles
        self.cols, self.rows = faceplates.grid(len(tiles))
        self.focus = max(0, min(focus, len(tiles) - 1))

    def _go(self, index: int) -> str | None:
        index = max(0, min(index, len(self.tiles) - 1))
        if index == self.focus:
            return None
        self.focus = index
        return "moved"

    def handle(self, action: str) -> str | None:
        """Returns "open:<id>", "quit", "moved" or None."""
        step = {"left": -1, "right": 1}
        if self.rows == 1:
            step.update({"up": -1, "down": 1})
        if action in step:
            return self._go(self.focus + step[action])
        if action in ("up", "down"):
            row = self.focus // self.cols + (1 if action == "down" else -1)
            if not 0 <= row < self.rows:
                return None
            return self._go(row * self.cols + self.focus % self.cols)
        if action == "activate":
            return f"open:{self.tiles[self.focus].id}"
        if action == "back":
            return "quit"
        return None

    @property
    def current(self) -> Tile:
        return self.tiles[self.focus]


def child_env(environ: dict | None = None) -> dict:
    """Environment for a faceplate app: no Steam overlay preload and no Steam app ids, so neither
    panel's game detection mistakes the launcher (or the app it opened) for a game."""
    env = dict(os.environ if environ is None else environ)
    for key in SCRUB_ENV:
        env.pop(key, None)
    return env


def launched_from_steam(environ: dict | None = None) -> bool:
    env = os.environ if environ is None else environ
    return any(env.get(k) not in (None, "", "0") for k in STEAM_ENV)


def theme_override(argv: list[str], environ: dict | None = None) -> str | None:
    """A one-off look for this run: ``--theme=X`` / ``--theme X``, else $CHAOTIC_THEME."""
    env = os.environ if environ is None else environ
    for i, arg in enumerate(argv):
        if arg.startswith("--theme="):
            return theme.normalise(arg.split("=", 1)[1])
        if arg == "--theme" and i + 1 < len(argv):
            return theme.normalise(argv[i + 1])
    return theme.normalise(env.get("CHAOTIC_THEME", ""))


def want_fullscreen(argv: list[str], environ: dict | None = None) -> bool:
    env = os.environ if environ is None else environ
    if "--windowed" in argv:
        return False
    if "--fullscreen" in argv:
        return True
    return (launched_from_steam(env) or env.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope"
            or bool(env.get("GAMESCOPE_WAYLAND_DISPLAY")))


def load_focus(home: Path, tiles: list[Tile] | None = None) -> int:
    try:
        ids = [t.id for t in (tiles if tiles is not None else default_tiles())]
        return ids.index(json.loads(state_file(home).read_text()).get("focus"))
    except (OSError, ValueError, AttributeError):
        return 0


def save_focus(home: Path, tile_id: str) -> None:
    path = state_file(home)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"focus": tile_id}))
        os.replace(tmp, path)
    except OSError:
        pass


def load_raw_input(home: Path):
    """The E-Ink app's upstream controller module (stdlib-only), or None."""
    root = home / ".local/share/chaotic-eink/app/upstream"
    if not (root / "desktop_controller.py").exists():
        return None
    if str(root) not in sys.path:
        sys.path.append(str(root))
    try:
        import desktop_controller  # type: ignore
    except Exception:  # noqa: BLE001 -- keyboard keeps working
        return None
    return desktop_controller


class HubView:
    def __init__(self, model: HubModel, home: Path, *, fullscreen: bool, theme_choice: str | None = None,
                 gaming: bool = False):
        import tkinter as tk
        import tkinter.font as tkfont
        self.tk = tk
        self.model = model
        self.home = home
        self.root = tk.Tk(className="chaotic-launcher")
        self.root.title("Chaotic Screen Manager")
        self.gaming = gaming
        self.theme_choice = theme.normalise(theme_choice) or theme.load_choice(home)
        self.look = theme.resolve(self.theme_choice, gaming=gaming, system=lambda: theme.system_scheme(home))
        self.pal = theme.palette(self.look)
        self.root.configure(bg=self.pal["bg"])
        if fullscreen:
            self.root.attributes("-fullscreen", True)
        else:
            self.root.geometry("1280x800")
        self._set_icon()
        self.canvas = tk.Canvas(self.root, bg=self.pal["bg"], highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.fonts = {name: tkfont.Font(family="DejaVu Sans", size=1, weight=w) for name, w in
                      (("word", "bold"), ("title", "bold"), ("body", "normal"), ("hint", "normal"), ("key", "bold"))}
        self.tkfont = tkfont
        self.text_scale = self._measure_text_scale()
        self.images: dict[str, object] = {}
        self.tile_boxes: list[tuple[int, int, int, int]] = []
        self.message = ""
        self.message_until = 0.0
        self.child: subprocess.Popen | None = None
        self.child_started = 0.0
        self.child_tile: Tile | None = None
        self.raw_queue: "queue.Queue" = queue.Queue()
        self.readers: list = []
        self.gate = None
        self.controller = load_raw_input(home)
        self._status_busy = False
        self._last_status = 0.0
        for key, action in (("<Left>", "left"), ("<Right>", "right"), ("<Up>", "up"), ("<Down>", "down"),
                            ("<Return>", "activate"), ("<KP_Enter>", "activate"), ("<space>", "activate"),
                            ("<Escape>", "back"), ("<BackSpace>", "back"), ("q", "back")):
            self.root.bind(key, lambda _e, a=action: self.action(a, from_key=True))
        for key in ("t", "T"):
            self.root.bind(key, lambda _e: self.cycle_theme())
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<Configure>", lambda _e: self.draw())
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(50, self._focus_window)
        self.root.after(30, self._poll)
        self._start_raw()
        self.refresh_status()

    # -- window / input --------------------------------------------------------------------
    def _set_icon(self) -> None:
        icon = self.home / ".local/share/icons/hicolor/256x256/apps/chaotic.png"
        try:
            self._icon = self.tk.PhotoImage(file=str(icon))
            self.root.iconphoto(True, self._icon)
        except Exception:  # noqa: BLE001
            pass

    def _focus_window(self) -> None:
        try:
            self.root.lift()
            self.root.focus_force()
        except Exception:  # noqa: BLE001
            pass

    def _focused(self) -> bool:
        try:
            return self.root.focus_displayof() is not None
        except Exception:  # noqa: BLE001
            return False

    def _start_raw(self) -> None:
        if self.controller is None or self.readers:
            return
        try:
            self.gate = self.controller.InputGate()
            for cls in (self.controller.RawGamepadInput, self.controller.RawPuckInput):
                reader = cls(self.raw_queue)
                reader.start()
                self.readers.append(reader)
        except Exception:  # noqa: BLE001
            self._stop_raw()

    def _stop_raw(self) -> None:
        for reader in self.readers:
            try:
                reader.close()
            except Exception:  # noqa: BLE001
                pass
        self.readers = []
        self.gate = None
        while True:
            try:
                self.raw_queue.get_nowait()
            except queue.Empty:
                break

    def _accept(self, action: str, stamp_ms: float) -> bool:
        if self.gate is None:
            return True
        try:
            return bool(self.gate.accept(action, stamp_ms))
        except Exception:  # noqa: BLE001
            return True

    def action(self, action: str, *, from_key: bool = False) -> None:
        if self.child is not None:
            return
        if from_key and not self._accept(action, time.monotonic() * 1000.0):
            return
        result = self.model.handle(action)
        if result == "quit":
            self.close()
        elif result and result.startswith("open:"):
            self.open_tile(self.model.current)
        elif result == "moved":
            save_focus(self.home, self.model.current.id)
            self.draw()

    def _click(self, event) -> None:
        for i, (x0, y0, x1, y1) in enumerate(self.tile_boxes):
            if x0 <= event.x <= x1 and y0 <= event.y <= y1:
                if i == self.model.focus:
                    self.action("activate")
                else:
                    self.model.focus = i
                    save_focus(self.home, self.model.current.id)
                    self.draw()
                return

    def _poll(self) -> None:
        now_ms = time.monotonic() * 1000.0
        viewable = self.child is None and bool(self.root.winfo_viewable())
        focused = self._focused()
        while True:
            try:
                action, captured = self.raw_queue.get_nowait()
            except queue.Empty:
                break
            if viewable and focused and now_ms - captured <= STALE_MS and self._accept(action, captured):
                self.action(action)
        if self.child is not None and self.child.poll() is not None:
            self._child_done()
        if self.child is None and time.monotonic() - self._last_status >= POLL_STATUS_SEC:
            self.refresh_status()
        if self.message and time.monotonic() > self.message_until:
            self.message = ""
            self.draw()
        self.root.after(30, self._poll)

    # -- children ----------------------------------------------------------------------------
    def open_tile(self, tile: Tile) -> None:
        if not tile.installed(self.home):
            self.flash(f"{tile.title.title()} app is not installed ({tile.wrapper})")
            return
        try:
            self.child = subprocess.Popen([str(tile.wrapper_path(self.home)), *tile.args], env=child_env(),
                                          stdin=subprocess.DEVNULL, start_new_session=False)
        except OSError as error:
            self.flash(f"Could not open {tile.title.title()}: {error}")
            return
        self.child_tile = tile
        self.child_started = time.monotonic()
        self._stop_raw()                     # the faceplate app reads the controller itself
        self.root.withdraw()

    def _child_done(self) -> None:
        code = self.child.returncode if self.child else 0
        quick = time.monotonic() - self.child_started < 2.0
        tile = self.child_tile
        self.child = None
        self.child_tile = None
        self.root.deiconify()
        if self.model and self.root.attributes("-fullscreen"):
            self.root.attributes("-fullscreen", True)
        self.root.after(50, self._focus_window)
        self._start_raw()
        if code and quick and tile is not None:
            self.flash(f"{tile.title.title()} app exited with code {code}")
        self.refresh_status()

    def flash(self, text: str, seconds: float = 5.0) -> None:
        self.message = text
        self.message_until = time.monotonic() + seconds
        self.draw()

    # -- look ------------------------------------------------------------------------------------
    def set_theme(self, choice: str, *, save: bool = True) -> None:
        """Switch to ``choice`` (dark / light / system), redraw and (by default) remember it.

        In Gaming Mode the window is always dark, so a change there is not saved: it would alter
        the look of every Chaotic window on the desktop without the user seeing it."""
        choice = theme.normalise(choice) or theme.DEFAULT
        self.theme_choice = choice
        if save and not self.gaming:
            theme.save_choice(choice, self.home)
        self.look = theme.resolve(choice, gaming=self.gaming, system=lambda: theme.system_scheme(self.home))
        self.pal = theme.palette(self.look)
        self.root.configure(bg=self.pal["bg"])
        self.canvas.configure(bg=self.pal["bg"])
        label = {"dark": "Dark", "light": "Light", "system": f"System ({self.look})"}[choice]
        self.flash(f"Look: {label}" + ("  ·  Gaming Mode always uses dark (not saved)" if self.gaming else ""), 3.0)

    def cycle_theme(self) -> None:
        if self.child is None:
            self.set_theme(theme.next_choice(self.theme_choice))

    # -- status ------------------------------------------------------------------------------
    def refresh_status(self) -> None:
        self._last_status = time.monotonic()
        if self._status_busy:
            return
        self._status_busy = True

        def work():
            results = {}
            try:
                for tile in self.model.tiles:
                    if tile.installed(self.home):
                        try:
                            results[tile.id] = tile.fetch()
                        except Exception:  # noqa: BLE001 -- one bad screen must not blank the others
                            results[tile.id] = ("Status unavailable", "warn", None)
            finally:
                try:
                    self.root.after(0, lambda: self._apply_status(results))
                except Exception:  # noqa: BLE001 -- window already gone
                    pass
        threading.Thread(target=work, daemon=True).start()

    def _apply_status(self, results: dict) -> None:
        self._status_busy = False
        changed = False
        for tile in self.model.tiles:
            if not tile.installed(self.home):
                new = ("Not installed", "off", None)
            else:
                new = results.get(tile.id, ("…", "off", None))
            if (tile.status_line, tile.level, tile.preview_png) != new:
                tile.status_line, tile.level, tile.preview_png = new
                changed = True
        if changed:
            self.draw()

    # -- drawing -----------------------------------------------------------------------------
    def _photo(self, key: str, png: bytes | None, max_w: int, max_h: int):
        """A PhotoImage scaled by whole factors to fit max_w x max_h (crisp pixels)."""
        if not png:
            return None
        try:
            img = self.tk.PhotoImage(data=base64.b64encode(png).decode())
        except Exception:  # noqa: BLE001
            return None
        w, h = img.width(), img.height()
        if w <= 0 or h <= 0:
            return None
        up, down = best_scale(w, h, max_w, max_h)
        if up > 1:
            img = img.zoom(up)
        if down > 1:
            img = img.subsample(down)
        self.images[key] = img
        return img

    def _placeholder_image(self, tile: Tile, style: str, w: int, h: int):
        """The flower for an empty tile (see placeholder.py), cached per style and size."""
        key = f"placeholder-{tile.id}-{style}-{w}x{h}"
        if key in self.images:
            return self.images[key]
        img = None
        try:
            if style == "pixel":
                rows = placeholder.pixel_rows(tile.screen_bg)
                img = self.tk.PhotoImage(width=placeholder.PIXEL_W, height=placeholder.PIXEL_H)
                img.put(" ".join("{" + " ".join(row) + "}" for row in rows))
                up, down = best_scale(placeholder.PIXEL_W, placeholder.PIXEL_H, w, h)
                if up > 1:
                    img = img.zoom(up)
                if down > 1:
                    img = img.subsample(down)
            else:
                svg = placeholder.flower_svg(style, w, h, tile.screen_bg).encode()
                png = subprocess.run(["rsvg-convert", "-w", str(w), "-h", str(h)], input=svg,
                                     capture_output=True, timeout=10, check=True).stdout
                img = self.tk.PhotoImage(data=base64.b64encode(png).decode())
        except Exception:  # noqa: BLE001 -- no rsvg-convert, odd Tk: fall back to plain text
            img = None
        self.images[key] = img
        return img

    def _draw_placeholder(self, tile: Tile, px0: int, py0: int, px1: int, py1: int, t: float, body_f) -> None:
        """A flower and a friendly line where a screen has no preview yet (new installs)."""
        c = self.canvas
        style = placeholder.style_for(tile.id, tile.kind)
        caption = placeholder.caption_for(tile.id)
        ink = theme.ink_on(placeholder.PAPER if style == "eink" else tile.screen_bg)   # on the panel's own colour
        line = body_f.metrics("linespace")
        pad = int(14 * t)
        w, h = max(8, px1 - px0 - 2 * pad), max(8, py1 - py0 - 2 * pad - line - pad)
        img = self._placeholder_image(tile, style, w, h)
        cx = (px0 + px1) // 2
        if img is None:
            c.create_text(cx, (py0 + py1) // 2, text=caption, font=body_f, fill=ink, width=px1 - px0 - 2 * pad)
            return
        c.create_image(cx, py0 + pad + h // 2, image=img)
        c.create_text(cx, py1 - pad, text=_fit(caption, body_f, px1 - px0 - 2 * pad), font=body_f,
                      fill=ink, anchor="s")

    def _wordmark(self, cx: int, top: int, size: int) -> int:
        c, f = self.canvas, self.fonts["word"]
        f.configure(size=self._px(size))
        spacing = int(size * 0.14)
        word = "CHAOTIC"
        widths = [f.measure(ch) for ch in word]
        total = sum(widths) + spacing * (len(word) - 1)
        x = cx - total / 2
        for ch, w in zip(word, widths):
            c.create_text(x, top, text=ch, font=f, fill=self.pal["text"], anchor="nw")
            x += w + spacing
        y = top + int(size * 1.25)
        step, amp = max(6, int(size * 0.2)), max(2, int(size * 0.09))
        pts, i, x = [], 0, cx - total / 2
        while x <= cx + total / 2:
            k = 1.0 if (i // 3) % 2 else 0.45
            pts.append((x, y + (amp if i % 2 else -amp) * k))
            i += 1
            x += step
        n = max(1, len(pts) - 1)
        for j in range(n):                      # gradient by segments
            t = j / n
            chaos = self.pal["chaos"]
            colour = _mix(chaos[0], chaos[1], t * 2) if t < 0.5 else _mix(chaos[1], chaos[2], (t - 0.5) * 2)
            (x0, y0), (x1, y1) = pts[j], pts[min(j + 1, len(pts) - 1)]
            c.create_line(x0, y0, x1, y1, fill=colour, width=max(2, int(size * 0.06)), capstyle="round")
        return y + amp + 4

    def _spaced(self, cx: int, top: int, text: str, font, spacing: int, fill: str) -> int:
        """Letter-spaced text centred on cx (tk has no letter-spacing); returns its bottom."""
        widths = [font.measure(ch) for ch in text]
        x = cx - (sum(widths) + spacing * (len(text) - 1)) / 2
        for ch, w in zip(text, widths):
            self.canvas.create_text(x, top, text=ch, font=font, fill=fill, anchor="nw")
            x += w + spacing
        return top + font.metrics("linespace")

    def _px(self, size: int) -> int:
        """Tk font size (negative = pixels) for a layout size in screen pixels."""
        return -max(1, round(size / self.text_scale))

    def _measure_text_scale(self) -> float:
        """How much bigger than asked the system draws text.

        The layout already scales with the window, but with desktop display scaling (KDE at 2x on a
        4K TV: Xft.dpi 192) fontconfig also doubles every pixel size, so text came out twice as big
        as the layout allows and titles/status lines were cut short.  DejaVu Sans at 100 px has a
        116 px line at 96 dpi; the ratio is the extra scale (1.0 when there is none).
        """
        probe = self.tkfont.Font(family="DejaVu Sans", size=-100)
        if probe.actual("family") != "DejaVu Sans":
            return 1.0
        ratio = probe.metrics("linespace") / 116.4
        return min(4.0, max(1.0, round(ratio * 4) / 4))

    def draw(self) -> None:
        c, pal = self.canvas, self.pal
        c.delete("all")
        W, H = max(c.winfo_width(), 640), max(c.winfo_height(), 400)
        unit = min(W / 1280, H / 800)
        pad = int(48 * unit)
        bottom_of_rule = self._wordmark(W // 2, int(26 * unit), int(60 * unit))
        sub_f = self.fonts["key"]
        sub_f.configure(size=self._px(int(17 * unit)))
        bottom_of_word = self._spaced(W // 2, bottom_of_rule + int(12 * unit), "SCREEN MANAGER", sub_f,
                                      int(6 * unit), pal["muted"])
        footer_h = int(70 * unit)
        top = bottom_of_word + int(28 * unit)
        gap = int(40 * unit)
        cols, rows = self.model.cols, self.model.rows
        tile_w = (W - 2 * pad - (cols - 1) * gap) // cols
        tile_h = (H - top - footer_h - int(20 * unit) - (rows - 1) * gap) // rows
        # inside a tile everything scales with the tile (the 2-up tile at 1280x800 is the 1.0 size);
        # fonts never drop below 75 % of the window scale so 3+ screens stay readable
        t = min(unit, tile_w / 576, tile_h / 555)
        tf = max(t, 0.75 * unit)
        self.tile_boxes = []
        title_f, body_f = self.fonts["title"], self.fonts["body"]
        body_f.configure(size=self._px(int(22 * tf)))
        # one title size for every tile (they share the font): the largest, down to 65 %, at which
        # every title fits whole ("PHOTO ALBUMS" in a 3-up row); only below that is a title cut short
        title_room = tile_w - 2 * int(28 * t) - 3 * max(4, int(9 * tf))
        size = int(34 * tf)
        title_f.configure(size=self._px(size))
        while size > int(34 * tf * 0.65) and any(title_f.measure(tl.title) > title_room for tl in self.model.tiles):
            size -= 1
            title_f.configure(size=self._px(size))
        n = len(self.model.tiles)
        for i, tile in enumerate(self.model.tiles):
            row, col = divmod(i, cols)
            in_row = min(cols, n - row * cols)            # a partial last row is centred
            row_left = (W - in_row * tile_w - (in_row - 1) * gap) // 2
            x0 = row_left + col * (tile_w + gap)
            y0 = top + row * (tile_h + gap)
            x1, y1 = x0 + tile_w, y0 + tile_h
            self.tile_boxes.append((x0, y0, x1, y1))
            focused = i == self.model.focus
            _round_rect(c, x0, y0, x1, y1, int(22 * t), fill=pal["tile"], outline=pal["focus"] if focused else pal["tile_edge"],
                        width=max(2, int((6 if focused else 2) * unit)))
            inner = int(28 * t)
            open_text = "Open  Ⓐ"
            dot_r = max(4, int(9 * tf))
            c.create_text(x0 + inner, y0 + inner, text=_fit(tile.title, title_f, tile_w - 2 * inner - 3 * dot_r),
                          font=title_f, fill=pal["text"], anchor="nw")
            dot_y = y0 + inner + title_f.metrics("linespace") // 2
            c.create_oval(x1 - inner - 2 * dot_r, dot_y - dot_r, x1 - inner, dot_y + dot_r,
                          fill=pal["level"].get(tile.level, pal["level"]["off"]), outline="")
            # preview frame between the title row and the status row: the inside is the panel's own
            # colour (tile.screen_bg) and the preview is drawn as-is, never recoloured; only the
            # neutral frame follows the look
            line = body_f.metrics("linespace")
            px0, py0 = x0 + inner, y0 + inner + title_f.metrics("linespace") + int(20 * t)
            # the status may take two lines (3-up tiles are narrow); the preview gives up the room
            reserve = body_f.measure(open_text) + int(32 * t)
            status_room = tile_w - 2 * inner - reserve
            status_lines = 2 if body_f.measure(tile.status_line) > status_room else 1
            px1, py1 = x1 - inner, y1 - inner - status_lines * line - int(22 * t)
            _round_rect(c, px0, py0, px1, py1, int(12 * t), fill=tile.screen_bg, outline=pal["frame"],
                        width=max(2, int(4 * t)))
            img = self._photo(tile.id, tile.preview_png, px1 - px0 - int(24 * t), py1 - py0 - int(24 * t))
            if img is not None:
                c.create_image((px0 + px1) // 2, (py0 + py1) // 2, image=img)
            else:
                self._draw_placeholder(tile, px0, py0, px1, py1, t, body_f)
            # status (left) and the Open hint (right) share one baseline; the status is cut short
            # before it can reach the hint's reserved width, so the two never touch
            base_y = y1 - inner
            status = tile.status_line if status_lines == 1 else _fit(tile.status_line, body_f, int(1.8 * status_room))
            c.create_text(x0 + inner, base_y, text=status, width=status_room,
                          font=body_f, fill=pal["muted"], anchor="sw")
            if focused:
                c.create_text(x1 - inner, base_y, text=open_text, font=body_f, fill=pal["focus"], anchor="se")
        hint_f = self.fonts["hint"]
        hint_f.configure(size=self._px(int(20 * unit)))
        arrows = "◀ ▶" if self.model.rows == 1 else "◀ ▶ ▲ ▼"
        text = self.message or f"{arrows}  choose      Ⓐ  open      Ⓑ  quit"
        c.create_text(W // 2, H - footer_h // 2, text=text, font=hint_f,
                      fill=pal["focus"] if self.message else pal["muted"])
        c.create_text(W - pad, H - footer_h // 2, text=f"v{VERSION}", font=hint_f, fill=pal["faint"], anchor="e")
        # author credit: required in every copy (GPL-3.0 section 7(b) term, see NOTICE.md)
        c.create_text(pad, H - footer_h // 2, text=CREDIT, font=hint_f, fill=pal["faint"], anchor="w")

    def close(self) -> None:
        self._stop_raw()
        try:
            self.root.destroy()
        except Exception:  # noqa: BLE001
            pass

    def run(self) -> None:
        self.root.mainloop()


def best_scale(w: int, h: int, max_w: int, max_h: int, limit: int = 8) -> tuple[int, int]:
    """Largest zoom/subsample fraction up/down (each <= limit) that fits w x h into max_w x max_h.
    Tk only scales by whole factors, so a fraction is zoom(up) then subsample(down)."""
    if w <= 0 or h <= 0 or max_w <= 0 or max_h <= 0:
        return 1, 1
    target = min(max_w / w, max_h / h)
    best = (1, limit)
    for down in range(1, limit + 1):
        up = min(limit, int(target * down + 1e-9))
        if up >= 1 and up / down > best[0] / best[1]:
            best = (up, down)
    from math import gcd
    g = gcd(*best)
    return best[0] // g, best[1] // g


def _mix(a: str, b: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb))


def _fit(text: str, font, width: int) -> str:
    if font.measure(text) <= width:
        return text
    while text and font.measure(text + "…") > width:
        text = text[:-1]
    return text + "…"


def _round_rect(c, x0, y0, x1, y1, r, **kw):
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
           x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    return c.create_polygon(pts, smooth=True, **kw)


def set_theme_cli(argv: list[str], home: Path) -> int:
    """``--set-theme dark|light|system``: remember the look (shared by every Chaotic app) and exit."""
    value = ""
    for i, arg in enumerate(argv):
        if arg.startswith("--set-theme="):
            value = arg.split("=", 1)[1]
        elif arg == "--set-theme" and i + 1 < len(argv):
            value = argv[i + 1]
    choice = theme.normalise(value)
    if choice is None:
        print(f"chaotic-launcher: --set-theme takes one of {', '.join(theme.CHOICES)}", file=sys.stderr)
        return 2
    if not theme.save_choice(choice, home):
        print(f"chaotic-launcher: could not write {theme.config_file(home)}", file=sys.stderr)
        return 1
    print(f"theme: {choice} ({theme.config_file(home)})")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--version" in argv:
        print(VERSION)
        return 0
    home = Path(os.environ.get("HOME") or Path.home())
    if "--set-theme" in argv or any(a.startswith("--set-theme=") for a in argv):
        return set_theme_cli(argv, home)
    override = theme_override(argv)
    gaming = theme.gaming_mode()             # gamescope only: Steam's ids also appear on the desktop
    fullscreen = want_fullscreen(argv)
    for key in SCRUB_ENV:                     # children must not inherit Steam's ids or preload
        os.environ.pop(key, None)
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    try:
        lock = open(runtime / "chaotic-launcher.lock", "w")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Chaotic launcher is already open", file=sys.stderr)
        return 0
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("chaotic-launcher: tkinter is not available on this system", file=sys.stderr)
        return 1
    tiles = faceplates.load(home)
    view = HubView(HubModel(tiles, load_focus(home, tiles)), home, fullscreen=fullscreen, theme_choice=override,
                   gaming=gaming)
    view.run()
    return 0

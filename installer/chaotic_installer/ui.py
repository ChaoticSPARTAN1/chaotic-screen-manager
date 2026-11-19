# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Chaotic Installer: a guided setup wizard (tkinter, stdlib only).

Welcome -> System check -> Screens -> JSAUX files -> Options -> Review -> Install -> Done.
The actual work is done by ../setup.sh (one source of truth for GUI and command line); this window
only collects choices, shows what will happen, and follows setup.sh's progress.

    python3 -m chaotic_installer            # real run
    python3 -m chaotic_installer --demo     # fake machine + simulated install: changes nothing
    python3 -m chaotic_installer --demo --page review   # open one page (screenshots)
    python3 -m chaotic_installer --demo --theme light   # dark (default) / light / system, this run only
"""
from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import checks, plan, theme

REPO = Path(__file__).resolve().parents[2]
VERSION = "0.2.0"
# JSAUX's official page for the Steam Machine faceplate apps; it offers the E-Ink SteamOS package
JSAUX_DOWNLOAD_PAGE = "https://jsaux.com/pages/steam-machine-faceplate-app-installation-guide"

# The active palette (theme.DARK or theme.LIGHT) as module names: BG, TILE, TEXT, FOCUS, ...
# Set by use_palette() before any widget is drawn; widgets read them at draw time.
LEVEL_COLOR: dict = {}


def use_palette(name: str) -> str:
    name = name if name in theme.PALETTES else "dark"
    globals().update(theme.PALETTES[name])
    LEVEL_COLOR.clear()
    LEVEL_COLOR.update({checks.OK: GOOD, checks.WARN: WARN_C, checks.FAIL: BAD})
    return name


use_palette("dark")
ANSI = re.compile(r"\x1b\[[0-9;]*m")

PAGES = [("welcome", "Welcome"), ("check", "System check"), ("screens", "Your screens"),
         ("files", "JSAUX files"), ("options", "Options"), ("review", "Review"),
         ("install", "Install"), ("done", "Done")]


def mix(a: str, b: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb))


# ---- demo data ------------------------------------------------------------------------------------

def demo_machine() -> checks.Machine:
    C = checks.Check
    m = checks.Machine(checks=[
        C("os", "Operating system", checks.OK, "SteamOS 3.9.5"),
        C("user", "Normal user account", checks.OK, "No admin password needed", True),
        C("systemd", "Background services", checks.OK, "systemd user services available", True),
        C("python", "Python", checks.OK, "3.14.6 with tkinter"),
        C("art", "Artwork renderer", checks.OK, "rsvg-convert found"),
        C("bluetooth", "Bluetooth (for E-Ink)", checks.OK, "Bluetooth is on"),
        C("desktop", "Desktop Mode", checks.OK, "Running in Desktop Mode"),
    ])
    m.steam_running, m.pixel_plugged, m.eink_stock, m.pixel_stock = True, True, True, True
    m.installed = {"eink": False, "pixel": False, "launcher": False}
    return m


DEMO_LOG = """== Checking this machine
OS: SteamOS 3.9.5  (tested: see COMPATIBILITY.md)
== E-Ink faceplate (Bluetooth)
zip: JSAUX-E-INK-V1.3-Installer.zip  sha256 c28c02b6e1c34eb2…  (tested: JSAUX E-Ink 1.3, 2026-11-15)
imported 29 files into chaotic-eink/upstream
+ chaotic-eink/install.sh
installed into ~/.local/share/chaotic-eink
+ chaotic-eink handoff chaotic
== Pixel faceplate (USB-C LED matrix)
+ chaotic-pixel/install.sh --enable
private runtime: CPython 3.12 (sha256 verified)
+ chaotic-pixel takeover --confirm
== Chaotic Screen Manager (the launcher app)
+ chaotic-launcher/install.sh
installed: ~/.local/bin/chaotic-launcher (0.2.0)
== Gaming Mode shortcut with library art
+ chaotic-launcher steam-shortcut install
steam -shutdown … writing shortcuts.vdf … rendering artwork … starting Steam
== Done"""


# ---- widgets ---------------------------------------------------------------------------------------

class UI:
    """Small styled widgets on plain tk (labels/frames/canvases: tk's native buttons look dated)."""

    def __init__(self, tk, fonts):
        self.tk = tk
        self.f = fonts

    def button(self, parent, text, command, kind="primary", width=None):
        tk = self.tk
        palette = {"primary": (ACCENT, ON_ACCENT, mix(ACCENT, HOVER, 0.15)),
                   "secondary": (TILE_HI, TEXT, mix(TILE_HI, HOVER, 0.08)),
                   "ghost": (BG, MUTED, GHOST_HI)}
        colors = palette[kind]
        edge = PRIMARY_EDGE      # light look: a 1 px dark edge keeps the orange button 3:1 against the page
        b = tk.Label(parent, text=text, font=self.f["button"], bg=colors[0], fg=colors[1], padx=26 - edge,
                     pady=12 - edge, bd=edge, cursor="hand2", takefocus=1, highlightthickness=3,
                     highlightbackground=parent["bg"], highlightcolor=RING, width=width)
        b.enabled = True
        b.colors = colors
        b.kind = kind

        def fire(_e=None):
            if b.enabled:
                command()
        b.bind("<Button-1>", fire)
        b.bind("<Return>", fire)
        b.bind("<space>", fire)
        b.bind("<Enter>", lambda _e: b.enabled and b.config(bg=b.colors[2]))
        b.bind("<Leave>", lambda _e: b.config(bg=b.colors[0] if b.enabled else TILE))

        def set_enabled(on: bool):
            b.enabled = on
            b.config(bg=b.colors[0] if on else TILE, fg=b.colors[1] if on else FAINT,
                     cursor="hand2" if on else "arrow",
                     relief="solid" if (on and edge and b.kind == "primary") else "flat")

        def restyle(new_kind: str):
            b.colors = palette[new_kind]
            b.kind = new_kind
            set_enabled(b.enabled)
        b.set_enabled = set_enabled
        b.restyle = restyle
        set_enabled(True)
        return b

    @staticmethod
    def wrap_to(label, container, minus: int):
        """Keep ``label`` wrapped to the container's current width (nothing clips at any size)."""
        container.bind("<Configure>", lambda e: label.config(wraplength=max(220, e.width - minus)), add="+")

    def card(self, parent, pad=22, bg=None):
        tk = self.tk
        bg = bg or TILE
        outer = tk.Frame(parent, bg=bg, highlightthickness=1, highlightbackground=EDGE, highlightcolor=FOCUS)
        inner = tk.Frame(outer, bg=bg)
        inner.pack(fill="both", expand=True, padx=pad, pady=pad - 4)
        return outer, inner

    def status_icon(self, parent, level, size=26, bg=None):
        bg = bg or TILE
        c = self.tk.Canvas(parent, width=size, height=size, bg=bg, highlightthickness=0)
        color = LEVEL_COLOR.get(level, FAINT)
        c.create_oval(1, 1, size - 1, size - 1, fill=color, outline="")
        s = size / 26
        if level == checks.OK:
            c.create_line(7 * s, 13.5 * s, 11.5 * s, 18 * s, 19.5 * s, 8.5 * s, fill=ON_STATUS, width=3 * s,
                          capstyle="round", joinstyle="round")
        elif level == checks.WARN:
            c.create_line(13 * s, 6.5 * s, 13 * s, 15 * s, fill=ON_STATUS, width=3 * s, capstyle="round")
            c.create_oval(11.3 * s, 18 * s, 14.7 * s, 21.4 * s, fill=ON_STATUS, outline="")
        elif level == checks.FAIL:
            for a, b2 in (((8, 8), (18, 18)), ((18, 8), (8, 18))):
                c.create_line(a[0] * s, a[1] * s, b2[0] * s, b2[1] * s, fill=ON_STATUS, width=3 * s, capstyle="round")
        return c

    def checkbox(self, parent, on, size=28, bg=None, radio=False):
        bg = bg or TILE
        c = self.tk.Canvas(parent, width=size, height=size, bg=bg, highlightthickness=0)

        def draw(state, enabled=True):
            c.delete("all")
            col = MARK if (state and enabled) else (FAINT if state else CONTROL)
            if radio:
                c.create_oval(2, 2, size - 2, size - 2, outline=col if not state else col, width=3)
                if state:
                    c.create_oval(8, 8, size - 8, size - 8, fill=col, outline="")
            else:
                c.create_rectangle(2, 2, size - 2, size - 2, outline=col, width=3, fill=col if state else bg)
                if state:
                    s = size / 28
                    c.create_line(7 * s, 14.5 * s, 12 * s, 19.5 * s, 21 * s, 9 * s, fill=ON_MARK, width=3.4 * s,
                                  capstyle="round", joinstyle="round")
        draw(on)
        c.draw = draw
        return c

    def toggle(self, parent, title, desc, var, on_change=None, disabled_reason="", radio_value=None, pad=18):
        """A whole-card checkbox (or radio when radio_value is given). Click or Enter/Space toggles."""
        tk = self.tk
        outer, inner = self.card(parent, pad=pad)
        outer.config(takefocus=1, cursor="hand2")
        radio = radio_value is not None
        state = (var.get() == radio_value) if radio else bool(var.get())
        box = self.checkbox(inner, state, radio=radio)
        box.grid(row=0, column=0, rowspan=2, sticky="n", padx=(0, 16 if desc or disabled_reason else 10), pady=2)
        t = tk.Label(inner, text=title, font=self.f["h3"], bg=TILE, fg=TEXT, anchor="w", justify="left")
        t.grid(row=0, column=1, sticky="w")
        d = tk.Label(inner, text=disabled_reason or desc, font=self.f["small"], bg=TILE,
                     fg=WARN_C if disabled_reason else MUTED, anchor="w", justify="left", wraplength=640)
        self.wrap_to(d, inner, 70)
        if disabled_reason or desc:   # title-only cards stay one line high
            d.grid(row=1, column=1, sticky="w", pady=(3, 0))
        inner.columnconfigure(1, weight=1)
        enabled = not disabled_reason

        def refresh():
            cur = (var.get() == radio_value) if radio else bool(var.get())
            box.draw(cur, enabled)
            t.config(fg=TEXT if enabled else FAINT)

        def flip(_e=None):
            if not enabled:
                return
            var.set(radio_value if radio else (not var.get()))
            refresh()
            if on_change:
                on_change()
        for w in (outer, inner, box, t, d):
            w.bind("<Button-1>", flip)
        outer.bind("<Return>", flip)
        outer.bind("<space>", flip)
        outer.bind("<FocusIn>", lambda _e: outer.config(highlightbackground=FOCUS, highlightthickness=3))
        outer.bind("<FocusOut>", lambda _e: outer.config(highlightbackground=EDGE, highlightthickness=1))
        outer.refresh = refresh
        refresh()
        return outer


# ---- the wizard ----------------------------------------------------------------------------------

class Wizard:
    def __init__(self, *, demo: bool = False, start: str = "welcome", fullscreen: bool = False,
                 theme_setting: str | None = None):
        import tkinter as tk
        import tkinter.font as tkfont
        self.tk = tk
        self.demo = demo
        # the shared setting (a re-install keeps it) unless --theme was given; Gaming Mode is always dark
        self.theme_setting = theme.valid(theme_setting) if theme_setting else theme.read_setting()
        self.palette = use_palette(theme.resolve(self.theme_setting))
        self.root = tk.Tk(className="chaotic-installer")
        self.root.title("Chaotic Installer")
        self._tk_palette()
        self.root.geometry("1240x800")
        self.root.minsize(1000, 680)
        if fullscreen:
            self.root.attributes("-fullscreen", True)
        fam = "DejaVu Sans"
        self.f = {"h1": tkfont.Font(family=fam, size=-34, weight="bold"),
                  "h2": tkfont.Font(family=fam, size=-22, weight="bold"),
                  "h3": tkfont.Font(family=fam, size=-19, weight="bold"),
                  "body": tkfont.Font(family=fam, size=-17),
                  "small": tkfont.Font(family=fam, size=-15),
                  "tiny": tkfont.Font(family=fam, size=-13),
                  "button": tkfont.Font(family=fam, size=-17, weight="bold"),
                  "step": tkfont.Font(family=fam, size=-16),
                  "stepb": tkfont.Font(family=fam, size=-16, weight="bold"),
                  "mono": tkfont.Font(family="DejaVu Sans Mono", size=-13)}
        self.ui = UI(tk, self.f)
        self.images = {}
        self._set_icon()
        self.choices = plan.Choices()
        self.machine = demo_machine() if demo else checks.inspect()
        self.zip = None
        self.agents_var = tk.BooleanVar(value=False)
        self.perm_var = tk.StringVar(value="prompt_destructive")
        self.theme_var = tk.StringVar(value=self.theme_setting)
        self.vars = {k: tk.BooleanVar(value=v) for k, v in
                     (("eink", True), ("pixel", True), ("steam", not self.machine.gaming_mode), ("takeover", True))}
        self.install_state = "idle"     # idle / running / ok / failed
        self.log_lines: list[str] = []
        self.queue: "queue.Queue" = queue.Queue()
        self._build_frame()
        self.page = start if start in dict(PAGES) else "welcome"
        if start in ("files", "options", "review", "install", "done") and self.zip is None:
            self._find_zip()
        if start == "install" and demo:
            self.show("install")
            self.root.after(300, self._start_install)
        elif start == "done" and demo:
            self.install_state = "ok"
            self.show("done")
        else:
            self.show(self.page)
        self.root.bind("<Escape>", lambda _e: self.back())
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(50, self._poll)

    # -- frame: sidebar + content ------------------------------------------------------------------
    def _set_icon(self):
        try:
            self._icon = self.tk.PhotoImage(file=str(REPO / "art/icon-256.png"))
            self.root.iconphoto(True, self._icon)
        except Exception:  # noqa: BLE001
            pass

    def _tk_palette(self):
        """Defaults for everything not styled by hand: mostly tk's own file dialog."""
        self.root.tk_setPalette(background=TILE, foreground=TEXT, activeBackground=TILE_HI, activeForeground=TEXT,
                                selectBackground=MARK, selectForeground=ON_MARK, highlightColor=FOCUS,
                                highlightBackground=TILE, insertBackground=TEXT, troughColor=TILE_HI,
                                disabledForeground=FAINT, selectColor=TILE)
        self.root.configure(bg=BG)
        # the file dialog is built from ttk widgets: 'clam' takes these colours
        from tkinter import ttk
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=TILE, foreground=TEXT, fieldbackground=BG, bordercolor=EDGE,
                        lightcolor=TILE, darkcolor=TILE, troughcolor=TILE_HI, selectbackground=MARK,
                        selectforeground=ON_MARK, insertcolor=TEXT, arrowcolor=TEXT, focuscolor=FOCUS)
        style.map(".", background=[("disabled", TILE), ("active", TILE_HI)], foreground=[("disabled", FAINT)])
        style.configure("TButton", background=TILE_HI)
        style.map("TButton", background=[("active", mix(TILE_HI, HOVER, 0.08))], bordercolor=[("focus", FOCUS)])
        style.map("TEntry", bordercolor=[("focus", FOCUS)])
        style.map("TCombobox", fieldbackground=[("readonly", BG)], foreground=[("readonly", TEXT)],
                  bordercolor=[("focus", FOCUS)])
        for key, value in (("background", TILE), ("foreground", TEXT), ("selectBackground", MARK),
                           ("selectForeground", ON_MARK)):
            self.root.option_add(f"*TCombobox*Listbox.{key}", value)
        # the dialog's file list (::tk::IconList) sets a white canvas and black names in its Create
        # method; a mixin repaints both after it, in the current palette (selection uses the TEntry
        # colours set above)
        self.root.tk.eval("""
            namespace eval ::chaotic {}
            catch {
                auto_load ::tk::IconList
                if {[info commands ::chaotic::IconColours] eq ""} {
                    oo::class create ::chaotic::IconColours {
                        method Create {} {
                            next
                            my variable canvas fill
                            $canvas configure -background $::chaotic::listbg
                            set fill $::chaotic::listfg
                        }
                    }
                    oo::define ::tk::IconList mixin -append ::chaotic::IconColours
                }
            }""")
        self.root.tk.call("set", "::chaotic::listbg", TILE)
        self.root.tk.call("set", "::chaotic::listfg", TEXT)

    def _retheme(self):
        """Apply the Appearance choice right away (the whole window is rebuilt in the new palette)."""
        self.theme_setting = self.theme_var.get()
        name = theme.resolve(self.theme_setting)
        if name != self.palette:
            self.palette = use_palette(name)
            for w in self.root.winfo_children():
                w.destroy()
            self._tk_palette()
            self._build_frame()
        self.show(self.page)
        card = getattr(self, "theme_cards", {}).get(self.theme_setting)
        if card is not None:   # keep the controller focus on the card just chosen
            self.root.after(60, card.focus_set)

    def _build_frame(self):
        tk = self.tk
        self.side = tk.Frame(self.root, bg=SIDEBAR, width=300)
        self.side.pack(side="left", fill="y")
        self.side.pack_propagate(False)
        brand = tk.Canvas(self.side, width=300, height=128, bg=SIDEBAR, highlightthickness=0)
        brand.pack(fill="x")
        self._wordmark(brand, 32, 34, 30)
        brand.create_text(34, 98, text="INSTALLER", font=self.f["stepb"], fill=MUTED, anchor="w")
        self.steps_box = tk.Frame(self.side, bg=SIDEBAR)
        self.steps_box.pack(fill="x", padx=26, pady=(10, 0))
        # author credit: required in every copy (GPL-3.0 section 7(b) term, see NOTICE.md)
        tk.Label(self.side, text="as is, no warranty", font=self.f["tiny"], bg=SIDEBAR,
                 fg=FAINT, anchor="w").pack(side="bottom", fill="x", padx=28, pady=(2, 18))
        tk.Label(self.side, text=f"v{VERSION}  ·  GPL-3.0-or-later", font=self.f["tiny"], bg=SIDEBAR,
                 fg=FAINT, anchor="w").pack(side="bottom", fill="x", padx=28, pady=(2, 0))
        tk.Label(self.side, text="by ChaoticSPARTAN1", font=self.f["tiny"], bg=SIDEBAR,
                 fg=FAINT, anchor="w").pack(side="bottom", fill="x", padx=28, pady=(4, 0))
        main = tk.Frame(self.root, bg=BG)
        main.pack(side="left", fill="both", expand=True)
        head = tk.Frame(main, bg=BG)
        head.pack(fill="x", padx=56, pady=(44, 0))
        self.h1 = tk.Label(head, font=self.f["h1"], bg=BG, fg=TEXT, anchor="w", justify="left")
        self.h1.pack(fill="x")
        self.sub = tk.Label(head, font=self.f["body"], bg=BG, fg=MUTED, anchor="w", justify="left", wraplength=820)
        self.sub.pack(fill="x", pady=(8, 0))
        foot = tk.Frame(main, bg=BG)     # packed before the body: a tall page never squeezes Back / Next
        foot.pack(side="bottom", fill="x", padx=56, pady=(10, 34))
        self.body = tk.Frame(main, bg=BG)
        self.body.pack(fill="both", expand=True, padx=56, pady=(28, 0))
        self.hint = tk.Label(foot, font=self.f["small"], bg=BG, fg=MUTED, anchor="w")
        self.hint.pack(side="left")
        self.next_btn = self.ui.button(foot, "Next", self.next)
        self.next_btn.pack(side="right")
        self.back_btn = self.ui.button(foot, "Back", self.back, kind="secondary")
        self.back_btn.pack(side="right", padx=(0, 14))

    def _wordmark(self, c, x, y, size):
        spacing = int(size * 0.14)
        import tkinter.font as tkfont
        f = tkfont.Font(family="DejaVu Sans", size=-size, weight="bold")
        self.f["_word"] = f
        cx = x
        for ch in "CHAOTIC":
            c.create_text(cx, y, text=ch, font=f, fill=TEXT, anchor="nw")
            cx += f.measure(ch) + spacing
        width = cx - spacing - x
        yy = y + int(size * 1.3)
        n = 14
        step, amp = width / n, size * 0.09
        pts = [(x + i * step, yy + (amp if i % 2 else -amp) * (1.0 if (i // 3) % 2 else 0.45)) for i in range(n + 1)]
        for j in range(n):
            t = j / n
            col = mix(CHAOS[0], CHAOS[1], t * 2) if t < 0.5 else mix(CHAOS[1], CHAOS[2], (t - 0.5) * 2)
            c.create_line(*pts[j], *pts[j + 1], fill=col, width=3, capstyle="round")

    def _pages(self) -> list[str]:
        ids = [p for p, _ in PAGES]
        if not self.vars["eink"].get():
            ids.remove("files")
        return ids

    def _draw_steps(self):
        tk = self.tk
        for w in self.steps_box.winfo_children():
            w.destroy()
        ids = self._pages()
        cur = ids.index(self.page)
        for i, pid in enumerate(ids):
            row = tk.Frame(self.steps_box, bg=SIDEBAR)
            row.pack(fill="x", pady=7)
            c = tk.Canvas(row, width=30, height=30, bg=SIDEBAR, highlightthickness=0)
            c.pack(side="left")
            if i < cur or (pid == "install" and self.install_state == "ok"):
                c.create_oval(2, 2, 28, 28, fill=GOOD, outline="")
                c.create_line(9, 15.5, 13.5, 20, 21, 10.5, fill=ON_STATUS, width=3, capstyle="round")
                fg, font = MUTED, self.f["step"]
            elif i == cur:
                c.create_oval(2, 2, 28, 28, fill=MARK, outline="")
                c.create_text(15, 15, text=str(i + 1), font=self.f["stepb"], fill=ON_MARK)
                fg, font = TEXT, self.f["stepb"]
            else:
                c.create_oval(3, 3, 27, 27, outline=CONTROL, width=2)
                c.create_text(15, 15, text=str(i + 1), font=self.f["step"], fill=FAINT)
                fg, font = FAINT, self.f["step"]
            tk.Label(row, text=dict(PAGES)[pid], font=font, bg=SIDEBAR, fg=fg, anchor="w").pack(side="left", padx=12)

    # -- navigation -----------------------------------------------------------------------------
    def show(self, page: str):
        self.page = page
        for w in self.body.winfo_children():
            w.destroy()
        self.hint.config(text="", fg=MUTED)
        self.back_btn.pack_forget()
        self.next_btn.pack_forget()
        self.next_btn.pack(side="right")
        ids = self._pages()
        if ids.index(page) > 0 and page not in ("install", "done"):
            self.back_btn.pack(side="right", padx=(0, 14))
        self.next_btn.config(text="Next")
        self.next_btn.restyle("primary")
        self.next_btn.set_enabled(True)
        getattr(self, f"page_{page}")()
        self._draw_steps()
        self.root.after(30, lambda: self.next_btn.focus_set())

    def next(self):
        ids = self._pages()
        if self.page == "review":
            self.show("install")
            self.root.after(200, self._start_install)
            return
        if self.page == "done":
            self.close()
            return
        if self.page == "install":
            return
        self.show(ids[ids.index(self.page) + 1])

    def back(self):
        ids = self._pages()
        if self.page in ("welcome", "install", "done"):
            return
        self.show(ids[ids.index(self.page) - 1])

    def heading(self, title, sub=""):
        self.h1.config(text=title)
        self.sub.config(text=sub)

    # -- pages ----------------------------------------------------------------------------------
    def page_welcome(self):
        tk = self.tk
        self.heading("Set up your faceplate screens",
                     "Chaotic Screen Manager runs the JSAUX E-Ink and PIXEL faceplates without Decky. "
                     "It takes a few minutes.")
        wrap = tk.Frame(self.body, bg=BG)
        wrap.pack(fill="both", expand=True)
        img = self._image("cover", REPO / "art/steam-cover-600x900.png", 5, zoom=2)   # 240 x 360
        if img is not None:   # packed first so it always gets its full width
            tk.Label(wrap, image=img, bg=BG, highlightthickness=1, highlightbackground=EDGE).pack(
                side="right", anchor="n", padx=(36, 0))
        left = tk.Frame(wrap, bg=BG)
        left.pack(side="left", fill="both", expand=True)
        for title, text in (("No Decky needed", "Runs on its own, next to Steam: nothing is injected into Steam."),
                            ("No admin password", "Installs in your home folder only. Undo it any time."),
                            ("One app for every screen", "Live previews, settings, and a Gaming Mode shortcut with art."),
                            ("Your stock apps stay", "JSAUX's apps are paused, not removed. Switch back whenever you like.")):
            row = tk.Frame(left, bg=BG)
            row.pack(fill="x", pady=11)
            self.ui.status_icon(row, checks.OK, bg=BG).pack(side="left", anchor="n", pady=2)
            col = tk.Frame(row, bg=BG)
            col.pack(side="left", padx=16, fill="x", expand=True)
            tk.Label(col, text=title, font=self.f["h3"], bg=BG, fg=TEXT, anchor="w").pack(fill="x")
            text_l = tk.Label(col, text=text, font=self.f["small"], bg=BG, fg=MUTED, anchor="w", justify="left")
            text_l.pack(fill="x", pady=(2, 0))
            self.ui.wrap_to(text_l, left, 60)
        notice = tk.Label(left, text="An independent project: not affiliated with, or endorsed by, JSAUX, Valve, "
                          "Anthropic or OpenAI. Provided as is.", font=self.f["tiny"], bg=BG, fg=MUTED,
                          anchor="w", justify="left")
        notice.pack(fill="x", pady=(18, 0))
        self.ui.wrap_to(notice, left, 60)
        self.next_btn.config(text="Get started")
        if any(self.machine.installed.values()):
            self.hint.config(text="Chaotic Screen Manager is already installed: this will update it and keep your settings.")

    def page_check(self):
        tk = self.tk
        m = self.machine
        warn = [c for c in m.checks if c.level != checks.OK]
        self.heading("System check", "Everything looks good." if not warn else
                     "A few things to know. Only red items stop the setup.")
        grid = tk.Frame(self.body, bg=BG)
        grid.pack(fill="x")
        for i, c in enumerate(m.checks):
            outer, inner = self.ui.card(grid, pad=16)
            outer.grid(row=i // 2, column=i % 2, sticky="nsew", padx=(0 if i % 2 == 0 else 8, 8 if i % 2 == 0 else 0),
                       pady=6)
            self.ui.status_icon(inner, c.level).pack(side="left", anchor="n", pady=2)
            col = tk.Frame(inner, bg=TILE)
            col.pack(side="left", padx=14, fill="x", expand=True)
            tk.Label(col, text=c.title, font=self.f["h3"], bg=TILE, fg=TEXT, anchor="w").pack(fill="x")
            tk.Label(col, text=c.detail, font=self.f["small"], bg=TILE, fg=MUTED if c.level == checks.OK else
                     LEVEL_COLOR[c.level], anchor="w", justify="left", wraplength=360).pack(fill="x", pady=(2, 0))
        grid.columnconfigure(0, weight=1, uniform="c")
        grid.columnconfigure(1, weight=1, uniform="c")
        again = self.ui.button(self.body, "Check again", self._recheck, kind="ghost")
        again.pack(anchor="w", pady=(14, 0))
        if m.blocked:
            self.next_btn.set_enabled(False)
            self.hint.config(text="Fix the red item above, then press Check again.", fg=BAD)

    def _recheck(self):
        if not self.demo:
            self.machine = checks.inspect()
        self.show("check")

    def page_screens(self):
        tk = self.tk
        m = self.machine
        self.heading("Which screens do you have?", "Pick one or both. You can add the other one later.")
        row = tk.Frame(self.body, bg=BG)
        row.pack(fill="x")
        for key, title, kind, found, ok in (
                ("eink", "E-Ink", "Bluetooth  ·  648 × 480 paper display",
                 "Stock JSAUX E-Ink app found: settings carry over" if m.eink_stock else
                 "New panel? You'll pair it in the app after setup", m.eink_stock),
                ("pixel", "PIXEL", "USB-C  ·  64 × 54 RGB LED matrix",
                 "Plugged in and detected" if m.pixel_plugged else "Not plugged in right now: that's fine",
                 m.pixel_plugged)):
            col = tk.Frame(row, bg=BG)
            col.pack(side="left", fill="both", expand=True, padx=(0, 18) if key == "eink" else (0, 0))
            stage = tk.Frame(col, bg=STAGE, height=270, highlightthickness=1, highlightbackground=EDGE)
            stage.pack(fill="x")
            stage.pack_propagate(False)
            img = self._image(f"glyph_{key}", REPO / f"art/glyph-{key}.png", 1)
            if img is not None:
                tk.Label(stage, image=img, bg=STAGE).place(relx=0.5, rely=0.5, anchor="center")
            card = self.ui.toggle(col, title, kind, self.vars[key], on_change=self._screens_changed)
            card.pack(fill="x", pady=(10, 0))
            status = tk.Frame(col, bg=BG)
            status.pack(fill="x", pady=(12, 0), padx=4)
            self.ui.status_icon(status, checks.OK if ok else checks.WARN, size=20, bg=BG).pack(side="left", anchor="n")
            lab = tk.Label(status, text=found, font=self.f["small"], bg=BG, fg=MUTED, anchor="w", justify="left")
            lab.pack(side="left", padx=10, fill="x", expand=True)
            self.ui.wrap_to(lab, status, 40)
        self._screens_changed()

    def _screens_changed(self):
        any_on = self.vars["eink"].get() or self.vars["pixel"].get()
        self.next_btn.set_enabled(any_on)
        self.hint.config(text="" if any_on else "Choose at least one screen.", fg=WARN_C)
        self._draw_steps()

    def _find_zip(self):
        if self.demo:
            self.zip = checks.ZipInfo(str(Path.home() / "Downloads/JSAUX-E-INK-V1.3-Installer.zip"), "tested",
                                      "Tested version (JSAUX E-Ink 1.3), all files verified", "1.3")
            return
        zips = checks.find_zips()
        self.zip = checks.check_zip(REPO, str(zips[0]) if zips else None)

    def page_files(self):
        tk = self.tk
        if self.zip is None:
            self._find_zip()
        z = self.zip
        self.heading("JSAUX's E-Ink files",
                     "Chaotic E-Ink runs on JSAUX's own display code. It isn't included here, so setup copies it out "
                     "of the official installer zip from jsaux.com, checking every file.")
        outer, inner = self.ui.card(self.body, pad=24)
        outer.pack(fill="x")
        level = {"tested": checks.OK, "imported": checks.OK, "untested": checks.WARN}.get(z.status, checks.FAIL)
        self.ui.status_icon(inner, level, size=34).pack(side="left", anchor="n", pady=2)
        col = tk.Frame(inner, bg=TILE)
        col.pack(side="left", padx=18, fill="x", expand=True)
        name = Path(z.path).name if z.path else {"imported": "Already imported"}.get(z.status, "No zip found yet")
        tk.Label(col, text=name, font=self.f["h3"], bg=TILE, fg=TEXT, anchor="w").pack(fill="x")
        tk.Label(col, text=z.detail, font=self.f["small"], bg=TILE, fg=MUTED if level == checks.OK else
                 LEVEL_COLOR[level], anchor="w").pack(fill="x", pady=(3, 0))
        if z.path:
            tk.Label(col, text=str(Path(z.path).parent).replace(str(Path.home()), "~"), font=self.f["tiny"], bg=TILE,
                     fg=FAINT, anchor="w").pack(fill="x", pady=(3, 0))
        btns = tk.Frame(self.body, bg=BG)
        btns.pack(fill="x", pady=(18, 0))
        self.ui.button(btns, "Choose file…", self._choose_zip, kind="secondary").pack(side="left")
        self.ui.button(btns, "Look again", lambda: (self._find_zip(), self.show("files")), kind="ghost").pack(
            side="left", padx=10)
        self.ui.button(btns, "Open the JSAUX download page", self._open_jsaux, kind="ghost").pack(side="left")
        steps = tk.Frame(self.body, bg=BG)
        steps.pack(fill="x", pady=(30, 0))
        tk.Label(steps, text="Don't have it?", font=self.f["h3"], bg=BG, fg=TEXT, anchor="w").pack(fill="x")
        for n, text in enumerate(("Press Open the JSAUX download page (jsaux.com, Steam Machine faceplate app guide).",
                                  "Download \"JSAUX E-INK Program Package - Steam OS (V1.3)\" to Downloads (JSAUX-E-INK-V1.3-Installer.zip).",
                                  "Come back here and press Look again."), 1):
            line = tk.Label(steps, text=f"{n}.  {text}", font=self.f["small"], bg=BG, fg=MUTED, anchor="w",
                            justify="left")
            line.pack(fill="x", pady=(6, 0))
            self.ui.wrap_to(line, steps, 10)
        ok = z.status in ("tested", "imported")
        self.next_btn.set_enabled(ok)
        if not ok:
            self.hint.config(text="Tested versions: " + ", ".join(checks.tested_versions(REPO) or ["see COMPATIBILITY.md"]),
                             fg=MUTED)
        self.choices.eink_zip = z.path if z.status == "tested" else None

    def _choose_zip(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(title="Choose the JSAUX E-Ink installer zip",
                                          initialdir=str(Path.home() / "Downloads"),
                                          filetypes=[("JSAUX installer", "*.zip"), ("All files", "*")])
        if path:
            self.zip = checks.check_zip(REPO, path) if not self.demo else self.zip
            self.show("files")

    def _open_jsaux(self):
        if not self.demo:
            subprocess.Popen(["xdg-open", JSAUX_DOWNLOAD_PAGE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)

    def page_options(self):
        tk = self.tk
        m = self.machine
        self.heading("Options", "The defaults suit most people.")
        reason = "Switch to Desktop Mode to add the Steam shortcut (Steam has to restart)." if m.gaming_mode else ""
        gap = 8 if self.agents_var.get() else 12     # the agent choices add a row: keep it all on screen
        self.ui.toggle(self.body, "Add to Steam with artwork",
                       "A 'Chaotic Screen Manager' tile in your library with cover art, to open it from Gaming Mode. "
                       "Steam closes and reopens for a few seconds.", self.vars["steam"],
                       disabled_reason=reason).pack(fill="x", pady=(0, gap))
        self.ui.toggle(self.body, "Switch the screens over now",
                       "Chaotic takes over the panels; JSAUX's apps are paused (not removed) and you can switch back.",
                       self.vars["takeover"]).pack(fill="x", pady=(0, gap))
        self.ui.toggle(self.body, "Claude Code / Codex activity",
                       "Optional, for people who use these AI coding tools: a small badge shows when an agent is "
                       "working or needs you, plus tools so agents can drive the screens.", self.agents_var,
                       on_change=lambda: self.show("options")).pack(fill="x", pady=(0, gap))
        if self.agents_var.get():
            sub = tk.Frame(self.body, bg=BG)     # side by side: the page must fit 1000 x 680
            sub.pack(fill="x", padx=(48, 0), pady=(0, gap))
            for i, (title, desc, value) in enumerate((
                    ("Ask before risky actions", "Agents can show things on the screens freely, but must ask "
                     "before installing or changing settings files. Recommended.", "prompt_destructive"),
                    ("Never ask", "Fastest, but only if you fully trust what your agents read.", "full"))):
                self.ui.toggle(sub, title, desc, self.perm_var, radio_value=value, pad=14,
                               on_change=lambda: self.show("options")).grid(
                    row=0, column=i, sticky="nsew", padx=(0, 6) if i == 0 else (6, 0))
                sub.columnconfigure(i, weight=1, uniform="perm")
        # Appearance: one row; the choice applies right away and is saved for every Chaotic window
        look = tk.Frame(self.body, bg=BG)
        look.pack(fill="x")
        tk.Label(look, text="Appearance", font=self.f["h3"], bg=BG, fg=TEXT, anchor="w").grid(
            row=0, column=0, sticky="w", padx=(0, 14))
        self.theme_cards = {}
        for i, value in enumerate(theme.THEMES, 1):
            card = self.ui.toggle(look, theme.LABELS[value], "", self.theme_var, radio_value=value,
                                  on_change=self._retheme, pad=10)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 1 else 6, 0 if i == 3 else 6))
            look.columnconfigure(i, weight=1, uniform="look")
            self.theme_cards[value] = card
        if m.gaming_mode or theme.gaming_mode():
            self.hint.config(text="Gaming Mode always uses the dark look.", fg=MUTED)

    def _sync_choices(self):
        c = self.choices
        c.eink, c.pixel = self.vars["eink"].get(), self.vars["pixel"].get()
        c.steam_shortcut = self.vars["steam"].get() and not self.machine.gaming_mode
        c.takeover = self.vars["takeover"].get()
        c.agents, c.agent_permissions = self.agents_var.get(), self.perm_var.get()
        c.theme = self.theme_var.get()
        if c.eink and self.zip and self.zip.status == "tested":
            c.eink_zip = self.zip.path

    def page_review(self):
        tk = self.tk
        self._sync_choices()
        self.heading("Ready to install", "Here's exactly what will happen. Nothing has changed yet.")
        box = tk.Frame(self.body, bg=BG)
        box.pack(fill="x")
        for title, text in plan.review(self.choices):
            outer, inner = self.ui.card(box, pad=16)
            outer.pack(fill="x", pady=5)
            tk.Label(inner, text=title, font=self.f["h3"], bg=TILE, fg=TEXT, anchor="nw", width=24).pack(
                side="left", anchor="n")
            text_l = tk.Label(inner, text=text, font=self.f["small"], bg=TILE, fg=MUTED, anchor="w", justify="left")
            text_l.pack(side="left", fill="x", expand=True, padx=(12, 0))
            self.ui.wrap_to(text_l, inner, 340)
        notes = tk.Frame(self.body, bg=BG)
        notes.pack(fill="x", pady=(18, 0))
        items = ["No admin password, nothing outside your home folder, Decky is never touched."]
        if self.choices.steam_shortcut and self.machine.steam_running:
            items.insert(0, "Steam will close and reopen once, near the end. Save any game first.")
        for t in items:
            r = tk.Frame(notes, bg=BG)
            r.pack(fill="x", pady=4)
            self.ui.status_icon(r, checks.WARN if t.startswith("Steam") else checks.OK, size=20, bg=BG).pack(side="left")
            tk.Label(r, text=t, font=self.f["small"], bg=BG, fg=TEXT if t.startswith("Steam") else MUTED,
                     anchor="w").pack(side="left", padx=10)
        self.next_btn.config(text="Install")

    # -- install --------------------------------------------------------------------------------
    def page_install(self):
        tk = self.tk
        self._sync_choices()
        self.heading("Installing…", "This takes a few minutes. Keep this window open.")
        self.steps = plan.steps_for(self.choices)
        self.step_state = {sid: "pending" for sid, _l, _h in self.steps}
        bar = tk.Canvas(self.body, height=14, bg=BG, highlightthickness=0)
        bar.pack(fill="x")
        self.bar = bar
        self.action = tk.Label(self.body, text="Starting…", font=self.f["small"], bg=BG, fg=MUTED, anchor="w")
        self.action.pack(fill="x", pady=(10, 14))
        self.step_rows = {}
        lst = tk.Frame(self.body, bg=BG)
        lst.pack(fill="x")
        for sid, label, _h in self.steps:
            r = tk.Frame(lst, bg=BG)
            r.pack(fill="x", pady=5)
            icon = tk.Canvas(r, width=26, height=26, bg=BG, highlightthickness=0)
            icon.pack(side="left")
            lab = tk.Label(r, text=label, font=self.f["body"], bg=BG, fg=FAINT, anchor="w")
            lab.pack(side="left", padx=14)
            self.step_rows[sid] = (icon, lab)
        self.details_on = False
        self.details_btn = self.ui.button(self.body, "Show details", self._toggle_details, kind="ghost")
        self.details_btn.pack(anchor="w", pady=(16, 0))
        self.log = tk.Text(self.body, height=9, bg=LOG_BG, fg=LOG_FG, font=self.f["mono"], relief="flat",
                           insertbackground=LOG_FG, selectbackground=MARK, selectforeground=ON_MARK,
                           highlightthickness=1, highlightbackground=EDGE, padx=12, pady=10, wrap="word")
        self.next_btn.config(text="Installing…")
        self.next_btn.set_enabled(False)
        self._render_progress()

    def _toggle_details(self):
        self.details_on = not self.details_on
        if self.details_on:
            self.log.pack(fill="both", expand=True, pady=(10, 0))
            self.log.delete("1.0", "end")
            self.log.insert("end", "\n".join(self.log_lines[-400:]))
            self.log.see("end")
        else:
            self.log.pack_forget()
        self.details_btn.config(text="Hide details" if self.details_on else "Show details")

    def _render_progress(self):
        done = sum(1 for s in self.step_state.values() if s == "done")
        total = max(1, len(self.step_state))
        frac = done / total
        if any(s == "active" for s in self.step_state.values()):
            frac += 0.5 / total
        c = self.bar
        c.delete("all")
        w = max(c.winfo_width(), 600)
        c.create_rectangle(0, 2, w, 12, fill=TILE_HI, outline="")
        c.create_rectangle(0, 2, int(w * frac), 12, fill=MARK, outline="")
        for sid, (icon, lab) in self.step_rows.items():
            st = self.step_state[sid]
            icon.delete("all")
            if st == "done":
                icon.create_oval(1, 1, 25, 25, fill=GOOD, outline="")
                icon.create_line(7, 13.5, 11.5, 18, 19.5, 8.5, fill=ON_STATUS, width=3, capstyle="round")
                lab.config(fg=MUTED)
            elif st == "active":
                icon.create_oval(1, 1, 25, 25, outline=MARK, width=3)
                icon.create_oval(8, 8, 18, 18, fill=MARK, outline="")
                lab.config(fg=TEXT, font=self.f["h3"])
            elif st == "failed":
                icon.create_oval(1, 1, 25, 25, fill=BAD, outline="")
                icon.create_line(8, 8, 18, 18, fill=ON_STATUS, width=3)
                icon.create_line(18, 8, 8, 18, fill=ON_STATUS, width=3)
                lab.config(fg=BAD)
            else:
                icon.create_oval(2, 2, 24, 24, outline=CONTROL, width=2)
                lab.config(fg=FAINT, font=self.f["body"])

    def _start_install(self):
        if self.install_state == "running":
            return
        self.install_state = "running"
        self.log_lines = []
        if self.demo:
            threading.Thread(target=self._demo_worker, daemon=True).start()
        else:
            threading.Thread(target=self._worker, args=(plan.setup_args(self.choices),), daemon=True).start()

    def _worker(self, args):
        env = {k: v for k, v in os.environ.items() if k not in ("LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHONPATH",
                                                                    "PYTHONHOME", "SteamAppId", "SteamGameId")}
        try:
            proc = subprocess.Popen([str(REPO / "setup.sh"), *args], cwd=str(REPO), env=env, text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            for line in proc.stdout:
                self.queue.put(("line", line.rstrip("\n")))
            self.queue.put(("exit", proc.wait()))
        except OSError as error:
            self.queue.put(("line", f"could not start setup.sh: {error}"))
            self.queue.put(("exit", 127))

    def _demo_worker(self):
        for line in DEMO_LOG.splitlines():
            time.sleep(0.35 if line.startswith("==") else 0.18)
            self.queue.put(("line", line))
        self.queue.put(("exit", 0))

    def _poll(self):
        try:
            while True:
                kind, value = self.queue.get_nowait()
                if kind == "line":
                    self._on_line(ANSI.sub("", value))
                else:
                    self._on_exit(value)
        except queue.Empty:
            pass
        self.root.after(50, self._poll)

    def _on_line(self, line):
        self.log_lines.append(line)
        if self.page != "install":
            return
        if self.details_on:
            self.log.insert("end", ("\n" if self.log.index("end-1c") != "1.0" else "") + line)
            self.log.see("end")
        sid = plan.step_for_line(line, self.steps)
        if sid:
            for k, v in self.step_state.items():
                if v == "active":
                    self.step_state[k] = "done"
            self.step_state[sid] = "active"
        elif line.strip() and not line.startswith("=="):
            text = line[2:] if line.startswith("+ ") else line
            text = text.replace(str(REPO) + "/", "").replace(str(Path.home()), "~")
            self.action.config(text=text if len(text) < 110 else text[:107] + "…")
        self._render_progress()

    def _on_exit(self, code):
        if code == 0:
            for k in self.step_state:
                self.step_state[k] = "done"
            self.install_state = "ok"
            self._render_progress()
            self.root.after(600, lambda: self.show("done"))
        else:
            self.install_state = "failed"
            for k, v in self.step_state.items():
                if v == "active":
                    self.step_state[k] = "failed"
            self._render_progress()
            failed = next((label for sid, label, _h in self.steps if self.step_state[sid] == "failed"), "setup")
            self.heading("Setup stopped", f"Something went wrong during: {failed}. Nothing else was changed after "
                         "that point. The details below show the exact error.")
            if not self.details_on:
                self._toggle_details()
            self.next_btn.config(text="Close")
            self.next_btn.set_enabled(True)
            self.next_btn.bind("<Button-1>", lambda _e: self.close(force=True))
            self.back_btn.pack(side="right", padx=(0, 14))
            self.back_btn.config(text="Save log")
            self.back_btn.bind("<Button-1>", lambda _e: self._save_log())

    def _save_log(self):
        out = Path.home() / "chaotic-install.log"
        out.write_text("\n".join(self.log_lines) + "\n")
        self.hint.config(text=f"Saved to {out}".replace(str(Path.home()), "~"), fg=MUTED)

    # -- done -----------------------------------------------------------------------------------
    def page_done(self):
        tk = self.tk
        self._sync_choices()
        self.heading("You're all set", "Your screens are now run by Chaotic Screen Manager.")
        top = tk.Frame(self.body, bg=BG)
        top.pack(fill="x")
        big = self.ui.status_icon(top, checks.OK, size=72, bg=BG)
        big.pack(side="left", anchor="n")
        col = tk.Frame(top, bg=BG)
        col.pack(side="left", padx=26, fill="x", expand=True)
        nxt = [("Open it", "Chaotic Screen Manager is in your app menu.")]
        if self.choices.steam_shortcut:
            nxt.append(("In Gaming Mode", "Find 'Chaotic Screen Manager' in your Steam library (Non-Steam). "
                                          "Use the D-pad to pick a screen and A to open it."))
        if self.choices.eink:
            nxt.append(("E-Ink not connected?", "Open the E-Ink tile → Connection, and pick your panel."))
        if self.choices.agents:
            nxt.append(("Codex users", "Open Codex once, type /hooks, and choose Trust for the Chaotic entries."))
        nxt.append(("Undo", "Run ./uninstall.sh in this folder. Your screens go back to the JSAUX apps."))
        for title, text in nxt:
            r = tk.Frame(col, bg=BG)
            r.pack(fill="x", pady=7)
            tk.Label(r, text=title, font=self.f["h3"], bg=BG, fg=TEXT, anchor="nw", width=19).pack(
                side="left", anchor="n")
            text_l = tk.Label(r, text=text, font=self.f["small"], bg=BG, fg=MUTED, anchor="w", justify="left")
            text_l.pack(side="left", fill="x", expand=True)
            self.ui.wrap_to(text_l, r, 270)
        btns = tk.Frame(self.body, bg=BG)
        btns.pack(fill="x", pady=(26, 0))
        self.ui.button(btns, "Open Chaotic Screen Manager", self._open_app).pack(side="left")
        self.next_btn.config(text="Close")
        self.next_btn.restyle("secondary")

    def _open_app(self):
        if self.demo:
            return
        launcher = Path.home() / ".local/bin/chaotic-launcher"
        if launcher.exists():
            subprocess.Popen([str(launcher), "--windowed"], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.close(force=True)

    # -- misc -----------------------------------------------------------------------------------
    def _image(self, key, path: Path, subsample: int, zoom: int = 1):
        try:
            img = self.tk.PhotoImage(file=str(path))
            if zoom > 1:
                img = img.zoom(zoom)
            if subsample > 1:
                img = img.subsample(subsample)
        except Exception:  # noqa: BLE001
            return None
        self.images[key] = img
        return img

    def close(self, force: bool = False):
        if self.install_state == "running" and not force:
            self.hint.config(text="Please wait until the install finishes.", fg=WARN_C)
            return
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    demo = "--demo" in argv
    start = "welcome"
    if "--page" in argv:
        start = argv[argv.index("--page") + 1]
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("The installer window needs tkinter. Use ./setup.sh instead (see SETUP.md).", file=sys.stderr)
        return 1
    if os.getuid() == 0:
        print("Run the installer as your normal user, not root.", file=sys.stderr)
        return 1
    theme_setting = argv[argv.index("--theme") + 1] if "--theme" in argv[:-1] else None
    Wizard(demo=demo, start=start, fullscreen="--fullscreen" in argv, theme_setting=theme_setting).run()
    return 0

# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""What the installer will do for a set of choices: the setup.sh command line, the steps shown in
the progress list, and the plain-language review.  Pure functions (tested)."""
from __future__ import annotations

from dataclasses import dataclass

from . import theme


@dataclass
class Choices:
    eink: bool = True
    pixel: bool = True
    eink_zip: str | None = None
    steam_shortcut: bool = True
    takeover: bool = True
    agents: bool = False
    agent_permissions: str = "prompt_destructive"    # or "full"
    theme: str | None = None                         # dark / light / system: saved for every Chaotic window


# setup.sh prints "== <title>" at the start of each section; these map titles to progress steps
STEPS = [
    ("check", "Checking this machine", "Checking this machine"),
    ("eink", "E-Ink faceplate", "E-Ink faceplate"),
    ("pixel", "Pixel faceplate", "Pixel faceplate"),
    ("launcher", "Chaotic Screen Manager app", "Chaotic Screen Manager"),
    ("agents", "Claude Code / Codex", "Claude Code / Codex"),
    ("steam", "Steam shortcut and artwork", "Gaming Mode shortcut"),
    ("done", "Finishing", "Done"),
]


def setup_args(c: Choices) -> list[str]:
    only = [n for n, on in (("eink", c.eink), ("pixel", c.pixel)) if on] + ["launcher"]
    args = ["--yes", "--only", ",".join(only)]
    if c.eink and c.eink_zip:
        args += ["--eink-zip", c.eink_zip]
    if not c.takeover:
        args.append("--no-takeover")
    if c.agents:
        args += ["--agents", "--agent-permissions", c.agent_permissions]
    if c.steam_shortcut:
        args.append("--steam-shortcut")
    if c.theme in theme.THEMES:
        args += ["--theme", c.theme]
    return args


def steps_for(c: Choices) -> list[tuple[str, str, str]]:
    keep = {"check", "launcher", "done"}
    if c.eink:
        keep.add("eink")
    if c.pixel:
        keep.add("pixel")
    if c.agents:
        keep.add("agents")
    if c.steam_shortcut:
        keep.add("steam")
    return [s for s in STEPS if s[0] in keep]


def step_for_line(line: str, steps) -> str | None:
    """The step id a setup.sh section header belongs to, or None for ordinary output."""
    text = line.strip()
    if not text.startswith("== "):
        return None
    title = text[3:].strip()
    for sid, _label, header in steps:
        if title.startswith(header):
            return sid
    return None


def review(c: Choices) -> list[tuple[str, str]]:
    """(title, explanation) rows for the review page."""
    rows = []
    if c.eink:
        rows.append(("E-Ink faceplate", "Copies JSAUX's files out of your zip (each one verified) and installs Chaotic E-Ink."
                     + (" The panel switches to Chaotic; the stock app is paused, not removed." if c.takeover else "")))
    if c.pixel:
        rows.append(("Pixel faceplate", "Installs Chaotic Pixel and its Python runtime, then starts the updated Pixel service."
                     + (" The panel switches to Chaotic; the stock app is paused, not removed." if c.takeover else "")))
    look = {"dark": " Chaotic windows use the dark look.", "light": " Chaotic windows use the light look.",
            "system": " Chaotic windows follow Desktop Mode's light or dark look."}.get(c.theme or "", "")
    rows.append(("Chaotic Screen Manager", "The app with a live preview of every screen, in your app menu." + look))
    if c.steam_shortcut:
        rows.append(("Steam (Gaming Mode)", "Adds 'Chaotic Screen Manager' to your library with cover art. Steam closes and reopens "
                     "for a few seconds."))
    if c.agents:
        mode = "they ask before risky actions" if c.agent_permissions == "prompt_destructive" else "they never ask"
        rows.append(("Claude Code / Codex", f"Activity badges on your screens and tools for your agents ({mode})."))
    return rows

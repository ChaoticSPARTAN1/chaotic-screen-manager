# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Renders the files Chaotic E-Ink places outside its app tree from ``app/templates``.

Single source of truth for ``install.sh``, ``doctor --fix`` and the daemon's wrapper
self-heal: every generated file is ``expected_files()[path]``.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import paths
from .fsutil import atomic_write_bytes, atomic_write_text

WRAPPERS = paths.WRAPPER_ROLES


def system_python() -> str:
    return os.environ.get("CHAOTIC_EINK_SYSTEM_PYTHON", "").strip() or "/usr/bin/python3"


def templates_dir(root: Path | None = None) -> Path:
    return Path(root) if root else paths.templates_dir()


def context() -> dict:
    home = paths.home_override()
    return {
        "@APP_DIR@": str(paths.app_dir()),
        "@BIN_DIR@": str(paths.bin_dir()),
        "@PYTHON@": system_python(),
        "@OWNER_FLAG@": str(paths.owner_flag()),
        "@ENV_PREFIX@": f"CHAOTIC_EINK_HOME={home} " if home else "",
        "@UNIT_ENV@": f"Environment=CHAOTIC_EINK_HOME={home}\n" if home else "",
    }


def render(name: str, extra: dict | None = None, *, root: Path | None = None) -> str:
    text = (templates_dir(root) / name).read_text(encoding="utf-8")
    for key, value in {**context(), **(extra or {})}.items():
        text = text.replace(key, value)
    return text


def wrapper_text(name: str, *, root: Path | None = None) -> str:
    return render("wrapper.sh.in", {"@ROLE@": WRAPPERS[name]}, root=root)


def unit_files(*, root: Path | None = None) -> dict[Path, str]:
    unit_dir = paths.systemd_user_dir()
    return {
        unit_dir / paths.SERVICE_UNIT: render("chaotic-eink-daemon.service.in", root=root),
        unit_dir / paths.MAINT_SERVICE_UNIT: render("chaotic-eink-maint.service.in", root=root),
        unit_dir / paths.MAINT_TIMER_UNIT: render("chaotic-eink-maint.timer.in", root=root),
    }


def dropin_path() -> Path:
    return paths.systemd_user_dir() / f"{paths.STOCK_SERVICE_UNIT}.d" / paths.STOCK_DROPIN_NAME


def dropin_text(*, root: Path | None = None) -> str:
    return render("50-chaotic-handoff.conf.in", root=root)


def wrapper_files(*, root: Path | None = None) -> dict[Path, str]:
    return {paths.wrapper_path(name): wrapper_text(name, root=root) for name in WRAPPERS}


def desktop_files(*, root: Path | None = None) -> dict[Path, str]:
    return {paths.applications_dir() / "chaotic-eink.desktop": render("chaotic-eink.desktop.in", root=root)}


def icon_files(*, root: Path | None = None) -> dict[Path, Path]:
    base = templates_dir(root)
    icons = paths.icons_dir()
    return {icons / "scalable/apps/chaotic-eink.svg": base / "chaotic-eink.svg",
            icons / "256x256/apps/chaotic-eink.png": base / "chaotic-eink.png"}


def expected_files(*, units: bool = True, root: Path | None = None) -> dict[Path, str]:
    out = {**wrapper_files(root=root), **desktop_files(root=root)}
    if units:
        out.update(unit_files(root=root))
    return out


def write_file(path: Path, text: str) -> None:
    mode = 0o755 if path.parent == paths.bin_dir() else 0o644
    atomic_write_text(path, text, mode)


def heal_wrappers(*, root: Path | None = None) -> list[str]:
    """Rewrite any wrapper that is missing or differs from the template."""
    if not templates_dir(root).is_dir():
        return []
    fixed = []
    for path, text in wrapper_files(root=root).items():
        try:
            current = path.read_text(encoding="utf-8")
        except OSError:
            current = None
        if current != text or not os.access(path, os.X_OK):
            write_file(path, text)
            fixed.append(str(path))
    return fixed


def install_icons(*, root: Path | None = None) -> None:
    for target, source in icon_files(root=root).items():
        atomic_write_bytes(target, source.read_bytes(), 0o644)

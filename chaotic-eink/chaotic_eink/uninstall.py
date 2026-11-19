# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Remove Chaotic E-Ink.  ``uninstall.sh`` wraps this.

Order: give the panel back to the stock app when it is viable, disable and remove our
units, timer and stock-unit drop-in, remove wrappers, desktop entry, icons and the app
tree, then remove only our entries from the agent configs (merge-safe).  Config and
state are kept unless ``--purge``.  Never touches Decky or the stock app's files.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path

from . import paths, templating


def targets() -> list[Path]:
    unit_dir = paths.systemd_user_dir()
    icons = paths.icons_dir()
    return [unit_dir / paths.SERVICE_UNIT, unit_dir / paths.MAINT_SERVICE_UNIT, unit_dir / paths.MAINT_TIMER_UNIT,
            templating.dropin_path(), *(paths.wrapper_path(n) for n in templating.WRAPPERS),
            paths.applications_dir() / "chaotic-eink.desktop", icons / "scalable/apps/chaotic-eink.svg",
            icons / "256x256/apps/chaotic-eink.png", paths.share_dir()]


def _systemctl(log: list[str], *args: str) -> None:
    from . import sysd
    try:
        sysd.systemctl(*args, timeout=60)
    except sysd.RealSystemdRefused as error:
        log.append(f"skipped: {error}")
    except (OSError, subprocess.SubprocessError) as error:
        log.append(f"systemctl {' '.join(args)} failed: {error}")


def run(*, dry_run: bool, purge: bool, keep_agent_config: bool) -> list[str]:
    log: list[str] = []
    verb = "would" if dry_run else "did"
    if paths.owner_flag().exists():
        from .handoff import HandoffError, handoff_stock, stock_viable
        viable, reason = stock_viable()
        if viable:
            log.append(f"{verb} hand the panel back to the stock app")
            if not dry_run:
                try:
                    handoff_stock()
                except HandoffError as error:
                    log.append(f"handoff stock failed: {error}")
        else:
            log.append(f"stock app not viable ({reason}); the panel will have no daemon after uninstall")
    for unit in (paths.SERVICE_UNIT, paths.MAINT_TIMER_UNIT):
        log.append(f"{verb} systemctl --user disable --now {unit}")
        if not dry_run:
            _systemctl(log, "disable", "--now", unit)
    for path in targets():
        if path.exists() or path.is_symlink():
            log.append(f"{verb} remove {path}")
            if not dry_run:
                shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
    dropin_dir = templating.dropin_path().parent
    if not dry_run and dropin_dir.is_dir() and not any(dropin_dir.iterdir()):
        dropin_dir.rmdir()
    if not keep_agent_config:
        from . import agentcfg
        try:
            for change in (agentcfg.unregister_claude(dry_run=dry_run) + agentcfg.unregister_codex(dry_run=dry_run)
                           + agentcfg.hooks_uninstall(claude=True, codex=True, dry_run=dry_run)):
                if change.diff or change.commands:
                    log.append(f"{verb} remove our entries from {change.path}")
        except Exception as error:  # noqa: BLE001 -- report, keep going
            log.append(f"agent config cleanup failed: {error}")
    if purge:
        for path in (paths.config_dir(), paths.state_dir()):
            if path.exists():
                log.append(f"{verb} remove {path}")
                if not dry_run:
                    shutil.rmtree(path)
    else:
        log.append(f"kept {paths.config_dir()} and {paths.state_dir()} (use --purge to remove)")
    if not dry_run:
        _systemctl(log, "daemon-reload")
    return log


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="uninstall.sh")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--purge", action="store_true", help="also remove config and state")
    parser.add_argument("--keep-agent-config", action="store_true", help="leave Claude/Codex registration and hooks")
    args = parser.parse_args(argv)
    for line in run(dry_run=args.dry_run, purge=args.purge, keep_agent_config=args.keep_agent_config):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

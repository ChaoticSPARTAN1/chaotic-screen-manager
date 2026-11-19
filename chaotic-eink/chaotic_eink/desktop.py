# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""``chaotic-eink-app``: the full upstream Tk desktop app, retitled and pointed at the
Chaotic daemon.  No upstream file is edited.  ``PRODUCT_NAME`` stays
"JSAUX E-INK": it is the hardware name the scan filter matches.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

from . import paths

RETITLE_KEYS = ("exit_title", "already_running", "backend_load_failed")


def configure_env() -> None:
    os.environ["JSAUX_EINK_SETTINGS_DIR"] = str(paths.config_dir())
    os.environ["JSAUX_EINK_DAEMON_URL"] = paths.daemon_url()
    os.environ["JSAUX_EINK_DAEMON_WS"] = paths.daemon_url().replace("http://", "ws://") + "/v1/events"
    os.environ["JSAUX_EINK_DESKTOP_LEASE"] = str(paths.desktop_lease())
    os.environ["JSAUX_AGENT_BRIDGE_ENABLED"] = "0"


def patch(daemon_client, desktop_app, desktop_i18n) -> None:
    daemon_client.DAEMON_SERVICE = paths.SERVICE_UNIT
    desktop_app.APP_TITLE = "Chaotic E-Ink"
    desktop_app.APP_ID = "chaotic-eink"
    desktop_app.WINDOW_ICON = "chaotic-eink.png"
    for table in desktop_i18n.DESKTOP_TEXT.values():
        for key in RETITLE_KEYS:
            if key in table:
                table[key] = table[key].replace("JSAUX E-INK", "Chaotic E-Ink")


def offer_switch() -> bool:
    """When Chaotic does not own the panel, offer the switch (kdialog, else Tk)."""
    question = ("Chaotic E-Ink does not control the panel yet (the JSAUX app does).\n\n"
                "Switch the panel to Chaotic E-Ink now?")
    if shutil.which("kdialog") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        answer = subprocess.run(["kdialog", "--title", "Chaotic E-Ink", "--yesno", question], check=False).returncode == 0
    else:
        from tkinter import Tk, messagebox
        root = Tk()
        root.withdraw()
        answer = messagebox.askyesno("Chaotic E-Ink", question)
        root.destroy()
    if not answer:
        return False
    proc = subprocess.run([str(paths.wrapper_path("chaotic-eink")), "handoff", "chaotic"], check=False)
    return proc.returncode == 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    configure_env()
    upstream = str(paths.upstream_dir())
    if upstream not in sys.path:
        sys.path.append(upstream)
    import daemon_client  # noqa: PLC0415 -- vendored upstream
    import desktop_app  # noqa: PLC0415
    import desktop_i18n  # noqa: PLC0415
    patch(daemon_client, desktop_app, desktop_i18n)
    self_test = "--self-test" in argv
    if not self_test and not paths.owner_flag().exists() and not paths.is_dry_run_env():
        if not offer_switch():
            return 0
    sys.argv = ["chaotic-eink-app", *argv]
    return int(desktop_app.main() or 0)


if __name__ == "__main__":
    raise SystemExit(main())

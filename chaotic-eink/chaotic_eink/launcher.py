# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Stdlib-only entry point for every role: env hygiene, runtime heal, then the role.

Started as ``python3 -B -S -P -m chaotic_eink.launcher <role> [args…]`` by the wrappers
in ``~/.local/bin`` and by the systemd units.  ``-S`` keeps OS site-packages off
``sys.path``; ``-P`` keeps the cwd/script dir off it; the package is never itself a
``sys.path`` entry, so its module names cannot shadow anything.

Roles ``cli``, ``mcp`` and ``menu`` are stdlib-only and run in-process on whatever
interpreter started them, so agents and the Gaming-Mode menu can reach ``doctor`` even
when the wheel runtime is broken.  ``daemon`` and ``app`` first get a probed site from
the heal ladder and then ``exec`` the role module with ``PYTHONPATH=<site>:<app>``.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import paths

ROLE_MODULES = {"daemon": "chaotic_eink.daemon", "app": "chaotic_eink.desktop"}
SCRUB = ("LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHONHOME", "PYTHONSTARTUP")


def scrub_env() -> None:
    for key in SCRUB:
        os.environ.pop(key, None)
    os.environ["PYTHONNOUSERSITE"] = "1"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    paths.repair_session_env()


def check_dry_run_guard() -> None:
    """A dry-run daemon must live entirely in a scratch prefix."""
    if not paths.is_dry_run_env():
        return
    root = paths.home_override()
    real_config = (Path.home() / ".config" / paths.APP_NAME).resolve()
    if root is None:
        raise SystemExit("CHAOTIC_EINK_DRY_RUN=1 requires CHAOTIC_EINK_HOME=<scratch prefix>")
    if paths.config_dir().resolve() == real_config:
        raise SystemExit("refusing: dry-run would use the real config dir")


def _notify(message: str) -> None:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return
    if shutil.which("notify-send"):
        try:
            subprocess.run(["notify-send", "-a", "Chaotic E-Ink", "Chaotic E-Ink", message], timeout=5,
                           check=False, capture_output=True)
        except (OSError, subprocess.SubprocessError):
            pass


def exec_role(role: str, argv: list[str]) -> int:
    from . import runtime
    from .templating import heal_wrappers
    if role == "daemon":
        try:
            heal_wrappers()
        except OSError as error:
            sys.stderr.write(f"chaotic-eink: wrapper heal skipped: {error}\n")
    try:
        result = runtime.ensure_runtime(role)
    except runtime.RuntimeUnavailable as error:
        message = f"Chaotic E-Ink cannot start ({role}): {error.reason}"
        sys.stderr.write(message + "\n")
        _notify(message)
        return runtime.EXIT_UNAVAILABLE
    app = str(paths.app_dir())
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{result.site}:{app}"
    env["CHAOTIC_EINK_RUNTIME_SITE"] = str(result.site)
    env["CHAOTIC_EINK_RUNTIME_PYTHON"] = result.python
    if result.python != sys.executable:
        cert = Path("/etc/ssl/certs/ca-certificates.crt")
        env.setdefault("SSL_CERT_FILE", str(cert if cert.exists() else result.site / "certifi/cacert.pem"))
    command = [result.python, "-B", "-S", "-P", "-m", ROLE_MODULES[role], *argv]
    if os.environ.get("CHAOTIC_EINK_LAUNCHER_PRINT") == "1":  # test hook: show, do not exec
        sys.stdout.write(" ".join(command) + "\n")
        return 0
    os.execve(result.python, command, env)
    return 0  # pragma: no cover


def open_albums_window(argv: list[str]) -> int:
    """The photo album manager: a WebEngine window (qml6) on the daemon's /ui/albums/ page;
    else Chrome --app (flatpak); else the default browser."""
    import fcntl
    import shutil
    from . import theme
    qml = Path(__file__).resolve().parent / "webui" / "Main.qml"
    candidates = []
    # a gamescope session only: Steam's own ids (SteamGameId...) also appear on the desktop
    gaming = theme.is_gaming_mode() or "--fullscreen" in argv
    # Gaming Mode is always dark; the page gets the theme in its URL (no flash of the wrong one),
    # "system" stays "system" there so the page follows prefers-color-scheme itself
    setting = "dark" if gaming else theme.configured()
    url = paths.daemon_url() + "/ui/albums/?theme=" + setting
    window = theme.resolve(setting, gaming=gaming)   # the window colour before the page paints
    if shutil.which("qml6") and qml.exists():
        candidates.append(["qml6", str(qml), "--"] + (["--fullscreen"] if gaming else []) + [f"--theme={window}", url])
    if shutil.which("flatpak"):
        candidates.append(["flatpak", "run", "com.google.Chrome", f"--app={url}"])
    if shutil.which("xdg-open"):
        candidates.append(["xdg-open", url])
    if "--print" in argv:
        sys.stdout.write(" ".join(candidates[0]) + "\n" if candidates else "none\n")
        return 0
    if not candidates:
        sys.stderr.write(f"no window available; open {url} in a browser\n")
        return 1
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    try:
        lock = open(runtime / "chaotic-eink-albums.lock", "w")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.stderr.write("the photo album window is already open\n")
        return 0
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--enable-gamepad-extensions")
    os.execvp(candidates[0][0], candidates[0])
    return 0  # pragma: no cover


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in paths.ROLES:
        sys.stderr.write(f"usage: python3 -m chaotic_eink.launcher {{{'|'.join(paths.ROLES)}}} [args…]\n")
        return 2
    role, rest = argv[0], argv[1:]
    scrub_env()
    if role == "app" and rest[:1] == ["--menu"]:
        role, rest = "menu", rest[1:]
    if role == "app" and rest[:1] == ["--albums"]:
        return open_albums_window(rest[1:])
    if role in ("daemon",):
        check_dry_run_guard()
    if role in ROLE_MODULES:
        return exec_role(role, rest)
    if role == "cli":
        from .cli import main as cli_main
        return cli_main(rest)
    if role == "mcp":
        from .mcp_server import main as mcp_main
        return mcp_main(rest)
    from .menu import main as menu_main
    return menu_main(rest)


if __name__ == "__main__":
    raise SystemExit(main())

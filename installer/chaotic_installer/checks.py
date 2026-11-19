# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Read-only checks for the installer: what this machine has, what is plugged in, which JSAUX zip
is available.  Nothing here changes the system.  Every function returns plain data so the UI can
show it and the tests can fake it."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

OK, WARN, FAIL = "ok", "warn", "fail"
PIXEL_USB = ("1a86", "7523")     # the PIXEL's CH340 USB-serial bridge


@dataclass
class Check:
    id: str
    title: str
    level: str          # ok / warn / fail
    detail: str
    blocking: bool = False


@dataclass
class ZipInfo:
    path: str | None
    status: str          # tested / untested / invalid / missing / imported
    detail: str
    version: str = ""


@dataclass
class Machine:
    checks: list[Check] = field(default_factory=list)
    gaming_mode: bool = False
    steam_running: bool = False
    pixel_plugged: bool = False
    eink_stock: bool = False
    pixel_stock: bool = False
    installed: dict = field(default_factory=dict)

    @property
    def blocked(self) -> bool:
        return any(c.blocking and c.level == FAIL for c in self.checks)


def _run(argv: list[str], timeout: float = 5) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def os_release(path: str = "/etc/os-release") -> dict:
    out = {}
    try:
        for line in Path(path).read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k] = v.strip().strip('"')
    except OSError:
        pass
    return out


def pixel_plugged(sys_usb: str = "/sys/bus/usb/devices") -> bool:
    for dev in Path(sys_usb).glob("*"):
        try:
            if ((dev / "idVendor").read_text().strip(), (dev / "idProduct").read_text().strip()) == PIXEL_USB:
                return True
        except OSError:
            continue
    return False


def unit_exists(unit: str) -> bool:
    code, out = _run(["systemctl", "--user", "list-unit-files", unit, "--no-legend"])
    return code == 0 and unit in out


def gaming_mode(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return env.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope" or bool(env.get("GAMESCOPE_WAYLAND_DISPLAY"))


def inspect(home: Path | None = None) -> Machine:
    home = home or Path.home()
    rel = os_release()
    m = Machine()
    name = f"{rel.get('NAME', 'Linux')} {rel.get('VERSION_ID', '')}".strip()
    steamos = rel.get("ID") == "steamos"
    m.checks.append(Check("os", "Operating system", OK if steamos else WARN,
                          name + ("" if steamos else " (not SteamOS: may work, not tested)")))
    m.checks.append(Check("user", "Normal user account", OK if os.getuid() != 0 else FAIL,
                          "No admin password needed" if os.getuid() != 0 else "Don't run the installer as root",
                          blocking=True))
    code, _ = _run(["systemctl", "--user", "is-system-running"])
    has_systemd = shutil.which("systemctl") is not None and code != 127
    m.checks.append(Check("systemd", "Background services", OK if has_systemd else FAIL,
                          "systemd user services available" if has_systemd else "systemd (systemctl --user) is required",
                          blocking=True))
    m.checks.append(Check("python", "Python", OK, f"{sys.version.split()[0]} with tkinter"))
    rsvg = shutil.which("rsvg-convert") is not None
    m.checks.append(Check("art", "Artwork renderer", OK if rsvg else WARN,
                          "rsvg-convert found" if rsvg else "rsvg-convert missing: icons and Steam art are skipped"))
    code, out = _run(["systemctl", "is-active", "bluetooth"])
    bt = out.strip() == "active"
    m.checks.append(Check("bluetooth", "Bluetooth (for E-Ink)", OK if bt else WARN,
                          "Bluetooth is on" if bt else "Bluetooth is off or missing: needed for the E-Ink faceplate"))
    m.gaming_mode = gaming_mode()
    m.checks.append(Check("desktop", "Desktop Mode", WARN if m.gaming_mode else OK,
                          "Running in Desktop Mode" if not m.gaming_mode else
                          "Gaming Mode: adding the Steam shortcut needs Desktop Mode"))
    m.steam_running = _run(["pgrep", "-x", "steam"])[0] == 0
    m.pixel_plugged = pixel_plugged()
    m.eink_stock = unit_exists("jsaux-eink-daemon.service")
    m.pixel_stock = unit_exists("jsaux-matrix-hub.service")
    bin_dir = home / ".local/bin"
    m.installed = {k: (bin_dir / w).exists() for k, w in
                   (("eink", "chaotic-eink"), ("pixel", "chaotic-pixel"), ("launcher", "chaotic-launcher"))}
    return m


def find_zips(home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    found = []
    for folder in (home / "Downloads", home / "Desktop", home):
        found += sorted(folder.glob("JSAUX-E-INK-V*-Installer*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    return found


def check_zip(repo: Path, zip_path: str | None) -> ZipInfo:
    """Verify a zip with the repo's importer (dry run).  'imported' when upstream/ is already complete."""
    tool = repo / "chaotic-eink/tools/import_jsaux_zip.py"
    code, _ = _run([sys.executable, "-I", "-B", str(tool), "--check"], timeout=60)
    if code == 0:
        return ZipInfo(zip_path, "imported", "JSAUX files are already imported and verified")
    if not zip_path:
        return ZipInfo(None, "missing", "No JSAUX E-Ink installer zip found in Downloads")
    code, out = _run([sys.executable, "-I", "-B", str(tool), "--dry-run", zip_path], timeout=120)
    if code == 0:
        version = ""
        if "(tested: JSAUX E-Ink " in out:
            version = out.split("(tested: JSAUX E-Ink ", 1)[1].split(",", 1)[0]
        return ZipInfo(zip_path, "tested", f"Tested version (JSAUX E-Ink {version or '?'}), all files verified",
                       version)
    if "REFUSED" in out:
        return ZipInfo(zip_path, "untested", "This JSAUX version hasn't been tested with Chaotic yet")
    return ZipInfo(zip_path, "invalid", "This doesn't look like the JSAUX E-Ink installer zip")


def tested_versions(repo: Path) -> list[str]:
    try:
        doc = json.loads((repo / "compat.json").read_text())
        return [f"{v['package']}" for v in doc.get("jsaux_eink", [])]
    except (OSError, ValueError, KeyError):
        return []

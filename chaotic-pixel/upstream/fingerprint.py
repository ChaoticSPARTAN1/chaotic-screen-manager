#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Fingerprint the stock JSAUX PIXEL stack (read-only) and diff two fingerprints.

    fingerprint.py [--out DIR]                      fingerprint the installed stack (default upstream/baseline/<ver>)
    fingerprint.py --package ZIP_OR_DIR --out DIR   fingerprint an unpacked/zip package WITHOUT running anything in it
    fingerprint.py --diff OLD_DIR NEW_DIR [--report FILE]

Nothing from the stock stack or a package is ever executed; binaries are only read
(``strings``-like scan in Python, plus ``nm -C`` / ``ldd -r`` on the installed stack, which
read but do not run the target). Output is text metadata, not redistributable binaries.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HOME = Path(os.environ.get("HOME") or os.path.expanduser("~"))
RT = HOME / ".local/lib/jsaux-matrixlink"
DAEMON = HOME / ".local/bin/jsaux-matrix-daemon"
STUDIO = HOME / ".local/bin/jsaux-matrix-studio-v12"
UNIT_DIR = HOME / ".config/systemd/user"
HERE = Path(__file__).resolve().parent

ROUTE_RE = re.compile(rb"/v1/[a-z0-9_/\-]+|/health\b")
EXTERNAL = {"/v1/forecast", "/v1/search"}
AMBIENT = ("steady", "breathing", "gradient-7", "rainbow-flow", "running-light", "wave", "matrix-rain")
MODULES = ("dashboard", "playtime", "countdown", "chronograph", "system_performance", "media_control",
           "notification_center", "weather", "productivity", "social_status", "creative_module", "custom",
           "device_link", "ai_agent")


def ascii_strings(data: bytes, n: int = 4) -> set[bytes]:
    return set(re.findall(rb"[\x20-\x7e]{%d,}" % n, data))


def utf16_strings(data: bytes, n: int = 4) -> set[bytes]:
    return {m.replace(b"\x00", b"") for m in re.findall(rb"(?:[\x20-\x7e]\x00){%d,}" % n, data)}


def routes_of(files: list[Path]) -> list[str]:
    found = set()
    for f in files:
        try:
            data = f.read_bytes()
        except OSError:
            continue
        for s in ascii_strings(data) | utf16_strings(data):
            for m in ROUTE_RE.findall(s):
                r = m.decode().rstrip("/")
                if r not in EXTERNAL and len(r) > 4:
                    found.add(r)
    return sorted(found)


def flatten_keys(obj, prefix="") -> list[str]:
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict) and v:
                out += flatten_keys(v, p)
            else:
                out.append(p)
    return out


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(argv, **kw) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60, **kw).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def fingerprint_installed(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    rel = json.loads((RT / "refresh/release.json").read_text()) if (RT / "refresh/release.json").exists() else {}
    bins = [DAEMON, RT / "refresh/libjsaux-refresh-gate.so", RT / "refresh/libjsaux-settings-ui.so"]
    fp = {"version": rel.get("version"), "build": rel.get("build"),
          "routes": routes_of(bins),
          "files": {str(p.relative_to(HOME)): sha(p) for p in [DAEMON, STUDIO, *bins, RT / "ai-agent/codex"]
                    if p.exists()},
          "ambient_effects": [], "module_ids": [], "protocol_symbols": []}
    data = DAEMON.read_bytes() if DAEMON.exists() else b""
    strs = ascii_strings(data) | utf16_strings(data)
    fp["ambient_effects"] = [e for e in AMBIENT if e.encode() in strs]
    fp["module_ids"] = [m for m in MODULES if m.encode() in strs]
    nm = _run(["nm", "-C", str(DAEMON)]) if shutil.which("nm") and DAEMON.exists() else ""
    fp["protocol_symbols"] = sorted({m for m in re.findall(r"ProtocolCodec::\w+", nm)})
    (out / "nm-ledmatrix.txt").write_text("\n".join(sorted({l.split(" ", 2)[-1] for l in nm.splitlines()
                                                             if "ledmatrix::" in l or "jsaux_" in l})) + "\n")
    for f in [UNIT_DIR / "jsaux-matrix-hub.service", *sorted((UNIT_DIR / "jsaux-matrix-hub.service.d").glob("*.conf"))]:
        if f.exists():
            shutil.copy(f, out / f"unit-{f.name}")
    if (RT / "refresh/release.json").exists():
        shutil.copy(RT / "refresh/release.json", out / "release.json")
    vendor = Path("/usr/lib/systemd/user/gamescope-mangoapp.service")
    if vendor.exists():
        (out / "mangoapp-execstart.txt").write_text(
            "".join(l + "\n" for l in vendor.read_text().splitlines() if l.startswith("ExecStart=")))
    if shutil.which("ldd"):
        env = {**os.environ, "LD_LIBRARY_PATH": str(RT)}
        lines = []
        for t in (DAEMON, RT / "refresh/libjsaux-refresh-gate.so", RT / "plugins/platforms/libqoffscreen.so"):
            if t.exists():
                txt = _run(["ldd", "-r", str(t)], env=env)
                bad = [l for l in txt.splitlines() if "not found" in l or "undefined symbol" in l]
                lines.append(f"{t.name}: {'clean' if not bad else bad}")
        (out / "ldd-r.txt").write_text("\n".join(lines) + "\n")
    settings_keys = []
    prof = HOME / ".config/JSAUX/jsaux-matrix-daemon/profiles.json"
    if prof.exists():
        settings_keys = flatten_keys(json.loads(prof.read_text()).get("displaySettings", {}))
    fp["settings_keys"] = sorted(settings_keys)
    plugin = HOME / "homebrew/plugins/Jsaux-Matrix-Display/main.py"   # read once while it still exists
    if plugin.exists():
        fp["plugin_functions"] = sorted(set(re.findall(r"^    async def (\w+)\(", plugin.read_text(), re.M)))
    (out / "fingerprint.json").write_text(json.dumps(fp, indent=2, sort_keys=True) + "\n")
    return fp


def fingerprint_package(src: Path, out: Path) -> dict:
    """Unpack (if a zip) into a fresh scratch dir and fingerprint by reading files only."""
    work = Path(tempfile.mkdtemp(prefix="cp-pkg-"))
    try:
        if src.is_file() and zipfile.is_zipfile(src):
            with zipfile.ZipFile(src) as z:
                for name in z.namelist():
                    if name.startswith("/") or ".." in Path(name).parts:
                        raise SystemExit(f"refusing unsafe path in zip: {name}")
                z.extractall(work)
            root = work
        else:
            root = src
        files = {str(p.relative_to(root)): sha(p) for p in sorted(root.rglob("*")) if p.is_file()}
        sums = {}
        for s in root.rglob("SHA256SUMS"):
            for line in s.read_text().splitlines():
                parts = line.split()
                if len(parts) == 2:
                    sums[parts[1].lstrip("*").lstrip("./")] = parts[0]
        bins = [p for p in root.rglob("*") if p.is_file() and (p.name in ("jsaux-matrix-daemon",) or
                                                                p.name.startswith("libjsaux-"))]
        installer = next(iter(root.rglob("install-matrixlink.sh")), None)
        rel = next(iter(root.rglob("release.json")), None)
        fp = {"files": files, "routes": routes_of(bins),
              "sha256sums_ok": all(files.get(k) == v for k, v in sums.items() if k in files) if sums else None,
              "installer_requires_decky": bool(installer and re.search(r"plugin_loader|homebrew",
                                                                      installer.read_text(errors="replace"))),
              "release": json.loads(rel.read_text()) if rel else None}
        out.mkdir(parents=True, exist_ok=True)
        (out / "fingerprint.json").write_text(json.dumps(fp, indent=2, sort_keys=True) + "\n")
        return fp
    finally:
        shutil.rmtree(work, ignore_errors=True)


def diff(old_dir: Path, new_dir: Path) -> str:
    a = json.loads((old_dir / "fingerprint.json").read_text())
    b = json.loads((new_dir / "fingerprint.json").read_text())
    lines = [f"# Upstream review: {a.get('version')} -> {b.get('version') or (b.get('release') or {}).get('version')}", ""]
    changed = False
    for key in ("routes", "settings_keys", "ambient_effects", "module_ids", "protocol_symbols", "plugin_functions"):
        sa, sb = set(a.get(key) or []), set(b.get(key) or [])
        if sa != sb:
            changed = True
            lines.append(f"## {key}")
            lines += [f"- added: `{x}`" for x in sorted(sb - sa)] + [f"- removed: `{x}`" for x in sorted(sa - sb)]
            lines.append("")
    fa, fb = a.get("files") or {}, b.get("files") or {}
    mod = sorted(k for k in fa.keys() & fb.keys() if fa[k] != fb[k])
    if mod:
        changed = True
        lines += ["## changed files"] + [f"- `{k}`" for k in mod] + [""]
    if b.get("installer_requires_decky"):
        lines.append("Note: the official installer still requires Decky (plugin_loader / homebrew).")
    if not changed:
        lines.append("no change")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out")
    ap.add_argument("--package")
    ap.add_argument("--diff", nargs=2)
    ap.add_argument("--report")
    a = ap.parse_args(argv)
    if a.diff:
        text = diff(Path(a.diff[0]), Path(a.diff[1]))
        if a.report:
            Path(a.report).write_text(text)
        print(text, end="")
        return 0 if text.strip().endswith("no change") else 1
    if a.package:
        fp = fingerprint_package(Path(a.package), Path(a.out or tempfile.mkdtemp(prefix="cp-fp-")))
        print(json.dumps({k: v for k, v in fp.items() if k != "files"}, indent=2))
        return 0
    rel = json.loads((RT / "refresh/release.json").read_text()) if (RT / "refresh/release.json").exists() else {}
    out = Path(a.out or HERE / "baseline" / (rel.get("version") or "unknown"))
    fp = fingerprint_installed(out)
    print(f"wrote {out}: {len(fp['routes'])} routes, {len(fp['settings_keys'])} settings keys")
    return 0


if __name__ == "__main__":
    sys.exit(main())

# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Codex adoption, the no-root mangoapp mask, and the Decky-free readiness checks.

Project rule: no agent ever uninstalls, wipes, disables or stops Decky Loader or removes
~/homebrew. ``decky_preflight`` only *reports* whether it is safe for him to do it.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from ..core.fsutil import read_json, sha256_file, utc_stamp
from ..core.registry import OpError

# ---------------------------------------------------------------- adopt-codex
def adopt_codex(paths, source: str = "jsaux", path: str | None = None, dry_run: bool = False) -> dict:
    link = paths.home / ".local/bin/codex"
    if source == "jsaux":
        src = paths.stock_runtime / "ai-agent/codex"
        meta = read_json(paths.stock_runtime / "ai-agent/source.json", {}) or {}
        version, expected = meta.get("version"), meta.get("binary_sha256")
        if not src.is_file():
            raise OpError("source_missing", f"{src} not found")
        if not expected:
            raise OpError("no_hash", "source.json has no binary_sha256; refusing to adopt an unverified binary")
    else:
        if not path:
            raise OpError("invalid_params", "source=path needs path")
        src, expected, version = Path(path), None, "custom"
        if not src.is_file():
            raise OpError("source_missing", f"{src} not found")
    actual = sha256_file(src)
    if expected and actual != expected:
        raise OpError("hash_mismatch", f"{src} SHA-256 {actual} != source.json {expected}")
    dest_dir = paths.vendor_dir / f"codex-{version}"
    dest = dest_dir / "codex"
    old_target = os.readlink(link) if link.is_symlink() else (str(link) if link.exists() else None)
    plan = [f"copy {src} -> {dest} (sha256 {actual[:16]}...)", f"point {link} -> {dest}",
            f"record previous link target: {old_target}"]
    if dry_run:
        return {"dry_run": True, "plan": plan, "version": version}
    dest_dir.mkdir(parents=True, exist_ok=True)
    if not dest.exists() or sha256_file(dest) != actual:
        tmp = dest.with_suffix(".tmp")
        shutil.copy2(src, tmp)
        os.chmod(tmp, 0o755)
        os.replace(tmp, dest)
    if link.exists() and not link.is_symlink():
        raise OpError("not_a_symlink", f"{link} is a regular file; refusing to replace it")
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp_link = link.with_name(f".codex.chaotic-pixel-{utc_stamp()}")
    os.symlink(dest, tmp_link)
    os.replace(tmp_link, link)
    note = paths.vendor_dir / "previous-codex-link.json"
    note.write_text(json.dumps({"at": time.time(), "previous_target": old_target, "adopted": str(dest)}, indent=1))
    return {"adopted": str(dest), "version": version, "link": str(link), "previous_target": old_target,
            "sha256": actual}


# ---------------------------------------------------------------- mangoapp mask
VENDOR_UNIT = Path("/usr/lib/systemd/user/gamescope-mangoapp.service")
STOCK_DROPIN = ".config/systemd/user/gamescope-mangoapp.service.d/90-jsaux-pixel.conf"
MASK_DROPIN = ".config/systemd/user.control/gamescope-mangoapp.service.d/90-jsaux-pixel.conf"
BASELINE_EXECSTART = ["ExecStart=/usr/bin/mangoapp"]


def vendor_execstart(vendor_unit: Path = VENDOR_UNIT) -> list[str]:
    lines = []
    files = [vendor_unit] + sorted(Path("/usr/lib/systemd/user/gamescope-mangoapp.service.d").glob("*.conf"))
    for f in files:
        try:
            lines += [l.strip() for l in f.read_text().splitlines() if l.strip().startswith("ExecStart=")]
        except OSError:
            continue
    return lines


def mangoapp_status(paths, runner=None, vendor_unit: Path = VENDOR_UNIT) -> dict:
    stock = paths.home / STOCK_DROPIN
    mask = paths.home / MASK_DROPIN
    script = paths.home / ".local/bin/jsaux-mangoapp.py"
    vendor = vendor_execstart(vendor_unit)
    checks = {"stock_dropin_present": stock.exists(), "script_present": script.exists(),
              "python3_present": os.access("/usr/bin/python3", os.X_OK),
              "mangoapp_present": os.path.exists("/usr/bin/mangoapp"),
              "vendor_execstart": vendor, "vendor_drift": vendor != BASELINE_EXECSTART,
              "mask_present": mask.exists()}
    if script.exists() and runner is not None:
        r = runner.run(["/usr/bin/python3", "-I", "-c", "import ast,sys; ast.parse(open(sys.argv[1]).read())",
                        str(script)], timeout=10)
        checks["script_parses"] = r.ok
    problems = []
    if checks["stock_dropin_present"]:
        if not checks["script_present"]:
            problems.append("jsaux-mangoapp.py is missing")
        if not checks["python3_present"]:
            problems.append("/usr/bin/python3 is missing")
        if checks.get("script_parses") is False:
            problems.append("jsaux-mangoapp.py does not parse")
        if not checks["mangoapp_present"]:
            problems.append("/usr/bin/mangoapp is missing")
        if checks["vendor_drift"]:
            problems.append("SteamOS changed gamescope-mangoapp's ExecStart; the stale JSAUX override wins")
    if checks["mask_present"]:
        want = mask_content(vendor)
        if mask.read_text() != want:
            problems.append("our mask no longer matches the vendor ExecStart lines")
        if not checks["stock_dropin_present"]:
            problems.append("stock drop-in is gone: run `chaotic-pixel mangoapp-mask remove`")
    checks["problems"] = problems
    checks["remedy"] = "chaotic-pixel mangoapp-mask install (no root; the user approves)" if problems and \
        not checks["mask_present"] else None
    return checks


def mask_content(vendor: list[str]) -> str:
    return "[Service]\nExecStart=\n" + "".join(l + "\n" for l in vendor)


def mangoapp_mask(paths, runner, action: str, dry_run: bool = False) -> dict:
    mask = paths.home / MASK_DROPIN
    if action == "status":
        return mangoapp_status(paths, runner)
    if action == "install":
        vendor = vendor_execstart()
        if not vendor:
            raise OpError("vendor_unit_unreadable", "cannot read the vendor ExecStart lines; refusing")
        content = mask_content(vendor)
        plan = {"write": str(mask), "content": content, "then": "systemctl --user daemon-reload"}
        if dry_run:
            return {"dry_run": True, **plan}
        mask.parent.mkdir(parents=True, exist_ok=True)
        mask.write_text(content)
        if not paths.dev:
            runner.run(["systemctl", "--user", "daemon-reload"], timeout=20)
        return {"installed": True, **plan}
    if action == "remove":
        if dry_run:
            return {"dry_run": True, "remove": str(mask), "exists": mask.exists()}
        existed = mask.exists()
        if existed:
            mask.unlink()
            if not paths.dev:
                runner.run(["systemctl", "--user", "daemon-reload"], timeout=20)
        return {"removed": existed}
    raise OpError("invalid_params", f"unknown action {action}")


# ---------------------------------------------------------------- Decky readiness (report only)
def _systemctl(runner, *args) -> str:
    r = runner.run(["systemctl", *args], timeout=5)
    return r.text.strip() or r.err.strip()


def decky_state(paths, runner) -> dict:
    return {"plugin_loader_active": _systemctl(runner, "is-active", "plugin_loader.service"),
            "plugin_loader_enabled": _systemctl(runner, "is-enabled", "plugin_loader.service"),
            "homebrew_exists": (paths.home / "homebrew").exists(),
            "jsaux_plugin_dir_exists": (paths.home / "homebrew/plugins/Jsaux-Matrix-Display").exists()}


def verify_decky_free(paths, runner, owner_status: dict | None = None) -> dict:
    d = decky_state(paths, runner)
    rows = []

    def row(check, ok, detail="", warn=False):
        rows.append({"check": check, "ok": bool(ok), "warning": warn and not ok, "detail": detail})

    row("plugin_loader inactive or not found", d["plugin_loader_active"] != "active", d["plugin_loader_active"])
    row("Jsaux-Matrix-Display plugin dir gone", not d["jsaux_plugin_dir_exists"],
        "still present (Decky 'uninstall' keeps ~/homebrew; its _uninstall hook and direct serial writers come back "
        "if Decky is reinstalled)", warn=True)
    row("chaotic-pixel.service active", _systemctl(runner, "--user", "is-active", "chaotic-pixel.service") == "active")
    if owner_status is not None:
        row("owner chaotic and connected", owner_status.get("owner") == "chaotic" and owner_status.get("connected"),
            json.dumps({k: owner_status.get(k) for k in ("owner", "connected", "conflict")}))
    for name in ("jsaux-matrix-daemon", "jsaux-matrix-studio"):
        p = paths.home / ".local/bin" / name
        row(f"stock {name} still installed", os.access(p, os.X_OK), str(p))
    row("stock unit file present", paths.stock_unit_file.exists(), str(paths.stock_unit_file))
    row("JSAUX installer kept on disk", (paths.home / "JSAUX-PIXEL-V1.3-Installer").is_dir(),
        "~/JSAUX-PIXEL-V1.3-Installer is the only source for a Decky-free reinstall of the fallback")
    codex = shutil.which("codex", path=str(paths.home / ".local/bin")) or ""
    row("codex present", bool(codex), os.path.realpath(codex) if codex else "missing")
    reg = None
    try:
        from .agent_config import mcp_register_status
        reg = mcp_register_status(paths)
        row("chaotic-pixel registered for Claude and Codex",
            reg["claude"]["registered"] and reg["codex"]["registered"], "")
    except Exception as exc:  # pragma: no cover
        row("MCP registration readable", False, str(exc))
    return {"rows": rows, "ok": all(r["ok"] or r["warning"] for r in rows), "decky": d,
            "manual": ["claude mcp list  # chaotic-pixel connected", "codex --version",
                       "get_preview vs the physical panel (the user looks)",
                       "hand-back drill: handback --confirm, then takeover --confirm"]}


def decky_preflight(paths, runner, owner_status: dict | None = None, doctor: dict | None = None) -> dict:
    """Is it safe to uninstall Decky? Report only; never touches Decky."""
    d = decky_state(paths, runner)
    blockers, notes = [], []
    if owner_status is None:
        blockers.append("the Chaotic Pixel daemon is not reachable")
    else:
        if owner_status.get("owner") != "chaotic":
            blockers.append("Chaotic Pixel does not own the panel yet (run: chaotic-pixel takeover --confirm)")
        elif not owner_status.get("connected"):
            blockers.append("Chaotic Pixel owns the panel but is not connected")
        if owner_status.get("conflict"):
            blockers.append(f"ownership conflict: {owner_status['conflict']}")
    if doctor is not None and doctor.get("critical"):
        blockers.append(f"doctor reports {len(doctor['critical'])} critical problem(s)")
    from .agent_config import mcp_register_status
    reg = mcp_register_status(paths)
    if not (reg["claude"]["registered"] and reg["codex"]["registered"]):
        blockers.append("MCP not registered for both agents (chaotic-pixel register)")
    link = paths.home / ".local/bin/codex"
    if os.path.realpath(link).startswith(str(paths.stock_runtime)):
        notes.append("~/.local/bin/codex points into the JSAUX runtime: fine for the Decky uninstall, but run "
                     "`chaotic-pixel adopt-codex` before ever uninstalling the stock JSAUX PIXEL app")
    if d["homebrew_exists"]:
        notes.append("A normal Decky uninstall keeps ~/homebrew; Chaotic Pixel does not use it at runtime")
    notes.append("Do NOT remove the 'JSAUX PIXEL' plugin from Decky's own plugin list: its _uninstall hook deletes "
                 "the whole stock companion. Use the Decky installer's uninstall instead.")
    notes.append("The E-Ink side must be ready as well: the Decky uninstall removes both faceplates' plugins.")
    return {"safe_to_uninstall_decky": not blockers, "blockers": blockers, "notes": notes, "decky": d,
            "policy": "Chaotic Pixel never stops, disables or uninstalls Decky; the user does it."}



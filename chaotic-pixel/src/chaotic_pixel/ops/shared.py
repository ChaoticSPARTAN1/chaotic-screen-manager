# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Local ops that edit files shared with other programs, or install/remove Chaotic itself.

All are ``local`` (they work with the daemon down or broken) and all take ``dry_run``. The ones
that change which code runs (app_install, app_rollback, runtime_bootstrap, adopt_codex, and
mcp_register / hooks_install, which write commands other programs execute) are also ``admin``:
the CLI and MCP server run them in-process, and over HTTP they need the per-boot admin token
(see core/admin_token.py).
"""

from __future__ import annotations

from .. import installer
from ..core.registry import OpError, op
from ..core.schema import CONFIRM, DRY_RUN, obj, s_bool, s_enum, s_str
from ..integrations import agent_config, system
from ..integrations.steam_shortcut import SteamShortcut

PERMS = s_enum(["full", "prompt_destructive", "none"],
               "prompt_destructive (default) = agents ask before installers, config writes and ownership changes; "
               "full = never ask", default="prompt_destructive")
CLIENTS = {"claude": s_bool(default=True), "codex": s_bool(default=True)}


@op("mcp_register", "Register the chaotic-pixel MCP server for Claude Code (~/.claude.json) and Codex "
    "(~/.codex/config.toml, with tool_timeout_sec 120, startup_timeout_sec 20, env_vars) and write the permission "
    "entries: full = Claude allow rule mcp__chaotic-pixel__* + Codex default_tools_approval_mode approve.",
    obj({**CLIENTS, "permissions": PERMS, "dry_run": DRY_RUN, "confirm": CONFIRM}), guarded=True, local=True,
    admin=True)
def mcp_register(ctx, p):
    return agent_config.mcp_register(ctx.paths, p["claude"], p["codex"], p["permissions"], p["dry_run"])


@op("mcp_unregister", "Remove exactly what mcp_register added (server entries and our permission rules).",
    obj({**CLIENTS, "dry_run": DRY_RUN, "confirm": CONFIRM}), guarded=True, local=True, destructive=True)
def mcp_unregister(ctx, p):
    return agent_config.mcp_unregister(ctx.paths, p["claude"], p["codex"], p["dry_run"])


@op("mcp_register_status", "Parsed registration state for both clients (files only, nothing is run), including "
    "the permission mode found.", read_only=True, local=True)
def mcp_register_status(ctx, p):
    return agent_config.mcp_register_status(ctx.paths)


@op("hooks_install", "Merge our hook entries into ~/.claude/settings.json and ~/.codex/hooks.json. Existing "
    "entries are left byte-identical. Codex then needs the user's one-time review in the Codex TUI.",
    obj({**CLIENTS, "mode": s_enum(["hooks"], default="hooks", description="'notify' fallback is later"),
         "dry_run": DRY_RUN, "confirm": CONFIRM}), guarded=True, local=True, admin=True)
def hooks_install(ctx, p):
    return agent_config.hooks_install(ctx.paths, p["claude"], p["codex"], p["dry_run"])


@op("hooks_uninstall", "Remove exactly our hook entries (arrays/keys we made empty are dropped).",
    obj({**CLIENTS, "dry_run": DRY_RUN, "confirm": CONFIRM}), guarded=True, local=True, destructive=True)
def hooks_uninstall(ctx, p):
    return agent_config.hooks_uninstall(ctx.paths, p["claude"], p["codex"], p["dry_run"])


@op("hooks_status", "Installed hook entries per client, wrong-target entries, Codex notify key, and the Codex "
    "trust state of our hooks (trusted / untrusted / changed / unknown).", read_only=True, local=True)
def hooks_status(ctx, p):
    return agent_config.hooks_status(ctx.paths)


STEAM = {"steam_root": s_str("Steam root (default ~/.local/share/Steam); tests use a scratch copy")}


@op("steam_shortcut_install", "Optional/legacy: add the Pixel-only 'Chaotic Pixel' non-Steam shortcut + grid art "
    "(the main shortcut is 'Chaotic Screen Manager', made by chaotic-launcher). Stops and restarts Steam; "
    "refused while a game runs or in a Gaming Mode (gamescope) session.", obj({**STEAM, "dry_run": DRY_RUN, "confirm": CONFIRM}), guarded=True, local=True,
    destructive=True)
def steam_shortcut_install(ctx, p):
    return SteamShortcut(ctx.paths, ctx.runner, p.get("steam_root")).install(p["dry_run"])


@op("steam_shortcut_uninstall", "Remove the 'Chaotic Pixel' shortcut (restores the file's original entries).",
    obj({**STEAM, "dry_run": DRY_RUN, "confirm": CONFIRM}), guarded=True, local=True, destructive=True)
def steam_shortcut_uninstall(ctx, p):
    return SteamShortcut(ctx.paths, ctx.runner, p.get("steam_root")).uninstall(p["dry_run"])


@op("steam_shortcut_status", "Whether the shortcut and its grid art exist, per Steam user.", obj(STEAM),
    read_only=True, local=True)
def steam_shortcut_status(ctx, p):
    return SteamShortcut(ctx.paths, ctx.runner, p.get("steam_root")).status()


@op("adopt_codex", "Vendor the JSAUX-bundled Codex (SHA-256 checked against source.json) into "
    "~/.local/share/chaotic-pixel/vendor and re-point ~/.local/bin/codex at it. The one Codex-adoption mechanism "
    "for both faceplates.", obj({"source": s_enum(["jsaux", "path"], default="jsaux"), "path": s_str(),
                                 "dry_run": DRY_RUN, "confirm": CONFIRM}), guarded=True, local=True, destructive=True,
    admin=True)
def adopt_codex(ctx, p):
    return system.adopt_codex(ctx.paths, p["source"], p.get("path"), p["dry_run"])


@op("mangoapp_mask", "No-root mask of the stock gamescope-mangoapp override (in ~/.config/systemd/user.control); "
    "status also reports vendor ExecStart drift.",
    obj({"action": s_enum(["status", "install", "remove"]), "dry_run": DRY_RUN, "confirm": s_bool(default=False)},
        ["action"]), local=True, destructive=True)
def mangoapp_mask(ctx, p):
    if p["action"] != "status" and not p["dry_run"] and not p["confirm"]:
        raise OpError("confirm_required", "mangoapp_mask install/remove changes a Valve unit's effective config",
                      hint="confirm: true (the user approves)")
    return system.mangoapp_mask(ctx.paths, ctx.runner, p["action"], p["dry_run"])


ALLOW_REAL_SYSTEMD = s_bool(default=False, description="run real systemctl --user even though this is a dev "
                            "instance or a non-default prefix (refused by default)")


@op("app_install", "Install or update from a repo checkout into ~/.local/share/chaotic-pixel (launchers, unit, "
    "desktop entry, stock snapshot, and by default the pinned private CPython; offline -> system Python and a "
    "doctor warning). With enable=true the installer enables the unit and starts the installed build, "
    "restarting a running service.",
    obj({"source": s_str(), "enable": s_bool(default=False), "allow_real_systemd": ALLOW_REAL_SYSTEMD,
         "runtime": s_bool(default=True, description="install the pinned private CPython (false = --no-runtime)"),
         "dry_run": DRY_RUN, "confirm": CONFIRM}),
    guarded=True, local=True, open_world=True, destructive=True, admin=True)
def app_install(ctx, p):
    from pathlib import Path
    src = Path(p["source"]).expanduser().resolve() if p.get("source") else installer.REPO_ROOT
    if not ((src / "VERSION").is_file() and (src / "install.sh").is_file()
            and (src / "src/chaotic_pixel/__init__.py").is_file()):
        raise OpError("invalid_params", f"{src} is not a Chaotic Pixel checkout (VERSION, install.sh, src/chaotic_pixel)")
    return installer.install(ctx.paths, ctx.runner, src, p["dry_run"], p["enable"], p["runtime"],
                             p["allow_real_systemd"])


@op("app_rollback", "Switch app/current to the previous installed version and restart the service.",
    obj({"dry_run": DRY_RUN, "confirm": CONFIRM, "allow_real_systemd": ALLOW_REAL_SYSTEMD}), guarded=True,
    local=True, destructive=True, admin=True)
def app_rollback(ctx, p):
    return installer.rollback(ctx.paths, ctx.runner, p["dry_run"], p["allow_real_systemd"])


@op("app_uninstall", "Remove Chaotic Pixel (unit, launchers, desktop entry, app, runtime; purge also config, "
    "state, assets). Refuses while Chaotic owns the panel or while our MCP/hook entries remain.",
    obj({"purge": s_bool(default=False), "dry_run": DRY_RUN, "confirm": CONFIRM,
         "allow_real_systemd": ALLOW_REAL_SYSTEMD}), guarded=True, local=True,
    destructive=True)
def app_uninstall(ctx, p):
    from ..core.owner import OwnerManager
    owner = OwnerManager(ctx.paths, ctx.runner).owner().get("owner")
    reg = agent_config.mcp_register_status(ctx.paths)
    hs = agent_config.hooks_status(ctx.paths)
    present = reg["claude"]["registered"] or reg["codex"]["registered"] or bool(hs["claude"]["events"]) or \
        bool(hs["codex"]["events"])
    return installer.uninstall(ctx.paths, ctx.runner, p["purge"], p["dry_run"], owner, present,
                               p["allow_real_systemd"])


@op("runtime_bootstrap", "(Re)install the pinned private CPython (network; SHA-256 verified).",
    obj({"confirm": CONFIRM, "dry_run": DRY_RUN}), guarded=True, local=True, open_world=True, destructive=True,
    admin=True)
def runtime_bootstrap(ctx, p):
    from ..core import doctor
    if p["dry_run"]:
        script = ctx.paths.bin_dir / "chaotic-pixel-bootstrap-python"
        return {"dry_run": True, "would_run": [str(script if script.exists() else
                                                   installer.REPO_ROOT / "install/bootstrap-python.sh")],
                "lock": doctor.runtime_lock(ctx.paths), "state": doctor.private_runtime_state(ctx.paths)}
    r = doctor.run_bootstrap(ctx.paths, ctx.runner)
    state = doctor.private_runtime_state(ctx.paths)
    if state["state"] == "ok":
        for f in doctor.interpreter_cache_files(ctx.paths):
            try:
                f.unlink()
            except OSError:
                pass
    return {"ok": r["ok"] and state["state"] == "ok", "state": state, "output": r["output"][-2000:]}



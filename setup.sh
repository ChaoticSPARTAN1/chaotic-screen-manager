#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
# Chaotic Screen Manager: one-command setup for SteamOS (Desktop Mode, as your normal user).
#
#   ./setup.sh                                  # E-Ink + Pixel + launcher, asks before each change
#   ./setup.sh --eink-zip ~/Downloads/JSAUX-E-INK-V1.3-Installer.zip
#   ./setup.sh --only pixel,launcher            # skip the E-Ink part
#   ./setup.sh --agents --steam-shortcut        # also Claude/Codex badges and the Gaming Mode app
#   ./setup.sh --agents --agent-permissions full   # agents never ask (default: ask before risky tools)
#   ./setup.sh --dry-run                        # show what would happen, change nothing
#   ./setup.sh --yes                            # do not ask (for scripts / AI agents you trust)
#   ./setup.sh --no-takeover                    # install only; switch the panels over later
#   ./setup.sh --theme light                    # look of every Chaotic window: dark (default) / light / system
#
# Everything is installed under your home folder (no root, no sudo), so SteamOS updates do not
# remove it.  Nothing here uninstalls, stops or disables Decky Loader.  The JSAUX E-Ink daemon
# code is not included in this repo: it is imported from YOUR official installer zip (see
# COMPATIBILITY.md for the tested versions).
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
ONLY="eink,pixel,launcher"
EINK_ZIP=""
JSAUX_PAGE="https://jsaux.com/pages/steam-machine-faceplate-app-installation-guide"
AGENTS=0
PERMS="prompt_destructive"
SHORTCUT=0
DRY=0
YES=0
TAKEOVER=1
THEME=""

usage() { sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; }
while [ $# -gt 0 ]; do
    case "$1" in
        --only) shift; ONLY="$1" ;;
        --eink-zip) shift; EINK_ZIP="$1" ;;
        --agents) AGENTS=1 ;;
        --agent-permissions) shift; PERMS="$1" ;;
        --steam-shortcut) SHORTCUT=1 ;;
        --dry-run) DRY=1 ;;
        --yes|-y) YES=1 ;;
        --no-takeover) TAKEOVER=0 ;;
        --theme) shift; THEME="${1:-}"
            case "$THEME" in dark|light|system) ;; *) echo "--theme must be dark, light or system" >&2; exit 2 ;; esac ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
    shift
done

want() { case ",$ONLY," in *",$1,"*) return 0 ;; esac; return 1; }
say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
run() { echo "+ $*"; [ "$DRY" = 1 ] || "$@"; }
ask() {   # ask "question" -> 0 for yes
    [ "$YES" = 1 ] && return 0
    [ "$DRY" = 1 ] && { echo "(dry run: would ask) $1"; return 0; }
    printf '%s [y/N] ' "$1"
    read -r answer </dev/tty || answer=""
    case "$answer" in y|Y|yes|YES) return 0 ;; esac
    return 1
}

# -- preflight ------------------------------------------------------------------------------
say "Checking this machine"
[ "$(id -u)" -ne 0 ] || { echo "Run this as your normal user (not root / sudo)." >&2; exit 1; }
[ -x /usr/bin/python3 ] || { echo "/usr/bin/python3 not found" >&2; exit 1; }
command -v systemctl >/dev/null || { echo "systemd (systemctl --user) is required" >&2; exit 1; }
. /etc/os-release 2>/dev/null || true
echo "OS: ${PRETTY_NAME:-unknown} ${VERSION_ID:-}  (tested: see COMPATIBILITY.md)"
[ "${ID:-}" = "steamos" ] || echo "note: not SteamOS; it may still work on another systemd Linux."
/usr/bin/python3 -I -c 'import tkinter' 2>/dev/null || echo "note: tkinter missing: the launcher and E-Ink menu windows cannot open."
command -v rsvg-convert >/dev/null || echo "note: rsvg-convert missing: icons and Steam art are skipped."
if want eink && ! command -v bluetoothctl >/dev/null; then
    echo "note: bluetoothctl not found; the E-Ink faceplate needs Bluetooth."
fi

# -- E-Ink ----------------------------------------------------------------------------------
if want eink; then
    say "E-Ink faceplate (Bluetooth)"
    IMPORT="$HERE/chaotic-eink/tools/import_jsaux_zip.py"
    if ! /usr/bin/python3 -I -B "$IMPORT" --check >/dev/null 2>&1; then
        if [ -z "$EINK_ZIP" ]; then
            EINK_ZIP="$(ls -t "$HOME"/Downloads/JSAUX-E-INK-V*-Installer.zip 2>/dev/null | head -n 1 || true)"
        fi
        if [ -z "$EINK_ZIP" ] || [ ! -f "$EINK_ZIP" ]; then
            echo "Chaotic E-Ink needs the official JSAUX E-Ink installer zip:"
        echo "  $JSAUX_PAGE"
        echo "  -> \"JSAUX E-INK Program Package - Steam OS (V1.3)\""
            echo "Download it, then run: ./setup.sh --eink-zip ~/Downloads/JSAUX-E-INK-V1.3-Installer.zip"
            echo "(or skip the E-Ink part: --only pixel,launcher)"
            exit 3
        fi
        if [ "$DRY" = 1 ]; then
            run /usr/bin/python3 -I -B "$IMPORT" --dry-run "$EINK_ZIP"
        else
            /usr/bin/python3 -I -B "$IMPORT" "$EINK_ZIP"
        fi
    else
        echo "JSAUX files already imported and verified."
    fi
    if [ "$DRY" = 1 ]; then
        run "$HERE/chaotic-eink/install.sh" --dry-run || true
    else
        run "$HERE/chaotic-eink/install.sh"
    fi
    if [ "$TAKEOVER" = 1 ] && ask "Switch the E-Ink panel to Chaotic now? (stops the stock JSAUX E-Ink daemon; reversible with 'chaotic-eink handoff stock')"; then
        run "$HOME/.local/bin/chaotic-eink" handoff chaotic
    else
        echo "Skipped. Later: chaotic-eink handoff chaotic"
    fi
fi

# -- Pixel ----------------------------------------------------------------------------------
if want pixel; then
    say "Pixel faceplate (USB-C LED matrix)"
    if [ "$DRY" = 1 ]; then
        run "$HERE/chaotic-pixel/install.sh" --dry-run --enable
    else
        run "$HERE/chaotic-pixel/install.sh" --enable
    fi
    if [ "$TAKEOVER" = 1 ] && ask "Switch the Pixel panel to Chaotic now? (disables the stock JSAUX Pixel daemon; reversible with 'chaotic-pixel handback --confirm')"; then
        run "$HOME/.local/bin/chaotic-pixel" takeover --confirm || echo "takeover did not finish: is the Pixel plugged in? Retry later with: chaotic-pixel takeover --confirm"
    else
        echo "Skipped. Later: chaotic-pixel takeover --confirm"
    fi
fi

# -- launcher -------------------------------------------------------------------------------
if want launcher; then
    say "Chaotic Screen Manager (the launcher app)"
    run "$HERE/chaotic-launcher/install.sh"
fi

# -- optional: Claude Code / Codex ----------------------------------------------------------
if [ "$AGENTS" = 1 ]; then
    say "Claude Code / Codex: MCP tools and activity badges"
    echo "This adds entries to ~/.claude.json, ~/.claude/settings.json and ~/.codex/ (only our own entries; previews first)."
    want eink && run "$HOME/.local/bin/chaotic-eink" register --permissions "$PERMS" --dry-run || true
    want eink && run "$HOME/.local/bin/chaotic-eink" hooks install --dry-run || true
    want pixel && run "$HOME/.local/bin/chaotic-pixel" mcp_register --permissions "$PERMS" --dry-run || true
    want pixel && run "$HOME/.local/bin/chaotic-pixel" hooks_install --dry-run || true
    if ask "Apply these agent config changes?"; then
        want eink && run "$HOME/.local/bin/chaotic-eink" register --permissions "$PERMS"
        want eink && run "$HOME/.local/bin/chaotic-eink" hooks install
        want pixel && run "$HOME/.local/bin/chaotic-pixel" mcp_register --permissions "$PERMS" --confirm
        want pixel && run "$HOME/.local/bin/chaotic-pixel" hooks_install --confirm
        echo "Codex: open Codex, type /hooks, review the Chaotic entries and choose Trust (one time)."
    fi
fi

# -- optional: Gaming Mode shortcut ----------------------------------------------------------
if [ "$SHORTCUT" = 1 ] && want launcher; then
    say "Gaming Mode shortcut with library art"
    run "$HOME/.local/bin/chaotic-launcher" steam-shortcut install --dry-run
    if ask "Add 'Chaotic Screen Manager' to Steam? (Steam restarts for a few seconds; refused while a game runs or inside Gaming Mode)"; then
        run "$HOME/.local/bin/chaotic-launcher" steam-shortcut install
    fi
fi

say "Done"
if [ -n "$THEME" ]; then   # shared by every Chaotic window: ~/.config/chaotic/theme.json
    run env PYTHONPATH="$HERE/installer" /usr/bin/python3 -B -S -P -m chaotic_installer.theme set "$THEME" \
        || echo "note: the theme was not saved (every window stays dark)."
fi
[ "$DRY" = 1 ] && echo "(dry run: nothing was changed)"
echo "Open 'Chaotic Screen Manager' from the app menu, or run: chaotic-launcher"
echo "Health checks: chaotic-eink doctor  |  chaotic-pixel doctor"

# Manual setup

> Most people should use the guided installer instead: double-click **Install Chaotic** in this
> folder, or run `./install-gui.sh`.

Everything below is what `./setup.sh` does, one step at a time. Run it in **Desktop Mode** as
your normal user. No `sudo` is needed anywhere. Each command that changes something outside its
own folder has a `--dry-run` preview.

## 0. Before you start

- SteamOS 3.9 or newer, or another systemd Linux. [COMPATIBILITY.md](COMPATIBILITY.md) lists what has been tested.
- **E-Ink requires JSAUX E-Ink v1.3 for SteamOS.** Save `JSAUX-E-INK-V1.3-Installer.zip` in `~/Downloads/` and leave it zipped. The guided installer imports the files it needs. [Download the JSAUX E-Ink v1.3 ZIP](https://drive.usercontent.google.com/download?id=1V_KQPHf4B26ZxxHuSbOAzSUfw6BeHQ6w&export=download)
  Google Drive may ask you to confirm the download. [View the official file on Google Drive](https://drive.google.com/file/d/1V_KQPHf4B26ZxxHuSbOAzSUfw6BeHQ6w/view?usp=sharing)
- **Pixel only.** Select Pixel in the guided installer. No JSAUX download is required.
- Optional: `tkinter` (for the launcher and E-Ink menu windows), `rsvg-convert` (for icons and
  Steam art) and `qml6` with Qt WebEngine (for the photo album window; without it the album
  manager opens in your browser). All three are present on SteamOS.

```sh
git clone https://github.com/ChaoticSPARTAN1/chaotic-screen-manager.git ~/chaotic && cd ~/chaotic
```

## 1. E-Ink faceplate (Bluetooth)

```sh
python3 chaotic-eink/tools/import_jsaux_zip.py ~/Downloads/JSAUX-E-INK-V1.3-Installer.zip
./chaotic-eink/install.sh
chaotic-eink handoff chaotic         # Chaotic takes the panel (the stock E-Ink daemon is stopped, not removed)
chaotic-eink status                  # should say connected
```

- The first command copies JSAUX's daemon files out of your zip and checks each one. Nothing from the zip is run.
- To go back to the stock app: `chaotic-eink handoff stock`.
- To pair with a new panel: `chaotic-eink scan`, then `chaotic-eink connect`.

## 2. Pixel faceplate (USB-C)

```sh
./chaotic-pixel/install.sh --enable  # installs and starts the service (it waits until it owns the panel)
chaotic-pixel takeover --confirm     # Chaotic takes the panel from the stock Pixel daemon
chaotic-pixel get_status
```

To update an existing Pixel installation, open **Install Chaotic** in the new release folder
and select **Pixel**. The installer restarts the Pixel service and keeps your saved settings.
In the Pixel app, **Settings → Brightness range → Full panel range (0–100)** lets the brightness
slider reach hardware level 100.

To go back to the stock app: `chaotic-pixel handback --confirm`.

## 3. Chaotic Screen Manager (the launcher)

```sh
./chaotic-launcher/install.sh        # app menu entry "Chaotic Screen Manager", command chaotic-launcher
```

## 4. Optional: Gaming Mode shortcut with art

Steam must be idle (no game running), and this must run in Desktop Mode:

```sh
chaotic-launcher steam-shortcut install --dry-run
chaotic-launcher steam-shortcut install    # Steam restarts for a few seconds
```

This adds one shortcut, **Chaotic Screen Manager**, with a cover, wide capsule, hero, logo and icon (the files
are in [art/](art/)). If you'd rather not restart Steam, use Steam → *Add a Non-Steam Game* →
`~/.local/bin/chaotic-launcher`, and set the images from `art/` yourself.

## 5. Optional: Claude Code / Codex

These give your agents MCP tools for both screens, and show a small badge while an agent works or needs you:

```sh
chaotic-eink register --dry-run && chaotic-eink register
chaotic-eink hooks install --dry-run && chaotic-eink hooks install
chaotic-pixel mcp_register --dry-run && chaotic-pixel mcp_register --confirm
chaotic-pixel hooks_install --dry-run && chaotic-pixel hooks_install --confirm
```

- Only Chaotic's own entries are added to `~/.claude.json`, `~/.claude/settings.json` and `~/.codex/`. Your other settings are left exactly as they are.
- Codex needs a one-time trust: open Codex, type `/hooks`, review the Chaotic entries, and choose *Trust*.

## 6. Optional: light or dark

Every Chaotic window is dark unless you choose otherwise. The choice is shared by all of them and
saved in `~/.config/chaotic/theme.json` (`dark`, `light`, or `system` to follow Desktop Mode's
colour scheme). Gaming Mode always uses dark.

```sh
./setup.sh --only launcher --theme light     # or: PYTHONPATH=installer python3 -m chaotic_installer.theme set light
```

## Checking and removing

```sh
chaotic-eink doctor
chaotic-pixel doctor
./uninstall.sh --dry-run
./uninstall.sh            # --purge also deletes settings
```

## Removing Decky afterwards (optional)

Chaotic never touches Decky Loader. If you want Decky gone:

1. Run `chaotic-eink decky-preflight` and `chaotic-pixel decky_preflight`. Both must report it is safe.
2. Remove Decky yourself, the normal way.

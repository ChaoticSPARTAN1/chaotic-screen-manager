# Set it up with an AI agent

Paste the prompt below into **Claude Code** (or Codex or another coding agent) running on the
SteamOS machine, in Desktop Mode, inside the folder where you cloned this repository. The agent
does the work and asks you before every change that matters.

---

```text
Set up "Chaotic Screen Manager" from this repository on my SteamOS machine.
Follow SETUP.md, and use ./setup.sh where it fits.

Rules (do not break any of these):
1. Never uninstall, stop, disable or modify Decky Loader or anything under ~/homebrew.
2. Never use sudo or root, and never write outside my home folder.
3. Run every step with --dry-run first, show me what it will change, and wait for my OK.
   That applies especially to: taking over a panel from the stock JSAUX app,
   ~/.claude.json, ~/.claude/settings.json, ~/.codex/*, and Steam's shortcuts.vdf.
4. Do not restart or shut down Steam unless I say yes in this conversation, and never while
   a game is running. The Steam shortcut step must run in Desktop Mode.
5. Do not run test images or experiments on the E-Ink panel unless I'm watching and say so.
   When you're done, leave each panel on its normal dashboard.
6. Don't edit the files under chaotic-eink/upstream/ by hand. They come from JSAUX's zip via
   chaotic-eink/tools/import_jsaux_zip.py and are verified by fingerprint.
7. If anything fails, stop and tell me what failed with the exact error. Don't work around a
   safety check.

Steps:
a. Check the machine: SteamOS version, /usr/bin/python3, tkinter, rsvg-convert, Bluetooth.
   Compare with COMPATIBILITY.md and tell me about any differences.
b. Ask me which faceplates I have (E-Ink, Pixel, or both).
c. E-Ink: find the official JSAUX E-Ink installer zip (usually ~/Downloads/JSAUX-E-INK-V*-Installer.zip).
   If it's missing, ask me to save JSAUX-E-INK-V1.3-Installer.zip (SteamOS v1.3) in Downloads from
   https://drive.usercontent.google.com/download?id=1V_KQPHf4B26ZxxHuSbOAzSUfw6BeHQ6w&export=download
   then import it with chaotic-eink/tools/import_jsaux_zip.py.
   If the import is refused, stop: that JSAUX version hasn't been tested.
d. Run ./setup.sh --dry-run with the right --only and --eink-zip options. Show me the output,
   then run it for real with my OK.
e. Ask whether I want the Gaming Mode shortcut (--steam-shortcut) and the Claude Code / Codex
   badges and tools (--agents). Do each only after showing the dry run and getting my OK.
f. Verify: chaotic-eink status, chaotic-eink doctor, chaotic-pixel get_status,
   chaotic-pixel doctor. Open the launcher (chaotic-launcher) and confirm the screen tiles say Connected.
g. Give me a short summary: what's installed, what each panel shows, and how to undo it
   (./uninstall.sh).
```

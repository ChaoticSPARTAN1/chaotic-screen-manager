# Chaotic E-Ink — operations (plain steps)

## Switch the panel to Chaotic

1. Close the "JSAUX E-INK" window if it is open.
2. App menu → right-click **Chaotic E-Ink** → **Use Chaotic for the panel**
   (or in a terminal: `chaotic-eink handoff chaotic`).
3. Open **Chaotic E-Ink**. It should say *Connected*; the panel refreshes within a minute.
4. To go back (only while the JSAUX app is still installed): right-click →
   **Give the panel back to the JSAUX app** (`chaotic-eink handoff stock`).

## Gaming Mode shortcut (the Chaotic menu)

Most people need nothing here: the **Chaotic Screen Manager** shortcut (made by
`chaotic-launcher steam-shortcut install` or the guided installer) opens this menu from its
E-Ink tile. A separate E-Ink-only shortcut is optional:

In Desktop Mode open Steam → *Games* → *Add a Non-Steam Game*
→ tick **Chaotic E-Ink** → *Add*. Then right-click it → *Properties* → *Launch options*:
`--menu`. In Gaming Mode, start it like a game.

Scripted alternative (needs the user's OK; **run it from Desktop Mode** — it refuses inside a
Gaming Mode session, because `steam -shutdown` would end that session; it stops Steam only
if Steam is running and restarts it only in that case; `steam-shortcut uninstall` also
removes the grid art and the `game_exclude_appids` entry):
`chaotic-eink steam-shortcut install --dry-run` (shows the entry, writes nothing), then
`chaotic-eink steam-shortcut install`.

**If the menu says "keyboard mode"** (controller focus is not observable under gamescope):
Steam → the shortcut → *Controller settings* → pick the *Keyboard (WASD) and Mouse* /
arrow-keys template, bind D-pad → arrow keys, A → Enter, B → Esc.

Menu: D-pad/arrows move, A/Enter selects, B/Esc goes back (closes on the home page).

## Refresh rate

- Default: stock cadence (clock/dashboard/performance every minute, weather 4 h, calendar 12 h).
- Menu → *In-game options*: "Refresh every …" (live screens) and "in game: every …".
- Fast mode (as fast as Bluetooth allows, ~1 frame per 10–20 s today; identical frames are
  skipped): menu toggle, `chaotic-eink refresh-rate fast`, or MCP `eink_set_refresh mode=fast`.
- Back to normal: `chaotic-eink refresh-rate scheduled --interval 60`.

## Agent badge

Claude/Codex activity shows as a small pill next to the battery icon in the status bar
(WORKING / NEEDS INPUT / DONE); your screen stays up. Off: menu → *In-game options* → *Agent badge*, or
`chaotic-eink config set agent.badge=false`. Position: `agent.badge_position=status|top-left|top-right|bottom-left|bottom-right`.
The stock AI Agent screen gets no status-bar pill: its clock sits there, and the screen shows the
agent state in full anyway (corner positions still apply).

Codex hooks need a one-time trust: start Codex, open `/hooks`, review the Chaotic E-Ink
entries, choose *Trust*.

## Battery icon

Drawn by the stock code, so it looks exactly like stock. It shows `--` while the panel is not
connected, like stock, and also when the panel's most recent frame reply reported 0 (firmware
"unknown"), but only for 10 minutes after that reply (`UNKNOWN_FOR_SEC` in `battery.py`); after that
the normal reading applies again. Stock keeps an old cached value instead.

No charging bolt: the panel reports no charging state. Its only battery data is one percentage
byte (in the info reply and in its Bluetooth advert); there is no charging flag, no Bluetooth
battery service, and this machine has no power-supply entry for it. Stock V1.3 never draws its bolt
either (it forces charging to off). So no bolt is shown and there is no setting for one.

The percentage comes from the panel firmware as-is. On this panel it moves in 10 % steps (100, then
90, sometimes flipping between the two at the edge). Chaotic does not round or change it. The raw
value is logged to `~/.local/state/chaotic-eink/battery.jsonl` whenever it changes, and at most once
every 10 minutes while it stays the same.

## Before uninstalling Decky (the user does the Decky step)

1. `chaotic-eink decky-preflight` — must say `"safe_to_remove_decky": true`.
2. If it lists `stock_settings_backup`: `chaotic-eink decky-preflight --backup`.
3. If the JSAUX **Pixel** app will also be removed: run `chaotic-pixel adopt-codex` first
   (Codex currently lives inside the Pixel app's folder).
4. Decky "uninstall" keeps the stock apps working; "wipe" removes them. Prefer running
   "Uninstall JSAUX E-INK" first if you wipe.
5. After: `systemctl --user is-active chaotic-eink-daemon` → `active`; `chaotic-eink status`
   connected; `chaotic-eink refresh` updates the panel.
6. After a wipe without the JSAUX uninstaller: `chaotic-eink doctor --fix --retire-stock`.

## Health

`chaotic-eink status` / `chaotic-eink doctor` / the menu's home page show attention items
(runtime healed or degraded, private Python in use, two daemons, upstream update, …).
`chaotic-eink doctor --fix` repairs units, wrappers and installed files from the
installed pristine copy (no repo needed).

## Rollback

| Situation | Do |
|---|---|
| Chaotic misbehaves, stock still installed | `chaotic-eink handoff stock` |
| CLI unusable, stock still installed | `systemctl --user disable --now chaotic-eink-daemon; rm ~/.config/chaotic-eink/OWNER_CHAOTIC; systemctl --user start jsaux-eink-daemon` |
| Remove Chaotic | `./uninstall.sh --dry-run`, then `./uninstall.sh` (keeps config unless `--purge`) |
| A Chaotic screen misbehaves | `chaotic-eink screens clear; chaotic-eink rotation on --stock-order` |
| Hooks problem | `chaotic-eink hooks uninstall` |

# Upstream tracking

Baseline: **JSAUX PIXEL V1.3, build `20261103-v1.3`** (`baseline/CURRENT`, fingerprints in
`baseline/V1.3/`, produced read-only by `fingerprint.py` on 2026-11-14). `baseline/V1.3/release.json`
keeps only the identifying fields (product, version, build, package) of the package's release metadata.

## What of ours follows upstream

From the public JSAUX-PIXEL 1.2.0 repository (`fb46dc8`, MIT):

| Ours | Upstream (JSAUX-PIXEL @ `fb46dc8`, MIT) | Type |
|---|---|---|
| `src/chaotic_pixel/protocol/dy_frame.py` | `protocols/usb/dy_frame.py` | fork, body unchanged (`patches/dy_frame.diff` = header only) |
| `src/chaotic_pixel/protocol/transport.py` | `protocols/usb/transport.py` | fork, pyserial replaced by `serial_posix` (`patches/transport.diff`) |
| `src/chaotic_pixel/data/steam.py` | `decky-plugin/main.py` context scan | informed by (behaviour only, own code: manifest title, localconfig.vdf playtime, session baseline), extended to V1.3 behaviour (all libraries, shortcuts) |
| `src/chaotic_pixel/gfx/gif.py` | `decky-plugin/backend/matrix_api.py` | informed by |

From the closed JSAUX PIXEL V1.3 package (no software licence in the package):

| Ours | Upstream (V1.3 package) | Type |
|---|---|---|
| `src/chaotic_pixel/data/gamescope_frames.py` | `refresh/jsaux_fps_wayland.py`, `gamescope_socket()` in `refresh/jsaux-game-fps.py` | written for Chaotic against the Wayland wire spec and gamescope's `protocol/gamescope-control.xml` (BSD-2-Clause); follows the V1.3 approach (socket-alias check, per-app query), no V1.3 code; results checked against V1.3 |
| screens, FPS, weather, hw limits | closed daemon behaviour | own implementation, checked against fingerprints and (later) captures |

## Deliberate differences from stock

* Codex usage (`data/codex_quota.py`) is not derived from V1.3: it is written from the public Codex
  formats (openai/codex, Apache-2.0) and only fills the same five `/v1/aiagent` payload fields. Its
  own rules: `auth.json` is never written; the 5 h / 7 d figures come from the usage window nearest
  each length; a thread counts while its writer lock is held or it was active in the last
  10 minutes; token figures are usage inside each window, measured from the `token_count` event
  timestamps; no Codex process check.
* FPS: implemented sources, each with an off-switch (`data/fps.py`): a fresh MangoHud CSV log of
  the game process; X Present "frame shown" notices on the game's windows (`data/xpresent.py`);
  in Gaming Mode, gamescope's per-app frame statistics asked over the `gamescope_control` Wayland
  protocol, read-only (`data/gamescope_frames.py`); and, with no game running, the display refresh
  rate as the fallback. The mangoapp SysV queue and the gamescope stats FIFO are never read (they
  belong to Steam's overlay).
* Weather condition words (`Clear`, `Partly cloudy`, `Overcast`...) are our table; they must be
  checked against the stock `:39054 weather.currentKind` values in the parity pass.
* Agent activity is a badge only (design rule), never a full-panel takeover.
* Default ambient border is **off** until the capture shows whether stock draws one (stock setting
  says `enabled: true`).

## Parity status per screen

No stock frame capture exists yet. Every screen is **"not yet compared"**: layouts
are original, sized for the 64x54 panel, and will be adjusted against `tests/golden/stock-v1.3/`
once stock frames are captured. Free text (game titles, condition words) uses the 5x7 bitmap font with NFKD folding;
a Pango rasteriser (`textraster.py`) is not built yet.

## Codex hooks schema (checked 2026-11-14 against the installed 0.162.1 binary)

`strings` of the binary show `hooks.json`, an internally tagged `HookHandlerConfig` with a
`command` variant whose fields are `command`, `commandWindows`, `timeout`, `async`,
`statusMessage`, and `matcher` on the group. We write the same shape as Claude Code
(`{"hooks": {"<Event>": [{"matcher"?: "*", "hooks": [{"type": "command", "command": ..., "timeout": 5}]}]}}`)
and do **not** set `async` (its meaning is unconfirmed; our hook detaches by itself). The exact file
schema is still to be confirmed against a running Codex (`hooks status` after the user's one-time
review of the hooks in the Codex TUI).

## Workflow

1. `upstream/check.sh` (or `chaotic-pixel upstream_status --check`): compares the public repo's
   `main` (git ls-remote, read-only) with `fb46dc8` and the guide page's offered version with
   `baseline/CURRENT`. Exit 1 = something to review.
2. New package: download the zip, never run it; `python3 -I upstream/fingerprint.py --package <zip>
   --out /tmp/fp-new`, then `upstream/fingerprint.py --diff baseline/V1.3 /tmp/fp-new --report
   reviews/<date>-<version>.md`.
3. Integrate: protocol/safety constants first (with tests); every new route, RPC, settings key or
   enum value gets an entry in `stock_surface_map.json` (`tests/test_upstream.py` fails until it does).
4. After the Decky uninstall the official installer cannot run (it requires `plugin_loader`), so
   the stock fallback stays at V1.3 unless the Decky-free procedure in `stock-install-nodecky.md` is used.

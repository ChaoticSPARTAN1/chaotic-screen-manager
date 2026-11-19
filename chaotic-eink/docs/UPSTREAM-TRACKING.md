# Upstream tracking

Two signals: a local mirror of JSAUX's public E-Ink repository (head `deaac85`, 1.2) and the
jsaux.com package (V1.3, ahead of the repo). This is a maintainer workflow: the mirror and its
update script are not part of this repository, and the check step is skipped when they are
missing.

1. **Check** (weekly via `chaotic-eink-maint.timer`, or `chaotic-eink upstream check`):
   runs the maintainer's mirror update script (`update-jsaux-sources.sh`, kept next to the
   mirrors, not shipped here; it fast-forwards them), parses only the new-commit lines and the "E-INK: offered Vx.y" value, compares
   with *our* `upstream/UPSTREAM.json`, writes `~/.local/state/chaotic-eink/upstream.json`
   and raises an attention item on change.
2. **Stage** a downloaded installer zip: `chaotic-eink upstream stage ~/Downloads/<zip>`
   verifies every `SHA256SUMS` entry, extracts the payload into a new staging dir (nothing
   is executed) and writes `upstream-review-<version>.md` there: per-file changes, full diffs
   of `eink_daemon.py`/`eink_display.py`/`ble_lease.py`/`daemon_client.py`, added/removed
   RPCs and public `EInkCore` methods, URLs / `pkexec` / `sudo` / `/etc/` / font paths, wheel
   changes, and the **contract check** (`chaotic_eink/contracts.py`, ast-only).
3. **Review** (`chaotic-eink upstream diff`), then **adopt** (`chaotic-eink upstream adopt`):
   refuses unless the contract check passes; regenerates `upstream/`, `vendor/`,
   `UPSTREAM.json`, `wheels.lock.json` (h11 replacement re-applied). Then
   `./run_tests.sh`, `./install.sh`, a dry-run check, then a live check with someone watching the panel. Commit the adoption alone ("upstream: adopt JSAUX E-INK Vx.y");
   overlay fixes go in separate commits.

The contract (symbols the overlay touches, BLE touchpoints inside guarded methods, font
paths only inside the three patched getters, send-path audit for MCP job tools) is tested
on every run of the suite (`tests/test_upstream_and_static.py`, `tests/test_mcp.py`).
Never auto-adopt.

The official JSAUX installer only runs while Decky is installed; after Decky is gone,
`upstream stage` is the only intake.

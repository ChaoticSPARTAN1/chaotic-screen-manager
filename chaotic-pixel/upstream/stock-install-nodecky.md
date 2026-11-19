# Installing a newer stock JSAUX PIXEL fallback without Decky (manual, a person present)

Only if you want new stock binaries as the fallback. Chaotic Pixel does not need it. Never automated.

1. Fingerprint the package first (nothing is executed):
   `python3 -I upstream/fingerprint.py --package <zip> --out /tmp/fp-new` and the `--diff` report.
   If `release.json` says `hardwareFirmwareChanged`, stop and tell the user.
2. Derive a file-by-file copy list from that version's `install-matrixlink.sh`, leaving out the
   Decky plugin copy and every `plugin_loader` line (V1.3: `:127-129`, `:305`, `:316`, `:370-379`,
   `:416-431`, `:463`, `:484-486`) and the root-owned mangoapp drop-in. Commit the list under
   `upstream/reviews/`.
3. Root ownership left by the pkexec V1.3 installer: `~/.local/lib` is `root:root`, so
   `~/.local/lib/jsaux-matrixlink` is updated **in place** (`rsync` into it), never renamed or
   replaced; root-owned files in `~/.local/bin` are replaced by unlink + copy.
4. Back up the current stock tree by copying (never moving) to
   `~/.local/share/chaotic-pixel/import/stock-<old>/bin-backup/`.
5. Chaotic keeps the panel throughout (no hand-back needed). Copy, `systemctl --user daemon-reload`,
   `chaotic-pixel stock_fallback_check`, supervised capture if renderers changed, hand-back drill,
   `chaotic-pixel takeover --confirm`, re-snapshot stock settings, `chaotic-pixel doctor`.

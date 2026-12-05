# Compatibility (tested versions)

`compat.json` is the machine-readable version of this page. The setup scripts read it, and it
must be updated whenever a new JSAUX package is adopted.

| Component | Version | Tested | Notes |
|---|---|---|---|
| SteamOS | 3.9.5 (build 20261023.100) | 2026-11-15 | Valve Steam Machine; Steam's Deck UI and Desktop Mode |
| JSAUX E-Ink package | [JSAUX-E-INK-V1.3-Installer.zip](https://drive.usercontent.google.com/download?id=1V_KQPHf4B26ZxxHuSbOAzSUfw6BeHQ6w&export=download) (SteamOS v1.3), sha256 `c28c02b6…4a47ca` | 2026-11-15 | **Required.** Imported at setup by `chaotic-eink/tools/import_jsaux_zip.py` |
| JSAUX PIXEL package | `JSAUX-PIXEL-V1.3-Installer.zip` (V1.3, build 20261103-v1.3), sha256 `27766b6b…5e95b` | 2026-11-15 | Not needed by Chaotic Pixel; tested side by side and for hand-off |
| JSAUX-PIXEL source (MIT) | 1.2.0, commit `fb46dc8` | 2026-11-15 | Protocol code derived from it (`chaotic-pixel/NOTICE`) |
| Chaotic Screen Manager | 0.2.0 (E-Ink 0.1.0 · Pixel 0.1.5 · Launcher 0.2.0 · Installer 0.2.0) | 2026-11-15 | Pixel brightness and System Monitor text tested on 2026-12-05. |

## When JSAUX releases a new version

**Where to get it:** JSAUX's [Steam Machine faceplate app page](https://jsaux.com/pages/steam-machine-faceplate-app-installation-guide)
offers "JSAUX E-INK Program Package - Steam OS (V1.3)". Chaotic needs only that E-Ink package.

**Users:** if `import_jsaux_zip.py` refuses your zip, that version hasn't been tested yet.
Keep using the tested zip (JSAUX's site usually keeps older installers), or wait for a Chaotic
update that lists the new version.

**Maintainers:**

1. Stage the new zip: `chaotic-eink upstream stage <zip>`. It is verified against the package's own `SHA256SUMS`.
2. Read the generated review: changed RPC methods, settings and modules.
3. Adopt it with `chaotic-eink upstream adopt`. This rewrites `chaotic-eink/upstream/UPSTREAM.json` with the new file fingerprints.
4. Run `./chaotic-eink/run_tests.sh` and `./chaotic-eink/install.sh`, then do a live check on real hardware with someone watching the panel.
5. Add the new package to `compat.json` and to the table above: version, zip sha256, date, `"status": "tested"`.

For PIXEL, `chaotic-pixel/upstream/check.sh` reports when the public JSAUX-PIXEL repo or the
jsaux.com package changes.

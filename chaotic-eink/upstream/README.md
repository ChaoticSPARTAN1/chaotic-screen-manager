# upstream/ (filled at setup)

JSAUX's E-Ink daemon files go here. They are not part of this repository: run

    python3 chaotic-eink/tools/import_jsaux_zip.py ~/Downloads/JSAUX-E-INK-V1.3-Installer.zip

(or `./setup.sh`), which copies them out of your official JSAUX installer zip and checks each
file against `UPSTREAM.json`. See ../NOTICE.md and ../../COMPATIBILITY.md.

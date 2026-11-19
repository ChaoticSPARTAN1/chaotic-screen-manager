#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Fill chaotic-eink/upstream/ from YOUR copy of the official JSAUX E-Ink installer zip.

Chaotic E-Ink runs on JSAUX's own daemon code.  The public Chaotic repository does not
redistribute that code: you download the installer zip from JSAUX ("JSAUX E-INK Program Package -
Steam OS" on https://jsaux.com/pages/steam-machine-faceplate-app-installation-guide;
you need the faceplate anyway), and this script copies exactly the files Chaotic uses out of it.

    python3 chaotic-eink/tools/import_jsaux_zip.py ~/Downloads/JSAUX-E-INK-V1.3-Installer.zip
    python3 chaotic-eink/tools/import_jsaux_zip.py --check     # is upstream/ complete?

Safety: stdlib only, nothing from the zip is executed, every file is checked against the
SHA-256 recorded in upstream/UPSTREAM.json for the tested JSAUX version (compat.json lists the
tested versions).  A zip that does not match is refused and nothing is written.  Paths are taken
from UPSTREAM.json only (never from the zip), so a crafted zip cannot write elsewhere.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPSTREAM = HERE.parent / "upstream"
MANIFEST = UPSTREAM / "UPSTREAM.json"
COMPAT = HERE.parent.parent / "compat.json"
PAYLOAD = "payload/jsaux-eink-display/"
# Limits checked from the zip's directory BEFORE anything is decompressed.  The largest JSAUX file
# is ~350 KB and none compresses better than ~6:1, so these leave plenty of room.
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_COMPRESS_RATIO = 100


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def load_manifest() -> dict:
    doc = json.loads(MANIFEST.read_text())
    local = set(doc.get("local_additions") or [])
    return {rel: digest for rel, digest in doc["files"].items() if rel not in local}


DOWNLOAD_PAGE = "https://jsaux.com/pages/steam-machine-faceplate-app-installation-guide"


def download_hint() -> str:
    """Where to get the zip: JSAUX's Steam Machine faceplate app page (also in compat.json)."""
    names = [v.get("download_name") for v in tested_versions() if v.get("download_name")]
    pages = [v.get("download_page") for v in tested_versions() if v.get("download_page")]
    what = f'"{names[-1]}"' if names else "the E-Ink SteamOS package"
    return f"Download {what} from {pages[-1] if pages else DOWNLOAD_PAGE}"


def tested_versions() -> list[dict]:
    try:
        return json.loads(COMPAT.read_text()).get("jsaux_eink", [])
    except (OSError, ValueError):
        return []


def missing_files(files: dict) -> list[str]:
    bad = []
    for rel, digest in sorted(files.items()):
        p = UPSTREAM / rel
        if not p.is_file() or sha256_file(p) != digest:
            bad.append(rel)
    return bad


def package_root(archive: zipfile.ZipFile) -> str:
    """The folder holding SHA256SUMS (e.g. 'JSAUX-E-INK-V1.3-Installer/')."""
    for name in archive.namelist():
        if name.endswith("SHA256SUMS") and name.count("/") <= 1:
            return name[: -len("SHA256SUMS")]
    raise SystemExit("this does not look like a JSAUX installer zip (no SHA256SUMS at its root)")


def member_problem(info: zipfile.ZipInfo) -> str | None:
    """Why ``info`` must not be decompressed (too large / zip-bomb ratio), or None."""
    if info.file_size > MAX_MEMBER_BYTES:
        return f"too large ({info.file_size} bytes)"
    if info.file_size > 1024 * 1024 and info.file_size > MAX_COMPRESS_RATIO * max(info.compress_size, 1):
        return f"suspicious compression ratio ({info.file_size} from {info.compress_size} bytes)"
    return None


def import_zip(zip_path: Path, *, dry_run: bool = False) -> int:
    files = load_manifest()
    zip_sha = sha256_file(zip_path)
    known = {v["zip_sha256"]: v for v in tested_versions()}
    tag = known.get(zip_sha)
    print(f"zip: {zip_path.name}  sha256 {zip_sha[:16]}…  "
          + (f"(tested: JSAUX E-Ink {tag['version']}, {tag['date']})" if tag else "(not in compat.json)"))
    data: dict[str, bytes] = {}
    problems = []
    with zipfile.ZipFile(zip_path) as archive:
        root = package_root(archive)
        names = set(archive.namelist())
        for rel, digest in sorted(files.items()):
            member = root + PAYLOAD + rel
            if member not in names:
                problems.append(f"missing in zip: {rel}")
                continue
            too_big = member_problem(archive.getinfo(member))
            if too_big:
                problems.append(f"{too_big}: {rel}")
                continue
            with archive.open(member) as fh:
                blob = fh.read(MAX_MEMBER_BYTES + 1)
            if len(blob) > MAX_MEMBER_BYTES or sha256_bytes(blob) != digest:
                problems.append(f"different from the tested version: {rel}")
                continue
            data[rel] = blob
    if problems:
        print("\nREFUSED: this zip is not the JSAUX version Chaotic was tested with. Nothing was written.")
        for p in problems[:15]:
            print("  -", p)
        print("\nTested versions:")
        for v in tested_versions():
            print(f"  - {v['package']} (JSAUX E-Ink {v['version']}), sha256 {v['zip_sha256']}")
        print(download_hint())
        print("\nIf JSAUX released a newer version, check the project page for an update of Chaotic,\n"
              "or see COMPATIBILITY.md for how a maintainer adopts a new version.")
        return 2
    if dry_run:
        print(f"ok: all {len(data)} files match; --dry-run, nothing written")
        return 0
    for rel, blob in data.items():
        out = UPSTREAM / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(blob)
    print(f"imported {len(data)} files into {UPSTREAM}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("zip", nargs="?", type=Path, help="JSAUX-E-INK-V<version>-Installer.zip")
    ap.add_argument("--check", action="store_true", help="only report whether upstream/ is complete")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    files = load_manifest()
    if a.check or a.zip is None:
        bad = missing_files(files)
        if bad:
            print(f"upstream/ incomplete: {len(bad)} of {len(files)} JSAUX files missing or different")
            print(download_hint())
            print("then run: python3 chaotic-eink/tools/import_jsaux_zip.py <JSAUX-E-INK-V1.3-Installer.zip>")
            return 1
        print(f"upstream/ complete ({len(files)} JSAUX files verified)")
        return 0
    if not a.zip.is_file():
        print(f"not found: {a.zip}\n{download_hint()}", file=sys.stderr)
        return 1
    return import_zip(a.zip, dry_run=a.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())

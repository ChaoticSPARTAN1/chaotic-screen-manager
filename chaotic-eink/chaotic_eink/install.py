# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Copy the repo into the installed layout.  Stdlib only.

``install.sh`` is a thin wrapper around ``python3 -m chaotic_eink.install``.  It copies
(never symlinks), never deletes config or state, never enables or starts a unit, never
creates the ownership flag, never installs the stock-unit drop-in and never touches a
shared global file.  ``--dry-run`` lists what would be written; ``--prefix`` relocates
everything under a scratch prefix (``CHAOTIC_EINK_HOME``).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from . import __version__, paths

APP_PARTS = ("upstream", "chaotic_eink", "templates")


def _ignore(directory, names):
    return [n for n in names if n == "__pycache__" or n.endswith(".pyc") or n == "py_modules"]


def _copytree(src: Path, dst: Path) -> None:
    tmp = dst.with_name(dst.name + ".new")
    if tmp.exists():
        shutil.rmtree(tmp)
    shutil.copytree(src, tmp, ignore=_ignore)
    old = dst.with_name(dst.name + ".old")
    if dst.exists():
        if old.exists():
            shutil.rmtree(old)
        os.rename(dst, old)
    os.rename(tmp, dst)
    if old.exists():
        shutil.rmtree(old)


def upstream_members(src: Path) -> list[str]:
    """What gets installed from upstream/: the files UPSTREAM.json lists, the manifest and README.md.

    Anything else a user drops into upstream/ stays out of the installed import path.  Listed
    files that are missing (not imported yet) or are symlinks are skipped; a path that tries to
    leave the folder is refused.
    """
    doc = json.loads((src / "UPSTREAM.json").read_text())
    wanted = ["UPSTREAM.json", "README.md", *sorted(doc.get("files") or {})]
    out = []
    for rel in wanted:
        parts = Path(rel).parts
        if not rel or Path(rel).is_absolute() or ".." in parts:
            raise SystemExit(f"UPSTREAM.json lists an unsafe path: {rel!r}")
        path = src / rel
        if path.is_symlink() or not path.is_file() or rel in out:
            continue
        out.append(rel)
    return out


def _copy_upstream(src: Path, dst: Path) -> None:
    tmp = dst.with_name(dst.name + ".new")
    if tmp.exists():
        shutil.rmtree(tmp)
    for rel in upstream_members(src):
        target = tmp / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / rel, target)
    tmp.mkdir(parents=True, exist_ok=True)
    old = dst.with_name(dst.name + ".old")
    if dst.exists():
        if old.exists():
            shutil.rmtree(old)
        os.rename(dst, old)
    os.rename(tmp, dst)
    if old.exists():
        shutil.rmtree(old)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def version_string(repo: Path) -> str:
    try:
        described = subprocess.run(["git", "-C", str(repo), "describe", "--always", "--dirty"],
                                   capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        described = ""
    return f"{__version__} ({described or 'no-git'}) upstream 1.3\n"


def integrity_roots() -> list[Path]:
    share = paths.share_dir()
    return [paths.upstream_dir(), share / "app/chaotic_eink", paths.fonts_dir(), paths.templates_dir(),
            paths.pure_dir(), paths.lock_file(), paths.python_runtime_lock(), paths.wheelhouse_dir()]


def manifest_entries() -> dict[str, str]:
    """relpath (from share dir) -> sha256 for every integrity-checked installed file."""
    share = paths.share_dir()
    out = {}
    for root in integrity_roots():
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []
        for file in files:
            if "__pycache__" in file.parts or file.name == "chaotic-eink.png" and file.parent == paths.upstream_dir() / "assets":
                continue
            rel = str(file.relative_to(share))
            if rel.startswith("wheelhouse/") and not rel.startswith("wheelhouse/cp"):
                continue  # py3/ and fetched natives are not vendored
            out[rel] = _sha(file)
    return out


def _vendored_wheel_rels(repo: Path) -> set[str]:
    return {f"wheelhouse/{p.parent.name}/{p.name}" for p in (repo / "vendor/wheelhouse").glob("cp*/*.whl")}


def write_pristine(repo: Path) -> tuple[Path, Path]:
    share = paths.share_dir()
    entries = manifest_entries()
    vendored = _vendored_wheel_rels(repo)
    entries = {k: v for k, v in entries.items() if not k.startswith("wheelhouse/") or k in vendored}
    install_abi = "cp%d%d" % sys.version_info[:2]
    keep_abis = {install_abi, "cp314"}
    zip_path, manifest = paths.pristine_zip(), paths.pristine_manifest()
    tmp = zip_path.with_suffix(".zip.new")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as archive:
        for rel in sorted(entries):
            if rel.startswith("wheelhouse/") and rel.split("/")[1] not in keep_abis:
                continue
            archive.write(share / rel, rel)
    os.replace(tmp, zip_path)
    manifest.write_text("".join(f"{sha}  {rel}\n" for rel, sha in sorted(entries.items())))
    return zip_path, manifest


def plan(repo: Path, *, units: bool) -> list[str]:
    from . import templating
    share = paths.share_dir()
    lines = [f"copy {repo / part} -> {paths.app_dir() / part}"
             + (" (only the files UPSTREAM.json lists)" if part == "upstream" else "") for part in APP_PARTS]
    lines += [f"copy {repo / 'vendor/fonts'} -> {paths.fonts_dir()}",
              f"copy {repo / 'vendor/wheelhouse'} -> {share / 'wheelhouse'} (cp* only, py3/ kept)",
              f"copy {repo / 'vendor/pure'} -> {paths.pure_dir()}",
              f"copy {repo / 'vendor/wheels.lock.json'} -> {paths.lock_file()}",
              f"copy {repo / 'vendor/python-runtime.lock'} -> {paths.python_runtime_lock()}",
              f"write {paths.app_dir() / 'VERSION'}, {paths.pristine_zip()}, {paths.pristine_manifest()}",
              f"mkdir {paths.config_dir()} {paths.state_dir()} (kept if present)"]
    for path in templating.expected_files(units=units, root=repo / "templates"):
        lines.append(f"write {path}")
    for path in templating.icon_files(root=repo / "templates"):
        lines.append(f"write {path}")
    lines.append("NOT done by install: enable/start units, OWNER_CHAOTIC flag, stock drop-in, "
                 "~/.claude*, ~/.codex*, shortcuts.vdf")
    return lines


def install(repo: Path, *, units: bool = True, dry_run: bool = False) -> list[str]:
    from . import templating
    repo = Path(repo).resolve()
    actions = plan(repo, units=units)
    if dry_run:
        return actions
    share, app = paths.share_dir(), paths.app_dir()
    app.mkdir(parents=True, exist_ok=True)
    for part in APP_PARTS:
        (_copy_upstream if part == "upstream" else _copytree)(repo / part, app / part)
    _copytree(repo / "vendor/fonts", paths.fonts_dir())
    (paths.upstream_dir() / "assets").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(repo / "templates/chaotic-eink.png", paths.upstream_dir() / "assets/chaotic-eink.png")
    for abi_dir in sorted((repo / "vendor/wheelhouse").glob("cp*")):
        target = share / "wheelhouse" / abi_dir.name
        target.mkdir(parents=True, exist_ok=True)
        for wheel in abi_dir.glob("*.whl"):
            dest = target / wheel.name
            if not dest.exists() or _sha(dest) != _sha(wheel):
                shutil.copyfile(wheel, dest)
    _copytree(repo / "vendor/pure", paths.pure_dir())
    shutil.copyfile(repo / "vendor/wheels.lock.json", paths.lock_file())
    shutil.copyfile(repo / "vendor/python-runtime.lock", paths.python_runtime_lock())
    (app / "VERSION").write_text(version_string(repo))
    (app / "INSTALL.json").write_text(json.dumps({"units": units, "installed_at": time.time(),
                                                  "repo": str(Path(repo).resolve())}) + "\n")
    for directory in (paths.config_dir(), paths.state_dir(), paths.jobs_dir(), paths.runtime_dir()):
        directory.mkdir(parents=True, exist_ok=True)
    write_pristine(repo)
    for path, text in templating.expected_files(units=units).items():
        templating.write_file(path, text)
    templating.install_icons()
    return actions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="install.sh", description=__doc__.split("\n\n")[0])
    parser.add_argument("--prefix", help="scratch prefix (sets CHAOTIC_EINK_HOME)")
    parser.add_argument("--no-units", action="store_true", help="do not write systemd unit files")
    parser.add_argument("--dry-run", action="store_true", help="print what would be written")
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    args = parser.parse_args(argv)
    if args.prefix:
        os.environ["CHAOTIC_EINK_HOME"] = str(Path(args.prefix).expanduser().resolve())
    for line in install(Path(args.repo), units=not args.no_units, dry_run=args.dry_run):
        print(("[dry-run] " if args.dry_run else "") + line)
    if not args.dry_run:
        print(f"installed into {paths.share_dir()}")
        if not args.no_units:
            print("unit files written but NOT enabled; `chaotic-eink handoff chaotic` enables the daemon")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

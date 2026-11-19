# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Upstream intake: verify an official JSAUX E-INK package zip, stage it, review it and
adopt it into the repo's ``upstream/`` + ``vendor/`` trees.

Nothing from a package is ever executed.  Staged trees are only read (and parsed with
``ast`` by the contract checker).  Reached through ``chaotic-eink upstream …``.
"""
from __future__ import annotations

import datetime as _dt
import difflib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .. import paths
from ..wheel_fetch import (PackageIndex, FetchError, canonical_name, metadata_field,
                           metadata_requires, parse_wheel_filename, sha256_file)

PAYLOAD = "payload/jsaux-eink-display/"
UPSTREAM_FILES = (
    "main.py", "eink_daemon.py", "eink_display.py", "ble_lease.py", "daemon_client.py",
    "agent_status.py", "agent_codex.py", "display_preferences.py", "weather_locations.py",
    "ui_languages.py", "desktop_app.py", "desktop_controller.py", "desktop_i18n.py",
    "desktop_preferences.py", "render_subprocess.py", "runtime_wheel_extract.py",
    "plugin.json", "package.json",
)
UPSTREAM_DIRS = ("assets/", "preview/")
NATIVE_DISTS = ("aiohttp", "dbus-fast", "frozenlist", "multidict", "pillow", "propcache", "yarl")
# Pure packages whose bundled version is replaced at vendoring time (the bundle
# is not dependency-closed -- httpcore 1.0.9 needs h11>=0.16).
PURE_REPLACEMENTS = {
    "h11": {"version": "0.16.0", "filename": "h11-0.16.0-py3-none-any.whl",
            "sha256": "63cf8bbe7522de3bf65932fda1d9c2772064ffb3dae62d55932da54b31cb6c86",
            "reason": "bundled 0.14.0 violates httpcore 1.0.9 'h11>=0.16'"},
}
EXCLUDED = {
    "py_modules/xml/": "old copy of the stdlib xml package that main.py splices in front of the "
                       "real one when present; shadowing the stdlib breaks on Python bumps",
    "py_modules/bin/": "console-script stubs with foreign shebangs",
    "py_modules/<native packages>": "per-ABI natives come from runtime_wheels -> vendor/wheelhouse",
    "dist/": "Decky frontend (inlines LGPL @decky/api); Chaotic has no Decky UI",
    "installer and uninstaller scripts, systemd/, udev/": "Chaotic ships its own units; no root",
    "python_compatibility.sh": "replaced by chaotic_eink.runtime",
}
LICENSE_FLAGS = {
    "agent_codex.py": "not in the public MIT tree (cloud Codex/ChatGPT usage client)",
    "eink_daemon.py": "/v1/agent/events + agent_token code is not in the public MIT tree",
}
LOCAL_ADDITIONS = ("assets/chaotic-eink.png",)  # placed by install.sh into app/upstream/assets
PUBLIC_REPO_HEAD = "deaac85"


class PackageError(RuntimeError):
    pass


@dataclass
class Package:
    path: Path
    zip_sha256: str
    root: str  # "JSAUX-E-INK-V1.3-Installer/"
    sums: dict  # relpath (no leading ./) -> sha256
    version: str


def read_package(zip_path: Path) -> Package:
    zip_path = Path(zip_path)
    with zipfile.ZipFile(zip_path) as archive:
        names = archive.namelist()
        sums_name = next((n for n in names if n.endswith("/SHA256SUMS") and n.count("/") == 1), None)
        if not sums_name:
            raise PackageError("SHA256SUMS not found at the package root")
        root = sums_name[: -len("SHA256SUMS")]
        sums = {}
        for line in archive.read(sums_name).decode("utf-8").splitlines():
            if not line.strip():
                continue
            digest, rel = line.split(None, 1)
            sums[rel.strip().removeprefix("./")] = digest.lower()
        version = archive.read(root + "VERSION").decode().strip() if root + "VERSION" in names else "?"
    return Package(zip_path, sha256_file(zip_path), root, sums, version)


def verify_package(pkg: Package) -> list[str]:
    """Return problems; empty means every SHA256SUMS entry matches the zip content."""
    problems = []
    with zipfile.ZipFile(pkg.path) as archive:
        present = {n[len(pkg.root):] for n in archive.namelist() if not n.endswith("/")}
        for rel, digest in sorted(pkg.sums.items()):
            if rel not in present:
                problems.append(f"missing: {rel}")
                continue
            if hashlib.sha256(archive.read(pkg.root + rel)).hexdigest() != digest:
                problems.append(f"sha256 mismatch: {rel}")
        unlisted = sorted(p for p in present if p not in pkg.sums and p != "SHA256SUMS")
        problems.extend(f"not in SHA256SUMS: {p}" for p in unlisted)
    return problems


def _safe_rel(rel: str) -> str:
    norm = os.path.normpath(rel)
    if norm.startswith("..") or os.path.isabs(norm):
        raise PackageError(f"unsafe path in package: {rel}")
    return norm


def stage(zip_path: Path, staging_root: Path | None = None) -> Path:
    """Verify and extract the payload into a new empty staging dir; return it."""
    pkg = read_package(zip_path)
    problems = verify_package(pkg)
    if problems:
        raise PackageError("package verification failed:\n  " + "\n  ".join(problems[:20]))
    staging_root = Path(staging_root or (paths.state_dir() / "upstream-staging"))
    staging_root.mkdir(parents=True, exist_ok=True)
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = Path(tempfile.mkdtemp(prefix=f"{pkg.version}-{stamp}-", dir=staging_root))
    with zipfile.ZipFile(pkg.path) as archive:
        for rel in pkg.sums:
            if not rel.startswith(PAYLOAD):
                continue
            out = target / "payload" / _safe_rel(rel[len(PAYLOAD):])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(archive.read(pkg.root + rel))
    (target / "STAGED.json").write_text(json.dumps({
        "source": pkg.path.name, "zip_sha256": pkg.zip_sha256, "version": pkg.version,
        "staged_at": stamp, "sums": {k[len(PAYLOAD):]: v for k, v in pkg.sums.items() if k.startswith(PAYLOAD)},
    }, indent=1, sort_keys=True))
    _record_state({"staged": str(target), "staged_version": pkg.version})
    return target


def _record_state(update: dict) -> None:
    state_path = paths.upstream_state()
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        state = {}
    state.update(update)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    os.replace(tmp, state_path)


def last_staged() -> Path | None:
    try:
        value = json.loads(paths.upstream_state().read_text()).get("staged")
    except (OSError, ValueError):
        return None
    return Path(value) if value else None


# ---------------------------------------------------------------------------------
# Building the vendored trees
# ---------------------------------------------------------------------------------

def _payload_files(payload: Path) -> list[str]:
    out = [f for f in UPSTREAM_FILES if (payload / f).is_file()]
    for prefix in UPSTREAM_DIRS:
        base = payload / prefix
        if base.is_dir():
            out.extend(str(p.relative_to(payload)) for p in sorted(base.rglob("*")) if p.is_file())
    return sorted(out)


def _dist_info_dirs(py_modules: Path) -> list[Path]:
    return sorted(p for p in py_modules.iterdir() if p.is_dir() and p.name.endswith(".dist-info"))


def _record_top_levels(dist_info: Path) -> list[str]:
    tops = set()
    record = dist_info / "RECORD"
    if record.is_file():
        for line in record.read_text(encoding="utf-8").splitlines():
            rel = line.split(",", 1)[0]
            top = rel.split("/", 1)[0]
            if top and not top.endswith(".dist-info") and top != ".." and not top.endswith(".data"):
                tops.add(top)
    return sorted(tops)


def tree_sha256(root: Path, entries: list[str]) -> str:
    digest = hashlib.sha256()
    for entry in sorted(entries):
        base = root / entry
        files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())
        for file in files:
            if "__pycache__" in file.parts or file.suffix == ".pyc":
                continue
            digest.update(str(file.relative_to(root)).encode() + b"\0")
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def _wheel_metadata(wheel: Path) -> str:
    with zipfile.ZipFile(wheel) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".dist-info/METADATA") and n.count("/") == 1)
        return archive.read(name).decode("utf-8", "replace")


def extract_wheel(wheel: Path, target: Path, *, skip_natives: bool = False) -> list[str]:
    """Extract with path-escape checks (same rules as upstream runtime_wheel_extract.py)."""
    target = target.resolve()
    written = []
    with zipfile.ZipFile(wheel) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            rel = info.filename.replace("\\", "/")
            norm = os.path.normpath(rel)
            if norm.startswith("..") or os.path.isabs(norm):
                raise PackageError(f"unsafe wheel member {rel} in {wheel.name}")
            if skip_natives and norm.endswith(".so") and ".libs/" not in norm:
                continue
            out = (target / norm).resolve()
            if target not in out.parents:
                raise PackageError(f"wheel member escapes target: {rel}")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(archive.read(info))
            if info.external_attr >> 16 & 0o111:
                out.chmod(0o755)
            written.append(norm)
    return written


def build_vendor(staging: Path, repo: Path, *, index: PackageIndex | None = None,
                 verify_pypi: bool = True) -> dict:
    """(Re)generate ``repo/upstream`` and ``repo/vendor/{wheelhouse,pure}`` + locks from a
    staged payload.  Returns the new UPSTREAM.json document."""
    staged = json.loads((staging / "STAGED.json").read_text())
    payload = staging / "payload"
    index = index or PackageIndex()
    upstream = repo / "upstream"
    vendor = repo / "vendor"

    # upstream/
    files = _payload_files(payload)
    if upstream.exists():
        shutil.rmtree(upstream)
    upstream.mkdir(parents=True)
    hashes = {}
    for rel in files:
        out = upstream / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(payload / rel, out)
        digest = sha256_file(out)
        if staged["sums"].get(rel) != digest:
            raise PackageError(f"{rel}: staged copy does not match SHA256SUMS")
        hashes[rel] = digest

    # vendor/wheelhouse/<abi>/
    wheelhouse = vendor / "wheelhouse"
    if wheelhouse.exists():
        shutil.rmtree(wheelhouse)
    natives: dict[str, list] = {}
    pypi_digests: dict[str, dict] = {}
    for abi_dir in sorted((payload / "runtime_wheels").iterdir()):
        if not abi_dir.is_dir():
            continue
        for wheel in sorted(abi_dir.glob("*.whl")):
            parsed = parse_wheel_filename(wheel.name)
            out = wheelhouse / abi_dir.name / wheel.name
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(wheel, out)
            digest = sha256_file(out)
            rel = f"runtime_wheels/{abi_dir.name}/{wheel.name}"
            if staged["sums"].get(rel) != digest:
                raise PackageError(f"{rel}: staged copy does not match SHA256SUMS")
            verified = None
            if verify_pypi:
                try:
                    if parsed.name not in pypi_digests:
                        pypi_digests[parsed.name] = {
                            f.filename: f.sha256
                            for files_ in index.release_files(parsed.name).values() for f in files_}
                    verified = pypi_digests[parsed.name].get(wheel.name) == digest
                except FetchError:
                    verified = None
            natives.setdefault(abi_dir.name, []).append({
                "name": parsed.name, "version": parsed.version, "filename": wheel.name,
                "sha256": digest, "origin": f"jsaux-{staged['version']}",
                "requires": metadata_requires(_wheel_metadata(out)), "pypi_verified": verified,
            })

    # vendor/pure/  (flat site-packages layout; natives and excluded dirs are left out)
    pure = vendor / "pure"
    if pure.exists():
        shutil.rmtree(pure)
    pure.mkdir(parents=True)
    py_modules = payload / "py_modules"
    pure_lock = []
    for dist_info in _dist_info_dirs(py_modules):
        metadata = (dist_info / "METADATA").read_text(encoding="utf-8", errors="replace")
        name = canonical_name(metadata_field(metadata, "Name"))
        version = metadata_field(metadata, "Version")
        if name in NATIVE_DISTS:
            continue
        if name in PURE_REPLACEMENTS:
            spec = PURE_REPLACEMENTS[name]
            release = next((f for f in index.release_files(name).get(spec["version"], [])
                            if f.filename == spec["filename"]), None)
            if release is None or release.sha256 != spec["sha256"]:
                raise PackageError(f"cannot find the pinned {spec['filename']} on the index")
            with tempfile.TemporaryDirectory() as tmp:
                wheel = index.download(release, Path(tmp))
                written = extract_wheel(wheel, pure)
                tops = sorted({w.split("/", 1)[0] for w in written if not w.split("/", 1)[0].endswith(".dist-info")})
                dist_dir = next(w.split("/", 1)[0] for w in written if ".dist-info/" in w)
                meta = (pure / dist_dir / "METADATA").read_text(encoding="utf-8", errors="replace")
            pure_lock.append({
                "name": name, "version": spec["version"], "top_level": tops, "dist_info": dist_dir,
                "requires": metadata_requires(meta), "tree_sha256": tree_sha256(pure, tops + [dist_dir]),
                "origin": f"pypi {spec['filename']} sha256={spec['sha256']} ({spec['reason']})",
            })
            continue
        tops = _record_top_levels(dist_info)
        for top in tops + [dist_info.name]:
            source = py_modules / top
            if source.is_dir():
                shutil.copytree(source, pure / top, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            elif source.is_file():
                shutil.copyfile(source, pure / top)
        pure_lock.append({
            "name": name, "version": version, "top_level": tops, "dist_info": dist_info.name,
            "requires": metadata_requires(metadata), "tree_sha256": tree_sha256(pure, tops + [dist_info.name]),
            "origin": f"jsaux-{staged['version']} py_modules",
        })

    lock = {"schema": 1, "upstream_version": staged["version"], "natives": natives,
            "pure": sorted(pure_lock, key=lambda e: e["name"]),
            "pure_capable": ["aiohttp", "dbus-fast", "frozenlist", "multidict", "propcache", "yarl"]}
    (vendor / "wheels.lock.json").write_text(json.dumps(lock, indent=1, sort_keys=True) + "\n")

    doc = {
        "source": staged["source"], "zip_sha256": staged["zip_sha256"],
        "version": staged["version"].lstrip("V"), "copied_at": staged["staged_at"],
        "files": hashes, "excluded": EXCLUDED, "local_additions": list(LOCAL_ADDITIONS),
        "license_flags": LICENSE_FLAGS, "public_repo_head": PUBLIC_REPO_HEAD,
        "deviations": {name: spec["reason"] + f" -> {spec['version']}" for name, spec in PURE_REPLACEMENTS.items()},
    }
    (upstream / "UPSTREAM.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return doc


# ---------------------------------------------------------------------------------
# Review, adoption, upstream check
# ---------------------------------------------------------------------------------

_RPC_SET_RE = re.compile(r"^RPC_METHODS\s*=\s*\{(.*?)^\}", re.S | re.M)


def _rpc_methods(daemon_source: str) -> set[str]:
    match = _RPC_SET_RE.search(daemon_source)
    return set(re.findall(r'"([a-z_]+)"', match.group(1))) if match else set()


def _public_core_methods(main_source: str) -> set[str]:
    import ast
    tree = ast.parse(main_source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "EInkCore":
            return {n.name for n in node.body if isinstance(n, ast.AsyncFunctionDef) and not n.name.startswith("_")}
    return set()


def review(staging: Path, repo: Path) -> str:
    """Markdown review of a staged package against ``repo/upstream``."""
    payload = staging / "payload"
    current = repo / "upstream"
    staged = json.loads((staging / "STAGED.json").read_text())
    lines = [f"# Upstream review: JSAUX E-INK {staged['version']}", "",
             f"Source `{staged['source']}` sha256 `{staged['zip_sha256']}`", ""]
    new_files, old_files = set(_payload_files(payload)), set(_payload_files(current)) if current.exists() else set()
    lines += ["## Files", ""]
    changed = []
    for rel in sorted(new_files | old_files):
        a, b = current / rel, payload / rel
        if rel not in old_files:
            lines.append(f"- added `{rel}`")
        elif rel not in new_files:
            lines.append(f"- removed `{rel}`")
        elif sha256_file(a) != sha256_file(b):
            changed.append(rel)
            if rel.endswith(".py"):
                diff = list(difflib.unified_diff(a.read_text(errors="replace").splitlines(),
                                                 b.read_text(errors="replace").splitlines(), lineterm=""))
                plus = sum(1 for d in diff if d.startswith("+") and not d.startswith("+++"))
                minus = sum(1 for d in diff if d.startswith("-") and not d.startswith("---"))
                lines.append(f"- changed `{rel}` (+{plus} -{minus})")
            else:
                lines.append(f"- changed `{rel}`")
    if not changed and new_files == old_files:
        lines.append("- no changes")
    for rel in ("eink_daemon.py", "eink_display.py", "ble_lease.py", "daemon_client.py"):
        if rel in changed:
            diff = difflib.unified_diff((current / rel).read_text().splitlines(),
                                        (payload / rel).read_text().splitlines(), f"a/{rel}", f"b/{rel}", lineterm="")
            lines += ["", f"### Full diff: {rel}", "", "```diff", *diff, "```"]
    if (payload / "eink_daemon.py").exists() and (current / "eink_daemon.py").exists():
        old_rpc = _rpc_methods((current / "eink_daemon.py").read_text())
        new_rpc = _rpc_methods((payload / "eink_daemon.py").read_text())
        lines += ["", "## RPC methods", "", f"- added: {sorted(new_rpc - old_rpc) or 'none'}",
                  f"- removed: {sorted(old_rpc - new_rpc) or 'none'}"]
    if (payload / "main.py").exists() and (current / "main.py").exists():
        old_m = _public_core_methods((current / "main.py").read_text())
        new_m = _public_core_methods((payload / "main.py").read_text())
        lines += ["", "## Public EInkCore methods", "", f"- added: {sorted(new_m - old_m) or 'none'}",
                  f"- removed: {sorted(old_m - new_m) or 'none'}"]
        new_src = (payload / "main.py").read_text()
        lines += ["", "## Sensitive strings in main.py", ""]
        for pattern in ("https?://[^\"' )]+", "pkexec", "sudo", "/etc/", "/usr/share/fonts[^\"']*"):
            found = sorted(set(re.findall(pattern, new_src)))
            lines.append(f"- `{pattern}`: {found[:30] if found else 'none'}")
    old_wheels = {p.name for p in (repo / "vendor/wheelhouse").rglob("*.whl")} if (repo / "vendor/wheelhouse").exists() else set()
    new_wheels = {p.name for p in (payload / "runtime_wheels").rglob("*.whl")}
    lines += ["", "## Wheels", "", f"- added: {sorted(new_wheels - old_wheels) or 'none'}",
              f"- removed: {sorted(old_wheels - new_wheels) or 'none'}"]
    from ..contracts import check_upstream_tree
    problems = check_upstream_tree(payload)
    lines += ["", "## Contract check (ast, nothing executed)", ""]
    lines += [f"- FAIL {p}" for p in problems] or ["- all overlay symbols present"]
    return "\n".join(lines) + "\n"


def write_review(staging: Path, repo: Path) -> Path:
    text = review(staging, repo)
    version = json.loads((staging / "STAGED.json").read_text())["version"]
    target = staging / f"upstream-review-{version}.md"
    target.write_text(text)
    return target


def adopt(staging: Path, repo: Path, *, index: PackageIndex | None = None) -> dict:
    from ..contracts import check_upstream_tree
    problems = check_upstream_tree(staging / "payload")
    if problems:
        raise PackageError("contract check failed on the staged tree:\n  " + "\n  ".join(problems))
    doc = build_vendor(staging, repo, index=index)
    _record_state({"adopted": doc["version"], "adopted_from": str(staging)})
    return doc


def check(updater: Path | None = None, *, upstream_json: Path | None = None, timeout: float = 180) -> dict:
    """Run the shared updater (never edited by us) and compare with our UPSTREAM.json."""
    updater = Path(os.environ.get("CHAOTIC_EINK_UPDATER", "") or updater or paths.UPDATER)
    upstream_json = upstream_json or (paths.upstream_dir() / "UPSTREAM.json")
    try:
        ours = json.loads(Path(upstream_json).read_text())
    except (OSError, ValueError):
        ours = {}
    result = {"ours": ours.get("version"), "our_repo_head": ours.get("public_repo_head"),
              "checked_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")}
    if not updater.is_file():
        result.update(status="unavailable", reason=f"updater not found: {updater}")
        _record_state({"check": result})
        return result
    try:
        proc = subprocess.run(["bash", str(updater)], capture_output=True, text=True, timeout=timeout, cwd="/")
        output = proc.stdout
    except (OSError, subprocess.TimeoutExpired) as error:
        result.update(status="error", reason=str(error))
        _record_state({"check": result})
        return result
    offered = None
    match = re.search(r"E-INK: offered (V[0-9.]+|\?)", output)
    if match and match.group(1) != "?":
        offered = match.group(1).lstrip("V")
    section = output.split("== E-Ink", 1)[-1].split("==", 1)[0] if "== E-Ink" in output else ""
    new_commits = re.findall(r"^\s+([0-9a-f]{7,}) \d{4}-\d\d-\d\d (.*)$", section, re.M)
    head = None
    mirror = Path(os.environ.get("CHAOTIC_EINK_MIRROR", "") or paths.MIRROR)
    if (mirror / ".git").exists():
        try:
            head = subprocess.run(["git", "-C", str(mirror), "rev-parse", "--short=7", "HEAD"],
                                  capture_output=True, text=True, timeout=10).stdout.strip() or None
        except (OSError, subprocess.TimeoutExpired):
            head = None
    package_changed = bool(offered and ours.get("version") and offered.rstrip(".0") != str(ours["version"]).rstrip(".0"))
    repo_changed = bool(head and ours.get("public_repo_head") and not head.startswith(ours["public_repo_head"][:7]))
    result.update(status="changed" if (package_changed or repo_changed) else "no change",
                  offered=offered, mirror_head=head, new_commits=[" ".join(c) for c in new_commits],
                  package_changed=package_changed, repo_changed=repo_changed)
    _record_state({"check": result})
    return result

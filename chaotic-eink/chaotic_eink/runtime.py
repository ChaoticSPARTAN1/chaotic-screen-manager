# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Per-ABI runtime sites and the self-heal ladder.  Stdlib only.

A *site* is an immutable directory of third-party packages built for one CPython ABI
from the vendored wheelhouse (plus anything fetched later).  Running processes keep the
site they started with; a new build is made in a temp dir, probed in a child
interpreter, then renamed into place and published through an atomic pointer file.
A failed build never replaces a working site.

Ladder (first rung that probes clean wins):
  1. offline selection: native wheel (N) > pure-from-wheel (S, PURE_CAPABLE only) > py3 (P)
  2. network for unresolved names (normally only Pillow) and S/P -> native upgrades
  3. dependency closure from Requires-Dist (py3 wheels only)
  4. build + probe (stages 1-2)
  5. retry with every PURE_CAPABLE name forced to S; then "pure refresh" of the package
     the failing traceback points into
  6. private CPython 3.14 (daemon role) with its own offline cp314 site
  7. give up: health.json + exit 75 (systemd retries every 30 s)
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from . import health, paths
from .fsutil import atomic_write_json, atomic_write_text, file_lock, read_json
from .wheel_fetch import (FetchError, PackageIndex, Requirement, SpecifierSet, abi_python,
                          candidate_versions, canonical_name, default_marker_env, host_glibc,
                          iter_requirements, metadata_requires, parse_version, parse_wheel_filename,
                          sha256_file, wheel_rank)

NATIVE_NAMES = ("aiohttp", "dbus-fast", "frozenlist", "multidict", "pillow", "propcache", "yarl")
EXIT_UNAVAILABLE = 75
STAMP_FILE = ".chaotic-stamp"
SCHEMA = 2
PROBE_TIMEOUT = 120


class RuntimeUnavailable(RuntimeError):
    def __init__(self, reason: str, unresolved: Iterable[str] = ()):
        super().__init__(reason)
        self.reason = reason
        self.unresolved = sorted(unresolved)


@dataclass
class Choice:
    name: str
    version: str
    variant: str          # native | pure-from-wheel | pure (py3 wheel) | vendored-pure (dir)
    source: str           # wheel path, or the vendored pure dir
    sha256: str
    requires: list = field(default_factory=list)
    top_level: list = field(default_factory=list)
    dist_info: str = ""

    def key(self) -> list:
        return [self.name, self.version, self.variant, self.sha256]


@dataclass
class Selection:
    abi: str
    choices: dict = field(default_factory=dict)      # canonical name -> Choice
    unresolved: list = field(default_factory=list)

    def stamp(self) -> str:
        payload = json.dumps({"schema": SCHEMA, "abi": self.abi,
                              "choices": sorted(c.key() for c in self.choices.values())}, sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()

    def degraded(self) -> list[str]:
        return sorted(f"{c.name}={c.variant}" for c in self.choices.values()
                      if c.name in NATIVE_NAMES and c.variant != "native")

    def describe(self) -> dict:
        return {"abi": self.abi, "stamp": self.stamp(), "unresolved": list(self.unresolved),
                "choices": {n: {"version": c.version, "variant": c.variant} for n, c in sorted(self.choices.items())}}


@dataclass
class ProbeResult:
    ok: bool
    stage: int
    error: str = ""
    file: str = ""
    module: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class RuntimeResult:
    python: str
    abi: str
    site: Path
    selection: dict
    attention: list = field(default_factory=list)
    built: bool = False


# ---------------------------------------------------------------------------------
# Lock and wheelhouse
# ---------------------------------------------------------------------------------

def fetched_file() -> Path:
    return paths.share_dir() / "wheels.fetched.json"


def load_lock() -> dict:
    """The vendored lock (immutable, integrity-checked) merged with what was fetched later."""
    lock = read_json(paths.lock_file(), None)
    if not lock:
        raise RuntimeUnavailable(f"wheels.lock.json missing at {paths.lock_file()}")
    lock["fetched"] = list((read_json(fetched_file(), {}) or {}).get("fetched", []))
    return lock


def save_fetched(lock: dict) -> None:
    atomic_write_json(fetched_file(), {"fetched": lock.get("fetched", [])})


def pure_capable(lock: dict) -> set[str]:
    override = os.environ.get("CHAOTIC_EINK_PURE_CAPABLE")
    if override is not None:
        return {canonical_name(n) for n in override.split(",") if n.strip()}
    return {canonical_name(n) for n in lock.get("pure_capable", [])}


def _wheel_requires(wheel: Path) -> list[str]:
    try:
        with zipfile.ZipFile(wheel) as archive:
            name = next(n for n in archive.namelist() if n.endswith(".dist-info/METADATA") and n.count("/") == 1)
            return metadata_requires(archive.read(name).decode("utf-8", "replace"))
    except (OSError, StopIteration, zipfile.BadZipFile):
        return []


def _lock_wheel_entry(lock: dict, filename: str) -> Optional[dict]:
    for entries in (lock.get("natives") or {}).values():
        for entry in entries:
            if entry["filename"] == filename:
                return entry
    for entry in lock.get("fetched") or []:
        if entry["filename"] == filename:
            return entry
    return None


def _pinned_version(lock: dict, name: str) -> Optional[str]:
    for entries in (lock.get("natives") or {}).values():
        for entry in entries:
            if entry["name"] == name:
                return entry["version"]
    return None


def _wheels_in(directory: Path, name: str, python: tuple[int, int], glibc) -> list[Path]:
    if not directory.is_dir():
        return []
    out = []
    for wheel in directory.glob("*.whl"):
        try:
            parsed = parse_wheel_filename(wheel.name)
        except ValueError:
            continue
        if parsed.name == name and wheel_rank(wheel.name, python, glibc) is not None:
            out.append(wheel)
    return sorted(out, key=lambda w: parse_version(parse_wheel_filename(w.name).version))


def _choice_from_wheel(lock: dict, wheel: Path, variant: str) -> Choice:
    parsed = parse_wheel_filename(wheel.name)
    entry = _lock_wheel_entry(lock, wheel.name)
    digest = entry["sha256"] if entry else sha256_file(wheel)
    requires = (entry or {}).get("requires") or _wheel_requires(wheel)
    return Choice(parsed.name, parsed.version, variant, str(wheel), digest, list(requires))


def _highest_vendored_wheel(lock: dict, name: str) -> Optional[Path]:
    natives = lock.get("natives") or {}
    for abi in sorted(natives, key=lambda a: abi_python(a), reverse=True):
        for entry in natives[abi]:
            if entry["name"] == name:
                wheel = paths.wheelhouse_dir() / abi / entry["filename"]
                if wheel.is_file():
                    return wheel
    return None


def select_offline(abi: str, *, lock: dict | None = None, force_pure: Iterable[str] = (),
                   glibc: tuple[int, int] | None = None) -> Selection:
    lock = lock or load_lock()
    python = abi_python(abi)
    glibc = glibc or host_glibc()
    capable = pure_capable(lock)
    force = {canonical_name(n) for n in force_pure} & capable
    wheelhouse = paths.wheelhouse_dir()
    sel = Selection(abi)
    for name in NATIVE_NAMES:
        native = _wheels_in(wheelhouse / abi, name, python, glibc)
        pinned = _pinned_version(lock, name)
        if native and name not in force:
            chosen = next((w for w in native if parse_wheel_filename(w.name).version == pinned), native[-1])
            sel.choices[name] = _choice_from_wheel(lock, chosen, "native")
            continue
        stripped = _highest_vendored_wheel(lock, name) if name in capable else None
        if stripped is not None:
            sel.choices[name] = _choice_from_wheel(lock, stripped, "pure-from-wheel")
            continue
        pure = _wheels_in(wheelhouse / "py3", name, python, glibc)
        if pure:
            sel.choices[name] = _choice_from_wheel(lock, pure[-1], "pure")
            continue
        sel.unresolved.append(name)
    for entry in lock.get("pure") or []:
        name = entry["name"]
        override = _wheels_in(wheelhouse / "py3", name, python, glibc)
        newer = [w for w in override if parse_version(parse_wheel_filename(w.name).version) > parse_version(entry["version"])]
        if newer:
            sel.choices[name] = _choice_from_wheel(lock, newer[-1], "pure")
        else:
            sel.choices[name] = Choice(name, entry["version"], "vendored-pure", str(paths.pure_dir()),
                                       entry.get("tree_sha256", ""), list(entry.get("requires") or []),
                                       list(entry.get("top_level") or []), entry.get("dist_info", ""))
    return sel


# ---------------------------------------------------------------------------------
# Dependency closure and network resolution
# ---------------------------------------------------------------------------------

def constraints_for(sel: Selection, name: str, env: dict, *, exclude: str | None = None) -> list[Requirement]:
    out = []
    for owner, choice in sel.choices.items():
        if owner == exclude:
            continue
        for req in iter_requirements(choice.requires):
            if req.name == name and req.applies(env):
                out.append(req)
    return out


def closure_problems(sel: Selection) -> list[tuple[str, str]]:
    """(requirement text, owner) pairs that the selection does not satisfy."""
    env = default_marker_env(abi_python(sel.abi))
    problems = []
    for owner, choice in sorted(sel.choices.items()):
        for req in iter_requirements(choice.requires):
            if not req.applies(env):
                continue
            target = sel.choices.get(req.name)
            if target is None:
                if req.name in sel.unresolved:
                    continue
                problems.append((f"{req.name}{req.specifier}", owner))
            elif not req.specifier.contains(target.version, allow_prerelease=True):
                problems.append((f"{req.name}{req.specifier} (have {target.version})", owner))
    return problems


def _satisfies_all(version, reqs: list[Requirement]) -> bool:
    return all(r.specifier.contains(version) for r in reqs)


def _record_fetch(lock: dict, name: str, version: str, path: Path, sha: str, abi: str) -> None:
    lock.setdefault("fetched", [])
    if any(e["filename"] == path.name for e in lock["fetched"]):
        return
    lock["fetched"].append({"name": name, "version": version, "filename": path.name, "sha256": sha,
                            "abi": abi, "requires": _wheel_requires(path), "origin": "pypi",
                            "fetched_at": time.time()})


def resolve_network(sel: Selection, index: PackageIndex, *, lock: dict, upgrade: bool = True,
                    glibc: tuple[int, int] | None = None, fetch: bool = True) -> list[str]:
    """Rules a-d: pinned, newer, keep pure-from-wheel, pure fallback.  Fetches into the wheelhouse; returns notes.

    Trust model: this PyPI fallback is what keeps the app alive across SteamOS Python updates, so it
    may pick versions newer than the vendored lock.  It trusts PyPI (HTTPS JSON API) for the file
    list and digests; PackageIndex.download then refuses files without a sha256 or from any host
    other than files.pythonhosted.org.
    """
    python = abi_python(sel.abi)
    glibc = glibc or host_glibc()
    env = default_marker_env(python)
    capable = pure_capable(lock)
    notes = []
    targets = list(sel.unresolved)
    if upgrade:
        targets += [n for n, c in sel.choices.items() if n in NATIVE_NAMES and c.variant != "native"]
    for name in targets:
        constraints = constraints_for(sel, name, env, exclude=name)
        pin = _pinned_version(lock, name)
        try:
            available = candidate_versions(index, name, python, glibc=glibc)
        except FetchError as error:
            notes.append(f"{name}: index unavailable ({error})")
            continue
        natives = [(v, f, r) for v, f, r in available if r in (0, 1) and _satisfies_all(v, constraints)]
        pick = None
        if pin:
            pin_v = parse_version(pin)
            pick = next((item for item in natives if item[0] == pin_v), None)              # a
            if pick is None:
                pick = next((item for item in natives if item[0] > pin_v), None)           # b
        elif natives:
            pick = natives[-1]
        variant = "native"
        if pick is None and name in capable and name in sel.choices and sel.choices[name].variant == "pure-from-wheel":
            notes.append(f"{name}: keeping pure-from-wheel {sel.choices[name].version}")      # c
            continue
        if pick is None:
            pures = [(v, f, r) for v, f, r in available if r == 2 and _satisfies_all(v, constraints)]
            if pures:
                pick, variant = pures[-1], "pure"                                           # d
        if pick is None:
            notes.append(f"{name}: no usable wheel on the index for {sel.abi}")
            continue
        version, release, _rank = pick
        dest = paths.wheelhouse_dir() / (sel.abi if variant == "native" else "py3")
        if fetch:
            path = dest / release.filename
            if not path.is_file():
                try:
                    path = index.download(release, dest)
                except FetchError as error:   # refused (no digest / foreign host / mismatch) or offline
                    notes.append(f"{name}: download refused ({error})")
                    continue
            _record_fetch(lock, name, str(version), path, release.sha256, sel.abi if variant == "native" else "py3")
            sel.choices[name] = _choice_from_wheel(lock, path, variant)
        else:
            sel.choices[name] = Choice(name, str(version), variant, release.url, release.sha256,
                                       [])
        if name in sel.unresolved:
            sel.unresolved.remove(name)
        notes.append(f"{name}: {variant} {version}")
    return notes


def close_with_network(sel: Selection, index: PackageIndex, *, lock: dict, rounds: int = 4) -> list[str]:
    python = abi_python(sel.abi)
    env = default_marker_env(python)
    notes = []
    for _ in range(rounds):
        problems = closure_problems(sel)
        if not problems:
            return notes
        for text, _owner in problems:
            name = canonical_name(re.split(r"[<>=!~ (]", text, 1)[0])
            reqs = constraints_for(sel, name, env)
            try:
                pures = [(v, f) for v, f, r in candidate_versions(index, name, python, pure_only=True)
                         if _satisfies_all(v, reqs)]
            except FetchError as error:
                notes.append(f"closure {name}: {error}")
                continue
            if not pures:
                notes.append(f"closure {name}: nothing satisfies {text}")
                continue
            version, release = pures[-1]
            try:
                path = index.download(release, paths.wheelhouse_dir() / "py3")
            except FetchError as error:
                notes.append(f"closure {name}: download refused ({error})")
                continue
            _record_fetch(lock, name, str(version), path, release.sha256, "py3")
            sel.choices[name] = _choice_from_wheel(lock, path, "pure")
            notes.append(f"closure {name}: pure {version}")
    return notes


# ---------------------------------------------------------------------------------
# Building and probing
# ---------------------------------------------------------------------------------

def _extract_wheel(wheel: Path, target: Path, *, skip_natives: bool) -> None:
    from .tools.upstream_sync import extract_wheel
    extract_wheel(wheel, target, skip_natives=skip_natives)


def build_site(sel: Selection, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    pure_root = paths.pure_dir()
    for choice in sel.choices.values():
        if choice.variant == "vendored-pure":
            for entry in choice.top_level + ([choice.dist_info] if choice.dist_info else []):
                source = pure_root / entry
                if source.is_dir():
                    shutil.copytree(source, target / entry, dirs_exist_ok=True,
                                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                elif source.is_file():
                    shutil.copyfile(source, target / entry)
    for choice in sel.choices.values():
        if choice.variant != "vendored-pure":
            _extract_wheel(Path(choice.source), target, skip_natives=choice.variant == "pure-from-wheel")


def probe_env(site: Path, app: Path) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONHOME", "PYTHONSTARTUP", "LD_PRELOAD", "LD_LIBRARY_PATH")}
    env.update(PYTHONPATH=f"{site}:{app}", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def probe(site: Path, *, python: str, stage: int = 2, deprecations_fatal: bool = False,
          app: Path | None = None, timeout: float = PROBE_TIMEOUT) -> ProbeResult:
    app = app or paths.app_dir()
    argv = [python, "-B", "-S", "-P"]
    if deprecations_fatal:
        argv += ["-W", "error::DeprecationWarning"]
    argv += ["-m", "chaotic_eink.probe", "--stage", str(stage), "--site", str(site), "--app", str(app)]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd="/",
                              env=probe_env(site, app))
    except (OSError, subprocess.TimeoutExpired) as error:
        return ProbeResult(False, stage, f"probe did not run: {error}")
    last = (proc.stdout.strip().splitlines() or [""])[-1]
    try:
        raw = json.loads(last)
    except ValueError:
        return ProbeResult(False, stage, f"probe crashed (rc={proc.returncode}): {proc.stderr.strip()[-400:]}")
    return ProbeResult(bool(raw.get("ok")), int(raw.get("failed_stage", stage)), raw.get("error", ""),
                       raw.get("file", "") or "", raw.get("module") or "", raw)


def owning_distribution(site: Path, file: str, module: str = "") -> Optional[str]:
    """Map a failing file (or module name) inside the site to its distribution."""
    top = ""
    if file:
        try:
            top = Path(file).resolve().relative_to(site.resolve()).parts[0]
        except (ValueError, IndexError):
            top = ""
    if not top and module:
        top = module.split(".", 1)[0]
    if not top:
        return None
    top = top.removesuffix(".py")
    for dist_info in site.glob("*.dist-info"):
        record = dist_info / "RECORD"
        if not record.is_file():
            continue
        for line in record.read_text(encoding="utf-8", errors="replace").splitlines():
            first = line.split(",", 1)[0].split("/", 1)[0]
            if first.removesuffix(".py") == top:
                name = dist_info.name[: -len(".dist-info")].rsplit("-", 1)[0]
                return canonical_name(name)
    return None


def _python_abi(python: str) -> str:
    out = subprocess.run([python, "-S", "-c", "import sys;print('cp%d%d' % sys.version_info[:2])"],
                         capture_output=True, text=True, timeout=20)
    return out.stdout.strip()


# ---------------------------------------------------------------------------------
# Sites, pointers, the ladder
# ---------------------------------------------------------------------------------

def pointer_path(abi: str) -> Path:
    return paths.runtime_dir() / f"current-{abi}"


def current_site(abi: str) -> Optional[Path]:
    try:
        target = Path(pointer_path(abi).read_text().strip())
    except OSError:
        return None
    return target if target.is_dir() else None


def site_stamp(site: Path) -> Optional[str]:
    data = read_json(site / STAMP_FILE, None)
    return (data or {}).get("stamp")


def os_fingerprint() -> str:
    try:
        release = Path(os.environ.get("CHAOTIC_EINK_OS_RELEASE", "/etc/os-release")).read_text()
    except OSError:
        release = ""
    fields = dict(re.findall(r'^(BUILD_ID|VERSION_ID)="?([^"\n]*)"?', release, re.M))
    return json.dumps({"build": fields.get("BUILD_ID", ""), "version": fields.get("VERSION_ID", ""),
                       "python": sys.version.split()[0]}, sort_keys=True)


def _log(message: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}\n"
    with contextlib.suppress(OSError):
        paths.heal_log().parent.mkdir(parents=True, exist_ok=True)
        with open(paths.heal_log(), "a", encoding="utf-8") as handle:
            handle.write(line)
    sys.stderr.write(f"chaotic-eink runtime: {message}\n")


def _commit_site(sel: Selection, tmp: Path, probe_result: ProbeResult) -> Path:
    stamp = sel.stamp()
    atomic_write_json(tmp / STAMP_FILE, {"stamp": stamp, "built_at": time.time(), **sel.describe(),
                                         "probe": probe_result.raw})
    final = paths.runtime_dir() / f"site-{sel.abi}-{stamp[:8]}"
    if final.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    else:
        os.rename(tmp, final)
    atomic_write_text(pointer_path(sel.abi), str(final) + "\n")
    return final


def _try_build(sel: Selection, python: str, label: str) -> tuple[Optional[Path], ProbeResult]:
    paths.runtime_dir().mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".tmp-{sel.abi}-{os.getpid()}-", dir=paths.runtime_dir()))
    try:
        build_site(sel, tmp)
        result = probe(tmp, python=python, stage=2)
        _log(f"{label}: probe {'ok' if result.ok else 'FAILED: ' + result.error}")
        if not result.ok:
            return None, result
        return _commit_site(sel, tmp, result), result
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


def _network_allowed() -> bool:
    return os.environ.get("CHAOTIC_EINK_OFFLINE", "").strip() != "1"


def _new_index() -> PackageIndex:
    return PackageIndex(timeout=float(os.environ.get("CHAOTIC_EINK_FETCH_TIMEOUT", "20")))


def ensure_system_site(python: str, abi: str, *, force_slow: bool = False,
                       index: PackageIndex | None = None) -> RuntimeResult:
    """Steps 1-5 for one interpreter.  Raises RuntimeUnavailable when nothing probes clean."""
    lock = load_lock()
    sel = select_offline(abi, lock=lock)
    want = sel.stamp()
    cur = current_site(abi)
    if not force_slow and not sel.unresolved and cur is not None and site_stamp(cur) == want:
        return RuntimeResult(python, abi, cur, sel.describe(), _attention_for(sel))
    with file_lock(paths.runtime_build_lock(), timeout=300):
        lock = load_lock()
        sel = select_offline(abi, lock=lock)
        want = sel.stamp()
        cur = current_site(abi)
        if cur is not None and site_stamp(cur) == want and not sel.unresolved and not force_slow:
            return RuntimeResult(python, abi, cur, sel.describe(), _attention_for(sel))   # waiter re-check
        notes: list[str] = []
        index = index or (_new_index() if _network_allowed() else None)
        if index is not None and (sel.unresolved or sel.degraded()):
            notes += resolve_network(sel, index, lock=lock, upgrade=True)
            notes += close_with_network(sel, index, lock=lock)
            save_fetched(lock)
        if sel.unresolved:
            raise RuntimeUnavailable(f"unresolved for {abi}: {', '.join(sel.unresolved)}", sel.unresolved)
        if cur is not None and site_stamp(cur) == sel.stamp() and not force_slow:
            return RuntimeResult(python, abi, cur, sel.describe(), _attention_for(sel))
        site, result = _try_build(sel, python, f"{abi} build")
        if site:
            return RuntimeResult(python, abi, site, sel.describe(), _attention_for(sel, notes), built=True)
        failures = [result.error]
        # rung: every PURE_CAPABLE name as pure-from-wheel (rules out a bad new native wheel)
        forced = select_offline(abi, lock=lock, force_pure=NATIVE_NAMES)
        if forced.stamp() != sel.stamp() and not forced.unresolved:
            site, result = _try_build(forced, python, f"{abi} pure-capable fallback")
            if site:
                return RuntimeResult(python, abi, site, forced.describe(), _attention_for(forced, notes), built=True)
            failures.append(result.error)
        # rung: pure refresh of the distribution the traceback points into
        if index is not None:
            sel_r = forced if not forced.unresolved else sel
            refreshed: list[str] = []
            for _round in range(3):
                tmp = Path(tempfile.mkdtemp(prefix=f".tmp-{abi}-diag-", dir=paths.runtime_dir()))
                try:
                    build_site(sel_r, tmp)
                    diag = probe(tmp, python=python, stage=2)
                    dist = None if diag.ok else owning_distribution(tmp, diag.file, diag.module)
                finally:
                    shutil.rmtree(tmp, ignore_errors=True)
                if diag.ok or not dist or dist == "pillow":
                    break
                if not _pure_refresh(sel_r, dist, index, lock):
                    break
                refreshed.append(dist)
                save_fetched(lock)
                site, result = _try_build(sel_r, python, f"{abi} pure refresh {dist}")
                if site:
                    attention = _attention_for(sel_r, notes)
                    attention.append(("pure_refreshed", f"Refreshed pure packages from PyPI: {', '.join(refreshed)}"))
                    return RuntimeResult(python, abi, site, sel_r.describe(), attention, built=True)
                failures.append(result.error)
        raise RuntimeUnavailable(f"no runtime for {abi} probed clean: {' | '.join(f for f in failures if f)[:600]}")


def _pure_refresh(sel: Selection, dist: str, index: PackageIndex, lock: dict) -> bool:
    python = abi_python(sel.abi)
    env = default_marker_env(python)
    reqs = constraints_for(sel, dist, env, exclude=dist)
    current = sel.choices.get(dist)
    try:
        pures = [(v, f) for v, f, _r in candidate_versions(index, dist, python, pure_only=True)
                 if _satisfies_all(v, reqs) and (current is None or v > parse_version(current.version))]
    except FetchError:
        return False
    if not pures:
        return False
    version, release = pures[-1]
    try:
        path = index.download(release, paths.wheelhouse_dir() / "py3")
    except FetchError:
        return False
    _record_fetch(lock, dist, str(version), path, release.sha256, "py3")
    sel.choices[dist] = _choice_from_wheel(lock, path, "pure")
    return True


def _attention_for(sel: Selection, notes: Iterable[str] = ()) -> list[tuple[str, str]]:
    out = []
    if sel.degraded():
        out.append(("runtime_degraded", "Running without some native accelerators: " + ", ".join(sel.degraded())))
    return out


# -- private interpreter ------------------------------------------------------------

def private_python_lock() -> dict:
    return read_json(paths.python_runtime_lock(), {}) or {}


def private_interpreter() -> Optional[Path]:
    override = os.environ.get("CHAOTIC_EINK_PRIVATE_PYTHON", "").strip()
    if override:
        return Path(override) if Path(override).exists() else None
    candidate = paths.private_python_dir() / "bin" / "python3"
    return candidate if candidate.exists() else None


# The pinned private interpreter (vendor/python-runtime.lock) only ever comes from here.
PRIVATE_PYTHON_URL_PREFIX = "https://github.com/astral-sh/python-build-standalone/releases/download/"


def fetch_private_python(index_opener=None) -> Path:
    """Download + verify the pinned python-build-standalone tarball into share/python."""
    spec = private_python_lock()
    if not spec.get("url") or not spec.get("sha256"):
        raise RuntimeUnavailable("python-runtime.lock missing or incomplete")
    if not _network_allowed():
        raise RuntimeUnavailable("private Python not present and network disabled")
    dest = paths.private_python_dir()
    if (dest / "bin/python3").exists():
        return dest / "bin/python3"
    index = PackageIndex(opener=index_opener)
    from .wheel_fetch import ReleaseFile
    with tempfile.TemporaryDirectory(dir=paths.share_dir()) as tmp:
        tarball = index.download(ReleaseFile(spec["filename"], spec["url"], spec["sha256"]), Path(tmp),
                                 allowed_url_prefixes=(PRIVATE_PYTHON_URL_PREFIX,))
        extract_root = Path(tmp) / "x"
        with tarfile.open(tarball) as archive:
            archive.extractall(extract_root, filter="data")
        inner = extract_root / "python"
        if not (inner / "bin/python3").exists():
            raise RuntimeUnavailable("private Python tarball has no python/bin/python3")
        if dest.exists():
            shutil.rmtree(dest)
        os.rename(inner, dest)
    return dest / "bin/python3"


def failed_marker(abi: str, stamp: str) -> Path:
    return paths.runtime_dir() / f"failed-{abi}-{stamp[:8]}"


def _marker_fresh(marker: Optional[Path], os_changed: bool) -> bool:
    """A recent failure marker sends later starts straight to the private rung, until the
    OS changed, the app was reinstalled, or a day has passed."""
    if marker is None or not marker.exists() or os_changed:
        return False
    stamp = marker.stat().st_mtime
    with contextlib.suppress(OSError):
        if paths.pristine_manifest().stat().st_mtime > stamp:
            return False
    return time.time() - stamp < 86400


def ensure_runtime(role: str, *, python: str | None = None, index: PackageIndex | None = None) -> RuntimeResult:
    """The full ladder for one launch.  Raises RuntimeUnavailable after step 7 reporting."""
    python = python or sys.executable
    abi = os.environ.get("CHAOTIC_EINK_FAKE_ABI", "").strip() or "cp%d%d" % sys.version_info[:2]
    force_rung = os.environ.get("CHAOTIC_EINK_FORCE_RUNG", "").strip()
    fingerprint = os_fingerprint()
    previous_fp = None
    with contextlib.suppress(OSError):
        previous_fp = paths.os_stamp().read_text()
    os_changed = previous_fp is not None and previous_fp != fingerprint
    if os_changed:
        _log("SteamOS / Python update detected; forcing a full rebuild + probe")
    config = read_json(paths.chaotic_config_file(), {}) or {}
    private_mode = str(config.get("private_python", "auto"))
    failures = []
    attention: list = []
    try:
        lock = load_lock()
        marker = failed_marker(abi, select_offline(abi, lock=lock).stamp())
    except RuntimeUnavailable:
        marker = None
    skip_system = force_rung == "private" or _marker_fresh(marker, os_changed)
    if not skip_system:
        try:
            result = ensure_system_site(python, abi, force_slow=os_changed, index=index)
            _write_os_stamp(fingerprint)
            if marker is not None:
                with contextlib.suppress(OSError):
                    marker.unlink()
            _report_ok(result)
            return result
        except RuntimeUnavailable as error:
            failures.append(error)
            _log(f"system ladder failed for {abi}: {error.reason}")
            if marker is not None and role == "daemon":
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(error.reason)
    if role == "daemon" and private_mode != "off":
        try:
            interp = private_interpreter()
            if interp is None:
                interp = fetch_private_python()
            priv_abi = _python_abi(str(interp))
            result = ensure_system_site(str(interp), priv_abi, index=index)
            why = failures[0].reason if failures else f"forced ({force_rung})"
            result.attention.append(("running_on_private_python", f"Daemon runs on the private Python {priv_abi}: {why}"))
            _write_os_stamp(fingerprint)
            _report_ok(result)
            return result
        except (RuntimeUnavailable, FetchError, OSError, subprocess.SubprocessError) as error:
            failures.append(error if isinstance(error, RuntimeUnavailable) else RuntimeUnavailable(str(error)))
    unresolved = sorted({n for f in failures for n in getattr(f, "unresolved", [])})
    reason = "; ".join(f.reason for f in failures) or "unknown"
    health.set_section("runtime", {"ok": False, "abi": abi, "reason": reason, "unresolved": unresolved})
    message = f"No working runtime for {abi}: {reason}"
    if unresolved:
        message += f" (needs network for: {', '.join(unresolved)})"
    health.raise_attention("runtime_unavailable", message, health.ERROR)
    raise RuntimeUnavailable(reason, unresolved)


def _write_os_stamp(fingerprint: str) -> None:
    with contextlib.suppress(OSError):
        atomic_write_text(paths.os_stamp(), fingerprint)


def _report_ok(result: RuntimeResult) -> None:
    with contextlib.suppress(OSError, TimeoutError):
        health.set_section("runtime", {"ok": True, "abi": result.abi, "site": str(result.site),
                                       "python": result.python, "built": result.built,
                                       "degraded": [f"{n}={c['variant']}" for n, c in result.selection["choices"].items()
                                                    if n in NATIVE_NAMES and c["variant"] != "native"]})
        health.clear_attention("runtime_unavailable")
        codes = {code for code, _ in result.attention}
        for code, message in result.attention:
            health.raise_attention(code, message, health.WARNING)
        for code in ("runtime_degraded", "running_on_private_python"):
            if code not in codes:
                health.clear_attention(code)


# -- maintenance ----------------------------------------------------------------------

def gc_sites(keep_previous: int = 1) -> list[str]:
    """Remove site dirs that are neither current nor mapped by a live process."""
    runtime = paths.runtime_dir()
    if not runtime.is_dir():
        return []
    current = {Path(p.read_text().strip()) for p in runtime.glob("current-*") if p.is_file()}
    mapped = _mapped_paths(runtime)
    sites = sorted((p for p in runtime.glob("site-*") if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
    removed, kept_old = [], 0
    for site in sites:
        if site in current or any(str(m).startswith(str(site)) for m in mapped):
            continue
        if kept_old < keep_previous:
            kept_old += 1
            continue
        shutil.rmtree(site, ignore_errors=True)
        removed.append(site.name)
    for tmp in runtime.glob(".tmp-*"):
        try:
            pid = int(tmp.name.split("-")[2])
        except (IndexError, ValueError):
            pid = -1
        if pid <= 0 or not Path(f"/proc/{pid}").exists():
            shutil.rmtree(tmp, ignore_errors=True)
            removed.append(tmp.name)
    return removed


def _mapped_paths(prefix: Path) -> set[str]:
    out = set()
    for maps in Path("/proc").glob("[0-9]*/maps"):
        with contextlib.suppress(OSError):
            for line in maps.read_text().splitlines():
                if str(prefix) in line:
                    out.add(line.split()[-1])
    return out


def prefetch_next_abi(index: PackageIndex | None = None, *, current: str | None = None,
                      release_check=None) -> dict:
    """Resolve (and fetch) the next ABI's set; write next-abi.json; raise attention."""
    current = current or "cp%d%d" % sys.version_info[:2]
    major, minor = abi_python(current)
    nxt = f"cp{major}{minor + 1}"
    index = index or _new_index()
    lock = load_lock()
    sel = select_offline(nxt, lock=lock)
    notes = resolve_network(sel, index, lock=lock, upgrade=True)
    notes += close_with_network(sel, index, lock=lock)
    save_fetched(lock)
    report = {"abi": nxt, "checked_at": time.time(), "probed": False, "notes": notes,
              "packages": [{"name": n, "variant": c.variant, "version": c.version} for n, c in sorted(sel.choices.items())
                           if n in NATIVE_NAMES]
              + [{"name": n, "variant": "UNRESOLVED", "version": None} for n in sel.unresolved]}
    final = release_check(major, minor + 1) if release_check else _python_release_final(major, minor + 1)
    report["final_release_exists"] = final
    atomic_write_json(paths.next_abi_report(), report)
    if sel.unresolved and final:
        health.raise_attention("next_abi_unresolved",
                               f"Python {major}.{minor + 1} is released but these have no usable wheel yet: "
                               + ", ".join(sel.unresolved))
    else:
        health.clear_attention("next_abi_unresolved")
    return report


def _python_release_final(major: int, minor: int) -> Optional[bool]:
    url = "https://www.python.org/api/v2/downloads/release/?is_published=true&pre_release=false"
    try:
        index = PackageIndex()
        data = json.loads(index._get(url))
    except (FetchError, ValueError):
        return None
    prefix = f"Python {major}.{minor}."
    return any(str(item.get("name", "")).startswith(prefix) for item in data)


def degraded_rehearsal(python: str | None = None) -> dict:
    """Build a throwaway current-ABI site with every PURE_CAPABLE name stripped; probe it."""
    python = python or sys.executable
    abi = "cp%d%d" % sys.version_info[:2]
    sel = select_offline(abi, force_pure=NATIVE_NAMES)
    tmp = Path(tempfile.mkdtemp(prefix=f".tmp-{abi}-{os.getpid()}-rehearsal-", dir=paths.runtime_dir()))
    try:
        build_site(sel, tmp)
        result = probe(tmp, python=python, stage=2)
        deprecation = probe(tmp, python=python, stage=2, deprecations_fatal=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if result.ok:
        health.clear_attention("pure_fallback_broken")
    else:
        health.raise_attention("pure_fallback_broken", f"Stripped-site rehearsal failed: {result.error}")
    if not deprecation.ok and deprecation.raw.get("warning"):
        health.raise_attention("upstream_uses_deprecated_api", deprecation.error[:300], health.INFO)
    return {"ok": result.ok, "error": result.error, "deprecation_ok": deprecation.ok,
            "deprecation_error": deprecation.error, "variants": sel.degraded()}


def as_dict(result: RuntimeResult) -> dict:
    data = asdict(result)
    data["site"] = str(result.site)
    return data

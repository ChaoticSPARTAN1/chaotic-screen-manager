# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Stdlib-only wheel tooling: filename/tag parsing, a PEP 440 / PEP 508 subset, and a
small PyPI JSON client.

This is deliberately minimal and explicit.  It only has to answer questions about a
dozen known distributions (the JSAUX E-Ink runtime set), and every answer it gives is
checked afterwards by the runtime probe (``runtime.py``), so a wrong answer can never
replace a working runtime.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

PYPI_BASE = "https://pypi.org/pypi"
# Where PyPI serves wheel files.  download() refuses any other host unless the caller names one.
PYPI_FILES_PREFIX = "https://files.pythonhosted.org/"
USER_AGENT = "chaotic-eink-runtime/1"


def canonical_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def module_name(name: str) -> str:
    return canonical_name(name).replace("-", "_")


# ---------------------------------------------------------------------------------
# Versions (PEP 440 subset: release segment, pre/post/dev markers, local ignored)
# ---------------------------------------------------------------------------------

_VERSION_RE = re.compile(
    r"^\s*v?(?:(?P<epoch>\d+)!)?(?P<release>\d+(?:\.\d+)*)"
    r"(?:[-_.]?(?P<pre_l>a|b|c|rc|alpha|beta|pre|preview)[-_.]?(?P<pre_n>\d*))?"
    r"(?:(?:-(?P<post_n1>\d+))|(?:[-_.]?(?:post|rev|r)[-_.]?(?P<post_n2>\d*)))?"
    r"(?:[-_.]?dev[-_.]?(?P<dev_n>\d*))?"
    r"(?:\+[a-z0-9.]+)?\s*$",
    re.IGNORECASE,
)

_PRE_ORDER = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "c": 2, "rc": 2, "pre": 2, "preview": 2}


@dataclass(frozen=True, order=True)
class Version:
    key: tuple
    text: str = field(compare=False)
    release: tuple = field(compare=False, default=())
    is_prerelease: bool = field(compare=False, default=False)

    def __str__(self) -> str:
        return self.text


def parse_version(text: str) -> Version:
    match = _VERSION_RE.match(str(text))
    if not match:
        raise ValueError(f"unparseable version: {text!r}")
    release = tuple(int(part) for part in match.group("release").split("."))
    trimmed = list(release)
    while len(trimmed) > 1 and trimmed[-1] == 0:
        trimmed.pop()
    epoch = int(match.group("epoch") or 0)
    pre = (3, 0)  # "no pre-release" sorts after every pre-release
    if match.group("pre_l"):
        pre = (_PRE_ORDER[match.group("pre_l").lower()], int(match.group("pre_n") or 0))
    post_text = match.group("post_n1") or match.group("post_n2")
    has_post = match.group("post_n1") is not None or match.group("post_n2") is not None
    post = (1, int(post_text or 0)) if has_post else (0, 0)
    dev = (0, int(match.group("dev_n") or 0)) if match.group("dev_n") is not None else (1, 0)
    if match.group("dev_n") is not None and not match.group("pre_l") and not has_post:
        pre = (-1, 0)  # X.devN sorts before X.aN
    key = (epoch, tuple(trimmed), pre, post, dev)
    is_pre = bool(match.group("pre_l")) or match.group("dev_n") is not None
    return Version(key=key, text=str(text).strip(), release=release, is_prerelease=is_pre)


_SPEC_RE = re.compile(r"^\s*(~=|===|==|!=|<=|>=|<|>)\s*([^\s,;]+)\s*$")


@dataclass(frozen=True)
class Specifier:
    op: str
    value: str

    def contains(self, version: Version) -> bool:
        op, value = self.op, self.value
        if op in ("==", "!=") and value.endswith(".*"):
            prefix = tuple(int(p) for p in value[:-2].split("."))
            matched = version.release[: len(prefix)] == prefix
            return matched if op == "==" else not matched
        if op == "===":
            return version.text == value
        target = parse_version(value)
        if op == "==":
            return version == target
        if op == "!=":
            return version != target
        if op == "<":
            return version < target and not (version.is_prerelease and version.release == target.release)
        if op == "<=":
            return version <= target
        if op == ">":
            return version > target
        if op == ">=":
            return version >= target
        if op == "~=":
            release = target.release
            if len(release) < 2:
                raise ValueError("~= needs at least two release segments")
            prefix = release[:-1]
            return version >= target and version.release[: len(prefix)] == prefix
        raise ValueError(f"unknown operator {op}")


@dataclass(frozen=True)
class SpecifierSet:
    specs: tuple = ()

    @classmethod
    def parse(cls, text: str) -> "SpecifierSet":
        text = (text or "").strip()
        if not text:
            return cls(())
        specs = []
        for part in text.split(","):
            if not part.strip():
                continue
            match = _SPEC_RE.match(part)
            if not match:
                raise ValueError(f"bad specifier {part!r}")
            specs.append(Specifier(match.group(1), match.group(2)))
        return cls(tuple(specs))

    def contains(self, version: Version | str, *, allow_prerelease: bool = False) -> bool:
        if isinstance(version, str):
            version = parse_version(version)
        if version.is_prerelease and not allow_prerelease:
            return False
        return all(spec.contains(version) for spec in self.specs)

    def __str__(self) -> str:
        return ",".join(f"{s.op}{s.value}" for s in self.specs)


# ---------------------------------------------------------------------------------
# Markers (PEP 508 subset) and requirements
# ---------------------------------------------------------------------------------

_MARKER_TOKEN = re.compile(
    r"\s*(?:(?P<lp>\()|(?P<rp>\))|(?P<op>===|==|!=|<=|>=|~=|<|>|not\s+in\b|in\b)|"
    r"(?P<bool>and\b|or\b)|(?P<str>'[^']*'|\"[^\"]*\")|(?P<var>[A-Za-z_][A-Za-z0-9_.]*))"
)


def default_marker_env(python: tuple[int, int] | None = None) -> dict:
    major, minor = python or sys.version_info[:2]
    return {
        "python_version": f"{major}.{minor}",
        "python_full_version": f"{major}.{minor}.0" if python else platform.python_version(),
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": "x86_64",
        "os_name": "posix",
        "platform_release": "",
        "platform_version": "",
        "implementation_version": f"{major}.{minor}.0",
        "extra": "",
    }


def _tokenize_marker(text: str) -> list[tuple[str, str]]:
    tokens, pos = [], 0
    while pos < len(text):
        if text[pos:].strip() == "":
            break
        match = _MARKER_TOKEN.match(text, pos)
        if not match:
            raise ValueError(f"bad marker near {text[pos:]!r}")
        kind = match.lastgroup
        tokens.append((kind, " ".join(match.group(kind).split())))
        pos = match.end()
    return tokens


def evaluate_marker(text: str, env: dict) -> bool:
    tokens = _tokenize_marker(text)
    pos = 0

    def peek():
        return tokens[pos] if pos < len(tokens) else (None, None)

    def take():
        nonlocal pos
        token = tokens[pos]
        pos += 1
        return token

    def value():
        kind, tok = take()
        if kind == "str":
            return tok[1:-1]
        if kind == "var":
            return str(env.get(tok, ""))
        raise ValueError(f"expected value, got {tok!r}")

    def compare(left: str, op: str, right: str) -> bool:
        if op == "in":
            return left in right
        if op == "not in":
            return left not in right
        try:
            return Specifier(op, right).contains(parse_version(left))
        except ValueError:
            return {"==": left == right, "!=": left != right}.get(op, False)

    def atom() -> bool:
        kind, _ = peek()
        if kind == "lp":
            take()
            result = expr()
            if take()[0] != "rp":
                raise ValueError("missing )")
            return result
        left = value()
        kind, op = take()
        if kind != "op":
            raise ValueError(f"expected operator, got {op!r}")
        right = value()
        return compare(left, op, right)

    def conj() -> bool:
        result = atom()
        while peek() == ("bool", "and"):
            take()
            rhs = atom()
            result = result and rhs
        return result

    def expr() -> bool:
        result = conj()
        while peek() == ("bool", "or"):
            take()
            rhs = conj()
            result = result or rhs
        return result

    result = expr()
    if pos != len(tokens):
        raise ValueError(f"trailing marker tokens in {text!r}")
    return result


_REQ_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[(?P<extras>[^\]]*)\])?\s*"
    r"(?:\((?P<spec_paren>[^)]*)\)|(?P<spec>[^;]*))?\s*(?:;\s*(?P<marker>.*))?$"
)


@dataclass(frozen=True)
class Requirement:
    name: str
    specifier: SpecifierSet
    marker: str = ""
    extras: tuple = ()

    @classmethod
    def parse(cls, text: str) -> "Requirement":
        match = _REQ_RE.match(text)
        if not match:
            raise ValueError(f"bad requirement {text!r}")
        spec = (match.group("spec_paren") or match.group("spec") or "").strip()
        extras = tuple(e.strip() for e in (match.group("extras") or "").split(",") if e.strip())
        return cls(canonical_name(match.group("name")), SpecifierSet.parse(spec),
                   (match.group("marker") or "").strip(), extras)

    def applies(self, env: dict) -> bool:
        """True when the marker matches; requirements that need an extra never apply."""
        if not self.marker:
            return True
        if "extra" in self.marker:
            return False
        return evaluate_marker(self.marker, env)


def metadata_requires(metadata_text: str) -> list[str]:
    return [line.split(":", 1)[1].strip() for line in metadata_text.splitlines()
            if line.lower().startswith("requires-dist:")]


def metadata_field(metadata_text: str, key: str) -> str:
    prefix = key.lower() + ":"
    for line in metadata_text.splitlines():
        if line.lower().startswith(prefix):
            return line.split(":", 1)[1].strip()
        if not line.strip():
            break
    return ""


# ---------------------------------------------------------------------------------
# Wheel filenames and the tag matcher
# ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class WheelName:
    filename: str
    name: str
    version: str
    tags: frozenset  # of (python, abi, platform)


def parse_wheel_filename(filename: str) -> WheelName:
    base = os.path.basename(filename)
    if not base.endswith(".whl"):
        raise ValueError(f"not a wheel: {filename}")
    parts = base[:-4].split("-")
    if len(parts) == 6:
        name, version, _build, py, abi, plat = parts
    elif len(parts) == 5:
        name, version, py, abi, plat = parts
    else:
        raise ValueError(f"bad wheel filename: {filename}")
    tags = frozenset((p, a, pl) for p in py.split(".") for a in abi.split(".") for pl in plat.split("."))
    return WheelName(base, canonical_name(name), version, tags)


_LEGACY_MANYLINUX = {"manylinux1_x86_64": (2, 5), "manylinux2010_x86_64": (2, 12),
                     "manylinux2014_x86_64": (2, 17)}
_MANYLINUX_RE = re.compile(r"^manylinux_(\d+)_(\d+)_x86_64$")


def host_glibc() -> tuple[int, int]:
    try:
        text = os.confstr("CS_GNU_LIBC_VERSION") or ""
        major, minor = text.split()[1].split(".")[:2]
        return int(major), int(minor)
    except (ValueError, IndexError, OSError, AttributeError):
        return (2, 17)


def _platform_ok(plat: str, glibc: tuple[int, int]) -> bool:
    if plat == "any":
        return True
    if plat in _LEGACY_MANYLINUX:
        return _LEGACY_MANYLINUX[plat] <= glibc
    match = _MANYLINUX_RE.match(plat)
    if match:
        return (int(match.group(1)), int(match.group(2))) <= glibc
    return False  # musllinux, other arches, macOS, Windows


def tag_rank(tag: tuple, python: tuple[int, int], glibc: tuple[int, int]) -> Optional[int]:
    """0 = exact ABI, 1 = abi3, 2 = pure; None = unusable on this interpreter/host."""
    py, abi, plat = tag
    if not _platform_ok(plat, glibc):
        return None
    major, minor = python
    exact = f"cp{major}{minor}"
    if py == exact and abi == exact:
        return 0
    if abi == "abi3" and py.startswith("cp3"):
        try:
            if int(py[3:]) <= minor:
                return 1
        except ValueError:
            return None
    if abi == "none" and plat == "any" and py in ("py3", f"py{major}{minor}", "py2.py3"):
        return 2
    return None


def wheel_rank(filename: str, python: tuple[int, int], glibc: tuple[int, int] | None = None) -> Optional[int]:
    glibc = glibc or host_glibc()
    ranks = [r for r in (tag_rank(t, python, glibc) for t in parse_wheel_filename(filename).tags) if r is not None]
    return min(ranks) if ranks else None


def abi_python(abi: str) -> tuple[int, int]:
    match = re.match(r"^cp(\d)(\d+)$", abi)
    if not match:
        raise ValueError(f"bad ABI tag {abi!r}")
    return int(match.group(1)), int(match.group(2))


# ---------------------------------------------------------------------------------
# PyPI client
# ---------------------------------------------------------------------------------

class FetchError(RuntimeError):
    pass


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """No credential is ever sent to PyPI, and every file is checked against its SHA-256; a
    redirect is still followed only to another https URL, never down to plain http."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise urllib.error.HTTPError(req.full_url, code, f"redirect to a non-https URL refused: {msg}",
                                         headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    opener = urllib.request.build_opener(_HttpsOnlyRedirects())
    with opener.open(request, timeout=timeout) as response:  # noqa: S310 (fixed https base)
        return response.read()


@dataclass
class ReleaseFile:
    filename: str
    url: str
    sha256: str
    requires_python: str = ""
    yanked: bool = False


class PackageIndex:
    """PyPI JSON API reader.  ``base_url`` may be ``file://`` (fixtures) or unroutable
    (offline tests); ``attempts`` counts every network access so tests can assert zero."""

    def __init__(self, base_url: str | None = None, *, timeout: float = 20.0,
                 opener: Callable[[str, float], bytes] | None = None):
        self.base_url = (base_url or os.environ.get("CHAOTIC_EINK_PYPI_BASE") or PYPI_BASE).rstrip("/")
        self.timeout = timeout
        self.opener = opener or _default_opener
        self.attempts = 0
        self._cache: dict[str, dict] = {}

    def _get(self, url: str) -> bytes:
        self.attempts += 1
        if url.startswith("file://"):
            try:
                return Path(url[7:]).read_bytes()
            except OSError as error:
                raise FetchError(f"{url}: {error}") from error
        try:
            return self.opener(url, self.timeout)
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as error:
            raise FetchError(f"{url}: {error}") from error

    def project(self, name: str) -> dict:
        key = canonical_name(name)
        if key not in self._cache:
            if self.base_url.startswith("file://"):
                url = f"{self.base_url}/{key}.json"
            else:
                url = f"{self.base_url}/{key}/json"
            try:
                self._cache[key] = json.loads(self._get(url))
            except json.JSONDecodeError as error:
                raise FetchError(f"{url}: bad JSON: {error}") from error
        return self._cache[key]

    def release_files(self, name: str) -> dict[str, list[ReleaseFile]]:
        data = self.project(name)
        out: dict[str, list[ReleaseFile]] = {}
        for version, files in (data.get("releases") or {}).items():
            out[version] = [
                ReleaseFile(f["filename"], f.get("url", ""), (f.get("digests") or {}).get("sha256", ""),
                            f.get("requires_python") or "", bool(f.get("yanked")))
                for f in files if f.get("filename", "").endswith(".whl")
            ]
        return out

    def download(self, release: ReleaseFile, dest_dir: Path, *,
                 allowed_url_prefixes: tuple[str, ...] = (PYPI_FILES_PREFIX,)) -> Path:
        """Fetch ``release`` into ``dest_dir`` and verify it against its sha256.

        Trust model: the PyPI fallback (used when a SteamOS update brings a Python we have no
        vendored wheel for) trusts PyPI's JSON API over HTTPS to name the file and its digest; we
        then insist the file comes from PyPI's own file host and matches that digest.  Vendored and
        pinned files are checked the same way.  A release without a digest is refused outright.
        """
        name = release.filename
        if not name or name != Path(name).name or name.startswith("."):
            raise FetchError(f"refusing odd release filename {name!r}")
        expected = (release.sha256 or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise FetchError(f"refusing {name}: the index gave no usable sha256")
        if not any(release.url.startswith(prefix) for prefix in allowed_url_prefixes):
            raise FetchError(f"refusing {name}: unexpected download host in {release.url!r}")
        dest_dir.mkdir(parents=True, exist_ok=True)
        data = self._get(release.url)
        digest = hashlib.sha256(data).hexdigest()
        if digest != expected:
            raise FetchError(f"sha256 mismatch for {release.filename}: {digest} != {release.sha256}")
        target = dest_dir / release.filename
        tmp = target.with_suffix(".part")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        return target


def candidate_versions(index: PackageIndex, name: str, python: tuple[int, int], *,
                       glibc: tuple[int, int] | None = None, pure_only: bool = False
                       ) -> list[tuple[Version, ReleaseFile, int]]:
    """Every (version, best wheel, rank) usable on ``python``, ascending by version."""
    glibc = glibc or host_glibc()
    py_env = f"{python[0]}.{python[1]}.0"
    out = []
    for version_text, files in index.release_files(name).items():
        try:
            version = parse_version(version_text)
        except ValueError:
            continue
        if version.is_prerelease:
            continue
        best: tuple[int, ReleaseFile] | None = None
        for release in files:
            if release.yanked:
                continue
            if release.requires_python:
                try:
                    if not SpecifierSet.parse(release.requires_python).contains(py_env):
                        continue
                except ValueError:
                    pass
            rank = wheel_rank(release.filename, python, glibc)
            if rank is None or (pure_only and rank != 2):
                continue
            if best is None or rank < best[0]:
                best = (rank, release)
        if best is not None:
            out.append((version, best[1], best[0]))
    out.sort(key=lambda item: item[0])
    return out


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iter_requirements(texts: Iterable[str]) -> list[Requirement]:
    out = []
    for text in texts:
        try:
            out.append(Requirement.parse(text))
        except ValueError:
            continue
    return out

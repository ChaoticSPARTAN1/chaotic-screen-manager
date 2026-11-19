#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Build the public copy of this repository: a clean tree with fresh history and no remote push.

    python3 tools/export_public.py --out ../Chaotic-public [--denylist FILE] [--verify-zip ZIP]
    python3 tools/export_public.py --out X --approve-images   (after looking at each listed image)

What it does:
1. Copies the tracked and new (not ignored) files, except the private ones (EXCLUDE): planning
   and hand-off notes, JSAUX package files (users import them from their own zip), and
   captures of JSAUX's closed binaries.
2. Scans every exported file name and file body (binary files too, as raw bytes, and every
   member of each vendored .whl, with bounded sizes) against a
   deny-list of personal identifiers (``--denylist``, default ``plans/public-denylist.txt``; that
   file itself is private) plus generic secret patterns, and refuses symlinks, unknown binary
   types, PNGs carrying text/EXIF/time metadata and a .gitignore that would let JSAUX files or
   album working files be committed. Text is scanned twice: as written, and with adjacent string
   literals joined (``"ab" + "cd"``, ``"ab" "cd"``, a backslash line break between them), so a
   value split across literals is still caught. Every image (PNG, SVG, ...) must also be listed
   by its SHA-256 in the private approvals file (``--images-approved``, default
   ``plans/approved-images.txt``): a new or changed image refuses the export until a person has
   looked at its pixels and recorded it with ``--approve-images``.
   Any hit aborts the export and leaves nothing behind.
   The working tree must be clean (``git status --porcelain`` empty) unless ``--allow-dirty``.
3. Optionally (``--verify-zip``) imports the JSAUX zip into a throwaway copy and runs all three
   test suites there, which proves the public tree works when built from a user's zip.
4. Creates a new git repository in ``--out`` with ONE commit by the public identity. It never
   adds a remote and never pushes; that is a separate, manual step.
"""
from __future__ import annotations

import argparse
import bisect
import fnmatch
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
AUTHOR = "ChaoticSPARTAN1"
AUTHOR_EMAIL = "7498313+ChaoticSPARTAN1@users.noreply.github.com"   # GitHub's no-reply address

EXCLUDE = [
    "plans/*",
    "*/docs/HANDOFF.md",
    "*/docs/PAUSE-HANDOFF-*",
    # JSAUX E-Ink package files: imported at setup from the user's own zip (keep only the manifest)
    "chaotic-eink/upstream/*",
    # captures of JSAUX's closed PIXEL binaries / unit files (maintainer-only, regenerated from a zip)
    "chaotic-pixel/upstream/baseline/*/nm-ledmatrix.txt",
    "chaotic-pixel/upstream/baseline/*/ldd-r.txt",
    "chaotic-pixel/upstream/baseline/*/unit-*",
    "chaotic-pixel/upstream/baseline/*/mangoapp-execstart.txt",
]
KEEP = ["chaotic-eink/upstream/UPSTREAM.json"]
# Images may only be the project's own artwork and screenshots; anything else (a photo that slipped
# in, an album thumbnail) refuses the export instead of being published.
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".dng")
PHOTO_SUFFIXES = (".jpg", ".jpeg", ".heic", ".heif", ".dng")
IMAGE_ALLOW = ["art/*", "docs/*", "*/docs/*", "chaotic-eink/templates/*", "*/tests/fixtures/*"]


def image_problems(files: list[str]) -> list[str]:
    out = []
    for rel in files:
        low = rel.lower()
        if "chaotic albums" in low or low.endswith("/album.json") or low == "album.json":
            out.append(f"{rel}: photo album data")
        elif low.endswith(PHOTO_SUFFIXES):
            out.append(f"{rel}: camera photo format")
        elif low.endswith(IMAGE_SUFFIXES) and not any(fnmatch.fnmatch(rel, pat) for pat in IMAGE_ALLOW):
            out.append(f"{rel}: image outside art/, docs/ or templates/")
    return out
# Files that are not UTF-8 text must have one of these suffixes (everything in the export today:
# vendored wheels, project PNGs, vendored fonts; plus the usual web/icon formats).
BINARY_SUFFIXES = (".whl", ".png", ".svg", ".ttf", ".otf", ".woff2", ".ico")
# Binary test fixtures we made ourselves (e.g. a Steam shortcuts.vdf with sample entries); the
# deny-list scan still reads them as bytes.
FIXTURE_BINARY = ("*/tests/fixtures/*.vdf",)
# PNG chunks that can carry personal data (author/software text, camera EXIF, a timestamp).
PNG_METADATA_CHUNKS = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"}
# What the exported .gitignore must contain (leading "/" optional): JSAUX's files are imported from
# the user's zip and must never be committed back, and album working folders stay private.
GITIGNORE_REQUIRED = ["chaotic-eink/upstream/*", "!chaotic-eink/upstream/README.md",
                      "!chaotic-eink/upstream/UPSTREAM.json"]
GITIGNORE_CHAOTIC_DIR = {".chaotic/", ".chaotic", "**/.chaotic/", "**/.chaotic"}


def symlink_problems(root: Path, files: list[str]) -> list[str]:
    """Any candidate that is a symlink, or reached through one, is refused (never followed)."""
    base = root.resolve()
    out = []
    for rel in files:
        path = root / rel
        if path.is_symlink():
            out.append(f"{rel}: symlink (refused, never followed)")
        elif path.resolve() != base / rel:
            out.append(f"{rel}: reached through a symlinked folder")
    return out


def is_text(data: bytes) -> bool:
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def png_problems(rel: str, data: bytes) -> list[str]:
    """Refuse PNGs with metadata chunks; parses chunk headers only (no image library)."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return [f"{rel}: .png that is not a PNG"]
    out, i = [], 8
    while i + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[i:i + 8])
        if kind in PNG_METADATA_CHUNKS:
            out.append(f"{rel}: PNG carries a {kind.decode('latin-1')} metadata chunk (strip it first)")
        if kind == b"IEND":
            break
        i += 12 + length
    else:
        out.append(f"{rel}: truncated PNG")
    return out


def binary_problems(root: Path, files: list[str]) -> list[str]:
    out = []
    for rel in files:
        try:
            data = (root / rel).read_bytes()
        except OSError as error:
            out.append(f"{rel}: unreadable ({error})")
            continue
        low = rel.lower()
        if low.endswith(".png"):
            out += png_problems(rel, data)
        elif (not is_text(data) and not low.endswith(BINARY_SUFFIXES)
              and not any(fnmatch.fnmatch(rel, pat) for pat in FIXTURE_BINARY)):
            out.append(f"{rel}: binary file of a type the export does not know (allowed: {', '.join(BINARY_SUFFIXES)})")
    return out


def gitignore_problems(text: str | None) -> list[str]:
    if text is None:
        return [".gitignore: missing from the export"]
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        neg = line.startswith("!")
        body = line[1:] if neg else line
        lines.append(("!" if neg else "") + (body[1:] if body.startswith("/") else body))
    out = [f".gitignore: missing the rule {rule!r}" for rule in GITIGNORE_REQUIRED if rule not in lines]
    allowed = set(GITIGNORE_REQUIRED)
    out += [f".gitignore: {line!r} re-includes a JSAUX upstream file" for line in lines
            if line.startswith("!chaotic-eink/upstream") and line not in allowed]
    if not GITIGNORE_CHAOTIC_DIR & set(lines):
        out.append(".gitignore: missing the rule '.chaotic/' (album working files)")
    # git applies the last matching rule, so the exceptions must follow the last ignore rule
    last_ignore = max((i for i, line in enumerate(lines) if line == GITIGNORE_REQUIRED[0]), default=-1)
    for rule in GITIGNORE_REQUIRED[1:]:
        if rule in lines and lines.index(rule) < last_ignore:
            out.append(f".gitignore: {rule!r} must come after {GITIGNORE_REQUIRED[0]!r}")
    return out


def dirty_tree(repo: Path) -> list[str]:
    """``git status --porcelain`` lines (changes and untracked, not-ignored files)."""
    out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=repo,
                         capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line.strip()]


SECRETS = [r"sk-ant-[A-Za-z0-9_-]{10,}", r"sk-[A-Za-z0-9]{32,}", r"ghp_[A-Za-z0-9]{30,}", r"github[_]pat_",
           r"(?<![A-Za-z0-9+/])AKIA[0-9A-Z]{16}(?![A-Za-z0-9+/=])", r"AIza[0-9A-Za-z_-]{30,}", r"BEGIN [A-Z ]*PRIVATE KEY",
           r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.", r"xox[baprs]-[A-Za-z0-9-]{10,}"]
UPSTREAM_README = """# upstream/ (filled at setup)

JSAUX's E-Ink daemon files go here. They are not part of this repository: run

    python3 chaotic-eink/tools/import_jsaux_zip.py ~/Downloads/JSAUX-E-INK-V1.3-Installer.zip

(or `./setup.sh`), which copies them out of your official JSAUX installer zip and checks each
file against `UPSTREAM.json`. See ../NOTICE.md and ../../COMPATIBILITY.md.
"""


def candidate_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                         cwd=REPO, capture_output=True, check=True).stdout.decode()
    # lexists, not is_file: symlinks stay in the list so symlink_problems() can refuse them
    return sorted({f for f in out.split("\0") if f and os.path.lexists(REPO / f) and not (REPO / f).is_dir()})


def excluded(rel: str) -> bool:
    if rel in KEEP:
        return False
    return any(fnmatch.fnmatch(rel, pat) for pat in EXCLUDE) or "__pycache__" in rel or rel.endswith(".pyc")


def load_denylist(path: Path) -> list[tuple[re.Pattern, bool]]:
    rules = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        own_only = line.startswith("path:")
        rules.append((re.compile(line[5:] if own_only else line, re.I), own_only))
    return rules


# Size bounds for reading wheel members (a wheel is a zip; a member larger than this, or a wheel
# that expands past the total, refuses the export instead of being read into memory).
WHEEL_MEMBER_MAX = 64 * 1024 * 1024
WHEEL_TOTAL_MAX = 256 * 1024 * 1024
WHEEL_MEMBERS_MAX = 20000


# The seam between two adjacent string literals: a quote, then only "+", blanks or a (backslash)
# line break, then a quote (optionally with a Python r/b/f/u prefix).  Removing the seams joins
# "MT" + "ABG", "MT" "ABG" and 'MT' <backslash-newline> 'ABG' back into one value.
LITERAL_SEAM = re.compile(r"""["'](?:\\?\r?\n|[ \t])*(?:\+(?:\\?\r?\n|[ \t])*)?[rRbBfFuU]{0,2}["']""")


def join_literals(text: str) -> tuple[str, list[int], list[int]] | None:
    """``text`` with every literal seam removed, plus a map back to the original offsets
    (where each segment starts in the joined text, and in ``text``); None when there is no seam."""
    pieces, joined_starts, original_starts = [], [0], [0]
    last = size = 0
    for m in LITERAL_SEAM.finditer(text):
        pieces.append(text[last:m.start()])
        size += m.start() - last
        last = m.end()
        joined_starts.append(size)
        original_starts.append(last)
    if not pieces:
        return None
    pieces.append(text[last:])
    return "".join(pieces), joined_starts, original_starts


def _rule_hits(text: str, rules, secret_res, third_party: bool):
    for rx, own_only in rules:
        if own_only and third_party:
            continue
        for m in rx.finditer(text):
            yield m.start(), m.group(0).lower(), f"personal identifier ({rx.pattern})"
    for rx in secret_res:
        for m in rx.finditer(text):
            yield m.start(), m.group(0).lower(), f"looks like a secret ({rx.pattern})"


def _scan_text(name: str, text: str, rules, secret_res, third_party: bool) -> list[str]:
    hits, seen = [], set()
    for start, value, what in _rule_hits(text, rules, secret_res, third_party):
        seen.add((what, value))
        hits.append(f"{name}:{text.count(chr(10), 0, start) + 1}: {what}")
    joined = join_literals(text) if "\0" not in text else None   # binary data has no source literals
    if joined is not None:
        flat, joined_starts, original_starts = joined
        for start, value, what in _rule_hits(flat, rules, secret_res, third_party):
            if (what, value) in seen:       # already reported from the text as written
                continue
            seen.add((what, value))
            i = bisect.bisect_right(joined_starts, start) - 1
            where = original_starts[i] + start - joined_starts[i]
            hits.append(f"{name}:{text.count(chr(10), 0, where) + 1}: {what}, split across string literals")
    return hits


def _name_hits(name: str, rules, third_party: bool) -> list[str]:
    return [f"{name}: file name matches {rx.pattern!r}" for rx, own_only in rules
            if not (own_only and third_party) and rx.search(name)]


def scan_wheel(root: Path, rel: str, rules, secret_res, third_party: bool) -> list[str]:
    """Open a .whl (a zip) and scan every member's name and body, with bounded sizes."""
    hits = []
    try:
        with zipfile.ZipFile(root / rel) as zf:
            infos = zf.infolist()
            if len(infos) > WHEEL_MEMBERS_MAX:
                return [f"{rel}: wheel has {len(infos)} members (more than {WHEEL_MEMBERS_MAX})"]
            total = 0
            for info in infos:
                name = f"{rel}!{info.filename}"
                hits += [f"{name}: member name matches {rx.pattern!r}" for rx, own_only in rules
                         if not (own_only and third_party) and rx.search(info.filename)]
                if info.is_dir():
                    continue
                if info.file_size > WHEEL_MEMBER_MAX:
                    hits.append(f"{name}: member is {info.file_size} bytes (more than {WHEEL_MEMBER_MAX})")
                    continue
                total += info.file_size
                if total > WHEEL_TOTAL_MAX:
                    hits.append(f"{rel}: wheel expands past {WHEEL_TOTAL_MAX} bytes")
                    break
                with zf.open(info) as fh:
                    data = fh.read(WHEEL_MEMBER_MAX + 1)
                if len(data) > WHEEL_MEMBER_MAX:   # the header understated the size
                    hits.append(f"{name}: member expands past {WHEEL_MEMBER_MAX} bytes")
                    continue
                text = data.decode("utf-8", errors="surrogateescape")
                hits += _scan_text(name, text, rules, secret_res, third_party)
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError) as error:
        hits.append(f"{rel}: wheel could not be read ({error})")
    return hits


def scan(root: Path, files: list[str], rules) -> list[str]:
    hits = []
    secret_res = [re.compile(p) for p in SECRETS]
    for rel in files:
        third_party = rel.startswith("chaotic-eink/vendor/")
        hits += _name_hits(rel, rules, third_party)
        low = rel.lower()
        if low.endswith(".whl"):
            hits += scan_wheel(root, rel, rules, secret_res, third_party)
            continue
        if low.endswith(IMAGE_SUFFIXES):
            continue          # image data; PNG metadata is checked separately
        try:
            # every other file is scanned, binary ones too: undecodable bytes are kept as surrogates
            text = (root / rel).read_bytes().decode("utf-8", errors="surrogateescape")
        except OSError as error:
            hits.append(f"{rel}: unreadable ({error})")
            continue
        hits += _scan_text(rel, text, rules, secret_res if not third_party else [], third_party)
    return hits


# Images people look at (raster and vector): the deny-list cannot read what a picture shows, so
# each one must be approved by hash after a person has looked at it.
REVIEWED_IMAGE_SUFFIXES = IMAGE_SUFFIXES + (".svg", ".ico")


def load_image_approvals(path: Path) -> set[str]:
    """SHA-256 digests from the approvals file (``<sha256>  <path>`` lines, # comments)."""
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return set()
    out = set()
    for line in lines:
        field = line.split("#", 1)[0].split()
        if field and re.fullmatch(r"[0-9a-f]{64}", field[0]):
            out.add(field[0])
    return out


def unapproved_images(root: Path, files: list[str], approved: set[str]) -> list[tuple[str, str]]:
    """(path, sha256) of every image whose exact bytes nobody has approved yet."""
    out = []
    for rel in files:
        if rel.lower().endswith(REVIEWED_IMAGE_SUFFIXES):
            try:
                digest = hashlib.sha256((root / rel).read_bytes()).hexdigest()
            except OSError:
                continue            # binary_problems reports it
            if digest not in approved:
                out.append((rel, digest))
    return out


def record_image_approvals(path: Path, pending: list[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d")
    new = not path.exists()
    with open(path, "a", encoding="utf-8") as fh:
        if new:
            fh.write("# PRIVATE (never exported): images a person has looked at and approved for the public\n"
                     "# tree, by SHA-256 of their exact bytes. Read by tools/export_public.py.\n")
        for rel, digest in pending:
            fh.write(f"{digest}  {rel}  # approved {stamp}\n")


def copy_tree(dest: Path, files: list[str]) -> None:
    for rel in files:
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, out, follow_symlinks=False)
    (dest / "chaotic-eink/upstream").mkdir(parents=True, exist_ok=True)
    (dest / "chaotic-eink/upstream/README.md").write_text(UPSTREAM_README)


def verify_with_zip(tree: Path, zip_path: Path) -> None:
    """Import the zip into a throwaway copy and run all test suites there."""
    with tempfile.TemporaryDirectory(prefix="chaotic-verify-") as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(tree, work, ignore=shutil.ignore_patterns(".git"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        steps = [
            ["/usr/bin/python3", "-I", "-B", "chaotic-eink/tools/import_jsaux_zip.py", str(zip_path)],
            ["./chaotic-launcher/run_tests.sh"],
            ["./installer/run_tests.sh"],
            ["/usr/bin/python3", "-B", "-m", "unittest", "discover", "-s", "tests", "-t", "."],
            ["./chaotic-eink/run_tests.sh"],
        ]
        cwds = [work, work, work, work / "chaotic-pixel", work]
        for cmd, cwd in zip(steps, cwds):
            print("verify:", " ".join(cmd), flush=True)
            r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=1800)
            lines = (r.stdout + r.stderr).strip().splitlines()
            shown = [l for l in lines if l.startswith(("FAIL:", "ERROR:", "AssertionError", "Traceback"))][:12]
            shown += lines[-3:]
            print("   ", "\n    ".join(shown))
            if r.returncode != 0:
                raise SystemExit(f"verification failed: {' '.join(cmd)}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--denylist", type=Path, default=REPO / "plans/public-denylist.txt")
    ap.add_argument("--verify-zip", type=Path, help="JSAUX E-Ink installer zip: run all tests on the export")
    ap.add_argument("--version", default="0.2.0")
    ap.add_argument("--allow-dirty", action="store_true",
                    help="export even with uncommitted or untracked (not ignored) changes")
    ap.add_argument("--images-approved", type=Path, default=REPO / "plans/approved-images.txt",
                    help="private list of approved image SHA-256 digests")
    ap.add_argument("--approve-images", action="store_true",
                    help="record every image the export would refuse as approved, then stop without "
                         "exporting (only after a person has looked at each one)")
    a = ap.parse_args(argv)
    out = a.out.resolve()
    if out == REPO or REPO in out.parents:
        raise SystemExit("--out must be outside this repository")
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} exists and is not empty; remove it or choose another --out")
    dirty = dirty_tree(REPO)
    if dirty and not a.allow_dirty:
        print("EXPORT REFUSED: the working tree has uncommitted or untracked changes "
              "(commit them, or pass --allow-dirty):")
        for line in dirty[:30]:
            print("  ", line)
        return 1
    if dirty:
        print(f"WARNING: exporting {len(dirty)} uncommitted change(s) (--allow-dirty). This export holds "
              "content no private commit has: use it for checks only, commit and re-export before publishing.")
    files = [f for f in candidate_files() if not excluded(f)]
    rules = load_denylist(a.denylist)
    links = symlink_problems(REPO, files)
    if links:
        print("EXPORT REFUSED: symlinks are never exported:")
        for h in links[:60]:
            print("  ", h)
        return 1
    hits = image_problems(files) + binary_problems(REPO, files) + scan(REPO, files, rules)
    if hits:
        print("EXPORT REFUSED: personal or secret data found:")
        for h in hits[:60]:
            print("  ", h)
        print(f"({len(hits)} hits)")
        return 1
    pending = unapproved_images(REPO, files, load_image_approvals(a.images_approved))
    if a.approve_images:
        if pending:
            record_image_approvals(a.images_approved, pending)
        print(f"approved {len(pending)} image(s) in {a.images_approved}; nothing exported")
        for rel, digest in pending:
            print(f"   {digest[:16]}  {rel}")
        return 0
    if pending:
        print("EXPORT REFUSED: new or changed images nobody has approved (a picture can show a name, a "
              "place or a serial the text scan cannot read). Look at each one, then run again with "
              "--approve-images:")
        for rel, digest in pending[:60]:
            print(f"   {rel}  (sha256 {digest[:16]}...)")
        return 1
    print(f"scan clean: {len(files)} files, {len(rules)} deny rules + {len(SECRETS)} secret patterns")
    out.parent.mkdir(parents=True, exist_ok=True)
    final, out = out, Path(tempfile.mkdtemp(prefix=f".{out.name}.building-", dir=out.parent))
    try:   # build in a private temp folder; it replaces --out only when everything passed
        copy_tree(out, files)
        copied = [str(p.relative_to(out)) for p in out.rglob("*") if p.is_file() or p.is_symlink()]
        ignore = out / ".gitignore"
        rescan = (symlink_problems(out, copied) + image_problems(copied) + binary_problems(out, copied)
                  + scan(out, copied, rules) + gitignore_problems(ignore.read_text() if ignore.is_file() else None)
                  + [f"{rel}: image not approved" for rel, _ in
                     unapproved_images(out, copied, load_image_approvals(a.images_approved))])
        if rescan:
            raise SystemExit("post-copy scan failed:\n  " + "\n  ".join(rescan[:20]))
        if a.verify_zip:
            verify_with_zip(out, a.verify_zip)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    stamp = f"{int(time.time())} +0000"     # UTC offset: the commit dates carry no local timezone
    env = dict(os.environ, GIT_AUTHOR_NAME=AUTHOR, GIT_AUTHOR_EMAIL=AUTHOR_EMAIL,
               GIT_COMMITTER_NAME=AUTHOR, GIT_COMMITTER_EMAIL=AUTHOR_EMAIL,
               GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp, TZ="UTC")
    git = lambda *args: subprocess.run(["git", *args], cwd=out, env=env, check=True,   # noqa: E731
                                       capture_output=True, text=True)
    git("init", "-q", "-b", "main")
    git("config", "user.name", AUTHOR)
    git("config", "user.email", AUTHOR_EMAIL)
    git("add", "-A")
    git("commit", "-q", "-m", f"Chaotic Screen Manager {a.version}")
    head = git("log", "--format=%h %an <%ae> %s", "-1").stdout.strip()
    if final.exists():
        final.rmdir()          # only ever an empty folder (checked above)
    out.rename(final)
    print(f"public repo ready: {final}\n  {head}\n  no remote configured, nothing pushed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

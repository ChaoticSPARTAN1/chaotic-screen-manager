# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""tools/export_public.py safety checks (pure functions + one end-to-end run in a scratch git repo)."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import os
import re
import struct
import subprocess
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
GOOD_IGNORE = ("__pycache__/\nchaotic-eink/upstream/*\n!chaotic-eink/upstream/README.md\n"
               "!chaotic-eink/upstream/UPSTREAM.json\n.chaotic/\n")
# git in scratch repos must not read the user's config (hooks, signing, identity)
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def _load():
    spec = importlib.util.spec_from_file_location("export_public_under_test", REPO / "tools/export_public.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _png(*extra: bytes) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + b"".join(chunk(k, b"x") for k in extra)
            + chunk(b"IDAT", zlib.compress(b"\0\0")) + chunk(b"IEND", b""))


class Checks(unittest.TestCase):
    def setUp(self):
        self.ep = _load()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_symlinks_are_refused(self):
        (self.root / "real").mkdir()
        (self.root / "real/a.txt").write_text("a")
        (self.root / "link.txt").symlink_to(self.root / "real/a.txt")
        (self.root / "dirlink").symlink_to(self.root / "real")
        got = self.ep.symlink_problems(self.root, ["real/a.txt", "link.txt", "dirlink/a.txt"])
        self.assertEqual([g.split(":")[0] for g in got], ["link.txt", "dirlink/a.txt"])

    def test_png_metadata_chunks_are_refused(self):
        self.assertEqual(self.ep.png_problems("a.png", _png(b"bKGD", b"pHYs")), [])
        for kind in (b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"):
            with self.subTest(kind=kind):
                self.assertTrue(self.ep.png_problems("a.png", _png(kind)))
        self.assertTrue(self.ep.png_problems("a.png", b"GIF89a"))

    def test_unknown_binary_types_are_refused(self):
        (self.root / "ok.txt").write_text("hello")
        (self.root / "font.ttf").write_bytes(b"\0\1\2\xff")
        (self.root / "blob.bin").write_bytes(b"\0\1\2\xff")
        (self.root / "notes.md").write_bytes(b"latin-1 caf\xe9")
        (self.root / "art.png").write_bytes(_png(b"tEXt"))
        got = sorted(g.split(":")[0] for g in self.ep.binary_problems(
            self.root, ["ok.txt", "font.ttf", "blob.bin", "notes.md", "art.png"]))
        self.assertEqual(got, ["art.png", "blob.bin", "notes.md"])

    def test_non_utf8_files_are_still_scanned(self):
        (self.root / "font.ttf").write_bytes(b"\xff\xfe secret-name \0\xff")
        rules = [(__import__("re").compile("secret-name", 2), False)]
        self.assertTrue(self.ep.scan(self.root, ["font.ttf"], rules))

    def _wheel(self, name: str, members: dict) -> str:
        rel = f"chaotic-eink/vendor/wheelhouse/{name}"
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(self.root / rel, "w", zipfile.ZIP_DEFLATED) as zf:
            for member, body in members.items():
                zf.writestr(member, body)
        return rel

    def test_wheel_members_are_scanned(self):
        rules = [(re.compile("secret-name", re.I), False), (re.compile("own-only", re.I), True)]
        clean = self._wheel("clean-1.0-py3-none-any.whl", {"pkg/a.py": "x = 1\n", "pkg/b.so": b"\0\xff own-only"})
        self.assertEqual(self.ep.scan(self.root, [clean], rules), [])
        body = self._wheel("body-1.0-py3-none-any.whl", {"pkg/a.py": "x = 1\n# Secret-Name here\n"})
        got = self.ep.scan(self.root, [body], rules)
        self.assertEqual(len(got), 1)
        self.assertIn("!pkg/a.py:2: personal identifier", got[0])
        named = self._wheel("named-1.0-py3-none-any.whl", {"pkg/secret-name.txt": "ok"})
        self.assertIn("member name matches", self.ep.scan(self.root, [named], rules)[0])
        key = "sk-ant-" + "a" * 20
        secret = self._wheel("key-1.0-py3-none-any.whl", {"pkg/c.py": f"KEY = '{key}'\n"})
        self.assertIn("looks like a secret", self.ep.scan(self.root, [secret], rules)[0])

    def test_wheel_sizes_are_bounded(self):
        rel = self._wheel("big-1.0-py3-none-any.whl", {"pkg/big.bin": b"\0" * 4096})
        self.ep.WHEEL_MEMBER_MAX = 1024
        self.assertIn("member is 4096 bytes", self.ep.scan(self.root, [rel], [])[0])
        self.ep.WHEEL_MEMBER_MAX, self.ep.WHEEL_TOTAL_MAX = 8192, 6000
        rel = self._wheel("many-1.0-py3-none-any.whl", {"a": b"\0" * 4096, "b": b"\0" * 4096})
        self.assertIn("expands past 6000", self.ep.scan(self.root, [rel], [])[0])
        (self.root / "bad.whl").write_bytes(b"not a zip")
        self.assertIn("could not be read", self.ep.scan(self.root, ["bad.whl"], [])[0])

    def test_base64_run_is_not_an_aws_key(self):
        (self.root / "a.py").write_text("data = 'AAAAwAaAKIAAQAAAAAABAAHAM0AAQ'\n")
        self.assertEqual(self.ep.scan(self.root, ["a.py"], []), [])
        (self.root / "b.py").write_text("key = '%s%s'\n" % ("AKIA", "ABCDEFGHIJKLMNOP"))
        self.assertTrue(self.ep.scan(self.root, ["b.py"], []))

    def test_values_split_across_string_literals_are_caught(self):
        rules = [(re.compile("zq-private-value", re.I), False)]
        whole = self.ep._scan_text("a.py", "x = 'zq-private-value'\n", rules, [], False)
        self.assertEqual(len(whole), 1)
        self.assertNotIn("split", whole[0])
        for text in ('one\nx = "zq-priv" + "ate-value"\n', "one\nx = ('zq-priv'\n     'ate-value')\n",
                     'one\nx = "zq-priv" \\\n    "ate-value"\n', "one\nx = 'zq-' f'private' + r\"-value\"\n",
                     'one\nx = "zq" "-pri" "vate-" "value"\n'):
            with self.subTest(text=text):
                hits = self.ep._scan_text("a.py", text, rules, [], False)
                self.assertEqual(len(hits), 1, hits)
                self.assertTrue(hits[0].startswith("a.py:2: personal identifier"), hits)
                self.assertIn("split across string literals", hits[0])
        # the same value found as written is reported once, not again from the joined text
        self.assertEqual(len(self.ep._scan_text("a.py", "a = 'zq-private-value' + 'x'\n", rules, [], False)), 1)
        # unrelated literals are not joined through code
        self.assertEqual(self.ep._scan_text("a.py", "x = 'zq-priv' + y + 'ate-value'\n", rules, [], False), [])
        # secrets too
        secrets = [re.compile(p) for p in self.ep.SECRETS]
        self.assertTrue(self.ep._scan_text("a.py", "t = '%s' + 'abcdefghijklmnop'\n" % "sk-ant-", [], secrets, False))

    def test_join_literals_maps_back_to_the_original_lines(self):
        flat, joined_starts, original_starts = self.ep.join_literals('a\nb = "x" \\\n  "y"\nc = "p" + "q"\n')
        self.assertEqual(flat, 'a\nb = "xy"\nc = "pq"\n')
        self.assertEqual(len(joined_starts), len(original_starts))
        self.assertIsNone(self.ep.join_literals("no literals at all\n"))

    def test_gitignore_rules(self):
        self.assertEqual(self.ep.gitignore_problems(GOOD_IGNORE), [])
        self.assertEqual(self.ep.gitignore_problems(GOOD_IGNORE.replace("chaotic-eink/", "/chaotic-eink/")), [])
        self.assertTrue(self.ep.gitignore_problems(None))
        self.assertTrue(self.ep.gitignore_problems(GOOD_IGNORE.replace(".chaotic/\n", "")))
        self.assertTrue(self.ep.gitignore_problems(GOOD_IGNORE.replace("chaotic-eink/upstream/*\n", "")))
        self.assertTrue(self.ep.gitignore_problems(GOOD_IGNORE + "!chaotic-eink/upstream/main.py\n"))
        self.assertTrue(self.ep.gitignore_problems(GOOD_IGNORE + "chaotic-eink/upstream/*\n"))   # overrides exceptions

    def test_repo_gitignore_passes(self):
        self.assertEqual(self.ep.gitignore_problems((REPO / ".gitignore").read_text()), [])


class PrivateDenylist(unittest.TestCase):
    """The private deny-list (never exported) catches the real device identifiers and any
    real-looking MAC address in our own files, while the placeholders tests and docs use pass.
    The real values are never written in this file: they come from the deny-list's own
    "# sample:" lines, so the public copy holds none of them (there this class skips)."""

    DENY = REPO / "plans/public-denylist.txt"

    def setUp(self):
        if not self.DENY.is_file():
            self.skipTest("the private deny-list is not part of this tree")
        self.ep = _load()
        self.rules = self.ep.load_denylist(self.DENY)
        self.samples = [line.split(":", 1)[1].strip() for line in self.DENY.read_text().splitlines()
                        if re.match(r"#\s*sample:", line.strip())]

    def _hits(self, text, third_party=False):
        return self.ep._scan_text("f", text, self.rules, [], third_party)

    def test_device_identifiers_are_caught(self):
        self.assertTrue(self.samples, "the deny-list lists no '# sample:' values")
        for value in self.samples:
            with self.subTest(value=value):
                self.assertTrue(self._hits(f"x = '{value}'"), value)

    def test_split_device_identifiers_are_caught(self):
        """A value split across string literals is joined back before the rules run."""
        for value in self.samples:
            half = len(value) // 2
            for text in (f'x = "{value[:half]}" + "{value[half:]}"', f"x = ('{value[:half]}'\n     '{value[half:]}')",
                         f'x = "{value[:half]}" \\\n    "{value[half:]}"'):
                with self.subTest(text=text):
                    self.assertTrue(self._hits(text), text)

    def test_any_mac_in_our_files_is_caught(self):
        for octets in (["02", "1a", "2b", "3c", "4d", "5e"], ["00", "00", "00", "00", "00", "01"],
                       ["aa", "bb", "cc", "dd", "ef", "00"]):
            for sep in (":", "-"):
                value = sep.join(octets)
                with self.subTest(value=value):
                    self.assertTrue(self._hits(f"mac={value};"), value)
                    self.assertTrue(self._hits(f"addr {value.upper()}: up"), value)

    def test_placeholders_pass(self):
        for value in ("AA:BB:CC:DD:EE:FF", "AA:BB:CC:DD:EE:01", "aa-bb-cc-dd-ee-42", "AA:BB:CC:DD:EE:xx",
                      ":".join(["00"] * 6), ":".join(["ff"] * 6), ":".join(["01", "23", "45", "67", "89", "ab"]),
                      ":".join(["11", "22", "33", "44", "55", "66"]), ":".join(["12", "34", "56", "78", "9A", "BC"]),
                      "12:34:56", "fe80::1:2:3:4:5:6", "10:20-30:40:50:60"):
            with self.subTest(value=value):
                self.assertEqual(self._hits(f"mac = '{value}'"), [], value)

    def test_mac_rule_skips_vendored_files(self):
        value = ":".join(["02", "1a", "2b", "3c", "4d", "5e"])
        self.assertTrue(self._hits(value))
        self.assertEqual(self._hits(value, third_party=True), [])


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.src, self.out, self.deny = base / "src", base / "out", base / "deny.txt"
        self.approvals = base / "approved-images.txt"
        self.src.mkdir()
        self.deny.write_text("# none\nnever-matches-anything-xyz\n")
        self.approvals.write_text("# test\n%s  art/icon.png\n" % hashlib.sha256(_png(b"bKGD")).hexdigest())
        self.env = contextlib.ExitStack()
        for key, value in GIT_ENV.items():
            self.env.enter_context(_set_env(key, value))
        (self.src / ".gitignore").write_text(GOOD_IGNORE)
        (self.src / "README.md").write_text("hello\n")
        (self.src / "art").mkdir()
        (self.src / "art/icon.png").write_bytes(_png(b"bKGD"))
        self._git("init", "-q", "-b", "main")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "init")
        self.ep = _load()
        self.ep.REPO = self.src

    def tearDown(self):
        self.env.close()
        self.tmp.cleanup()

    def _git(self, *args):
        subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                       cwd=self.src, check=True, capture_output=True)

    def _main(self, *extra) -> int:
        with contextlib.redirect_stdout(io.StringIO()):
            return self.ep.main(["--out", str(self.out), "--denylist", str(self.deny),
                                 "--images-approved", str(self.approvals), *extra])

    def test_clean_tree_exports(self):
        self.assertEqual(self._main(), 0)
        self.assertTrue((self.out / "README.md").is_file())
        self.assertTrue((self.out / "chaotic-eink/upstream/README.md").is_file())
        self.assertTrue((self.out / ".git").is_dir())

    def test_dirty_tree_is_refused_unless_allowed(self):
        (self.src / "new.txt").write_text("untracked\n")
        self.assertEqual(self._main(), 1)
        self.assertFalse(self.out.exists())
        self.assertEqual(self._main("--allow-dirty"), 0)

    def test_symlink_is_refused(self):
        (self.src / "link.md").symlink_to(self.src / "README.md")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "link")
        self.assertEqual(self._main(), 1)
        self.assertFalse(self.out.exists())

    def test_png_with_text_chunk_is_refused(self):
        (self.src / "art/icon.png").write_bytes(_png(b"tEXt"))
        self._git("commit", "-q", "-am", "png")
        self.assertEqual(self._main(), 1)
        self.assertFalse(self.out.exists())

    def test_new_or_changed_image_waits_for_approval(self):
        (self.src / "art/icon.png").write_bytes(_png(b"bKGD", b"bKGD"))
        (self.src / "art/logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>\n")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "new art")
        self.assertEqual(self._main(), 1)
        self.assertFalse(self.out.exists())
        self.assertEqual(self._main("--approve-images"), 0)
        self.assertFalse(self.out.exists())          # approving never exports
        approved = self.approvals.read_text()
        self.assertIn(hashlib.sha256((self.src / "art/icon.png").read_bytes()).hexdigest(), approved)
        self.assertIn("art/logo.svg", approved)
        self.assertEqual(self._main(), 0)
        self.assertTrue((self.out / "art/icon.png").is_file())

    def test_missing_gitignore_rule_is_refused(self):
        (self.src / ".gitignore").write_text("__pycache__/\n")
        self._git("commit", "-q", "-am", "weaker ignore")
        with self.assertRaises(SystemExit):
            self._main()
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.out.parent.glob(".out.building-*")), [])


@contextlib.contextmanager
def _set_env(key: str, value: str):
    saved = os.environ.get(key)
    os.environ[key] = value
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = saved


if __name__ == "__main__":
    unittest.main()

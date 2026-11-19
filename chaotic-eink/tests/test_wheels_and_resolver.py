# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""PEP 440/508 subset, tag matcher, lock closure and the next-ABI resolver (fixtures)."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from chaotic_eink import runtime
from chaotic_eink.wheel_fetch import (PackageIndex, Requirement, SpecifierSet, evaluate_marker, default_marker_env,
                                      parse_version, parse_wheel_filename, tag_rank, wheel_rank)

from ._support import BASE, REPO, ScratchHome, env

FIXTURES = REPO / "tests/fixtures/pypi"


class Versions(unittest.TestCase):
    def test_ordering(self):
        ordered = ["1.0.dev1", "1.0a1", "1.0b2", "1.0rc1", "1.0", "1.0.post1", "1.1", "2.45.1", "5.0.26"]
        parsed = [parse_version(v) for v in ordered]
        self.assertEqual(parsed, sorted(parsed))
        self.assertEqual(parse_version("1.0"), parse_version("1.0.0"))

    def test_specifiers(self):
        self.assertTrue(SpecifierSet.parse(">=1.83.0,<3").contains("2.45.1"))
        self.assertFalse(SpecifierSet.parse(">=1.83.0,<3").contains("5.0.26"))
        self.assertTrue(SpecifierSet.parse("~=6.7").contains("6.9"))
        self.assertFalse(SpecifierSet.parse("~=6.7").contains("7.0"))
        self.assertTrue(SpecifierSet.parse("==3.*").contains("3.14.2"))
        self.assertFalse(SpecifierSet.parse(">=1").contains("2.0rc1"))

    def test_markers_and_requirements(self):
        env311 = default_marker_env((3, 11))
        self.assertTrue(evaluate_marker('python_version < "3.12"', env311))
        self.assertFalse(evaluate_marker('python_version >= "3.13" and platform_system == "Linux"', env311))
        self.assertTrue(evaluate_marker('(platform_system == "Darwin") or sys_platform == "linux"', env311))
        req = Requirement.parse('dbus-fast<3,>=1.83.0; platform_system == "Linux"')
        self.assertEqual(req.name, "dbus-fast")
        self.assertTrue(req.applies(env311))
        self.assertFalse(Requirement.parse('pytest; extra == "test"').applies(env311))
        self.assertEqual(Requirement.parse("multidict (<7.0,>=4.5)").specifier.contains("6.7.1"), True)


class TagMatcher(unittest.TestCase):
    def test_exact_abi3_pure_and_glibc(self):
        glibc = (2, 35)
        self.assertEqual(tag_rank(("cp315", "cp315", "manylinux_2_28_x86_64"), (3, 15), glibc), 0)
        self.assertEqual(tag_rank(("cp311", "abi3", "manylinux2014_x86_64"), (3, 15), glibc), 1)
        self.assertEqual(tag_rank(("py3", "none", "any"), (3, 15), glibc), 2)
        self.assertIsNone(tag_rank(("cp315", "cp315", "manylinux_2_39_x86_64"), (3, 15), glibc))
        self.assertIsNone(tag_rank(("cp315", "cp315", "musllinux_1_2_x86_64"), (3, 15), glibc))
        self.assertIsNone(tag_rank(("cp315", "cp315t", "manylinux_2_28_x86_64"), (3, 15), glibc))
        self.assertIsNone(tag_rank(("cp316", "abi3", "manylinux2014_x86_64"), (3, 15), glibc))

    def test_compound_filename(self):
        name = "frozenlist-1.8.0-cp314-cp314-manylinux1_x86_64.manylinux_2_28_x86_64.manylinux_2_5_x86_64.whl"
        self.assertEqual(parse_wheel_filename(name).name, "frozenlist")
        self.assertEqual(wheel_rank(name, (3, 14), (2, 5)), 0)  # manylinux1 alone is enough
        self.assertIsNone(wheel_rank(name, (3, 13), (2, 40)))

    def test_abi3_only_release_is_selected(self):
        fake = {"releases": {"1.0": [{"filename": "x-1.0-cp311-abi3-manylinux_2_17_x86_64.whl",
                                      "url": "https://example.invalid/x.whl", "digests": {"sha256": "0"}}]}}
        index = PackageIndex(opener=lambda url, timeout: json.dumps(fake).encode())
        from chaotic_eink.wheel_fetch import candidate_versions
        found = candidate_versions(index, "x", (3, 15), glibc=(2, 35))
        self.assertEqual([(str(v), r) for v, _f, r in found], [("1.0", 1)])
        self.assertEqual(candidate_versions(index, "x", (3, 15), glibc=(2, 12)), [])


class Lock(unittest.TestCase):
    def test_vendored_lock_is_dependency_closed_for_every_vendored_abi(self):
        with ScratchHome():
            lock = runtime.load_lock()
            for abi in ("cp311", "cp312", "cp313", "cp314"):
                with self.subTest(abi=abi):
                    sel = runtime.select_offline(abi, lock=lock, glibc=(2, 35))
                    self.assertEqual(sel.unresolved, [])
                    self.assertEqual(sel.degraded(), [])
                    self.assertEqual(runtime.closure_problems(sel), [])

    def test_h11_was_replaced(self):
        lock = json.loads((REPO / "vendor/wheels.lock.json").read_text())
        h11 = next(e for e in lock["pure"] if e["name"] == "h11")
        self.assertEqual(h11["version"], "0.16.0")
        self.assertIn("63cf8bbe7522", h11["origin"])
        self.assertTrue(all(e["pypi_verified"] for entries in lock["natives"].values() for e in entries))


class NextAbi(unittest.TestCase):
    def index(self) -> PackageIndex:
        return PackageIndex(f"file://{FIXTURES}")

    def test_cp315_offline_rungs_leave_only_pillow(self):
        with ScratchHome():
            sel = runtime.select_offline("cp315", glibc=(2, 35))
            self.assertEqual(sel.unresolved, ["pillow"])
            self.assertEqual(sel.choices["dbus-fast"].variant, "pure-from-wheel")
            self.assertEqual(sel.choices["dbus-fast"].version, "2.45.1")

    def test_cp315_resolver_fixture(self):
        with ScratchHome():
            lock = runtime.load_lock()
            sel = runtime.select_offline("cp315", lock=lock, glibc=(2, 35))
            index = self.index()
            runtime.resolve_network(sel, index, lock=lock, upgrade=True, glibc=(2, 35), fetch=False)
            self.assertEqual(sel.unresolved, [])
            got = {n: (c.variant, c.version) for n, c in sel.choices.items() if n in runtime.NATIVE_NAMES}
            self.assertEqual(got["pillow"], ("native", "12.3.0"))
            self.assertEqual(got["dbus-fast"], ("pure-from-wheel", "2.45.1"))   # 5.x violates bleak <3
            self.assertEqual(got["aiohttp"], ("native", "3.14.4"))
            self.assertEqual(got["multidict"], ("native", "6.8.0"))
            self.assertEqual(got["yarl"], ("native", "1.25.1"))
            self.assertEqual(got["propcache"], ("native", "0.5.3"))

    def test_prefetched_pillow_makes_cp315_complete_offline_without_fetching(self):
        with ScratchHome(copy_install=True) as home:
            target = home.path("share/wheelhouse/cp315")
            target.mkdir(parents=True)
            fake = target / "pillow-12.3.0-cp315-cp315-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl"
            shutil.copyfile(next(home.path("share/wheelhouse/cp314").glob("pillow-*.whl")), fake)
            index = PackageIndex("http://192.0.2.1:9")
            sel = runtime.select_offline("cp315", glibc=(2, 35))
            self.assertEqual(sel.unresolved, [])
            self.assertEqual(sel.choices["pillow"].variant, "native")
            self.assertEqual(index.attempts, 0)

    def test_prefetch_next_abi_reports_unresolved_pillow(self):
        with ScratchHome(copy_install=True) as home:
            fixtures = Path(tempfile.mkdtemp(dir=home.root))
            for path in FIXTURES.glob("*.json"):
                if path.name != "pillow.json":
                    shutil.copy(path, fixtures / path.name)
            data = json.loads((FIXTURES / "pillow.json").read_text())
            data["releases"] = {v: [f for f in fs if "cp315" not in f["filename"]] for v, fs in data["releases"].items()}
            (fixtures / "pillow.json").write_text(json.dumps(data))
            index = PackageIndex(f"file://{fixtures}")
            index.download = lambda release, dest: (_ for _ in ()).throw(AssertionError("no downloads in this test"))
            with env(CHAOTIC_EINK_PURE_CAPABLE="aiohttp,dbus-fast,frozenlist,multidict,propcache,yarl"):
                original = runtime.resolve_network
                runtime.resolve_network = lambda sel, idx, **kw: original(sel, idx, **{**kw, "fetch": False})
                try:
                    report = runtime.prefetch_next_abi(index, current="cp314", release_check=lambda a, b: True)
                finally:
                    runtime.resolve_network = original
            variants = {p["name"]: p["variant"] for p in report["packages"]}
            self.assertEqual(variants["pillow"], "UNRESOLVED")
            from chaotic_eink import health
            self.assertIn("next_abi_unresolved", health.attention_codes())
            report2 = None
            with env(CHAOTIC_EINK_PURE_CAPABLE=None):
                runtime.resolve_network = lambda sel, idx, **kw: original(sel, idx, **{**kw, "fetch": False})
                try:
                    report2 = runtime.prefetch_next_abi(index, current="cp314", release_check=lambda a, b: False)
                finally:
                    runtime.resolve_network = original
            self.assertNotIn("next_abi_unresolved", health.attention_codes())
            self.assertFalse(report2["final_release_exists"])

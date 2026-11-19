# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Every first-party source file carries the licence header that points to NOTICE.md.

GPL-3.0 section 7 asks for the additional terms (author credit, marking of modified versions) to
be stated, or pointed to, in the source files they cover, so a file copied out on its own still
says that credit is required.
"""
from __future__ import annotations

import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SUFFIXES = (".py", ".sh", ".js", ".css", ".qml", ".in", ".service", ".desktop", ".html")
# third-party or private trees: vendored packages, the JSAUX files imported from the user's zip,
# private planning notes, captures of the JSAUX V1.3 unit files
SKIP_DIRS = ("vendor", "__pycache__", ".git", "plans")
SKIP_PREFIXES = ("chaotic-eink/upstream/", "chaotic-pixel/upstream/baseline/")
HEADER = ("SPDX-License-Identifier: GPL-3.0-or-later",
          "Chaotic Screen Manager, created by ChaoticSPARTAN1",
          "Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md")
JSAUX_DERIVED = {"chaotic-pixel/src/chaotic_pixel/protocol/dy_frame.py": "protocols/usb/dy_frame.py at fb46dc8 (MIT",
                 "chaotic-pixel/src/chaotic_pixel/protocol/transport.py": "protocols/usb/transport.py at fb46dc8 (MIT"}


def source_files() -> list[str]:
    out = []
    for p in REPO.rglob("*"):
        rel = p.relative_to(REPO).as_posix()
        parts = rel.split("/")
        if (not p.is_file() or any(d in SKIP_DIRS or d.startswith(".") for d in parts[:-1])
                or rel.startswith(SKIP_PREFIXES) or not rel.endswith(SUFFIXES)):
            continue
        out.append(rel)
    return sorted(out)


class LicenseHeaderTests(unittest.TestCase):
    def test_every_source_file_has_the_header(self):
        files = source_files()
        self.assertGreater(len(files), 100)
        missing = []
        for rel in files:
            text = (REPO / rel).read_text(errors="replace")
            if not text.strip():
                continue                          # empty package markers carry no content
            head = "\n".join(text.splitlines()[:8])
            if not all(h in head for h in HEADER):
                missing.append(rel)
        self.assertEqual(missing, [], "files without the licence header")

    def test_jsaux_derived_files_keep_the_mit_provenance(self):
        for rel, needle in JSAUX_DERIVED.items():
            head = "\n".join((REPO / rel).read_text().splitlines()[:8])
            self.assertIn(needle, head, rel)
            self.assertIn("Copyright (c) 2026 JSAUX", head, rel)

    def test_logo_files_mark_the_exception(self):
        notice = (REPO / "NOTICE.md").read_text()
        for rel in ("chaotic-eink/chaotic_eink/frames.py", "chaotic-pixel/src/chaotic_pixel/gfx/icons.py",
                    "chaotic-pixel/src/chaotic_pixel/screens/content.py"):
            self.assertIn(f"`{rel}`", notice)
            head = "\n".join((REPO / rel).read_text().splitlines()[:8])
            self.assertIn("not covered by the GPL", head, rel)


if __name__ == "__main__":
    unittest.main()

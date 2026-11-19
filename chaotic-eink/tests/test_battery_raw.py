# SPDX-License-Identifier: GPL-3.0-or-later
# Chaotic Screen Manager, created by ChaoticSPARTAN1.
# Additional terms (GPL-3.0 section 7, author credit): see NOTICE.md in the project root.
"""Raw battery history: records changes and a periodic sample; flags a firmware 0 (unknown)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from chaotic_eink import battery


class RawBattery(unittest.TestCase):
    def setUp(self):
        battery._last.update(raw=None, at=0.0)

    def test_records_changes_and_periodic_samples(self):
        with tempfile.TemporaryDirectory(prefix="bat-") as d:
            f = Path(d) / "battery.jsonl"
            self.assertTrue(battery.record(100, "query", now=1000, path=f))
            self.assertFalse(battery.record(100, "query", now=1100, path=f))     # same, too soon
            self.assertTrue(battery.record(100, "query", now=1700, path=f))      # 10-minute sample
            self.assertTrue(battery.record(0, "query", now=1710, path=f))        # change
            s = battery.summary(f)
            self.assertEqual((s["readings"], s["min"], s["max"], s["zero_reported"]), (3, 0, 100, True))


    def test_raw_byte_is_unclamped(self):
        frame = bytes([0x91, 0x00, 0, 1, 0x02, 0x88, 0x01, 0xE0, 0, 108, 0xFF, 0x19])
        self.assertEqual(battery.raw_byte(frame), 255, "upstream clamps this to 100; the log must not")
        self.assertIsNone(battery.raw_byte(b"\x91\x00short"))

    def test_source_label(self):
        self.assertEqual(battery.SOURCE.get(), "advert")
        with battery.query_source():
            self.assertEqual(battery.SOURCE.get(), "query")
        self.assertEqual(battery.SOURCE.get(), "advert")

    def test_summary_survives_bad_rows(self):
        with tempfile.TemporaryDirectory(prefix="bat-") as d:
            f = Path(d) / "battery.jsonl"
            f.write_text('{"t": 1, "raw": 90, "source": "query"}\n{"t": 2, "ra\n{"t": 3}\n'
                         '{"t": 4, "raw": 255, "source": "advert"}\n')
            s = battery.summary(f)
            self.assertEqual((s["readings"], s["min"], s["max"], s["above_100_reported"]), (2, 90, 255, True))


    def test_unknown_only_for_a_recent_zero_reply(self):
        battery.note_query(0, now=1000)
        self.assertTrue(battery.unknown_now(now=1100))
        self.assertFalse(battery.unknown_now(now=1000 + battery.UNKNOWN_FOR_SEC + 1))
        battery.note_query(87, now=1200)
        self.assertFalse(battery.unknown_now(now=1210))


if __name__ == "__main__":
    unittest.main()

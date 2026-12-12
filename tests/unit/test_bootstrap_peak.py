"""tools/bootstrap_peak.py: the wasm seed's stage-0 peak memory against tools/ratchet.json's limit."""

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import bootstrap_peak as bp  # noqa: E402


def report(mb) -> str:
    return f"stage1: ok, wall 120 s, peak RSS {mb} MB\nstage2: ok, wall 90 s, peak RSS 9999 MB\n"


class PeakTest(unittest.TestCase):
    def test_the_checked_in_limit_leaves_headroom_below_4_gib(self):
        self.assertTrue(2900 < bp.limit() < 4096, bp.limit())

    def test_within_the_limit_passes(self):
        self.assertEqual(bp.check(report(bp.limit())), "")

    def test_over_the_limit_fails_naming_both_numbers(self):
        out = bp.check(report(bp.limit() + 1))
        self.assertIn(f"was {bp.limit() + 1} MB", out)
        self.assertIn(f"{bp.limit()} MB limit", out)

    def test_only_stage_1_counts(self):  # later stages run native, not under the seed's 4 GiB
        self.assertEqual(bp.peak(report(100)), 100)

    def test_no_report_line_passes(self):
        self.assertEqual(bp.check("bootstrap: ok\n"), "")

    def test_the_cli_exits_1_over_the_limit(self):
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "bs.log")
            with open(log, "w") as f:
                f.write(report(bp.limit() + 1))
            self.assertEqual(bp.main([log]), 1)
            with open(log, "w") as f:
                f.write(report(1))
            self.assertEqual(bp.main([log]), 0)


if __name__ == "__main__":
    unittest.main()

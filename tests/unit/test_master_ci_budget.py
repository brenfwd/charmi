"""master-ci's T1 timeouts come from measured stage times (tools/coord/master_ci_verdict.py `budget`), and the parts
run in sequence on a busy host.  Fixture files only; nothing waits or is timed."""

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "coord"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import master_ci_verdict as mcv  # noqa: E402

DEFAULT = 5400


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "t1-times")

    def record(self, part, *seconds):
        for s in seconds:
            mcv.append_time(self.path, part, s)

    def test_no_history_is_the_default(self):
        self.assertEqual(mcv.budget(self.path, "bootstrap", DEFAULT), DEFAULT)

    def test_twice_the_median_of_the_last_five(self):
        self.record("bootstrap", 100, 9000, 7000, 6000, 8000, 7500)  # the 100 is outside the last five
        self.assertEqual(mcv.budget(self.path, "bootstrap", DEFAULT), 2 * 7500)

    def test_never_below_the_default(self):
        self.record("bootstrap", 60, 70, 80)
        self.assertEqual(mcv.budget(self.path, "bootstrap", DEFAULT), DEFAULT)

    def test_capped_at_three_times_the_default(self):
        self.record("ci", 99999, 99999, 99999)
        self.assertEqual(mcv.budget(self.path, "ci", DEFAULT), 3 * DEFAULT)

    def test_parts_are_independent(self):
        self.record("ci", 2000, 2000, 2000)
        self.record("bootstrap", 100)
        self.assertEqual(mcv.budget(self.path, "ci", DEFAULT), DEFAULT)
        self.assertEqual(mcv.budget(self.path, "bootstrap", DEFAULT), DEFAULT)

    def test_serial_when_load_exceeds_jobs(self):
        self.assertTrue(mcv.run_serially(50.0, 8))
        self.assertFalse(mcv.run_serially(3.0, 8))

    def test_script_runs_the_parts_through_the_budget(self):
        src = open(os.path.join(ROOT, "tools", "master_ci.sh")).read()
        self.assertIn("timed_part bootstrap", src)
        self.assertIn("timed_part ci", src)
        self.assertIn("$VERDICT serial", src)


if __name__ == "__main__":
    unittest.main()

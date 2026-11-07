"""Phase 8c: charmc's support goldens and generated tables are current
(tests/charmc/gen_support_goldens.py --check), and charmi0 iterates no
set of non-string elements without sorting (tests/charmc/scan_set_order.py)."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class SupportGoldens(unittest.TestCase):
    def test_goldens_current(self) -> None:
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "charmc", "gen_support_goldens.py"), "--check"],
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_set_order_scan(self) -> None:
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "charmc", "scan_set_order.py")],
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_goldens_size(self) -> None:
        d = os.path.join(ROOT, "charmc", "testdata", "support")
        total = sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d))
        self.assertLess(total, 3 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()

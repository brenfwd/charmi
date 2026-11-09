"""Phase 8c: the support goldens (charmc/testdata/support) stay small."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class SupportGoldens(unittest.TestCase):
    def test_goldens_size(self) -> None:
        d = os.path.join(ROOT, "charmc", "testdata", "support")
        total = sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d))
        self.assertLess(total, 3 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()

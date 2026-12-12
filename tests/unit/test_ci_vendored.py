"""ci.sh builds the vendored libraries (tools/vendored.py) before any stage runs."""

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VENDORED = "tools/vendored.py"


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


class VendoredFirstTest(unittest.TestCase):
    def test_ci_sh_runs_vendored_before_stages(self):
        text = read("ci.sh")
        at = text.index(VENDORED)
        self.assertLess(at, text.index("\nwant() {"))
        self.assertLess(at, text.index("sh bootstrap/verify.sh"))


if __name__ == "__main__":
    unittest.main()

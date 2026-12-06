"""tools/ci_charmc.sh discovers tests/charmc/test_*.py, so a module runs unless tests/charmc/ci_skip.txt lists it
with a reason; this keeps the script and the skip list honest."""

import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKIP_FILE = os.path.join(ROOT, "tests", "charmc", "ci_skip.txt")
SCRIPT = os.path.join(ROOT, "tools", "ci_charmc.sh")


def charmc_modules() -> set[str]:
    d = os.path.join(ROOT, "tests", "charmc")
    return {f[:-3] for f in os.listdir(d) if re.fullmatch(r"test_\w+\.py", f)}


def skip_entries() -> dict[str, str]:
    """module -> reason, from `module reason` lines (`#` lines and blanks ignored)."""
    out = {}
    with open(SKIP_FILE) as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                mod, _, reason = line.partition(" ")
                out[mod] = reason.strip()
    return out


class CiDiscoverTests(unittest.TestCase):
    def test_every_skip_has_a_reason_and_a_module(self):
        mods = charmc_modules()
        for mod, reason in skip_entries().items():
            self.assertIn(mod, mods, f"{mod} is on the skip list but has no module")
            self.assertTrue(reason, f"{mod} is skipped without a reason")

    def test_every_module_runs_or_is_skipped(self):
        """The modules `ci_charmc.sh list` names plus the skip list are exactly the modules on disk."""
        out = subprocess.run(["sh", SCRIPT, "list"], cwd=ROOT, capture_output=True, text=True, check=True)
        run = set(out.stdout.split())
        skipped = set(skip_entries())
        self.assertEqual(run & skipped, set())
        missing = charmc_modules() - run - skipped
        self.assertEqual(missing, set(), "neither run by tools/ci_charmc.sh nor in tests/charmc/ci_skip.txt")


if __name__ == "__main__":
    unittest.main()

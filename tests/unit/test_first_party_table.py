"""project.FIRST_PARTY (charmc/src/build/project.charmi) lists exactly the directories of pkg/."""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FirstPartyTable(unittest.TestCase):
    def test_table_equals_pkg_dirs(self) -> None:
        with open(os.path.join(ROOT, "charmc", "src", "build", "project.charmi")) as f:
            m = re.search(r"pub const FIRST_PARTY: \[_\]\[\]u8 = \[(.*?)\]", f.read())
        assert m is not None
        table = sorted(re.findall(r'"([^"]+)"', m.group(1)))
        pkgs = sorted(
            d for d in os.listdir(os.path.join(ROOT, "pkg"))
            if os.path.isfile(os.path.join(ROOT, "pkg", d, "charmi.toml"))
        )
        self.assertEqual(table, pkgs, "add the new pkg/ directory to project.FIRST_PARTY")


if __name__ == "__main__":
    unittest.main()

"""./x ratchet (tools/ratchet.py): the counts, the rise messages, and the downward-only baseline.  Fixture repos only."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import ratchet  # noqa: E402

LONG_FN = "fn big() void {\n" + "    x;\n" * 160 + "}\n"


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def write(self, path: str, text: str) -> None:
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)
        subprocess.run(["git", "add", path], cwd=self.root, check=True)

    def run_ratchet(self, **kw) -> tuple[int, str]:
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = ratchet.run(self.root, **kw)
        return rc, err.getvalue()


class MeasureTests(Fixture):
    def test_counts_lines_per_area_and_skips_the_registry(self):
        self.write("std/a.charmi", "// D-123 and D-4567\n// none\n// D-99\n")
        self.write("docs/decisions.md", "D-123\n")
        self.write("docs/decisions/x.md", "D-123\n")
        self.write("docs/spec.md", "see D-1234\n")
        counts, _ = ratchet.measure(self.root)
        self.assertEqual(counts["decision citations: std"], 1)
        self.assertEqual(counts["decision citations: docs"], 1)
        self.assertEqual(counts["decision citations: tools"], 0)

    def test_history_wording_counts_lines(self):
        self.write("std/a.charmi", "// TEMP(8l) phase 4 charmi0\n// slice R\n// slice of bread\n")
        counts, _ = ratchet.measure(self.root)
        self.assertEqual(counts["history wording: TEMP(8"], 1)
        self.assertEqual(counts["history wording: phase N"], 1)
        self.assertEqual(counts["history wording: charmi0"], 1)
        self.assertEqual(counts["history wording: slice X"], 1)

    def test_long_files_and_functions_in_source_areas_only(self):
        self.write("std/big.charmi", "fn small() void {\n}\n" + "// x\n" * 1500 + LONG_FN)
        self.write("tests/big.charmi", LONG_FN)
        counts, items = ratchet.measure(self.root)
        self.assertEqual(items["long_files"], ["std/big.charmi"])
        self.assertEqual(items["long_functions"], ["std/big.charmi:big"])
        self.assertEqual(counts["functions over 150 lines"], 1)

    def test_env_vars_are_counted_once(self):
        self.write("tools/a.py", "CHARMI_ONE CHARMI_TWO\nCHARMI_ONE CHARMI_\n")
        counts, items = ratchet.measure(self.root)
        self.assertEqual(items["env_vars"], ["CHARMI_ONE", "CHARMI_TWO"])
        self.assertEqual(counts["distinct CHARMI_* variables"], 2)


class BaselineTests(Fixture):
    def test_first_run_writes_the_baseline_and_passes(self):
        self.write("std/a.charmi", "// D-123\n")
        self.assertEqual(self.run_ratchet()[0], 0)
        with open(os.path.join(self.root, ratchet.BASELINE)) as f:
            self.assertEqual(json.load(f)["counts"]["decision citations: std"], 1)

    def test_update_keeps_the_limits(self):
        self.write("std/a.charmi", "// D-123\n")
        self.run_ratchet()
        path = os.path.join(self.root, ratchet.BASELINE)
        with open(path) as f:
            base = json.load(f)
        base["limits"] = {"wasm stage-0 peak RSS (MB)": 3584}
        with open(path, "w") as f:
            json.dump(base, f)
        self.assertEqual(ratchet.run(self.root, update=True, quiet=True), 0)
        with open(path) as f:
            self.assertEqual(json.load(f)["limits"], {"wasm stage-0 peak RSS (MB)": 3584})

    def test_a_rise_fails_naming_what_rose(self):
        self.write("std/a.charmi", "// D-123\n")
        self.run_ratchet()
        self.write("std/b.charmi", "// D-124\nCHARMI_NEW\n" + LONG_FN)
        rc, err = self.run_ratchet()
        self.assertEqual(rc, 1)
        self.assertIn("decision citations: std rose 1 -> 2", err)
        self.assertIn("distinct CHARMI_* variables rose 0 -> 1: new CHARMI_NEW", err)
        self.assertIn("functions over 150 lines rose 0 -> 1: new std/b.charmi:big", err)

    def test_a_fall_passes_and_update_lowers_but_never_raises(self):
        self.write("std/a.charmi", "// D-123\n// D-124\n")
        self.run_ratchet()
        self.write("std/a.charmi", "// D-123\n")
        self.assertEqual(self.run_ratchet(update=True)[0], 0)
        self.write("std/a.charmi", "// D-123\n// D-124\n// D-125\n")
        self.assertEqual(self.run_ratchet(update=True)[0], 1)
        with open(os.path.join(self.root, ratchet.BASELINE)) as f:
            self.assertEqual(json.load(f)["counts"]["decision citations: std"], 1)

    def test_force_raises_the_baseline(self):
        self.write("std/a.charmi", "// D-123\n")
        self.run_ratchet()
        self.write("std/a.charmi", "// D-123\n// D-124\n")
        self.assertEqual(self.run_ratchet(force=True)[0], 0)
        self.assertEqual(self.run_ratchet()[0], 0)


class RepoTests(unittest.TestCase):
    def test_the_checked_in_baseline_holds(self):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = ratchet.run(ROOT, quiet=True) if os.path.exists(os.path.join(ROOT, ratchet.BASELINE)) else 0
        self.assertEqual(rc, 0, err.getvalue())


if __name__ == "__main__":
    unittest.main()

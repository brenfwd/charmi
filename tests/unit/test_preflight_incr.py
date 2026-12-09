"""tools/preflight_incr.py: preflight's fmt and seed steps look only at the files a lane changed, and remember passes."""

import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tools")
sys.path.insert(0, TOOLS)
import preflight  # noqa: E402
import preflight_incr  # noqa: E402


class IncrementalFmtTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "tree")
        for rel in ("std/a.charmi", "std/b.charmi", "examples/c.charmi"):
            self.write(rel, "fn main() {}\n")
        self.log = os.path.join(tmp.name, "calls.log")
        self.cc = os.path.join(tmp.name, "charmc")  # a fake formatter: logs each file it is asked to check
        with open(self.cc, "w") as f:
            f.write(f'#!/bin/sh\nshift 2\nfor p in "$@"; do echo "$p" >> {self.log}; done\nexit ${{FAKE_RC:-0}}\n')
        os.chmod(self.cc, os.stat(self.cc).st_mode | stat.S_IXUSR)
        cache = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": os.path.join(tmp.name, "cache")})
        cache.start()
        self.addCleanup(cache.stop)
        trunk = mock.patch.object(preflight_incr, "trunk_compiler", return_value=(self.cc, "trunksha"))
        trunk.start()
        self.addCleanup(trunk.stop)

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def formatted(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return f.read().split()

    def check(self, changed):
        return preflight.fmt_check(self.root, changed, [])

    def test_a_one_file_change_formats_one_file(self):
        self.assertFalse(self.check(["std/a.charmi"]))
        self.assertEqual(self.formatted(), ["std/a.charmi"])

    def test_a_passed_file_is_not_formatted_again_until_its_content_changes(self):
        self.check(["std/a.charmi", "std/b.charmi"])
        self.check(["std/a.charmi", "std/b.charmi"])
        self.assertEqual(self.formatted(), ["std/a.charmi", "std/b.charmi"])
        self.write("std/a.charmi", "fn main()  {}\n")
        self.check(["std/a.charmi", "std/b.charmi"])
        self.assertEqual(self.formatted()[2:], ["std/a.charmi"])

    def test_a_failing_file_is_reported_and_not_remembered(self):
        with mock.patch.dict(os.environ, {"FAKE_RC": "1"}):
            self.assertTrue(self.check(["std/a.charmi"]))
        self.assertTrue(self.check(["std/a.charmi"]) is False)  # the second run (rc 0) formats it again
        self.assertEqual(self.formatted(), ["std/a.charmi", "std/a.charmi"])

    def test_deleted_and_foreign_files_are_not_formatted(self):
        self.check(["std/gone.charmi", "README.md", "tools/x.py"])
        self.assertEqual(self.formatted(), [])

    def test_a_formatter_input_change_needs_the_whole_tree(self):
        for changed in (["charmc/src/fmt/doc.charmi"], ["pkg/p/charmi.toml"], ["bootstrap/charmc.wasm.txt"]):
            self.assertIsNone(preflight_incr.fmt_incremental(changed, preflight.FMT_TREES, self.root))


class SeedEntriesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        for i in range(20):
            os.makedirs(os.path.join(self.root, "std"), exist_ok=True)
            open(os.path.join(self.root, f"std/m{i}.charmi"), "w").close()
        os.makedirs(os.path.join(self.root, "charmc/src"))
        open(os.path.join(self.root, "charmc/src/x.charmi"), "w").close()

    def test_a_std_change_checks_charmc_not_the_file_alone(self):
        # A file alone would compile its test blocks, which the seed need not accept (only HEAD builds them).
        self.assertEqual(preflight_incr.seed_entries(["std/m1.charmi"], self.root), [preflight_incr.SEED_MAIN])
        self.assertEqual(preflight_incr.seed_entries(["std/gone.charmi"], self.root), [])

    def test_a_charmc_change_checks_the_whole_compiler(self):
        self.assertEqual(preflight_incr.seed_entries(["charmc/src/x.charmi"], self.root), [preflight_incr.SEED_MAIN])

    def test_a_passed_whole_compiler_check_is_remembered_until_charmc_or_std_changes(self):
        cache = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": os.path.join(self.root, "cache")})
        cache.start()
        self.addCleanup(cache.stop)
        passed = preflight_incr.PassedFiles("seed", "stage1", self.root)
        self.assertEqual(passed.unchecked([preflight_incr.SEED_MAIN]), [preflight_incr.SEED_MAIN])
        passed.record([preflight_incr.SEED_MAIN])
        self.assertEqual(passed.unchecked([preflight_incr.SEED_MAIN]), [])
        with open(os.path.join(self.root, "std/m1.charmi"), "w") as f:
            f.write("fn main() {}\n")
        self.assertEqual(passed.unchecked([preflight_incr.SEED_MAIN]), [preflight_incr.SEED_MAIN])

    def test_many_changes_check_the_compiler_once(self):
        many = [f"std/m{i}.charmi" for i in range(20)] + ["charmc/src/x.charmi"]
        self.assertEqual(preflight_incr.seed_entries(many, self.root), [preflight_incr.SEED_MAIN])


if __name__ == "__main__":
    unittest.main()

"""Lints and formatting are enforced by every command (docs/tooling.md "Lint levels"): `[lints]` of charmi.toml sets
the level of each rule, `unformatted` (a file `charmi fmt` would change) included, and `level = "forbid"` makes every
lint an error.  Under `forbid`, check, check --tests, build, run and test fail; under warn they pass with a warning.

    uv run python -m unittest tests.charmc.test_lint_enforce   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_charmi_cmd import CharmiTest  # noqa: E402

CLEAN = "pub fn main() void {}\n"
UNFORMATTED = "pub fn   main() void {}\n"
# `b = b +% 1` is the built-in rule `compound-assign` (style).
RULE_HIT = "pub fn main() void {\n    var b: u32 = 1\n    b = b +% 1\n    _ = b\n}\n"
COMMANDS = (("check",), ("check", "--tests"), ("build",), ("run",), ("test",))


class LintEnforceTests(CharmiTest):
    def package(self, lints: str, main: str) -> str:
        pkg = os.path.join(self.work, "p")
        os.makedirs(os.path.join(pkg, "src"), exist_ok=True)
        with open(os.path.join(pkg, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "p"\nversion = "0.1.0"\n' + lints)
        with open(os.path.join(pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(main)
        return pkg

    def every_command_fails(self, pkg: str, code: str, *fragments: str) -> None:
        for cmd in COMMANDS:
            with self.subTest(cmd=cmd):
                r = self.charmi(*cmd, cwd=pkg)
                self.assertNotEqual(r.returncode, 0, r.stderr)
                self.assertIn(f"error[{code}]", r.stderr)
                for f in fragments:
                    self.assertIn(f, r.stderr)

    def test_forbid_makes_an_unformatted_file_an_error_everywhere(self) -> None:
        pkg = self.package('\n[lints]\nunformatted = "forbid"\n', UNFORMATTED)
        self.every_command_fails(pkg, "X0101", "this file is not formatted", "`charmi fmt` would change this file",
                                 "-pub fn   main() void {}", "+pub fn main() void {}")

    def test_a_cached_build_still_reports_and_fails(self) -> None:
        pkg = self.package("", UNFORMATTED)
        for _ in range(2):
            r = self.charmi("build", cwd=pkg)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("warning[X0102]: this file is not formatted", r.stderr)
        with open(os.path.join(pkg, "charmi.toml"), "a", encoding="utf-8") as f:
            f.write('\n[lints]\nlevel = "forbid"\n')
        self.assertNotEqual(self.charmi("build", cwd=pkg).returncode, 0)

    def test_the_default_level_is_a_warning(self) -> None:
        pkg = self.package("", UNFORMATTED)
        for cmd in COMMANDS:
            with self.subTest(cmd=cmd):
                r = self.charmi(*cmd, cwd=pkg)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("warning[X0102]: this file is not formatted", r.stderr)

    def test_allow_turns_it_off(self) -> None:
        pkg = self.package('\n[lints]\nunformatted = "allow"\n', UNFORMATTED)
        r = self.charmi("check", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("not formatted", r.stderr)

    def test_a_formatted_file_passes_under_forbid(self) -> None:
        pkg = self.package('\n[lints]\nlevel = "forbid"\n', CLEAN)
        for cmd in COMMANDS:
            with self.subTest(cmd=cmd):
                r = self.charmi(*cmd, cwd=pkg)
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_level_forbid_is_one_switch_for_everything(self) -> None:
        pkg = self.package('\n[lints]\nlevel = "forbid"\n', RULE_HIT)
        self.every_command_fails(pkg, "X0101", "built-in rule `compound-assign`")
        # A rule allowed by name stays off, and a single rule can be a warning again.
        warn = self.package('\n[lints]\nlevel = "forbid"\ncompound-assign = "warn"\n', RULE_HIT)
        r = self.charmi("build", cwd=warn)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning[X0102]", r.stderr)

    def test_a_misspelt_name_or_level_is_reported(self) -> None:
        pkg = self.package('\n[lints]\nunformated = "forbid"\n', CLEAN)
        r = self.charmi("build", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("`[lints]` names `unformated`", r.stderr)
        self.assertIn("unformatted", r.stderr)
        bad = self.package('\n[lints]\nlevel = "loud"\n', CLEAN)
        self.assertIn("`lints.level` must be", self.charmi("check", cwd=bad).stderr)

    def test_clean_files_are_cached_by_content(self) -> None:
        pkg = self.package('\n[lints]\nlevel = "forbid"\n', CLEAN)
        cache = os.path.join(self.home, ".cache", "charmi", "fmt")
        self.assertEqual(self.charmi("check", cwd=pkg).returncode, 0)
        before = sorted(os.listdir(cache)) if os.path.isdir(cache) else []
        self.assertTrue(before, "a clean file leaves a cache entry")
        self.assertEqual(self.charmi("check", cwd=pkg).returncode, 0)
        self.assertEqual(sorted(os.listdir(cache)), before)
        # A changed text is linted again, never answered from its old entry.
        with open(os.path.join(pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(UNFORMATTED)
        r = self.charmi("check", cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[X0101]", r.stderr)


if __name__ == "__main__":
    unittest.main()

"""Package lints of charmi.toml, enforced on every check, build and test (decision manifest-lints):
`[lints] max_file_lines` (X0103, `// fmt-allow: too-long-file REASON`) and `[audit] deny_unsafe` with
`allow_unsafe` (F0002); both on in a package `charmi new` makes.

    uv run python -m unittest tests.charmc.test_manifest_lints   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_charmi_cmd import CharmiTest  # noqa: E402

LONG_MAIN = "pub fn main() void {}\n" + "// filler\n" * 8
UNSAFE_MAIN = (
    "pub fn main() void {\n"
    "    let x: u8 = 1\n"
    "    let p = &x as *u8\n"
    "    unsafe { let _ = *p }\n"
    "}\n"
)
COMMANDS = (("check",), ("build",), ("test",))


class LintTests(CharmiTest):
    def package(self, toml: str, main: str) -> str:
        pkg = os.path.join(self.work, "p")
        os.makedirs(os.path.join(pkg, "src"), exist_ok=True)
        with open(os.path.join(pkg, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "p"\nversion = "0.1.0"\n' + toml)
        with open(os.path.join(pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(main)
        return pkg

    def refused(self, pkg: str, code: str, *fragments: str) -> None:
        for cmd in COMMANDS:
            with self.subTest(cmd=cmd):
                r = self.charmi(*cmd, cwd=pkg)
                self.assertNotEqual(r.returncode, 0, r.stderr)
                self.assertIn(f"error[{code}]", r.stderr)
                self.assertIn("help:", r.stderr)
                for f in fragments:
                    self.assertIn(f, r.stderr)

    def accepted(self, pkg: str) -> None:
        for cmd in COMMANDS:
            with self.subTest(cmd=cmd):
                r = self.charmi(*cmd, cwd=pkg)
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_file_lines_over_the_limit(self) -> None:
        pkg = self.package("\n[lints]\nmax_file_lines = 5\n", LONG_MAIN)
        self.refused(pkg, "X0103", "src/main.charmi", "9 lines long", "max_file_lines", "too-long-file")

    def test_file_lines_within_the_limit_or_unset(self) -> None:
        self.accepted(self.package("\n[lints]\nmax_file_lines = 9\n", LONG_MAIN))
        self.accepted(self.package("", LONG_MAIN))

    def test_file_lines_allowed_with_a_reason(self) -> None:
        toml = "\n[lints]\nmax_file_lines = 5\n"
        self.accepted(self.package(toml, "// fmt-allow: too-long-file generated table\n" + LONG_MAIN))
        # No reason: the comment silences nothing.
        self.refused(self.package(toml, "// fmt-allow: too-long-file\n" + LONG_MAIN), "X0103")

    def test_lints_table_errors(self) -> None:
        for body, why in (("max_file_lines = 0\n", "whole number from 1"), ("max_lines = 5\n", "must be a level string")):
            with self.subTest(body=body):
                r = self.charmi("check", cwd=self.package("\n[lints]\n" + body, LONG_MAIN))
                self.assertNotEqual(r.returncode, 0, r.stderr)
                self.assertIn(why, r.stderr)

    def test_deny_unsafe(self) -> None:
        pkg = self.package("\n[audit]\ndeny_unsafe = true\n", UNSAFE_MAIN)
        self.refused(pkg, "F0002", "src/main.charmi:4", "allow_unsafe")

    def test_unsafe_allowed_unlisted_or_listed(self) -> None:
        self.accepted(self.package("", UNSAFE_MAIN))
        self.accepted(self.package("\n[audit]\ndeny_unsafe = false\n", UNSAFE_MAIN))
        self.accepted(self.package('\n[audit]\ndeny_unsafe = true\nallow_unsafe = ["main"]\n', UNSAFE_MAIN))

    def test_deny_unsafe_must_be_a_boolean(self) -> None:
        r = self.charmi("check", cwd=self.package('\n[audit]\ndeny_unsafe = "yes"\n', UNSAFE_MAIN))
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("must be `true` or `false`", r.stderr)


class NewTemplateTests(CharmiTest):
    def test_new_package_has_both_lints_on_and_passes(self) -> None:
        self.assertEqual(self.charmi("new", "hello").returncode, 0)
        toml = self.read("hello", "charmi.toml")
        self.assertIn("[lints]\nmax_file_lines = 1000\n", toml)
        self.assertIn("[audit]\ndeny_unsafe = true\n", toml)
        pkg = os.path.join(self.work, "hello")
        for cmd in COMMANDS:
            with self.subTest(cmd=cmd):
                r = self.charmi(*cmd, cwd=pkg)
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_new_package_refuses_unsafe(self) -> None:
        self.assertEqual(self.charmi("new", "hello").returncode, 0)
        main = os.path.join(self.work, "hello", "src", "main.charmi")
        with open(main, "w", encoding="utf-8") as f:
            f.write(UNSAFE_MAIN)
        r = self.charmi("check", cwd=os.path.join(self.work, "hello"))
        self.assertIn("error[F0002]", r.stderr)


if __name__ == "__main__":
    unittest.main()

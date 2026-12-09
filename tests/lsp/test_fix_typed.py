"""`charmi code fix`'s typed rewriting (fix.typed; docs/proposals/w23-sprint.md section 8 #1, #2; decision fx-typed): the
project's fmt plugin rewrites are matched with sema's types, applied, and checked again; a rewrite that would
not type-check is rolled back at that site alone and listed with the compiler's message."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402

# `.MethodOn` is exact with sema's types: `bag().size()` is a `Bag`'s, `o.size()` another type's.
TYPED_RULES = """\
import std.syntax.Rule

pub const rules = [
    Rule { name: "bag-len", on: .MethodOn("Bag", "size"), action: .Rewrite, rewrite: "$recv.len()", message: "use len" },
]
"""

TYPED_MAIN = """\
const Bag = struct {
    n: usize,

    pub fn size(self: &Self) usize { self.n }

    pub fn len(self: &Self) usize { self.n }
}

const Other = struct {
    pub fn size(self: &Self) usize { 0 }
}

fn bag() Bag { Bag { n: 2 } }

pub fn main() void {
    let a = bag().size()
    let o = Other {}
    let b = o.size()
    let _ = a +% b
}
"""

# `new` returns a `u32`: the rewrite checks where the result's type is inferred, not where it must be an `i32`.
ROLLBACK_RULES = """\
import std.syntax.Rule

pub const rules = [
    Rule { name: "old-new", on: .Call("old"), action: .Rewrite, rewrite: "new($1)", message: "use new" },
]
"""

ROLLBACK_MAIN = """\
fn old(x: i32) i32 { x }

fn new(x: i32) u32 { u32.try_from(x) ?? 0 }

pub fn main() void {
    let a: i32 = old(1)
    let b = old(2)
    let _ = a
    let _ = b
}
"""


def run(*args: str, cwd: str) -> subprocess.CompletedProcess:
    return subprocess.run([compiler.charmc_binary(), *args], cwd=cwd, capture_output=True, text=True, timeout=300)


class FixTypedTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.pkg = self.dir.name
        os.makedirs(os.path.join(self.pkg, "src"))
        with open(os.path.join(self.pkg, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "p"\n\n[fmt]\nplugins = ["rules.charmi"]\n')

    def tearDown(self) -> None:
        self.dir.cleanup()

    def write(self, rules: str, main: str) -> None:
        with open(os.path.join(self.pkg, "rules.charmi"), "w", encoding="utf-8") as f:
            f.write(rules)
        with open(self.main_path(), "w", encoding="utf-8") as f:
            f.write(main)

    def main_path(self) -> str:
        return os.path.join(self.pkg, "src", "main.charmi")

    def main_text(self) -> str:
        with open(self.main_path(), encoding="utf-8") as f:
            return f.read()

    def test_a_one_off_pattern_with_a_typed_hole(self) -> None:
        # fx-pattern: `-e` is a `.Code` rule; `$x: Bag` is checked with sema's types.
        self.write(TYPED_RULES, TYPED_MAIN)
        r = run("code", "fix", "-e", "($x: Bag).size() => $x.len()", cwd=self.pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("    let a = bag().len()\n", self.main_text())
        self.assertIn("    let b = o.size()\n", self.main_text())
        self.assertRegex(r.stderr, r"charmi code fix: 1 rewrite in 1 of \d+ files \(e 1\)")

    def test_one_off_mistakes(self) -> None:
        self.write(TYPED_RULES, TYPED_MAIN)
        for expr, msg in (("$x.size()", "`-e` takes `PATTERN => REPLACEMENT`"),
                          ("f($) => g()", "a `$` in a pattern is followed by a hole's name"),
                          ("$x.size() => $y.len()", "the replacement uses `$y`")):
            r = run("code", "fix", "-e", expr, cwd=self.pkg)
            self.assertEqual(r.returncode, 2, expr)
            self.assertIn(msg, r.stderr, expr)

    def test_typed_match_rewrites_only_the_typed_receiver(self) -> None:
        self.write(TYPED_RULES, TYPED_MAIN)
        r = run("code", "fix", cwd=self.pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("    let a = bag().len()\n", self.main_text())
        self.assertIn("    let b = o.size()\n", self.main_text())
        self.assertRegex(r.stderr, r"charmi code fix: 1 rewrite in 1 of \d+ files \(bag-len 1\)")
        self.assertNotIn("does not type-check", r.stderr)
        # Applied once: nothing is left to rewrite.
        again = run("code", "fix", cwd=self.pkg)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertNotIn("fix:", again.stderr)

    def test_a_rewrite_that_does_not_check_is_rolled_back_at_that_site(self) -> None:
        self.write(ROLLBACK_RULES, ROLLBACK_MAIN)
        r = run("code", "fix", cwd=self.pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.main_text()
        self.assertIn("    let a: i32 = old(1)\n", text)
        self.assertIn("    let b = new(2)\n", text)
        self.assertRegex(r.stderr, r"charmi code fix: 1 rewrite in 1 of \d+ files \(old-new 1\); skipped 1 site")
        self.assertRegex(
            r.stderr,
            r"main\.charmi:6:18: skipped `old-new`: the result would not type-check; rolled back: \S*main\.charmi:6:\d+: T\d+ ",
        )
        check = run("check", cwd=self.pkg)
        self.assertEqual(check.returncode, 0, check.stderr)

    def test_dry_run_prints_the_diff_and_writes_nothing(self) -> None:
        self.write(ROLLBACK_RULES, ROLLBACK_MAIN)
        r = run("code", "fix", "--dry-run", cwd=self.pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("+    let b = new(2)\n", r.stdout)
        self.assertNotIn("+    let a: i32 = new(1)", r.stdout)
        self.assertEqual(self.main_text(), ROLLBACK_MAIN)

    def test_rule_option_names_the_plugin(self) -> None:
        self.write(ROLLBACK_RULES, ROLLBACK_MAIN)
        os.rename(os.path.join(self.pkg, "rules.charmi"), os.path.join(self.pkg, "other.charmi"))
        with open(os.path.join(self.pkg, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "p"\n')
        r = run("code", "fix", "--rule", "other.charmi", cwd=self.pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("    let b = new(2)\n", self.main_text())

    def test_a_file_named_on_the_command_line(self) -> None:
        # Regression: a named file was compared with a newline-terminated real path and never matched.
        self.write(TYPED_RULES, TYPED_MAIN)
        r = run("code", "fix", os.path.join("src", "main.charmi"), cwd=self.pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("    let a = bag().len()\n", self.main_text())

    def test_a_program_that_does_not_check(self) -> None:
        broken = ROLLBACK_MAIN.replace("    let _ = b\n", "    let _ = b\n    let c: bool = 1\n")
        self.write(ROLLBACK_RULES, broken)
        r = run("code", "fix", "--typed", cwd=self.pkg)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("`--typed`", r.stderr)
        self.assertEqual(self.main_text(), broken)
        # Without `--typed`: matched file-local, with a note; no rewrite adds an error.
        r = run("code", "fix", "--rule", "rules.charmi", cwd=self.pkg)
        self.assertIn("note: the program had errors, so the rules matched by syntax", r.stderr)
        self.assertIn("    let b = new(2)\n", self.main_text())
        self.assertIn("    let a: i32 = old(1)\n", self.main_text())


if __name__ == "__main__":
    unittest.main()

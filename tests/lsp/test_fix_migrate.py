"""One-off migrations: `charmi fix --rule -` on a package that no longer type-checks after an API rename
(docs/tooling.md "One-off migrations").  The rules match by syntax, each rewrite is kept when it adds no error,
modules only tests reach are rewritten too, and the work is counted (`--stats`), not timed."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402

# `Foo.new` was renamed `Foo.init`: every call below is the old API.
LIB = """\
pub const Foo = struct {
    pub x: i32,

    pub fn init(x: i32) Foo { Foo { x: x } }
}

pub fn make() Foo { Foo.new(3) }
"""

# The entry calls the old API too, so it is one of the files the rules rewrite (its own text is the root's).
MAIN = """\
import lib
import lib.Foo
import std.env.Env

pub fn main(env: Env) void {
    defer env.finish()
    let a = Foo.new(1)
    let _ = a.x +% lib.make().x +% alias()
}

fn alias() i32 {
    const F = Foo
    F.new(2).x
}
"""

# Reached only from a test module no import names.
SUPPORT = """\
import lib.Foo

pub fn sample() Foo { Foo.new(4) }
"""

TESTS = """\
import lib_test_support

test "the sample" {
    let _ = lib_test_support.sample()
}
"""

RULES = """\
import std.syntax.Rule

pub const rules = [
    Rule { name: "foo-new", on: .Code("Foo.new($..a)"), action: .Rewrite, message: "now init", rewrite: "Foo.init($..a)" },
]
"""

# The alias's own name, the documented way to reach a call through `const F = Foo`.
ALIAS_RULE = RULES.replace("]\n", """\
    Rule { name: "f-new", on: .Code("F.new($..a)"), action: .Rewrite, message: "now init", rewrite: "F.init($..a)" },
]
""")


def stats(stderr: str) -> dict[str, int]:
    m = re.search(r"^fix-stats:(.*)$", stderr, re.M)
    assert m, stderr
    return {k: int(v) for k, v in (kv.split("=") for kv in m.group(1).split())}


class FixMigrateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.root = self.dir.name
        self.write("charmi.toml", '[package]\nname = "app"\nversion = "0.1.0"\n')
        self.write("src/main.charmi", MAIN)
        self.write("src/lib.charmi", LIB)
        self.write("src/lib_test_support.charmi", SUPPORT)
        self.write("src/lib_tests.charmi", TESTS)

    def tearDown(self) -> None:
        self.dir.cleanup()

    def write(self, name: str, text: str) -> None:
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def read(self, name: str) -> str:
        with open(os.path.join(self.root, name)) as f:
            return f.read()

    def run_charmc(self, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
        return subprocess.run([compiler.charmc_binary(), *args], cwd=self.root, input=stdin,
                              capture_output=True, text=True, timeout=600)

    def fix(self, rules: str) -> subprocess.CompletedProcess:
        r = self.run_charmc("fix", "--allow-dirty", "--stats", "--rule", "-", stdin=rules)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_old_api_is_rewritten_although_it_does_not_type_check(self):
        r = self.fix(RULES)
        self.assertNotIn("skipped", r.stderr)
        self.assertIn("pub fn make() Foo { Foo.init(3) }", self.read("src/lib.charmi"))
        self.assertIn("let a = Foo.init(1)", self.read("src/main.charmi"))
        # The module only a test module reaches.
        self.assertIn("Foo.init(4)", self.read("src/lib_test_support.charmi"))
        # The alias's call is left, and the note says how to reach it.
        self.assertIn("F.new(2)", self.read("src/main.charmi"))
        self.assertIn("needs a rule for the name it uses", r.stderr)
        self.assertNotIn("fix the errors first", r.stderr)
        s = stats(r.stderr)
        self.assertEqual(s["rewrites"], 3, r.stderr)
        # Counted work: the entry and one probe for the modules it does not reach, one verification, one
        # more pass to see nothing is left; no per-site bisection.
        self.assertLessEqual(s["analyses"], 6, r.stderr)

    def test_with_the_alias_rule_the_package_checks_clean(self):
        r = self.fix(ALIAS_RULE)
        self.assertIn("F.init(2)", self.read("src/main.charmi"))
        self.assertIn("the program type-checks now", r.stderr)
        check = self.run_charmc("check")
        self.assertEqual(check.returncode, 0, check.stderr)


if __name__ == "__main__":
    unittest.main()

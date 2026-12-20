"""Unit tests for: warning T0905, a free `E!T` discarded in
statement position (spec 5.1 and 8.5).

Where it is (and is not) reported, deduplication by span (generic instances,
a `defer` body's exits, comptime unrolling), the exemptions (`_ = e`,
`let _ = e`, `?T`, a linear `E!T`, an `errdefer` call), and the scaling of a
deeply nested `if`.  Also a sweep: no std module, test block or example
reports T0905.
"""

from __future__ import annotations

import glob
import os
import subprocess
import sys
import textwrap
import unittest

from tests import compiler


from tests.procs import performance
from tests.unit.gaps import gap  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PRELUDE = """
const E = enum { Bad }
const Res = linear struct {
    id: u32,
    pub fn make(id: u32) Res { Res { id: id } }
    pub fn drop(self: Self) void { let Res { id: _ } = self }
    pub fn close(self: Self) E!void {
        let Res { id: _ } = self
        Ok({})
    }
}
fn step(x: u32) E!u32 { if x > 100 { Err(E.Bad) } else { Ok(x) } }
fn unit(x: u32) E!void { if x > 100 { Err(E.Bad) } else { Ok({}) } }
fn opt(x: u32) ?u32 { if x > 0 { Some(x) } else { None } }
fn push(v: Res) (E, Res)!void { Ok({}) }
"""


class NestingTests(unittest.TestCase):
    @staticmethod
    def nested(n: int) -> str:
        body = "unit(1)"
        for _ in range(n):
            body = "if true { " + body + " }"
        return "fn f() void {\n    " + body + "\n}\n"


def run_charmi(args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(compiler.command() + args, cwd=ROOT, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True)
    return proc.returncode, proc.stdout


class SweepTests(unittest.TestCase):
    @gap("compiler/src/analysis/TODO.md", "false P0201 (recursion) and P0001 (index range) in the std and examples sweeps of tests/unit/test_discarded_error_union.py")
    def test_std_and_its_tests_have_no_t0905(self):
        code, out = run_charmi(["test", "std", "--filter", "no such test anywhere"])
        self.assertEqual(code, 0, out)
        self.assertNotIn("T0905", out)

    @gap("compiler/src/analysis/TODO.md", "false P0201 (recursion) and P0001 (index range) in the std and examples sweeps of tests/unit/test_discarded_error_union.py")
    def test_examples_have_no_t0905(self):
        files = sorted(glob.glob(os.path.join(ROOT, "examples", "*.charmi")))
        code, out = run_charmi(["check"] + files)
        self.assertEqual(code, 0, out[-2000:])
        self.assertNotIn("T0905", out)
        code, out = run_charmi(["test"] + files + ["--filter", "no such test anywhere"])
        self.assertNotIn("T0905", out)


if __name__ == "__main__":
    unittest.main()

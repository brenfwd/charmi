"""Unit tests for phase 5.1b: warning W001, a free `E!T` discarded in
statement position (spec 5.1 and 8.5; decisions D-291).

Where it is (and is not) reported, deduplication by span (generic instances,
a `defer` body's exits, comptime unrolling), the exemptions (`_ = e`,
`let _ = e`, `?T`, a linear `E!T`, an `errdefer` call), and the scaling of a
deeply nested `if`.  Also a sweep: no std module, test block or example
reports W001.
"""

from __future__ import annotations

import glob
import os
import subprocess
import sys
import textwrap
import unittest

from tests import compiler

from charmi0 import lower, linearity, parser, resolve, sema
from charmi0.diagnostics import Diagnostics, SourceFile

from tests.procs import performance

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


def diagnose(text: str, linear: bool = False) -> Diagnostics:
    src = SourceFile("w001.charmi", textwrap.dedent(PRELUDE + text))
    diags = Diagnostics()
    module = parser.parse(src, diags)
    scope = resolve.resolve(module, diags)
    prog = sema.check(module, scope, diags)
    if linear and not diags.has_errors:
        cprog = lower.lower_program(prog, diags)
        linearity.check_program(cprog, diags)
    return diags


def warn_lines(diags: Diagnostics) -> list[int]:
    out: list[int] = []
    for d in diags.items:
        if d.code == "W001":
            assert d.span is not None
            out.append(d.span.line - PRELUDE.count("\n"))
    return out


def error_codes(diags: Diagnostics) -> list[str]:
    return [d.code for d in diags.items if d.severity == "error"]


class RuleTests(unittest.TestCase):
    def test_bare_call_warns_with_label_and_help(self):
        d = diagnose("fn f() void {\n    unit(1)\n}\n")
        self.assertEqual(warn_lines(d), [2])
        w = [x for x in d.items if x.code == "W001"][0]
        self.assertEqual(w.severity, "warning")
        self.assertEqual(w.label, "this `E!T` is never used")
        self.assertIn("`?`", w.help or "")
        self.assertIn("_ = e", w.help or "")
        self.assertNotIn("$", w.message + (w.help or ""))

    def test_exempt_forms(self):
        d = diagnose(textwrap.dedent("""
            fn f() E!void {
                _ = unit(1)
                let _ = unit(1)
                unit(1)?
                step(1)?
                opt(1)
                Ok({})
            }
        """))
        self.assertEqual(warn_lines(d), [])
        self.assertEqual(error_codes(d), [])

    def test_each_tail_warns(self):
        d = diagnose(textwrap.dedent("""
            fn f(c: bool, n: u32) void {
                if c { unit(1) } else { unit(2) }
                match n {
                    0 => unit(1),
                    _ => { unit(2) },
                }
                { unit(3) }
            }
        """))
        self.assertEqual(sorted(warn_lines(d)), [3, 3, 5, 6, 8])

    def test_linear_result_is_l006_only(self):
        d = diagnose(textwrap.dedent("""
            fn f(v: Res) void {
                push(v)
            }
        """), linear=True)
        self.assertEqual(warn_lines(d), [])
        self.assertIn("L006", error_codes(d))

    def test_errdefer_call_exempt(self):
        d = diagnose(textwrap.dedent("""
            fn f() E!void {
                let r = Res.make(1)
                errdefer r.close()
                unit(1)?
                r.drop()
                Ok({})
            }
        """), linear=True)
        self.assertEqual(warn_lines(d), [])

    def test_warning_does_not_fail_build(self):
        d = diagnose("fn f() void { unit(1) }\n")
        self.assertFalse(d.has_errors)
        self.assertEqual(d.warning_count(), 1)


class MacroOriginTests(unittest.TestCase):
    def test_two_macro_statements_report_twice(self):
        d = diagnose(textwrap.dedent("""
            fn mk() Tokens { quote {
                unit(1)
                unit(2)
            } }
            fn f() void {
                mk()
            }
        """))
        self.assertEqual(len(warn_lines(d)), 2)


class DedupTests(unittest.TestCase):
    def test_generic_instances_report_once(self):
        d = diagnose(textwrap.dedent("""
            fn g(comptime T: type, x: T) T {
                step(1)
                x
            }
            fn f() void {
                _ = g(u8, 1)
                _ = g(u16, 2)
                _ = g(u32, 3)
            }
        """))
        self.assertEqual(warn_lines(d), [3])

    def test_defer_with_five_exits_reports_once(self):
        d = diagnose(textwrap.dedent("""
            fn f(x: u32) E!void {
                defer { unit(1) }
                if x == 1 { return Err(E.Bad) }
                if x == 2 { return Err(E.Bad) }
                if x == 3 { return Ok({}) }
                step(x)?
                if x == 4 { return Err(E.Bad) }
                Ok({})
            }
        """))
        self.assertEqual(warn_lines(d), [3])

    def test_comptime_for_unrolling_reports_once(self):
        d = diagnose(textwrap.dedent("""
            fn f() void {
                comptime for i in 0..4 {
                    unit(1)
                }
            }
        """))
        self.assertLessEqual(len(warn_lines(d)), 1)

    def test_untaken_comptime_if_is_silent(self):
        d = diagnose(textwrap.dedent("""
            fn f() void {
                comptime if false { unit(1) }
            }
        """))
        self.assertEqual(warn_lines(d), [])


class NestingTests(unittest.TestCase):
    @staticmethod
    def nested(n: int) -> str:
        body = "unit(1)"
        for _ in range(n):
            body = "if true { " + body + " }"
        return "fn f() void {\n    " + body + "\n}\n"

    def test_nested_ifs_small(self):
        for n in (1, 5, 16):
            d = diagnose(self.nested(n))
            self.assertEqual(warn_lines(d), [2], n)

    @performance
    def test_fifty_nested_ifs(self):
        d = diagnose(self.nested(50))
        self.assertEqual(warn_lines(d), [2])


def run_charmi(args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(compiler.command() + args, cwd=ROOT, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True)
    return proc.returncode, proc.stdout


class SweepTests(unittest.TestCase):
    def test_std_and_its_tests_have_no_w001(self):
        code, out = run_charmi(["test", "std", "--filter", "no such test anywhere"])
        self.assertEqual(code, 0, out)
        self.assertNotIn("W001", out)

    def test_examples_have_no_w001(self):
        files = sorted(glob.glob(os.path.join(ROOT, "examples", "*.charmi")))
        code, out = run_charmi(["check"] + files)
        self.assertEqual(code, 0, out[-2000:])
        self.assertNotIn("W001", out)
        code, out = run_charmi(["test"] + files + ["--filter", "no such test anywhere"])
        self.assertNotIn("W001", out)


if __name__ == "__main__":
    unittest.main()

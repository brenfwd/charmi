"""Phase 5a: `test` blocks, std.testing and `charmi0 test` (spec 7.5, 8.4;
decisions D-210..D-217).

* sema: the function made for a test (display, link and set names), the
  order of ``HProgram.tests``, the generated runner, tests ignored by
  `build` / `run`, checked by `check`;
* the runner protocol: the test executable's argument (usage errors), the
  fd-3 verdict records, statuses;
* the CLI: discovery, `--filter` / `--exact`, capture, ordering, usage
  errors, determinism of the emitted IR;
* the reflection members of phase 5a (``reflect.child_type``,
  ``int_member``, ``applies``).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

from tests import compiler

from charmi0 import driver, hir, parser, reflect, resolve, sema, testrun
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def run_cli(args: list[str], cwd: str | None = None, env_extra: dict[str, str] | None = None
            ) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    if env_extra is not None:
        for k in env_extra:
            env[k] = env_extra[k]
    return subprocess.run(compiler.command() + args, cwd=cwd or ROOT, capture_output=True,
                          text=True, timeout=300, env=env)


def front(text: str, tests: bool, runner: bool = False, path: str = "unit_tests.charmi"):
    """Parse + resolve + sema of ``text`` (std.testing loaded when it is
    imported, or implicitly for the runner)."""
    src = SourceFile(os.path.join(ROOT, "tests", "unit", path), textwrap.dedent(text))
    diags = Diagnostics()
    module = parser.parse(src, diags)
    implicit = [["std", "testing"]] if runner else []
    scope = resolve.resolve(module, diags, implicit=implicit)
    mode = None
    if tests:
        mode = sema.TestMode([scope], runner)
    prog = sema.check(module, scope, diags, None, mode)
    return prog, diags


SAMPLE = """\
import std.testing

const E = enum { BadDigit, Empty }

fn digit(c: u8) E!u32 {
    if c < 48 { return Err(E.BadDigit) }
    Ok((c -% 48) as u32)
}

/// Adds.
test "adds" {
    testing.expect_eq(u32, 3, 1 + 2)?
}

test "digits" {
    let d = digit(55)?
    testing.expect(d == 7)?
}

test "empty" {}
"""


class SemaTests(unittest.TestCase):
    def test_test_functions(self):
        prog, diags = front(SAMPLE, True)
        self.assertFalse(diags.has_errors, diags.render("short"))
        names = []
        for f in prog.functions:
            if f.test_name != "":
                names.append((f.name, f.symbol, f.test_name, f.is_pub, len(f.params)))
        self.assertEqual(names, [('test "adds"', "charmi:test:unit_tests:0", "adds", False, 0),
                                 ('test "digits"', "charmi:test:unit_tests:1", "digits", False, 0),
                                 ('test "empty"', "charmi:test:unit_tests:2", "empty", False, 0)])
        digits = [f for f in prog.functions if f.test_name == "digits"][0]
        self.assertEqual(str(digits.ret), 'test "digits".Error { BadDigit, Empty, TestFailed }!void')
        empty = [f for f in prog.functions if f.test_name == "empty"][0]
        self.assertEqual(str(empty.ret), 'test "empty".Error {}!void')
        # `check` lists no runner, `test` does.
        self.assertIsNone(prog.test_main)

    def test_runner_and_order(self):
        prog, diags = front(SAMPLE, True, True)
        self.assertFalse(diags.has_errors, diags.render("short"))
        self.assertEqual([(t.module, t.name) for t in prog.tests],
                         [("unit_tests", "adds"), ("unit_tests", "digits"), ("unit_tests", "empty")])
        tm = prog.test_main
        self.assertIsNotNone(tm)
        self.assertEqual(tm.symbol, sema.TEST_MAIN_SYMBOL)
        self.assertIn(tm, prog.functions)
        # The index, then argc / argv / envp for tests that take an `Env` (D-262).
        self.assertEqual([p.ty for p in tm.params], [T.U32, T.I32, T.USIZE, T.USIZE])
        self.assertEqual(tm.ret, T.I32)
        # One arm per test and one for an index past them; each test's arm
        # matches Ok and every variant of its set.
        assert tm.body is not None and isinstance(tm.body.tail, hir.HMatch)
        arms = tm.body.tail.arms
        self.assertEqual(len(arms), 4)
        digits_case = arms[1].body
        assert isinstance(digits_case, hir.HMatch)
        self.assertEqual(len(digits_case.arms), 4)  # Ok, BadDigit, Empty, TestFailed

    def test_build_ignores_tests(self):
        broken = SAMPLE + 'test "broken" {\n    let x: u32 = nope\n}\n'
        _prog, diags = front(broken, False)
        self.assertFalse(diags.has_errors, diags.render("short"))
        _prog, diags = front(broken, True)
        self.assertIn("N001", [d.code for d in diags.items])

    def test_tail_rules(self):
        prog, diags = front("""\
            import std.testing
            test "void tail" { let _x = 1 }
            test "result tail" { testing.expect(true) }
            test "ok tail" { Ok({}) }
            test "number tail" { 5 }
            """, True)
        self.assertEqual([(d.code, d.span.line) for d in diags.items if d.severity == "error"], [("T001", 5)])

    def test_n009_without_testing(self):
        tmp = tempfile.mkdtemp()
        try:
            std = os.path.join(tmp, "std")
            os.mkdir(std)
            path = os.path.join(tmp, "t.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write('test "x" {}\n')
            diags = Diagnostics()
            opts = driver.Options(stdlib=std, tests=True, test_runner=True, check_only=True)
            driver.compile_file(path, opts, diags)
            errs = [(d.code, d.span.line if d.span is not None else 0) for d in diags.items if d.severity == "error"]
            self.assertEqual(errs, [("N009", 1)])
        finally:
            shutil.rmtree(tmp)

    def test_n009_runner_signature(self):
        # Review 5a #2: a runner found by name but with another signature is
        # N009, not a bad call reaching codegen.
        tmp = tempfile.mkdtemp()
        try:
            std = os.path.join(tmp, "std")
            shutil.copytree(os.path.join(ROOT, "std"), std)
            tpath = os.path.join(std, "testing.charmi")
            with open(tpath, encoding="utf-8") as f:
                text = f.read()
            self.assertIn("fn runner_fail(name: []u8,", text)
            with open(tpath, "w", encoding="utf-8") as f:
                f.write(text.replace("fn runner_fail(name: []u8,", "fn runner_fail(name: u32,"))
            path = os.path.join(tmp, "t.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write('import std.testing\ntest "x" { testing.expect(false)? }\n')
            diags = Diagnostics()
            opts = driver.Options(stdlib=std, tests=True, test_runner=True, check_only=True)
            driver.compile_file(path, opts, diags)
            errs = [(d.code, d.span.line if d.span is not None else 0) for d in diags.items if d.severity == "error"]
            self.assertEqual(errs, [("N009", 2)])
            self.assertIn("`runner_fail` has the wrong signature", diags.items[0].message)
        finally:
            shutil.rmtree(tmp)


class ReflectionTests(unittest.TestCase):
    def test_child(self):
        self.assertIs(reflect.child_type(T.SliceType(T.U8, False)), T.U8)
        self.assertIs(reflect.child_type(T.ArrayType(T.BOOL, 3)), T.BOOL)
        self.assertIs(reflect.child_type(T.RefType(T.U32, True)), T.U32)
        self.assertIs(reflect.child_type(T.RawPtrType(T.I8, False, True)), T.I8)
        self.assertIs(reflect.child_type(T.RangeType(T.U16, 1, 5)), T.U16)
        self.assertIsNone(reflect.child_type(T.U32))
        self.assertNotEqual(reflect.applies("child", T.BOOL), "")

    def test_int_members(self):
        self.assertEqual(reflect.int_member("MIN", T.I8), -128)
        self.assertEqual(reflect.int_member("MAX", T.U8), 255)
        self.assertEqual(reflect.int_member("BITS", T.USIZE), 64)
        self.assertEqual(reflect.int_member("signed", T.I16), True)
        r = T.RangeType(T.U8, 3, 10)
        self.assertEqual((reflect.int_member("MIN", r), reflect.int_member("MAX", r), reflect.int_member("BITS", r),
                          reflect.int_member("signed", r)), (3, 9, 8, False))
        self.assertIsNone(reflect.int_member("MAX", T.BOOL))
        # Phase 5g (D-267): a float type has its own constants.
        self.assertIn("MIN_POSITIVE", reflect.applies("BITS", T.F64))
        self.assertEqual(reflect.applies("MAX", T.F64), "")
        self.assertEqual(reflect.applies("INF", T.F32), "")
        self.assertIn("f32", reflect.applies("INF", T.I32))
        self.assertEqual(reflect.float_member("EPSILON", T.F32), 2.0 ** -23)
        self.assertIsNone(reflect.float_member("INF", T.U8))
        for m in ("child", "MIN", "MAX", "BITS", "signed"):
            self.assertIn(m, reflect.MEMBERS)
            self.assertIn(m, reflect.MEMBER_TYPES)
            self.assertIn(m, reflect.MEMBER_DOCS)
            self.assertNotIn(m, reflect.SPEC_MEMBERS)


class VerdictTests(unittest.TestCase):
    """The fd-3 records (D-215) as the driver reads them."""

    def test_records(self):
        self.assertTrue(testrun.verdict_of(0, b"ok\n", b"", b"").passed)
        r = testrun.verdict_of(1, b"fail expect failed\n", b"x", b"")
        self.assertFalse(r.passed)
        self.assertEqual(r.verdict, "expect failed")
        self.assertEqual(testrun.verdict_of(1, b"error BadDigit\n", b"", b"").verdict, "error BadDigit")
        self.assertEqual(testrun.verdict_of(0, b"", b"", b"").verdict,
                         "exited with status 0 before reporting a verdict")
        self.assertEqual(testrun.verdict_of(-11, b"", b"", b"").verdict, "killed by signal 11 (SIGSEGV)")
        self.assertFalse(testrun.verdict_of(3, b"ok\n", b"", b"").passed)

    def test_selection(self):
        self.assertTrue(testrun.selected("m", "adds", [], False))
        self.assertTrue(testrun.selected("m", "adds", ["add"], False))
        self.assertTrue(testrun.selected("m", "adds", ["m: a"], False))
        self.assertFalse(testrun.selected("m", "adds", ["add"], True))
        self.assertTrue(testrun.selected("m", "adds", ["adds"], True))
        self.assertTrue(testrun.selected("m", "adds", ["m: adds"], True))
        self.assertTrue(testrun.selected("m", "adds", ["zzz", "dd"], False))


PROTOCOL = """\
import std.testing

extern "c" { fn printf(fmt: *u8, ...) i32 }

test "passes" {
    testing.expect(true)?
}

test "fails" {
    unsafe { let _ = printf("out of fails\\n".ptr) }
    testing.expect_eq(u32, 1, 2)?
}

test "add numbers" {
    testing.expect_eq(u32, 4, 2 + 2)?
}
"""


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-testing-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel: str, text: str) -> str:
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(text))
        return path

    def test_protocol_of_the_executable(self):
        """The executable takes one decimal index below the number of tests
        (else usage, status 2) and writes one record to fd 3."""
        path = self.write("proto.charmi", PROTOCOL)
        exe = os.path.join(self.tmp, "proto")
        diags = Diagnostics()
        opts = driver.Options(output=exe, tests=True, test_runner=True)
        res = driver.compile_file(path, opts, diags)
        self.assertTrue(res.ok, diags.render("short"))
        r = testrun.run_one(exe, 0, 30)
        self.assertTrue(r.passed)
        self.assertEqual(r.stdout, b"")
        r = testrun.run_one(exe, 1, 30)
        self.assertFalse(r.passed)
        self.assertEqual(r.verdict, "expect_eq failed: expected 1, actual 2")
        self.assertEqual(r.stdout, b"out of fails\n")
        for argv in ([], ["3"], ["-1"], ["1x"], [""], ["0", "1"], ["99999999999999999999999"]):
            proc = subprocess.run([exe] + argv, capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 2, argv)
            self.assertIn(b"usage: a test executable takes one argument", proc.stderr)
        # Run by hand (fd 3 closed), a test still runs; its record is lost.
        proc = subprocess.run([exe, "2"], capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0)
        proc = subprocess.run([exe, "1"], capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 1)

    def test_build_and_run_ignore_tests(self):
        path = self.write("broken.charmi", """\
            test "broken" {
                let x: u32 = nope
            }
            pub fn main() i32 { 0 }
            """)
        ll = os.path.join(self.tmp, "broken.ll")
        proc = run_cli(["build", path, "-o", os.path.join(self.tmp, "broken"), f"--emit-llvm={ll}"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(ll, encoding="utf-8") as f:
            self.assertNotIn("charmi:test", f.read())
        proc = run_cli(["run", path])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = run_cli(["check", path, "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[N001]", proc.stderr)
        proc = run_cli(["test", path, "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")

    def test_filters(self):
        path = self.write("filters.charmi", PROTOCOL)
        proc = run_cli(["test", path, "--filter", "pass"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, 'test filters: "passes" ... ok\n\n'
                                      "test result: ok. 1 passed; 0 failed; 2 filtered out\n")
        proc = run_cli(["test", path, "--filter", "pass", "--filter=numbers"])
        self.assertEqual(proc.stdout.count(" ... ok"), 2)
        proc = run_cli(["test", path, "--filter", "add", "--exact"])
        self.assertEqual(proc.stdout, "test result: ok. 0 passed; 0 failed; 3 filtered out\n")
        proc = run_cli(["test", path, "--filter", "filters: add numbers", "--exact"])
        self.assertEqual(proc.returncode, 0)
        self.assertIn('test filters: "add numbers" ... ok', proc.stdout)
        proc = run_cli(["test", path, "--filter", "nothing matches this"])
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "test result: ok. 0 passed; 0 failed; 3 filtered out\n")
        # Diagnostics never depend on the filter: a broken test elsewhere
        # still stops the run.
        bad = self.write("filters_bad.charmi", PROTOCOL + 'test "bad" { let x: u32 = nope }\n')
        proc = run_cli(["test", bad, "--filter", "passes", "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[N001]", proc.stderr)

    def test_report_and_capture(self):
        path = self.write("report.charmi", PROTOCOL)
        proc = run_cli(["test", path])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, 'test report: "passes" ... ok\n'
                                      'test report: "fails" ... FAILED\n'
                                      'test report: "add numbers" ... ok\n'
                                      '\n'
                                      '---- report: "fails" ----\n'
                                      'expect_eq failed: expected 1, actual 2\n'
                                      '---- report: "fails" stdout ----\n'
                                      'out of fails\n'
                                      '\n'
                                      'test result: FAILED. 2 passed; 1 failed; 0 filtered out\n')

    def test_several_files(self):
        a = self.write("a.charmi", 'import std.testing\ntest "a" { testing.expect(true)? }\n')
        b = self.write("b.charmi", 'import std.testing\ntest "b" { testing.expect(false)? }\n')
        proc = run_cli(["test", a, b])
        self.assertEqual(proc.returncode, 1)
        self.assertIn(f"==> {a} <==\ntest a: \"a\" ... ok", proc.stdout)
        self.assertIn(f"==> {b} <==\ntest b: \"b\" ... FAILED", proc.stdout)

    def test_std_file_by_path(self):
        """A std file given by path keeps its owner markers (D-233, D-246)."""
        proc = run_cli(["test", os.path.join(ROOT, "std", "collections.charmi")])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("test result: ok.", proc.stdout)

    def test_package_order(self):
        """A package is one executable: modules by path, tests in source
        order; `tests/` is searched after `src`."""
        root = os.path.join(self.tmp, "pkg")
        self.write("pkg/charmi.toml", '[package]\nname = "pkg"\nversion = "0.1.0"\n')
        self.write("pkg/src/zeta.charmi", 'import std.testing\ntest "z2" {}\ntest "z1" {}\n')
        self.write("pkg/src/alpha/beta.charmi", 'package alpha\nimport std.testing\npub fn one() u32 { 1 }\n'
                                                'test "b" {}\n')
        self.write("pkg/tests/check.charmi", 'import std.testing\nimport alpha.beta\n'
                                             'test "c" { testing.expect(beta.one() == 1)? }\n')
        proc = run_cli(["test", root])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, 'test alpha.beta: "b" ... ok\n'
                                      'test check: "c" ... ok\n'
                                      'test zeta: "z2" ... ok\n'
                                      'test zeta: "z1" ... ok\n'
                                      '\n'
                                      'test result: ok. 4 passed; 0 failed; 0 filtered out\n')
        proc = run_cli(["test"], cwd=os.path.join(root, "src"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("4 passed", proc.stdout)

    def test_usage_errors(self):
        path = self.write("u.charmi", 'test "u" {}\n')
        for argv in (["test", path, "-o", "x"], ["test", path, "--nope"], ["test", self.tmp],
                     ["test", path, "--exact"], ["test", path, "--target", "aarch64-apple-darwin"],
                     ["test", path, "--timeout", "x"], ["test", path, "--timeout=-1"], ["test", path, "--timeout"]):
            proc = run_cli(argv)
            self.assertEqual(proc.returncode, 2, argv)
            self.assertIn("usage:", proc.stderr)

    def test_build_without_main(self):
        """Review 5a #4: `build` / `run` of a module without `main` is T013
        (at the first test, naming `charmi0 test`), not a linker error;
        `check` and `test` accept it (D-219)."""
        path = self.write("only.charmi", 'import std.testing\n\ntest "t" { testing.expect(true)? }\n')
        for argv in (["build", path, "-o", os.path.join(self.tmp, "only"), "--error-format=short"],
                     ["run", path, "--error-format=short"]):
            proc = run_cli(argv)
            self.assertEqual(proc.returncode, 1, argv)
            self.assertIn(f"{path}:3:1: error[T013]: the entry module has no `main` function", proc.stderr)
            self.assertNotIn("D002", proc.stderr)
        self.assertEqual(run_cli(["check", path]).returncode, 0)
        self.assertEqual(run_cli(["test", path]).returncode, 0)
        lib = self.write("lib.charmi", "fn f() u32 { 1 }\n")
        proc = run_cli(["build", lib, "-o", os.path.join(self.tmp, "lib"), "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn(f"{lib}:1:1: error[T013]", proc.stderr)

    def test_timeout(self):
        """Review 5a #3: a test still running after `--timeout SECS` is
        killed and FAILED, and the next test still runs (D-216)."""
        path = self.write("hang.charmi", """\
            import std.testing
            test "spins" {
                var i: u32 = 0
                loop {
                    i = i +% 1
                }
            }
            test "after" { testing.expect(true)? }
            """)
        proc = run_cli(["test", path, "--timeout", "1"])
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn('test hang: "spins" ... FAILED', proc.stdout)
        self.assertIn('test hang: "after" ... ok', proc.stdout)
        self.assertIn("timed out: still running after 1 s", proc.stdout)

    def test_deterministic_ir(self):
        path = self.write("det.charmi", PROTOCOL)
        texts = []
        for seed in ("1", "12345"):
            ll = os.path.join(self.tmp, f"det{seed}.ll")
            proc = run_cli(["test", path, f"--emit-llvm={ll}"], env_extra={"PYTHONHASHSEED": seed})
            self.assertEqual(proc.returncode, 1, proc.stderr)
            with open(ll, encoding="utf-8") as f:
                texts.append(f.read())
        self.assertEqual(texts[0], texts[1])
        self.assertIn('define internal i32 @"charmi:test_main"', texts[0])
        self.assertIn("define i32 @main(i32", texts[0])

    def test_debug_info_names_tests(self):
        """With -g a test's DISubprogram is named `test "name"` (D-215)."""
        path = self.write("dbg.charmi", PROTOCOL)
        ll = os.path.join(self.tmp, "dbg.ll")
        proc = run_cli(["test", path, "-g", f"--emit-llvm={ll}"])
        self.assertEqual(proc.returncode, 1, proc.stderr)
        with open(ll, encoding="utf-8") as f:
            text = f.read()
        self.assertIn('DISubprogram(name: "test \\22passes\\22"', text)
        self.assertIn('DISubprogram(name: "charmi:test_main"', text)


if __name__ == "__main__":
    unittest.main()

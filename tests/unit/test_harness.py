"""Self-test of tests/run_tests.py (header parsing, diagnostics parsing,
matching rules, discovery) and a lint of the real test corpus.

None of this needs the compiler: the end-to-end cases use a tiny fake
compiler script written to a temporary directory.
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import textwrap
import unittest

from tests import run_tests as rt


def write(path: str, text: str) -> None:
    d = os.path.dirname(path)
    if d != "":
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


class ParseOutputTests(unittest.TestCase):
    def test_basic_block(self):
        exp = rt.parse_expectations(
            "// expect-output:\n// Hello, Charmi!\n// 42\n\nfn main() {}\n"
        )
        self.assertEqual(exp.output, "Hello, Charmi!\n42\n")
        self.assertEqual(exp.output_line, 1)
        self.assertEqual(exp.exit_code, 0)
        self.assertFalse(exp.has_exit)
        self.assertEqual(exp.problems, [])

    def test_empty_comment_line_is_empty_output_line(self):
        exp = rt.parse_expectations("// expect-output:\n// a\n//\n// b\ncode\n")
        self.assertEqual(exp.output, "a\n\nb\n")

    def test_only_first_space_removed(self):
        exp = rt.parse_expectations("// expect-output:\n//   indented\n//x\n")
        self.assertEqual(exp.output, "  indented\nx\n")

    def test_block_ends_at_non_comment_line(self):
        exp = rt.parse_expectations("// expect-output:\n// one\nlet x = 1\n// not output\n")
        self.assertEqual(exp.output, "one\n")

    def test_block_ends_at_directive(self):
        exp = rt.parse_expectations(
            "// expect-output:\n// Hello\n// expect-exit: 3\n// more\n"
        )
        self.assertEqual(exp.output, "Hello\n")
        self.assertEqual(exp.exit_code, 3)
        self.assertTrue(exp.has_exit)

    def test_no_block_means_none(self):
        exp = rt.parse_expectations("pub fn main() void {}\n")
        self.assertIsNone(exp.output)
        self.assertEqual(exp.errors, [])
        self.assertEqual(exp.markers, [])

    def test_empty_block(self):
        exp = rt.parse_expectations("// expect-output:\npub fn main() void {}\n")
        self.assertEqual(exp.output, "")

    def test_crlf_tolerated(self):
        exp = rt.parse_expectations("// expect-output:\r\n// a\r\n\r\n")
        self.assertEqual(exp.output, "a\n")

    def test_second_block_is_a_problem(self):
        exp = rt.parse_expectations("// expect-output:\n// a\n\n// expect-output:\n// b\n")
        self.assertEqual(exp.output, "a\n")
        self.assertEqual(len(exp.problems), 1)


class ParseDirectiveTests(unittest.TestCase):
    def test_expect_exit(self):
        exp = rt.parse_expectations("// expect-exit: 42\n")
        self.assertEqual(exp.exit_code, 42)
        self.assertTrue(exp.has_exit)

    def test_malformed_exit(self):
        exp = rt.parse_expectations("// expect-exit: lots\n")
        self.assertEqual(len(exp.problems), 1)

    def test_expect_errors(self):
        exp = rt.parse_expectations(
            "// expect-error: L001 at line 12\n//expect-error:  B002  at line 3 \n"
        )
        self.assertEqual(exp.errors, [("L001", 12), ("B002", 3)])
        self.assertEqual(exp.problems, [])

    def test_duplicate_error_is_a_problem(self):
        exp = rt.parse_expectations(
            "// expect-error: L001 at line 2\n// expect-error: L001 at line 2\n"
        )
        self.assertEqual(exp.errors, [("L001", 2)])
        self.assertEqual(len(exp.problems), 1)

    def test_malformed_error(self):
        for bad in (
            "// expect-error: L001 line 3\n",
            "// expect-error: l001 at line 3\n",
            "// expect-error: L001 at line\n",
            "// expect-error: L0011 at line 3\n",
        ):
            exp = rt.parse_expectations(bad)
            self.assertEqual(exp.errors, [], bad)
            self.assertEqual(len(exp.problems), 1, bad)

    def test_unknown_directive(self):
        exp = rt.parse_expectations("// expect-stderr: boom\n")
        self.assertEqual(len(exp.problems), 1)

    def test_directive_must_start_the_line(self):
        exp = rt.parse_expectations("let x = 1 // expect-error: L001 at line 1\n")
        self.assertEqual(exp.errors, [])
        self.assertEqual(exp.problems, [])


class MarkerTests(unittest.TestCase):
    def test_markers(self):
        src = textwrap.dedent(
            """\
            // expect-error: L001 at line 3
            fn f() {
                if flag { return 0 }   // <- L001
                x = 1 // <-L005, B002 (two errors here)
                y = 2 // <- L002 then text with T001 inside
            }
            """
        )
        exp = rt.parse_expectations(src)
        self.assertEqual(
            exp.markers, [("L001", 3), ("L005", 4), ("B002", 4), ("L002", 5)]
        )
        self.assertEqual(exp.problems, [])

    def test_marker_without_code(self):
        exp = rt.parse_expectations("x = 1 // <- here\n")
        self.assertEqual(exp.markers, [])
        self.assertEqual(len(exp.problems), 1)

    def test_lint_reject_ok(self):
        exp = rt.parse_expectations("// expect-error: L002 at line 2\nuse(t) // <- L002\n")
        self.assertEqual(rt.lint_expectations("reject", exp, 3), [])

    def test_lint_reject_missing_marker(self):
        exp = rt.parse_expectations("// expect-error: L002 at line 2\nuse(t)\n")
        problems = rt.lint_expectations("reject", exp, 3)
        self.assertEqual(len(problems), 1)
        self.assertIn("no `// <- L002` marker", problems[0])

    def test_lint_reject_extra_marker(self):
        exp = rt.parse_expectations(
            "// expect-error: L002 at line 2\nuse(t) // <- L002\nx // <- L001\n"
        )
        problems = rt.lint_expectations("reject", exp, 4)
        self.assertEqual(len(problems), 1)
        self.assertIn("marker `// <- L001` on line 3", problems[0])

    def test_lint_reject_wrong_line(self):
        exp = rt.parse_expectations("// expect-error: L002 at line 3\nuse(t) // <- L002\n\n")
        self.assertEqual(len(rt.lint_expectations("reject", exp, 4)), 2)

    def test_lint_reject_without_errors(self):
        exp = rt.parse_expectations("fn f() {}\n")
        self.assertEqual(len(rt.lint_expectations("reject", exp, 2)), 1)

    def test_lint_reject_line_out_of_range(self):
        exp = rt.parse_expectations("// expect-error: T001 at line 99\n")
        problems = rt.lint_expectations("reject", exp, 2)
        self.assertTrue(any("out of range" in p for p in problems))

    def test_lint_run_with_markers(self):
        exp = rt.parse_expectations("// expect-output:\n// x\n\ny // <- L001\n")
        self.assertEqual(len(rt.lint_expectations("run", exp, 5)), 1)

    def test_lint_run_ok(self):
        exp = rt.parse_expectations("// expect-exit: 1\n// expect-output:\n// x\n")
        self.assertEqual(rt.lint_expectations("run", exp, 4), [])


class DiagnosticParsingTests(unittest.TestCase):
    def test_parse_short(self):
        text = (
            "tests/reject/a.charmi:9:15: error[L001]: linear value `t` is not consumed\n"
            "some unrelated line\n"
            "C:\\weird:path.charmi:3:1: warning[T001]: something: with colons\n"
            "<unknown>:0:0: error[I001]: internal compiler error\n"
        )
        diags = rt.parse_short_diagnostics(text)
        self.assertEqual(len(diags), 3)
        self.assertEqual(diags[0].path, "tests/reject/a.charmi")
        self.assertEqual((diags[0].line, diags[0].col), (9, 15))
        self.assertEqual(diags[0].code, "L001")
        self.assertEqual(diags[0].message, "linear value `t` is not consumed")
        self.assertEqual(diags[1].path, "C:\\weird:path.charmi")
        self.assertEqual(diags[1].severity, "warning")
        self.assertEqual(diags[1].message, "something: with colons")
        self.assertEqual(diags[2].line, 0)

    def test_error_pairs_ignore_warnings_and_dedupe(self):
        text = (
            "f.charmi:3:1: error[L001]: a\n"
            "f.charmi:3:9: error[L001]: b\n"
            "f.charmi:4:1: warning[T001]: c\n"
            "f.charmi:5:2: error[B002]: d\n"
        )
        pairs = rt.error_pairs(rt.parse_short_diagnostics(text))
        self.assertEqual(pairs, {("L001", 3), ("B002", 5)})

    def test_render_short_round_trip(self):
        # The harness must understand exactly what diagnostics.render_short prints.
        from charmi0 import diagnostics as D

        src = D.SourceFile("x.charmi", "fn f() {\n    let t = 1\n}\n")
        diags = D.Diagnostics()
        diags.error("L001", "linear value `t` is not consumed", D.Span(src, 13, 18))
        parsed = rt.parse_short_diagnostics(diags.render("short"))
        self.assertEqual(rt.error_pairs(parsed), {("L001", 2)})
        self.assertEqual(parsed[0].col, 5)

    def test_compare_reject(self):
        exp = {("L001", 3)}
        self.assertEqual(rt.compare_reject(exp, {("L001", 3)}, 1, ""), [])
        msgs = rt.compare_reject(exp, {("L001", 3), ("L003", 2)}, 1, "")
        self.assertTrue(any(m.startswith("unexpected:") for m in msgs))
        msgs = rt.compare_reject(exp, set(), 1, "")
        self.assertTrue(any(m.startswith("missing:") for m in msgs))
        msgs = rt.compare_reject(exp, {("L001", 3)}, 0, "")
        self.assertEqual(len(msgs), 1)
        self.assertIn("accepted", msgs[0])
        msgs = rt.compare_reject(exp, {("L001", 3)}, 1, "Traceback (most recent call last):\n")
        self.assertEqual(len(msgs), 1)
        self.assertIn("crashed", msgs[0])
        # An I001 diagnostic carries its traceback in a note: not a crash, but
        # the unexpected I001 itself fails the test.
        i001 = "x:1:1: error[I001]: boom\nTraceback (most recent call last):\n"
        self.assertFalse(rt.looks_like_crash(i001))
        msgs = rt.compare_reject(exp, {("L001", 3), ("I001", 1)}, 2, i001)
        self.assertTrue(any(m.startswith("unexpected: I001") for m in msgs))

    def test_output_diff(self):
        d = rt.output_diff("a\nb\n", "a\nc\n")
        self.assertIn("-b\n", d)
        self.assertIn("+c\n", d)
        d = rt.output_diff("a\n", "a")
        self.assertIn("No newline", d)

    def test_unit_summary(self):
        text = "....\n----\nRan 4 tests in 0.01s\n\nOK\n"
        self.assertEqual(rt.unit_summary(text), "Ran 4 tests in 0.01s, OK")


class DiscoveryTests(unittest.TestCase):
    def test_discover_recursive_and_select(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(os.path.join(tmp, "run", "b.charmi"), "")
            write(os.path.join(tmp, "run", "sub", "a.charmi"), "")
            write(os.path.join(tmp, "run", "notes.txt"), "")
            write(os.path.join(tmp, "reject", "deep", "er", "c.charmi"), "")
            write(os.path.join(tmp, "unit", "x.charmi"), "")
            cases = rt.discover(tmp)
            names = [c.name for c in cases]
            self.assertEqual(
                names, ["run/b.charmi", "run/sub/a.charmi", "reject/deep/er/c.charmi"]
            )
            self.assertEqual([c.kind for c in cases], ["run", "run", "reject"])
            picked = rt.select(cases, ["sub/", "er/c"])
            self.assertEqual([c.name for c in picked], ["run/sub/a.charmi", "reject/deep/er/c.charmi"])
            self.assertEqual(len(rt.select(cases, [])), 3)


FAKE_COMPILER = '''\
import os
import sys

# Fake charmi0 for harness tests.
#   build FILE -o OUT: OUT prints the `// fake-stdout: TEXT` lines of FILE and
#                      exits with the `// fake-exit: N` value.
#   check FILE ...:    prints every `// fake-diag: LINE CODE` of FILE in the
#                      short format and exits 1 (0 if there are none).
cmd = sys.argv[1]
path = sys.argv[2]
with open(path) as f:
    lines = f.read().split("\\n")
if cmd == "build":
    out = sys.argv[sys.argv.index("-o") + 1]
    printed = []
    status = 0
    for line in lines:
        if line.startswith("// fake-stdout: "):
            printed.append(line[len("// fake-stdout: "):])
        if line.startswith("// fake-exit: "):
            status = int(line[len("// fake-exit: "):])
        if line.startswith("// fake-hang"):
            printed.append("HANG")
        if line.startswith("// fake-compile-error"):
            sys.stderr.write(path + ":1:1: error[S001]: fake\\n")
            sys.exit(1)
    with open(out, "w") as f:
        f.write("#!" + sys.executable + "\\n")
        f.write("import sys\\n")
        f.write("import time\\n")
        for p in printed:
            if p == "HANG":
                f.write("time.sleep(60)\\n")
            else:
                f.write("print(" + repr(p) + ", flush=True)\\n")
        f.write("sys.exit(" + str(status) + ")\\n")
    os.chmod(out, 0o755)
    sys.exit(0)
if cmd == "check":
    n = 0
    for line in lines:
        if line.startswith("// fake-diag: "):
            parts = line[len("// fake-diag: "):].split()
            sys.stderr.write(path + ":" + parts[0] + ":5: error[" + parts[1] + "]: fake\\n")
            n += 1
    sys.exit(1 if n > 0 else 0)
sys.exit(2)
'''


class FakeCompilerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        fake = os.path.join(self.dir, "fake_charmi0.py")
        write(fake, FAKE_COMPILER)
        self.opts = rt.Options()
        self.opts.compiler = [sys.executable, fake]
        self.opts.compile_timeout = 60.0
        self.opts.run_timeout = 30.0

    def tearDown(self):
        self.tmp.cleanup()

    def case(self, kind: str, name: str, text: str) -> rt.TestCase:
        path = os.path.join(self.dir, kind, name)
        write(path, text)
        return rt.TestCase(kind, path, self.dir)

    def test_run_pass(self):
        c = self.case(
            "run",
            "ok.charmi",
            "// expect-exit: 3\n// expect-output:\n// hello\n// world\n\n"
            "// fake-stdout: hello\n// fake-stdout: world\n// fake-exit: 3\n",
        )
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.PASS, r.detail)

    def test_run_output_mismatch(self):
        c = self.case(
            "run", "bad.charmi", "// expect-output:\n// hello\n\n// fake-stdout: goodbye\n"
        )
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("-hello", r.detail)
        self.assertIn("+goodbye", r.detail)

    def test_run_exit_mismatch(self):
        c = self.case("run", "exit.charmi", "// fake-exit: 7\n")
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("expected exit status 0, got exit status 7", r.detail)

    def test_run_compile_error(self):
        c = self.case("run", "ce.charmi", "// fake-compile-error\n")
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("compile failed", r.detail)
        self.assertIn("error[S001]", r.detail)

    def test_run_timeout(self):
        self.opts.run_timeout = 1.0
        c = self.case("run", "hang.charmi", "// expect-output:\n// x\n\n// fake-stdout: x\n// fake-hang\n")
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("timed out", r.detail)

    def test_reject_pass(self):
        c = self.case(
            "reject",
            "ok.charmi",
            "// expect-error: L001 at line 3\n// fake-diag: 3 L001\nx // <- L001\n",
        )
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.PASS, r.detail)

    def test_reject_extra_error(self):
        c = self.case(
            "reject",
            "extra.charmi",
            "// expect-error: L001 at line 4\n// fake-diag: 4 L001\n"
            "// fake-diag: 2 L003\nx // <- L001\n",
        )
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("unexpected: L003 at line 2", r.detail)

    def test_reject_accepted(self):
        c = self.case("reject", "acc.charmi", "// expect-error: L001 at line 2\nx // <- L001\n")
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("accepted the program", r.detail)

    def test_reject_marker_mismatch_is_test_bug(self):
        c = self.case(
            "reject", "bug.charmi", "// expect-error: L001 at line 3\n// fake-diag: 3 L001\nx\n"
        )
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.TEST_BUG)

    def test_lint_only_skips_compiler(self):
        self.opts.compiler = ["/nonexistent/compiler"]
        self.opts.lint_only = True
        c = self.case("reject", "l.charmi", "// expect-error: L001 at line 2\nx // <- L001\n")
        self.assertEqual(rt.run_case(c, self.opts).status, rt.PASS)


class CorpusLintTests(unittest.TestCase):
    """Every real test file has well-formed headers and matching markers."""

    def test_corpus_headers(self):
        cases = rt.discover(rt.TESTS_DIR)
        self.assertGreater(len(cases), 0)
        for c in cases:
            text = rt.read_source(c.path)
            exp = rt.parse_expectations(text)
            problems = rt.lint_expectations(c.kind, exp, len(text.split("\n")))
            self.assertEqual(problems, [], c.name)
            if c.kind == "run":
                self.assertIsNotNone(exp.output, c.name + ": run tests need expect-output")

    def test_main_lint_mode(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            status = rt.main(["--lint"])
        self.assertEqual(status, 0, buf.getvalue())
        self.assertIn("0 failed, 0 test bugs", buf.getvalue())


if __name__ == "__main__":
    unittest.main()

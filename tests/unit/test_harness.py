"""Self-test of tests/run_tests.py (header parsing, diagnostics parsing,
matching rules, discovery) and a lint of the real test corpus.

None of this needs the compiler: the end-to-end cases use a tiny fake
compiler script written to a temporary directory.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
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


class RunDirectiveTests(unittest.TestCase):
    """`// run-args:`, `// run-stdin:`,
    `// run-env:` and `// expect-stderr:`."""

    def test_all_four(self):
        exp = rt.parse_expectations(
            "// run-args: a  b\tc\n"
            "// run-env: K=V=W\n"
            "// run-env: EMPTY=\n"
            "// run-stdin:\n// line 1\n//\n// line 3\n"
            "// expect-stderr:\n// error: Bad\n"
            "// expect-output:\n// ok\n"
            "// expect-exit: 1\n"
        )
        self.assertEqual(exp.problems, [])
        self.assertEqual(exp.run_args, ["a", "b", "c"])
        self.assertEqual(exp.run_env, [("K", "V=W"), ("EMPTY", "")])
        self.assertEqual(exp.stdin, "line 1\n\nline 3\n")
        self.assertEqual(exp.stderr, "error: Bad\n")
        self.assertEqual(exp.output, "ok\n")
        self.assertEqual(exp.exit_code, 1)
        self.assertTrue(exp.has_run_directives())
        self.assertTrue(rt.has_directives(exp))

    def test_defaults(self):
        exp = rt.parse_expectations("// expect-output:\n// x\n")
        self.assertIsNone(exp.stdin)
        self.assertIsNone(exp.stderr)
        self.assertEqual(exp.run_args, [])
        self.assertFalse(exp.has_run_directives())

    def test_empty_blocks(self):
        exp = rt.parse_expectations("// run-stdin:\n// expect-stderr:\nfn f() {}\n")
        self.assertEqual(exp.stdin, "")
        self.assertEqual(exp.stderr, "")

    def test_problems(self):
        exp = rt.parse_expectations(
            "// run-env: NOEQUALS\n// run-env: =x\n// run-stdin: inline\n"
            "// expect-stderr:\n// a\n// expect-stderr:\n// b\n// run-args: x\n// run-args: y\n// run-frob: 1\n"
        )
        self.assertEqual(len(exp.problems), 6, exp.problems)
        self.assertIn("unknown directive `run-frob`", exp.problems[-1])

    def test_reject_test_cannot_have_run_directives(self):
        exp = rt.parse_expectations("// run-args: a\n// expect-error: L0001 at line 3\nx // <- L0001\n")
        problems = rt.lint_expectations("reject", exp, 3)
        self.assertTrue(any("run-*" in p for p in problems), problems)

    def test_run_test_needs_arguments(self):
        exp = rt.parse_expectations("// run-args:\n// expect-exit: 0\n")
        problems = rt.lint_expectations("run", exp, 2)
        self.assertTrue(any("without arguments" in p for p in problems), problems)

    def test_program_gets_args_env_and_stdin(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "prog.py")
            write(script, "import os, sys\n"
                          "sys.stdout.write(' '.join(sys.argv[1:]) + '|' + os.environ.get('CHARMI_T', '') + '|'"
                          " + sys.stdin.read())\n"
                          "sys.stderr.write('err\\n')\n")
            env = dict(rt.COMPILER_ENV)
            env["CHARMI_T"] = "v"
            res = rt.run_process([sys.executable, script, "a", "b"], 30, tmp, "in\n", env)
            self.assertEqual(res.stdout, "a b|v|in\n")
            self.assertEqual(res.stderr, "err\n")
            res = rt.run_process([sys.executable, script], 30, tmp)  # stdin is /dev/null
            self.assertEqual(res.stdout, "||")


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
            "// expect-error: L0001 at line 12\n//expect-error:  B0002  at line 3 \n"
        )
        self.assertEqual(exp.errors, [("L0001", 12), ("B0002", 3)])
        self.assertEqual(exp.problems, [])

    def test_duplicate_error_is_a_problem(self):
        exp = rt.parse_expectations(
            "// expect-error: L0001 at line 2\n// expect-error: L0001 at line 2\n"
        )
        self.assertEqual(exp.errors, [("L0001", 2)])
        self.assertEqual(len(exp.problems), 1)

    def test_malformed_error(self):
        for bad in (
            "// expect-error: L0001 line 3\n",
            "// expect-error: l0001 at line 3\n",
            "// expect-error: L0001 at line\n",
            "// expect-error: L00011 at line 3\n",
        ):
            exp = rt.parse_expectations(bad)
            self.assertEqual(exp.errors, [], bad)
            self.assertEqual(len(exp.problems), 1, bad)

    def test_unknown_directive(self):
        exp = rt.parse_expectations("// expect-stdout: boom\n")
        self.assertEqual(len(exp.problems), 1)
        self.assertIn("unknown directive `expect-stdout`", exp.problems[0])

    def test_directive_must_start_the_line(self):
        exp = rt.parse_expectations("let x = 1 // expect-error: L0001 at line 1\n")
        self.assertEqual(exp.errors, [])
        self.assertEqual(exp.problems, [])


class StdAnchorTests(unittest.TestCase):
    """`CODE at fn NAME in <std>/FILE` anchors a std expectation to a function, not a line."""

    SRC = textwrap.dedent(
        """\
        //! a module
        pub fn List(comptime T: type) type {
            comptime if not ok(T) { @compile_error("bad") }
            return struct {
                const Self = @This()

                pub fn push(self: &mut Self, x: T) void {
                    if x {
                        a()
                    } else {
                        @compile_error(
                            "x",
                        )
                    }
                }

                pub unsafe fn grow(
                    self: &mut Self,
                ) void {
                    b()
                }
            }
        }

        pub const Str = struct {
            pub fn lit(s: []u8) Str {
                c()
            }
        }

        const TOP = 1
        """
    )

    def chains(self) -> list[str]:
        return rt.StdFile(self.SRC).chains

    def test_enclosing_chains(self):
        c = self.chains()
        self.assertEqual(c[0], "")  # `//! a module`
        self.assertEqual(c[2], "List")  # a guard of the type function
        self.assertEqual(c[6], "List.push")  # the header belongs to the function
        self.assertEqual(c[8], "List.push")
        self.assertEqual(c[10], "List.push")  # inside `} else {` and a call's parentheses
        self.assertEqual(c[12], "List.push")  # `)` of the call
        self.assertEqual(c[14], "List.push")  # the closing `}`
        self.assertEqual(c[18], "List.grow")  # `) void {` of a multi-line signature
        self.assertEqual(c[19], "List.grow")  # the body after it
        self.assertEqual(c[26], "Str.lit")  # a named struct is part of the chain
        self.assertEqual(c[31], "")  # outside every function

    def test_resolve(self):
        sf = rt.StdFile(self.SRC)
        self.assertEqual(sf.resolve("push"), ["List.push"])
        self.assertEqual(sf.resolve("List.push"), ["List.push"])
        self.assertEqual(sf.resolve("ush"), [])
        self.assertEqual(sf.resolve("lit"), ["Str.lit"])

    def box_new_line(self) -> int:
        """A line inside `Box(T).init` of the real std/mem.charmi (its header's next line)."""
        lines = rt.read_source(os.path.join(rt.STD_DIR, "mem.charmi")).split("\n")
        return next(i for i, l in enumerate(lines) if "pub fn init(" in l and "Box" not in l) + 2

    def test_parse_anchor(self):
        exp = rt.parse_expectations("// expect-error: C0005 at fn Box.init in <std>/mem.charmi\n"
                                    "// expect-message: C0005 at fn Box.init in <std>/mem.charmi: cannot destroy\n")
        self.assertEqual(exp.problems, [])
        self.assertEqual(exp.other_errors, [("<std>/mem.charmi", "C0005", "Box.init")])
        self.assertEqual(exp.messages, [("<std>/mem.charmi", "C0005", "Box.init", "cannot destroy")])

    def test_pinned_std_line_in_a_function_is_a_test_bug(self):
        exp = rt.parse_expectations(f"// expect-error: C0005 at line {self.box_new_line()} in <std>/mem.charmi\n")
        self.assertEqual(len(exp.problems), 1)
        self.assertIn("`C0005 at fn Box.init in <std>/mem.charmi`", exp.problems[0])

    def test_bad_anchors(self):
        for bad, why in (("// expect-error: C0005 at fn no_such_fn in <std>/mem.charmi\n", "no function"),
                         ("// expect-error: C0005 at fn deinit in <std>/mem.charmi\n", "names several functions"),
                         ("// expect-error: C0005 at fn init\n", "malformed"),
                         ("// expect-error: C0005 at fn f in <std>/no_such_file.charmi\n", "no such file")):
            exp = rt.parse_expectations(bad)
            self.assertEqual(len(exp.problems), 1, bad)
            self.assertIn(why, exp.problems[0], bad)

    def test_reported_std_lines_are_anchored(self):
        n = self.box_new_line()
        diags = rt.parse_short_diagnostics(f"{rt.STD_DIR}/mem.charmi:{n}:5: error[C0005]: x\n"
                                           "t.charmi:3:1: error[L0001]: y\n")
        tests = os.path.join(rt.ROOT, "tests")
        self.assertEqual(rt.error_triples(diags, tests, tests),
                         {("<std>/mem.charmi", "C0005", "Box.init"), ("t.charmi", "L0001", 3)})
        self.assertEqual(rt.describe_error("<std>/mem.charmi", "C0005", "Box.init", "t.charmi"),
                         "C0005 at fn Box.init in <std>/mem.charmi")


class MarkerTests(unittest.TestCase):
    def test_markers(self):
        src = textwrap.dedent(
            """\
            // expect-error: L0001 at line 3
            fn f() {
                if flag { return 0 }   // <- L0001
                x = 1 // <-L0003, B0002 (two errors here)
                y = 2 // <- L0101 then text with T0001 inside
            }
            """
        )
        exp = rt.parse_expectations(src)
        self.assertEqual(
            exp.markers, [("L0001", 3), ("L0003", 4), ("B0002", 4), ("L0101", 5)]
        )
        self.assertEqual(exp.problems, [])

    def test_marker_without_code(self):
        exp = rt.parse_expectations("x = 1 // <- here\n")
        self.assertEqual(exp.markers, [])
        self.assertEqual(len(exp.problems), 1)

    def test_lint_reject_ok(self):
        exp = rt.parse_expectations("// expect-error: L0101 at line 2\nuse(t) // <- L0101\n")
        self.assertEqual(rt.lint_expectations("reject", exp, 3), [])

    def test_lint_reject_missing_marker(self):
        exp = rt.parse_expectations("// expect-error: L0101 at line 2\nuse(t)\n")
        problems = rt.lint_expectations("reject", exp, 3)
        self.assertEqual(len(problems), 1)
        self.assertIn("no `// <- L0101` marker", problems[0])

    def test_lint_reject_extra_marker(self):
        exp = rt.parse_expectations(
            "// expect-error: L0101 at line 2\nuse(t) // <- L0101\nx // <- L0001\n"
        )
        problems = rt.lint_expectations("reject", exp, 4)
        self.assertEqual(len(problems), 1)
        self.assertIn("marker `// <- L0001` on line 3", problems[0])

    def test_lint_reject_wrong_line(self):
        exp = rt.parse_expectations("// expect-error: L0101 at line 3\nuse(t) // <- L0101\n\n")
        self.assertEqual(len(rt.lint_expectations("reject", exp, 4)), 2)

    def test_lint_reject_without_errors(self):
        exp = rt.parse_expectations("fn f() {}\n")
        self.assertEqual(len(rt.lint_expectations("reject", exp, 2)), 1)

    def test_lint_reject_line_out_of_range(self):
        exp = rt.parse_expectations("// expect-error: T0001 at line 99\n")
        problems = rt.lint_expectations("reject", exp, 2)
        self.assertTrue(any("out of range" in p for p in problems))

    def test_lint_run_with_markers(self):
        exp = rt.parse_expectations("// expect-output:\n// x\n\ny // <- L0001\n")
        self.assertEqual(len(rt.lint_expectations("run", exp, 5)), 1)

    def test_lint_run_ok(self):
        exp = rt.parse_expectations("// expect-exit: 1\n// expect-output:\n// x\n")
        self.assertEqual(rt.lint_expectations("run", exp, 4), [])


class DiagnosticParsingTests(unittest.TestCase):
    def test_parse_short(self):
        text = (
            "tests/reject/a.charmi:9:15: error[L0001]: linear value `t` is not consumed\n"
            "some unrelated line\n"
            "C:\\weird:path.charmi:3:1: warning[T0001]: something: with colons\n"
            "<unknown>:0:0: error[I0001]: internal compiler error\n"
        )
        diags = rt.parse_short_diagnostics(text)
        self.assertEqual(len(diags), 3)
        self.assertEqual(diags[0].path, "tests/reject/a.charmi")
        self.assertEqual((diags[0].line, diags[0].col), (9, 15))
        self.assertEqual(diags[0].code, "L0001")
        self.assertEqual(diags[0].message, "linear value `t` is not consumed")
        self.assertEqual(diags[1].path, "C:\\weird:path.charmi")
        self.assertEqual(diags[1].severity, "warning")
        self.assertEqual(diags[1].message, "something: with colons")
        self.assertEqual(diags[2].line, 0)

    def test_error_pairs_ignore_warnings_and_dedupe(self):
        text = (
            "f.charmi:3:1: error[L0001]: a\n"
            "f.charmi:3:9: error[L0001]: b\n"
            "f.charmi:4:1: warning[T0001]: c\n"
            "f.charmi:5:2: error[B0002]: d\n"
        )
        pairs = rt.error_pairs(rt.parse_short_diagnostics(text))
        self.assertEqual(pairs, {("L0001", 3), ("B0002", 5)})


    def test_compare_reject(self):
        exp = {("a.charmi", "L0001", 3)}
        self.assertEqual(rt.compare_reject(exp, {("a.charmi", "L0001", 3)}, 1, "", "a.charmi"), [])
        msgs = rt.compare_reject(exp, {("a.charmi", "L0001", 3), ("a.charmi", "L0002", 2)}, 1, "", "a.charmi")
        self.assertTrue(any(m.startswith("unexpected:") for m in msgs))
        msgs = rt.compare_reject(exp, set(), 1, "", "a.charmi")
        self.assertTrue(any(m.startswith("missing:") for m in msgs))
        msgs = rt.compare_reject(exp, {("a.charmi", "L0001", 3)}, 0, "", "a.charmi")
        self.assertEqual(len(msgs), 1)
        self.assertIn("accepted", msgs[0])
        msgs = rt.compare_reject(exp, {("a.charmi", "L0001", 3)}, 1, "Traceback (most recent call last):\n",
                                 "a.charmi")
        self.assertEqual(len(msgs), 1)
        self.assertIn("crashed", msgs[0])
        # An I0001 diagnostic carries its traceback in a note: not a crash, but
        # the unexpected I0001 itself fails the test.
        i0001 = "x:1:1: error[I0001]: boom\nTraceback (most recent call last):\n"
        self.assertFalse(rt.looks_like_crash(i0001))
        msgs = rt.compare_reject(exp, {("a.charmi", "L0001", 3), ("a.charmi", "I0001", 1)}, 2, i0001, "a.charmi")
        self.assertTrue(any(m.startswith("unexpected: I0001") for m in msgs))
        # The same code and line in another file is a different error.
        msgs = rt.compare_reject(exp, {("util.charmi", "L0001", 3)}, 1, "", "a.charmi")
        self.assertIn("missing:    L0001 at line 3", msgs)
        self.assertIn("unexpected: L0001 at line 3 in util.charmi", msgs)

    def test_error_triples_relative_to_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = (
                os.path.join(tmp, "main.charmi") + ":3:1: error[L0001]: a\n"
                + os.path.join(tmp, "lib", "util.charmi") + ":5:2: error[N0101]: b\n"
                + "<unknown>:0:0: error[I0001]: c\n"
            )
            got = rt.error_triples(rt.parse_short_diagnostics(text), tmp)
            self.assertEqual(got, {("main.charmi", "L0001", 3), ("lib/util.charmi", "N0101", 5),
                                   ("<unknown>", "I0001", 0)})
            self.assertEqual(rt.format_errors(got, "main.charmi"),
                             "L0001 at line 3, I0001 at line 0 in <unknown>, N0101 at line 5 in lib/util.charmi")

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
            write(os.path.join(tmp, "run", "b.charmi"), "// expect-exit: 0\n")
            write(os.path.join(tmp, "run", "sub", "a.charmi"), "// expect-output:\n// hi\n")
            write(os.path.join(tmp, "run", "notes.txt"), "")
            write(os.path.join(tmp, "reject", "deep", "er", "c.charmi"), "// expect-error: T0001 at line 2\n")
            write(os.path.join(tmp, "unit", "x.charmi"), "// expect-exit: 0\n")
            cases = rt.discover(tmp)
            names = [c.name for c in cases]
            self.assertEqual(
                names, ["run/b.charmi", "run/sub/a.charmi", "reject/deep/er/c.charmi"]
            )
            self.assertEqual([c.kind for c in cases], ["run", "run", "reject"])
            picked = rt.select(cases, ["sub/", "er/c"])
            self.assertEqual([c.name for c in picked], ["run/sub/a.charmi", "reject/deep/er/c.charmi"])
            self.assertEqual(len(rt.select(cases, [])), 3)

    def test_discover_helper_modules(self):
        # Outside multi-file tests only files with a directive (or a `pub fn
        # main`, a TEST BUG without one) are tests; the rest are helpers.
        with tempfile.TemporaryDirectory() as tmp:
            write(os.path.join(tmp, "run", "uses.charmi"),
                  "// expect-exit: 3\nimport shared.helper\npub fn main() i32 { helper.three() }\n")
            write(os.path.join(tmp, "run", "shared", "helper.charmi"), "pub fn three() i32 { 3 }\n")
            write(os.path.join(tmp, "run", "top_helper.charmi"), "pub fn f() i32 { 1 }\n")
            write(os.path.join(tmp, "run", "shared", "forgot.charmi"), "pub fn main() i32 { 0 }\n")
            cases = rt.discover(tmp)
            self.assertEqual([c.name for c in cases], ["run/shared/forgot.charmi", "run/uses.charmi"])
            bug = rt.load_case(cases[0])
            self.assertEqual(len(bug.problems), 1, bug.problems)
            self.assertIn("needs an `// expect-*` directive", bug.problems[0])
            self.assertEqual(rt.load_case(cases[1]).problems, [])

    def test_discover_package_tests(self):
        # A directory with charmi.toml is one package test; nothing
        # below it is a test.  A directory with only a main.charmi is not.
        with tempfile.TemporaryDirectory() as tmp:
            write(os.path.join(tmp, "run", "a.charmi"), "// expect-exit: 0\n")
            write(os.path.join(tmp, "run", "mods", "charmi.toml"), "[package]\nname = \"mods\"\n")
            write(os.path.join(tmp, "run", "mods", "src", "main.charmi"), "")
            write(os.path.join(tmp, "run", "mods", "src", "util.charmi"), "// expect-exit: 0\n")
            write(os.path.join(tmp, "run", "mods", "src", "lib", "x.charmi"), "")
            write(os.path.join(tmp, "run", "mods", "src", "lib", "charmi.toml"), "")
            write(os.path.join(tmp, "run", "mods", "std", "fmt.charmi"), "")
            write(os.path.join(tmp, "run", "app", "charmi.toml"),
                  "[package]\nmain = \"cli.tool\"\n[source]\nroots = [\"lib\", \"src\"]\n")
            write(os.path.join(tmp, "run", "app", "lib", "cli", "tool.charmi"), "// expect-exit: 0\n")
            write(os.path.join(tmp, "run", "old", "main.charmi"), "// expect-exit: 0\n")
            # directly in run/: a single-file test
            write(os.path.join(tmp, "run", "main.charmi"), "pub fn main() i32 { 0 }\n")
            cases = rt.discover(tmp)
            self.assertEqual([c.name for c in cases], ["run/a.charmi", "run/app/", "run/main.charmi", "run/mods/",
                                                       "run/old/main.charmi"])
            multi = cases[3]
            self.assertTrue(multi.multi)
            self.assertFalse(cases[2].multi)
            self.assertFalse(cases[4].multi)
            self.assertEqual(multi.entry, "src/main.charmi")
            self.assertEqual(multi.files, ["src/main.charmi", "src/lib/x.charmi", "src/util.charmi",
                                           "std/fmt.charmi"])
            self.assertEqual(multi.compiler_flags(), ["--stdlib", "std"])
            self.assertEqual(multi.target(), [])
            self.assertEqual(multi.cwd, os.path.join(tmp, "run", "mods"))
            self.assertEqual(cases[0].compiler_flags(), [])
            self.assertEqual(cases[0].target(), [cases[0].path])
            self.assertEqual(cases[1].entry, "lib/cli/tool.charmi")


FAKE_COMPILER = '''\
import os
import sys

# Fake charmi for harness tests.
#   build FILE -o OUT: OUT prints the `// fake-stdout: TEXT` lines of FILE and
#                      exits with the `// fake-exit: N` value.
#   check FILE ...:    prints every `// fake-diag: LINE CODE` of FILE in the
#                      short format and exits 1 (0 if there are none).
cmd = sys.argv[1]
# Without FILE (a package test, run in the package's directory) the entry
# module is src/main.charmi; `FILE` in `fake-diag` is then relative to the
# package directory, else to FILE's directory.
if len(sys.argv) > 2 and not sys.argv[2].startswith("-"):
    path = sys.argv[2]
    base = os.path.dirname(path)
else:
    path = os.path.join("src", "main.charmi")
    base = ""
with open(path) as f:
    lines = f.read().split("\\n")
def build_one(flags, out):
    """One build with ``flags``: (exit status, what it prints on stderr).
    `// fake-stdout-if: FLAG TEXT` prints TEXT only when FLAG is given,
    `// fake-compile-error-if: FLAG` fails only then."""
    printed = []
    status = 0
    err = ""
    for line in lines:
        if line.startswith("// fake-stdout: "):
            printed.append(line[len("// fake-stdout: "):])
        if line.startswith("// fake-stdout-if: "):
            flag, _, text = line[len("// fake-stdout-if: "):].partition(" ")
            if flag in flags:
                printed.append(text)
        if line.startswith("// fake-exit: "):
            status = int(line[len("// fake-exit: "):])
        if line.startswith("// fake-hang"):
            printed.append("HANG")
        if line.startswith("// fake-compile-error") and (
                not line.startswith("// fake-compile-error-if: ")
                or line[len("// fake-compile-error-if: "):].strip() in flags):
            return 1, err + path + ":1:1: error[S0001]: fake\\n"
        if line.startswith("// fake-warn: "):
            parts = line[len("// fake-warn: "):].split()
            where = path if len(parts) < 3 else os.path.join(base, parts[2])
            err += where + ":" + parts[0] + ":1: warning[" + parts[1] + "]: fake\\n"
    with open(out, "w") as f:
        f.write("#!" + sys.executable + "\\n")
        f.write("import sys\\n")
        f.write("import time\\n")
        for p in printed:
            if p == "HANG":
                f.write("time.sleep(60)\\n")
            elif p == "FOLDER":
                f.write("import os; print(os.path.dirname(os.getcwd()))\\n")
            else:
                f.write("print(" + repr(p) + ", flush=True)\\n")
        f.write("sys.exit(" + str(status) + ")\\n")
    os.chmod(out, 0o755)
    return 0, err


if cmd == "build" and "--variants" in sys.argv:
    # `build FILE --variants "A;B" -o DIR` (charmi's --variants): DIR/K/a,
    # DIR/K.stdout, DIR/K.stderr, DIR/K.status.
    sets = sys.argv[sys.argv.index("--variants") + 1].split(";")
    out_dir = sys.argv[sys.argv.index("-o") + 1]
    worst = 0
    for k, text in enumerate(sets):
        os.makedirs(os.path.join(out_dir, str(k)), exist_ok=True)
        st, err = build_one(text.split(), os.path.join(out_dir, str(k), "a"))
        for name, data in (("stdout", ""), ("stderr", err), ("status", str(st) + "\\n")):
            with open(os.path.join(out_dir, str(k) + "." + name), "w") as f:
                f.write(data)
        worst = worst or st
    sys.exit(worst)
if cmd == "build":
    out = sys.argv[sys.argv.index("-o") + 1]
    st, err = build_one(sys.argv, out)
    sys.stderr.write(err)
    sys.exit(st)
if cmd == "check":
    n = 0
    for line in lines:
        if line.startswith("// fake-diag: "):
            parts = line[len("// fake-diag: "):].split()
            where = path
            if len(parts) > 2:  # `// fake-diag: LINE CODE FILE`: in another file
                where = os.path.join(base, parts[2])
            sys.stderr.write(where + ":" + parts[0] + ":5: error[" + parts[1] + "]: fake\\n")
            n += 1
        if line.startswith("// fake-warn: "):
            parts = line[len("// fake-warn: "):].split()
            where = path if len(parts) < 3 else os.path.join(base, parts[2])
            sys.stderr.write(where + ":" + parts[0] + ":1: warning[" + parts[1] + "]: fake\\n")
    sys.exit(1 if n > 0 else 0)
sys.exit(2)
'''


class FakeCompilerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        fake = os.path.join(self.dir, "fake_charmi.py")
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

    def test_reject_std_anchor(self):
        """An error in a std function matches `at fn NAME` wherever the function's line is."""
        lines = rt.read_source(os.path.join(rt.STD_DIR, "mem.charmi")).split("\n")
        n = next(i for i, l in enumerate(lines) if "pub fn init(" in l and "Box" not in l) + 2
        c = self.case("reject", "std.charmi", "// expect-error: C0005 at fn Box.init in <std>/mem.charmi\n"
                      f"// fake-diag: {n} C0005 {rt.STD_DIR}/mem.charmi\n")
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.PASS, r.detail)
        c = self.case("reject", "other.charmi", "// expect-error: C0005 at fn Box.try_init in <std>/mem.charmi\n"
                      f"// fake-diag: {n} C0005 {rt.STD_DIR}/mem.charmi\n")
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("missing:    C0005 at fn Box.try_init in <std>/mem.charmi", r.detail)

    def test_run_pass(self):
        c = self.case(
            "run",
            "ok.charmi",
            "// expect-exit: 3\n// expect-output:\n// hello\n// world\n\n"
            "// fake-stdout: hello\n// fake-stdout: world\n// fake-exit: 3\n",
        )
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.PASS, r.detail)

    @unittest.skipUnless(os.access("/dev/shm", os.W_OK), "no folder in memory on this host")
    def test_run_in_memory(self):
        """A program's folder is in memory: one that syncs its files timed out while the disk was busy."""
        c = self.case("run", "folder.charmi", "// expect-output:\n// /dev/shm\n\n// fake-stdout: FOLDER\n")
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
        c = self.case("run", "exit.charmi", "// expect-exit: 0\n// fake-exit: 7\n")
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("expected exit status 0, got exit status 7", r.detail)

    def test_run_compile_error(self):
        c = self.case("run", "ce.charmi", "// expect-exit: 0\n// fake-compile-error\n")
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("compile failed", r.detail)
        self.assertIn("error[S0001]", r.detail)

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
            "// expect-error: L0001 at line 3\n// fake-diag: 3 L0001\nx // <- L0001\n",
        )
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.PASS, r.detail)

    def test_reject_extra_error(self):
        c = self.case(
            "reject",
            "extra.charmi",
            "// expect-error: L0001 at line 4\n// fake-diag: 4 L0001\n"
            "// fake-diag: 2 L0002\nx // <- L0001\n",
        )
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("unexpected: L0002 at line 2", r.detail)

    def test_reject_accepted(self):
        c = self.case("reject", "acc.charmi", "// expect-error: L0001 at line 2\nx // <- L0001\n")
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("accepted the program", r.detail)

    def test_reject_marker_mismatch_is_test_bug(self):
        c = self.case(
            "reject", "bug.charmi", "// expect-error: L0001 at line 3\n// fake-diag: 3 L0001\nx\n"
        )
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.TEST_BUG)

    def multi_case(self, kind: str, name: str, files: dict[str, str]) -> rt.TestCase:
        """A package test: ``files`` relative to the package
        directory, the entry module ``src/main.charmi`` (``main.charmi``
        stands for it), plus a ``charmi.toml``."""
        root = os.path.join(self.dir, kind, name)
        write(os.path.join(root, "charmi.toml"), "[package]\nname = \"" + name + "\"\n")
        for rel, text in files.items():
            if rel == "main.charmi":
                rel = "src/main.charmi"
            write(os.path.join(root, rel), text)
        return rt.TestCase(kind, rt.package_entry(root), self.dir, root)

    def test_multi_file_reject_pass(self):
        c = self.multi_case("reject", "mods", {
            "main.charmi": "// expect-error: L0001 at line 4\n// expect-error: N0101 at line 2 in src/lib/u.charmi\n"
                           "// fake-diag: 4 L0001\nx // <- L0001\n// fake-diag: 2 N0101 src/lib/u.charmi\n",
            "src/lib/u.charmi": "fn f() {}\ny // <- N0101\n",
        })
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.PASS, r.detail)
        self.assertEqual(c.name, "reject/mods/")

    def test_multi_file_reject_wrong_file(self):
        c = self.multi_case("reject", "wrong", {
            "main.charmi": "// expect-error: N0101 at line 2 in src/u.charmi\n// fake-diag: 2 N0101\n",
            "src/u.charmi": "fn f() {}\ny // <- N0101\n",
        })
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("missing:    N0101 at line 2 in src/u.charmi", r.detail)
        self.assertIn("unexpected: N0101 at line 2\n", r.detail + "\n")

    def test_warnings_are_compared(self):
        # expect-warning: reject and run tests compare the set of
        # warnings, with markers like errors; warnings never fail a run test.
        ok = self.multi_case("reject", "warn", {
            "main.charmi": "// expect-error: L0001 at line 5\n// expect-warning: N0205 at line 6\n"
                           "// expect-warning: N0205 at line 1 in src/u.charmi\n// fake-diag: 5 L0001\n"
                           "x // <- L0001\ny // <- N0205\n// fake-warn: 6 N0205\n// fake-warn: 1 N0205 src/u.charmi\n",
            "src/u.charmi": "a // <- N0205\n",
        })
        r = rt.run_case(ok, self.opts)
        self.assertEqual(r.status, rt.PASS, r.detail)
        missing = self.multi_case("reject", "nowarn", {
            "main.charmi": "// expect-error: L0001 at line 4\n// expect-warning: N0205 at line 5\n// fake-diag: 4 L0001\n"
                           "x // <- L0001\ny // <- N0205\n",
        })
        r = rt.run_case(missing, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("expected warnings: N0205 at line 5", r.detail)
        run = self.multi_case("run", "warnrun", {
            "main.charmi": "// expect-output:\n// hi\n// expect-warning: N0205 at line 5\n\nx // <- N0205\n"
                           "// fake-stdout: hi\n// fake-warn: 5 N0205\n",
        })
        r = rt.run_case(run, self.opts)
        self.assertEqual(r.status, rt.PASS, r.detail)
        extra = self.case("run", "extra_warn.charmi", "// expect-exit: 0\n// fake-warn: 1 N0205\n")
        r = rt.run_case(extra, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("reported warnings: N0205 at line 1", r.detail)

    def test_multi_file_lint(self):
        # Markers in modules must match `in FILE` expectations; directives
        # belong in the entry module; `in FILE` must name a file of the test.
        bad = [
            {"main.charmi": "// expect-error: N0101 at line 2 in src/u.charmi\n", "src/u.charmi": "a\nb\n"},
            {"main.charmi": "// expect-error: N0101 at line 1\nx // <- N0101\n", "src/u.charmi": "a // <- N0101\n"},
            {"main.charmi": "// expect-error: N0101 at line 2\nx // <- N0101\n",
             "src/u.charmi": "// expect-error: N0101 at line 1\n"},
            {"main.charmi": "// expect-error: N0101 at line 2 in src/v.charmi\nx\n", "src/u.charmi": ""},
            {"main.charmi": "// expect-error: N0101 at line 9 in src/u.charmi\n", "src/u.charmi": "// <- N0101\n"},
            {"main.charmi": "// expect-error: N0101 at line 2\nx // <- N0101\n",
             "src/u.charmi": "// expect-warning: N0205 at line 1\n"},
            {"main.charmi": "// expect-error: N0101 at line 3\n// expect-warning: N0101 at line 3\nx // <- N0101\n"},
        ]
        i = 0
        for files in bad:
            c = self.multi_case("reject", "bad" + str(i), files)
            spec = rt.load_case(c)
            self.assertNotEqual(spec.problems, [], files)
            i += 1
        ok = self.multi_case("reject", "ok", {
            "main.charmi": "// expect-error: N0101 at line 2 in src/u.charmi\n",
            "src/u.charmi": "a\nb // <- N0101\n"})
        spec = rt.load_case(ok)
        self.assertEqual(spec.problems, [])
        self.assertEqual(spec.expected, {("src/u.charmi", "N0101", 2)})
        run = self.multi_case("run", "r", {"main.charmi": "// expect-output:\n", "src/u.charmi": "a // <- L0001\n"})
        self.assertNotEqual(rt.load_case(run).problems, [])
        nofile = self.multi_case("run", "noentry", {"src/other.charmi": "// expect-exit: 0\n"})
        self.assertEqual(rt.run_case(nofile, self.opts).status, rt.TEST_BUG)

    def test_single_file_in_file_is_a_test_bug(self):
        c = self.case("reject", "single.charmi", "// expect-error: L0001 at line 2 in x.charmi\n")
        self.assertEqual(rt.run_case(c, self.opts).status, rt.TEST_BUG)

    def test_multi_file_run_pass(self):
        c = self.multi_case("run", "mods", {
            "main.charmi": "// expect-output:\n// hi\n\n// fake-stdout: hi\n",
            "u.charmi": "// a module: no directives\n",
        })
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.PASS, r.detail)

    def test_shared_front_end_variants(self):
        """``--variants`` with several flag sets: one ``build --variants``
        compile, each set judged as if built alone; the first failing set
        is the result, named by its flags."""
        self.opts.variants = [[], ["-O2"], ["-Os"]]
        c = self.case("run", "v.charmi", "// expect-output:\n// hi\n\n// fake-stdout: hi\n// fake-stdout-if: -Os extra\n")
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("with build flags `-Os`", r.detail)
        self.assertIn("+extra", r.detail)
        self.opts.share_front_end = False
        r2 = rt.run_case(c, self.opts)
        self.assertEqual(r2.status, rt.FAIL)
        self.assertIn("with build flags `-Os`", r2.detail)

    def test_shared_front_end_compile_error_of_one_set(self):
        self.opts.variants = [[], ["-O2"]]
        c = self.case("run", "e.charmi", "// expect-output:\n// hi\n\n// fake-stdout: hi\n"
                                         "// fake-compile-error-if: -O2\n")
        r = rt.run_case(c, self.opts)
        self.assertEqual(r.status, rt.FAIL)
        self.assertIn("with build flags `-O2`", r.detail)
        self.assertIn("compile failed", r.detail)
        self.assertIn("error[S0001]", r.detail)
        self.assertIn("$ ", r.detail)
        self.assertIn(" -O2", r.detail)

    def test_also_variants_is_a_second_result(self):
        """``--also-variants``: the default build's result, and one more over
        the extra sets from the same compile."""
        self.opts.also_variants = [["-O2"], ["-g"]]
        c = self.case("run", "a.charmi", "// expect-output:\n// hi\n\n// fake-stdout: hi\n// fake-stdout-if: -g dbg\n")
        main, more = rt.run_case_also(c, self.opts)
        self.assertEqual(main.status, rt.PASS, main.detail)
        self.assertIsNotNone(more)
        self.assertEqual(more.status, rt.FAIL)
        self.assertIn("with build flags `-g`", more.detail)
        rej = self.case("reject", "r.charmi", "// expect-error: L0001 at line 3\n// fake-diag: 3 L0001\nx // <- L0001\n")
        main, more = rt.run_case_also(rej, self.opts)
        self.assertEqual(main.status, rt.PASS, main.detail)
        self.assertIsNone(more)

    def test_lint_only_skips_compiler(self):
        self.opts.compiler = ["/nonexistent/compiler"]
        self.opts.lint_only = True
        c = self.case("reject", "l.charmi", "// expect-error: L0001 at line 2\nx // <- L0001\n")
        self.assertEqual(rt.run_case(c, self.opts).status, rt.PASS)


class ExpectCompilerTests(unittest.TestCase):
    """`// expect-compiler: charmi`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def case(self, kind: str, name: str, text: str) -> rt.TestCase:
        path = os.path.join(self.dir, kind, name)
        write(path, text)
        return rt.TestCase(kind, path, self.dir)

    def test_parse(self):
        exp = rt.parse_expectations("// expect-compiler: charmi\n// expect-exit: 0\n")
        self.assertEqual(exp.problems, [])
        self.assertEqual(exp.compiler, "charmi")
        self.assertIsNone(rt.parse_expectations("// expect-exit: 0\n").compiler)

    def test_bad_value_and_duplicate(self):
        exp = rt.parse_expectations("// expect-compiler: gcc\n// expect-exit: 0\n")
        self.assertTrue(any("the only value is `charmi`" in p for p in exp.problems), exp.problems)
        exp = rt.parse_expectations("// expect-compiler: charmi\n// expect-compiler: charmi\n")
        self.assertTrue(any("duplicate `// expect-compiler:`" in p for p in exp.problems), exp.problems)

    def test_run_by_another_compiler(self):
        fake = os.path.join(self.dir, "fake_charmi.py")
        write(fake, FAKE_COMPILER)
        opts = rt.Options()
        opts.compiler = [sys.executable, fake]
        opts.compile_timeout = 60.0
        opts.run_timeout = 30.0
        c = self.case("run", "only.charmi", "// expect-compiler: charmi\n// expect-output:\n// hi\n\n"
                                            "// fake-stdout: hi\n")
        r = rt.run_case(c, opts)
        self.assertEqual(r.status, rt.PASS, r.detail)

    def test_lint_rejects_it_in_std_and_charmi(self):
        write(os.path.join(self.dir, "std", "a.charmi"), "// expect-compiler: charmi\npub fn f() void {}\n")
        write(os.path.join(self.dir, "charmi", "src", "b.charmi"), "pub fn g() void {}\n")
        problems = rt.lint_frozen_trees(self.dir)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("std/a.charmi:1: `// expect-compiler:` is not allowed in std/", problems[0])
        self.assertEqual(rt.lint_frozen_trees(rt.ROOT), [])


class CorpusLintTests(unittest.TestCase):
    """Every real test file has well-formed headers and matching markers."""

    def test_corpus_headers(self):
        cases = rt.discover(rt.TESTS_DIR)
        self.assertGreater(len(cases), 0)
        multi = 0
        for c in cases:
            spec = rt.load_case(c)
            self.assertEqual(spec.problems, [], c.name)
            if c.kind == "run":
                self.assertIsNotNone(spec.exp.output, c.name + ": run tests need expect-output")
            if c.multi:
                multi += 1
        self.assertGreater(multi, 0, "the corpus has package tests")

    def test_no_fixed_tmp_paths(self):
        """Corpus and std tests run concurrently (bootstrap and full tier; the `-O0` and `-O2` std variants): a
        fixed absolute /tmp path they create or delete collides.  Use a relative path (the per-run cwd) or
        a name with `process.id()`; `// tmp-ok: why` marks a path never created."""
        fixed = re.compile(r'"/tmp[/"]')
        bad = []
        roots = [os.path.join(rt.TESTS_DIR, kind) for kind in ("run", "reject", "test")] + [rt.STD_DIR]
        for root in roots:
            for dirpath, _, names in os.walk(root):
                for name in names:
                    if not name.endswith(".charmi"):
                        continue
                    path = os.path.join(dirpath, name)
                    with open(path, encoding="utf-8") as f:
                        for n, line in enumerate(f, 1):
                            if (fixed.search(line) and "tmp-ok:" not in line and "process.id()" not in line
                                    and not line.lstrip().startswith("//")):
                                bad.append(f"{os.path.relpath(path, os.path.dirname(rt.STD_DIR))}:{n}")
        self.assertEqual(bad, [], "fixed /tmp path in a corpus or std test: use a relative path or add `// tmp-ok: why`")

    def test_main_lint_mode(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            status = rt.main(["--lint"])
        self.assertEqual(status, 0, buf.getvalue())
        self.assertIn("0 failed, 0 test bugs", buf.getvalue())


class ExpectMessageTests(unittest.TestCase):
    """`// expect-message: CODE at line N [in FILE]: TEXT`."""

    HUMAN = (
        "warning[T0905]: the `E!u32` result is never used\n"
        "  --> /r/t.charmi:3:5\n"
        "   = help: handle it with `?` or `match`\n"
        "\n"
        "error[T0202]: `match` is not exhaustive: pattern `A` is not covered\n"
        "  --> /r/u.charmi:7:5\n"
        "   = help: add an arm for `A`\n"
    )

    def test_parse(self) -> None:
        exp = rt.parse_expectations(
            "// expect-message: T0202 at line 7: add an arm: or more\n"
            "// expect-message: T0202 at line 7 in u.charmi: pattern `A`\n"
            "// expect-message: T0202 at line 7\n")
        self.assertEqual(exp.messages, [(None, "T0202", 7, "add an arm: or more"), ("u.charmi", "T0202", 7, "pattern `A`")])
        self.assertEqual(len(exp.problems), 1)

    def test_human_blocks(self) -> None:
        diags = rt.parse_human_diagnostics(self.HUMAN)
        self.assertEqual([(d.severity, d.code, d.line) for d in diags], [("warning", "T0905", 3), ("error", "T0202", 7)])
        self.assertIn("help: add an arm", diags[1].text)
        self.assertNotIn("add an arm", diags[0].text)

    def test_message_problems(self) -> None:
        case = rt.TestCase("reject", "/r/t.charmi", "/r")
        spec = rt.CaseSpec(rt.Expectations())
        spec.exp.messages = [(None, "T0905", 3, "handle it with `?`"), ("u.charmi", "T0202", 7, "add an arm for `A`"),
                             ("u.charmi", "T0202", 7, "no such text"), (None, "T0001", 1, "x")]
        problems = rt.message_problems(case, spec, self.HUMAN)
        self.assertEqual(len(problems), 2)
        self.assertIn("`no such text` is not in the diagnostic", problems[0])
        self.assertIn("no such diagnostic", problems[1])


class RequiredCharmiSkipTests(unittest.TestCase):
    """The gate fails a skip in a unit module marked `REQUIRES_CHARMI = True`; local runs keep skipping."""

    def test_only_marked_modules_with_skips_are_reported(self):
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("test_marked.py", "REQUIRES_CHARMI = True\n"), ("test_plain.py", "X = 1\n")):
                with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                    f.write(text)
            results = [rt.ShardResult(m, True, "", 3, {"skipped": k}, 0.0)
                       for m, k in (("test_marked", 1), ("test_plain", 2), ("test_other", 0))]
            self.assertEqual(rt.required_charmi_skips(results, d), ["test_marked"])
            results[0].counts = {}
            self.assertEqual(rt.required_charmi_skips(results, d), [])


if __name__ == "__main__":
    unittest.main()

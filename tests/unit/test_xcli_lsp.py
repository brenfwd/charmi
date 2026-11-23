"""./x sig | hover | def (tools/xcli/lsp.py): one-shot answers from the language server."""

import contextlib
import io
import os
import sys
import tempfile
import unittest

REQUIRES_CHARMC = True  # tests/run_tests.py: a skip here fails the gate
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import lsp as lspq  # noqa: E402
from xcore import nav  # noqa: E402


def is_digit_line():
    """The line of `pub fn is_digit` in std/ascii.charmi (the file's other edits move it)."""
    with open(os.path.join(ROOT, "std", "ascii.charmi"), encoding="utf-8") as f:
        return next(n for n, line in enumerate(f, 1) if line.lstrip().startswith("pub fn is_digit("))


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = lspq.main(argv[0], list(argv[1:]))
    return code, out.getvalue()


class TextTests(unittest.TestCase):
    def test_hover_text_drops_fences_and_rules_and_shortens_paths(self):
        result = {"contents": {"kind": "markdown", "value": "```charmi\npub fn f(a: u8) bool\n```\n\n---\n\n"
                                                             "Doc.\n\n*defined in `/repo/std/a.charmi`*"}}
        self.assertEqual(lspq.hover_text(result, "/repo"),
                         ["pub fn f(a: u8) bool", "Doc.", "*defined in `std/a.charmi`*"])
        self.assertEqual(lspq.hover_text(None), [])

    def test_hover_text_is_capped(self):
        result = {"contents": {"value": "\n".join(f"line {i}" for i in range(40))}}
        lines = lspq.hover_text(result)
        self.assertEqual(len(lines), lspq.MAX_HOVER_LINES + 1)
        self.assertEqual(lines[-1], "(30 more lines)")

    def test_columns_count_utf16_units(self):
        self.assertEqual(lspq.utf16_col("ab", 1), 2)
        self.assertEqual(lspq.utf16_col("\U0001f600x", 1), 3)

    def test_a_target_names_the_words_of_its_line(self):
        line = is_digit_line()
        target = lspq.Target(f"std/ascii.charmi:{line}")
        words = [w for w, _ in target.places]
        self.assertIn("is_digit", words)
        self.assertNotIn("pub", words)
        self.assertNotIn("fn", words)
        one = lspq.Target(f"std/ascii.charmi:{line}:is_digit")
        self.assertEqual(one.places, [("is_digit", 8)])

    def test_package_root_is_the_nearest_manifest(self):
        self.assertEqual(lspq.package_root(os.path.join(ROOT, "charmc", "src", "sema", "core.charmi"), ROOT),
                         os.path.join(ROOT, "charmc"))
        self.assertEqual(lspq.package_root(os.path.join(ROOT, "std", "ascii.charmi"), ROOT), ROOT)


class SignatureTests(unittest.TestCase):
    def test_referenced_names_skip_keywords_comments_own_name_and_locals(self):
        body = ["fn walk(node: Node, depth: u32) bool {", "    let seen = visit(node) // ignored_call()",
                "    if seen { return finish(depth, seen) }", "    walk(node, depth)", "}"]
        self.assertEqual(lspq.referenced_names(body, "walk"), ["Node", "u32", "bool", "visit", "finish"])

    def test_diagnostic_line_is_path_line_code_message(self):
        diagnostic = {"range": {"start": {"line": 1, "character": 4}}, "code": "T0001", "message": "mismatched\nhelp: x"}
        self.assertEqual(lspq.diagnostic_line("/repo", "/repo/a/b.charmi", diagnostic), "a/b.charmi:2 T0001 mismatched")
        self.assertEqual(lspq.diagnostic_line("/repo", "/tmp/c.charmi", diagnostic), "/tmp/c.charmi:2 T0001 mismatched")


class FakeServer:
    """A language server that publishes after `delay` fake seconds, or never (delay None); no real waiting."""

    def __init__(self, delay, diagnostics=()):
        self.delay, self.found, self.requests, self.closed = delay, list(diagnostics), 0, False
        self.clock = None  # set by check_files
        self.now = 0.0

    def advance(self, seconds):
        self.now += seconds

    def diagnostics(self, paths, seconds=lspq.DIAGNOSTICS_SECONDS):
        self.requests += 1
        if self.delay is None or self.delay > seconds:
            self.advance(seconds)
            raise lspq.NoAnswer("no answer in time")
        self.advance(self.delay)
        return {p: self.found for p in paths}

    def unanswered(self, paths):
        return list(paths) if self.delay is None else []

    def close(self):
        self.closed = True


class CheckOutcomeTests(unittest.TestCase):
    def check(self, server, note=""):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = lspq.check_files(["std/ascii.charmi"], clock=lambda: server.now, starter=lambda *a: (server, note))
        return code, out.getvalue().splitlines()

    def test_no_answer_is_exit_3_and_names_the_file_and_the_limit(self):
        server = FakeServer(None)
        code, lines = self.check(server)
        self.assertEqual(code, lspq.NOT_CHECKED)
        self.assertEqual(lines, ["x check: std/ascii.charmi: no answer from the language server in "
                                 f"{lspq.DIAGNOSTICS_SECONDS} s; not checked (run ./x q check)"])
        self.assertEqual(server.requests, 1)
        self.assertTrue(server.closed)

    def test_a_late_answer_is_taken_and_a_slow_check_gets_a_note(self):
        server = FakeServer(lspq.DIAGNOSTICS_SECONDS - 1)
        code, lines = self.check(server)
        self.assertEqual((code, lines[0]), (0, "ok"))
        self.assertRegex(lines[-1], r"^\(89\.0 s: this file imports most of the compiler; ./x q check costs about")

    def test_a_fast_check_has_no_note_and_a_stale_compiler_is_said_first(self):
        code, lines = self.check(FakeServer(1.0), "compiler older than charmc/src (./x dev)")
        self.assertEqual(code, 0)
        self.assertEqual(lines[0], "x check: compiler older than charmc/src (./x dev); diagnostics may be wrong")
        self.assertEqual(lines[-1], lspq.FILE_LOCAL_NOTE)

    def test_diagnostics_are_exit_1(self):
        diagnostic = {"range": {"start": {"line": 0, "character": 0}}, "code": "T0001", "message": "bad"}
        self.assertEqual(self.check(FakeServer(0.5, [diagnostic]))[0], 1)

    def test_no_compiler_is_not_checked(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = lspq.check_files(["std/ascii.charmi"], starter=lambda *a: (None, "no compiler built (./x dev)"))
        self.assertEqual(code, lspq.NOT_CHECKED)


class ServerClockTests(unittest.TestCase):
    def test_diagnostics_wait_is_bounded_by_the_injected_clock(self):
        server = object.__new__(lspq.Server)
        server.opened, server.published, server.versions, server.texts = {"file:///x"}, {}, {}, {}
        now = [0.0]
        server.clock = lambda: now[0]
        reads = []

        def read_message(deadline):
            reads.append(deadline)
            now[0] += 40
            if now[0] > deadline:
                raise lspq.NoAnswer("no answer in time")
            if len(reads) == 2:
                server.published["file:///x"] = []

        server.read_message = read_message
        self.assertEqual(server.diagnostics(["/x"]), {"/x": []})  # answers at 80 s of the 90
        server.published.clear()
        reads.clear()
        now[0] = 0.0
        with self.assertRaises(lspq.NoAnswer):
            server.diagnostics(["/x"], seconds=30)
        self.assertEqual(reads, [30.0])


class ServerTests(unittest.TestCase):
    """With a compiler: the server's answer; with a compiler older than the tree it may be the declaration's text,
    which carries the same signature."""

    def setUp(self):
        if not lspq.pick_compiler(ROOT)[0]:
            self.skipTest("no charmc built")
        here = os.getcwd()
        os.chdir(ROOT)
        self.addCleanup(os.chdir, here)

    def test_sig_prints_the_signature_and_the_range(self):
        code, out = run("sig", "is_digit", "std/ascii.charmi")
        self.assertEqual(code, 0)
        line = is_digit_line()
        self.assertIn(f"std/ascii.charmi:{line}-{line}", out)
        self.assertIn("pub fn is_digit(c: u8) bool", out)

    def check(self, *files):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = lspq.check_files(list(files))
        return code, out.getvalue()

    def test_check_files_reports_an_injected_error_and_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = os.path.join(tmp, "bad.charmi")
            with open(bad, "w", encoding="utf-8") as f:
                f.write('fn main() {\n    let x: i32 = "a"\n}\n')
            code, out = self.check(bad)
        self.assertEqual(code, 1)
        self.assertIn(f"{bad}:2 T0001 mismatched types", out)
        self.assertEqual(out.splitlines()[-1], "file-local; ./x check before committing")

    def test_check_files_accepts_a_clean_file(self):
        code, out = self.check("std/ascii.charmi")
        self.assertEqual((code, out.splitlines()[0]), (0, "ok"))

    def test_sym_sigs_lists_what_the_body_references(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = nav.main("sym", ["is_comptime_only", "charmc/src/sema/types_preds.charmi", "--sigs"])
        self.assertEqual(code, 0)
        self.assertIn("-- signatures of what the body references:", out.getvalue())
        self.assertRegex(out.getvalue(), r"fn k\(ts: &.*Types, t: .*\) \?.*Ty\tcharmc/src/sema/core.charmi:\d+")

    def test_sig_of_an_unknown_name(self):
        code, out = run("sig", "no_such_function_anywhere_zz", "std/ascii.charmi")
        self.assertEqual(code, 1)
        self.assertIn("no definition", out)


if __name__ == "__main__":
    unittest.main()

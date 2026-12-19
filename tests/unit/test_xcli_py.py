"""./x py (tools/xcli/py.py, pyprelude.py): the transaction, the edit helpers, error output, UTF-16 edits, rename refusal;
and, with a compiler, the language-server helpers on a temporary package."""

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import common, edit, py, pylsp, pyprelude  # noqa: E402

BUILD = os.path.join(ROOT, "build")


class PyTestCase(unittest.TestCase):
    def setUp(self):
        os.makedirs(BUILD, exist_ok=True)
        self.dir = tempfile.mkdtemp(prefix="pytest-", dir=BUILD)  # inside the worktree: writes are allowed there
        self.rel = os.path.relpath(self.dir, ROOT)
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(os.chdir, os.getcwd())

    def path(self, name):
        return os.path.join(self.rel, name)

    def put(self, name, text):
        with open(os.path.join(self.dir, name), "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return self.path(name)

    def disk(self, name):
        with open(os.path.join(self.dir, name), encoding="utf-8", newline="") as f:
            return f.read()

    def run_py(self, source, dry=False, check=False):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = py.run_script(source, "<code>", [], dry, check)
        return code, out.getvalue()

    def fails(self, source, *needles):
        """The script fails with one line naming each needle; returns that line."""
        code, text = self.run_py(source)
        self.assertEqual(code, 1, text)
        self.assertEqual(len(text.strip().splitlines()), 1, text)
        for needle in needles:
            self.assertIn(needle, text)
        self.assertNotIn("Traceback", text)
        return text


class TransactionTests(PyTestCase):
    def test_second_edit_failing_writes_nothing(self):
        a, b = self.put("a.txt", "one\n"), self.put("b.txt", "two\n")
        self.fails(f'sub("{a}", "one", "1")\nsub("{b}", "three", "3")', "line 2", "OLD not found", "nothing written")
        self.assertEqual((self.disk("a.txt"), self.disk("b.txt")), ("one\n", "two\n"))

    def test_success_writes_all_and_reports_counts(self):
        a, b = self.put("a.txt", "one\ntwo\n"), self.put("b.txt", "x\n")
        code, text = self.run_py(f'sub("{a}", "two", "2\\n3")\nwrite("{b}", "y\\nz\\n")\nwrite("{self.path("new/c.txt")}", "c\\n")')
        self.assertEqual(code, 0, text)
        self.assertEqual(sorted(text.splitlines()),
                         sorted([f"{a} +2 -1", f"{b} +2 -1", f"{self.path('new/c.txt')} +1 -0"]))
        self.assertEqual((self.disk("a.txt"), self.disk("b.txt"), self.disk("new/c.txt")), ("one\n2\n3\n", "y\nz\n", "c\n"))

    def test_reads_see_staged_text(self):
        a = self.put("a.txt", "one\n")
        code, text = self.run_py(f'sub("{a}", "one", "two")\nassert read("{a}") == "two\\n"\nsub("{a}", "two", "three")\n'
                                 f'print(lines("{a}"), grep("three", "{self.rel}"))')
        self.assertEqual(code, 0, text)
        self.assertIn(f"['three'] [('{a}', 1, 'three')]", text)
        self.assertEqual(self.disk("a.txt"), "three\n")

    def test_dry_run_prints_the_diff_and_writes_nothing(self):
        a = self.put("a.txt", "one\ntwo\n")
        code, text = self.run_py(f'sub("{a}", "two", "2")', dry=True)
        self.assertEqual(code, 0)
        self.assertIn("-two", text)
        self.assertIn("+2", text)
        self.assertIn("nothing written", text)
        self.assertEqual(self.disk("a.txt"), "one\ntwo\n")

    def test_writes_outside_the_worktree_are_refused(self):
        outside = os.path.join(tempfile.gettempdir(), "xpy-outside.txt")
        self.fails(f'write("{outside}", "x")', "outside the worktree")
        self.assertFalse(os.path.exists(outside))
        self.fails('write(".git/hooks/x", "x")', "outside the worktree")
        link = os.path.join(self.dir, "link")
        os.symlink(tempfile.gettempdir(), link)
        self.fails(f'write("{self.path("link/xpy-outside.txt")}", "x")', "outside the worktree")

    def test_a_python_error_is_one_line_with_the_script_line(self):
        text = self.fails("a = 1\nb = a / 0", "<code> line 2", "b = a / 0", "ZeroDivisionError")
        self.assertTrue(text.startswith("x py: "))

    def test_a_syntax_error_and_sys_exit_write_nothing(self):
        a = self.put("a.txt", "one\n")
        self.fails(f'sub("{a}", "one", "2")\nif (:', "line 2")
        self.fails(f'sub("{a}", "one", "2")\nimport sys\nsys.exit(0)', "line 3")
        self.assertEqual(self.disk("a.txt"), "one\n")

    def test_print_is_capped_and_the_rest_goes_to_a_log(self):
        code, text = self.run_py("for i in range(70): print(i)")
        self.assertEqual(code, 0)
        lines = text.splitlines()
        self.assertEqual(lines[59], "59")
        self.assertIn("(10 more lines in build/q/", lines[60])
        log = os.path.join(ROOT, lines[60].split(" in ")[1].rstrip(")"))
        self.addCleanup(os.unlink, log)
        with open(log, encoding="utf-8") as f:
            self.assertEqual(f.read().split(), [str(i) for i in range(60, 70)])


class EditHelperTests(PyTestCase):
    def test_sub_counts(self):
        a = self.put("a.txt", "x\ny\nx\n")
        self.fails(f'sub("{a}", "x", "z")', "OLD occurs 2 times (lines 1, 3)", "n=None")
        self.fails(f'sub("{a}", "x", "z", n=3)', "occurs 2 times, expected 3")
        self.fails(f'sub("{a}", "w", "z", n=None)', "OLD not found")
        code, _ = self.run_py(f'assert sub("{a}", "x", "z", n=2) == 2')
        self.assertEqual((code, self.disk("a.txt")), (0, "z\ny\nz\n"))

    def test_zero_match_names_the_closest_line(self):
        a = self.put("a.txt", "alpha\nlet total = compute(a, b)\nomega\n")
        self.fails(f'sub("{a}", "let total = compute(a, c)", "x")', "closest line 2: let total = compute(a, b)")

    def test_resub(self):
        a = self.put("a.txt", "f(1)\ng(2)\n")
        self.fails(f'resub("{a}", r"\\w\\((\\d)\\)", r"\\1")', "matches 2 times")
        self.fails(f'resub("{a}", r"zzz", "")', "pattern not found")
        self.assertEqual(self.run_py(f'resub("{a}", r"\\w\\((\\d)\\)", r"\\1", n=None)')[0], 0)
        self.assertEqual(self.disk("a.txt"), "1\n2\n")

    def test_insert_and_delete(self):
        a = self.put("a.txt", "one\ntwo\nthree\n")
        self.assertEqual(self.run_py(f'insert_before("{a}", "one", "pre")\ninsert_after("{a}", "two", "post\\n")\n'
                                     f'delete("{a}", "three\\n")')[0], 0)
        self.assertEqual(self.disk("a.txt"), "pre\none\ntwo\npost\n")
        self.fails(f'insert_after("{a}", "zzz", "x")', "OLD not found")
        self.put("dup.txt", "q\nq\n")
        self.fails(f'insert_before("{self.path("dup.txt")}", "q", "x")', "OLD occurs 2 times")

    def test_an_anchor_ending_in_a_newline_inserts_right_after_its_line(self):
        a = self.put("a.txt", "a\r\nfoo\r\nb\r\n")
        self.assertEqual(self.run_py(f'insert_after("{a}", "foo\\n", "X")')[0], 0)
        self.assertEqual(self.disk("a.txt"), "a\r\nfoo\r\nX\r\nb\r\n")

    def test_uses_honours_whole_words_in_staged_text_and_show_is_capped(self):
        a = self.put("a.charmi", "foobar\nfoo x\n")
        code, text = self.run_py(f'write("{a}", "foobar\\nfoo y\\n")\nshow(uses("foo", "{self.rel}"))\nshow(list(range(100)))')
        self.assertEqual(code, 0, text)
        self.assertIn("('%s', 2, 'foo y')" % a, text)
        self.assertNotIn("foobar", text)
        self.assertIn("more lines in build/q/", text)
        self.addCleanup(lambda: [os.unlink(os.path.join(ROOT, l.split(" in ")[1].rstrip(")"))) for l in text.splitlines() if "more lines in" in l])

    def test_a_failing_commit_is_one_line_and_leaves_no_temp_files(self):
        self.fails(f'write("{self.path("a.txt")}", "\\udc80")', "nothing written")
        self.assertEqual(os.listdir(self.dir), [])

    def test_replace_lines(self):
        a = self.put("a.txt", "a\r\nb\r\nc\r\n")
        self.assertEqual(self.run_py(f'replace_lines("{a}", 2, 3, "B\\nC", expect="b\\nc")')[0], 0)
        self.assertEqual(self.disk("a.txt"), "a\r\nB\r\nC\r\n")
        self.fails(f'replace_lines("{a}", 1, 1, "x", expect="nope")', "hold 'a'")
        self.fails(f'replace_lines("{a}", 2, 9, "x")', "outside the file's 3 lines")
        # without a newline, expect is text the first replaced line contains (a stale-line guard)
        self.fails(f'replace_lines("{a}", 1, 1, "y", expect="B")', "not the expected text")
        self.assertEqual(self.run_py(f'replace_lines("{a}", 1, 2, "z", expect="a")')[0], 0)
        self.assertEqual(self.disk("a.txt"), "z\r\nC\r\n")

    def test_sub_all(self):
        a, b, c = self.put("a.txt", "k k\n"), self.put("b.txt", "k\n"), self.put("c.txt", "z\n")
        code, text = self.run_py(f'show(sub_all(["{a}", "{b}", "{c}"], "k", "m"))')
        self.assertEqual(code, 0, text)
        self.assertIn(f"'{a}': 2", text)
        self.assertNotIn(c, text.split("\n")[0])
        self.assertEqual((self.disk("a.txt"), self.disk("b.txt"), self.disk("c.txt")), ("m m\n", "m\n", "z\n"))
        self.fails(f'sub_all(["{c}"], "k", "m")', "not found in any")

    def test_declarations(self):
        a = self.put("a.charmi", "fn one() {\n    1\n}\n\nfn two() {\n    2\n}\n")
        code, text = self.run_py(f'show(decl("{a}", "two"))\nreplace_decl("{a}", "one", "fn one() {{\\n    11\\n}}")\n'
                                 f'insert_after_decl("{a}", "one", "fn mid() {{\\n}}")')
        self.assertEqual(code, 0, text)
        self.assertIn("(5, 7, 'fn two() {\\n    2\\n}')", text)
        self.assertEqual(self.disk("a.charmi"), "fn one() {\n    11\n}\n\nfn mid() {\n}\n\nfn two() {\n    2\n}\n")
        self.fails(f'decl("{a}", "tow")', "no declaration `tow`", "closest: two")
    DECL_SHAPES = {  # label: (the declaration `one`, what follows it)
        "multi-line signature and body": ("fn one(\n    a: i32,\n) void {\n    1\n}\n", ""),
        "one-line body": ("pub fn one() void {}\n", ""),
        "no blank line before the next": ("fn one() void {\n    1\n}\n", "fn two() void {\n    2\n}\n"),
    }

    def test_declaration_range_covers_the_whole_declaration(self):
        for label, (one, rest) in self.DECL_SHAPES.items():
            with self.subTest(label):
                a = self.put("s.charmi", one + rest)
                code, out = self.run_py(f'show(decl("{a}", "one")[:2])')
                self.assertEqual(code, 0, out)
                self.assertIn(f"(1, {one.count(chr(10))})", out)
                code, out = self.run_py(f'insert_after_decl("{a}", "one", "fn mid() {{}}")')
                self.assertEqual(code, 0, out)
                self.assertEqual(self.disk("s.charmi"), one + "\nfn mid() {}\n" + ("\n" if rest else "") + rest)
                a = self.put("s.charmi", one + rest)
                code, out = self.run_py(f'replace_decl("{a}", "one", "fn new() void {{}}")')
                self.assertEqual(code, 0, out)
                self.assertEqual(self.disk("s.charmi"), "fn new() void {}\n" + rest)


class CommitTests(PyTestCase):
    def test_commit_writes_every_file_or_none(self):
        a = os.path.join(self.dir, "a.txt")
        blocker = os.path.join(self.dir, "file")
        with open(blocker, "w") as f:
            f.write("x")
        with self.assertRaises(OSError):
            edit.commit({a: "new", os.path.join(blocker, "sub", "b.txt"): "x"})
        self.assertFalse(os.path.exists(a))
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith(".xsub-")], [])


COMPILER = common.pick_compiler(ROOT)[0]


@unittest.skipUnless(COMPILER, "no compiler for the language server")
class LanguageServerTests(PyTestCase):
    MAIN = 'import util\n\npub fn main(env: Env) !void {\n    defer env.finish()\n    let s = "é\U0001f600"; let ok = util.is_integer(4)\n}\n'
    UTIL = "pub fn is_integer(n: i32) bool {\n    n > 0\n}\n\npub fn twice(n: i32) bool {\n    is_integer(n)\n}\n"
    LEAK = ("const Buf = linear struct {\n    n: u32,\n    pub fn deinit(self: Self) void { let Buf { n: _ } = self }\n}\n\n"
            "pub fn early(stop: bool) u32 {\n    let b = Buf { n: 1 }\n    if stop { return 0 }\n    b.deinit()\n    1\n}\n")

    def package(self):
        self.put("charmi.toml", '[package]\nname = "pkg"\nversion = "0.1.0"\nmain = "main"\n')
        os.makedirs(os.path.join(self.dir, "src"))
        return self.put("src/main.charmi", self.MAIN), self.put("src/util.charmi", self.UTIL)

    def test_fmt_refuses_a_non_charmi_file(self):
        self.fails(f'fmt("{self.put("a.txt", "x\n")}")', "a.txt: formatting: not a Charmi file")

    def test_fmt_formatter_hang_and_missing_compiler_are_edit_errors(self):
        with unittest.mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("charmi", 1)):
            with self.assertRaisesRegex(pyprelude.EditError, "the formatter hung"):
                pyprelude.formatted(COMPILER, "x", "a.charmi")
        with self.assertRaisesRegex(pyprelude.EditError, "cannot run /no/such/charmi"):
            pyprelude.formatted("/no/such/charmi", "x", "a.charmi")

    def test_fmt_formats_the_staged_text_with_the_compiler(self):
        a = self.put("a.charmi", "fn   main( ) void {\nlet x=1}\n")
        code, text = self.run_py(f'fmt("{a}")')
        self.assertEqual(code, 0, text)
        self.assertEqual(self.disk("a.charmi"), "fn main() void {\n    let x = 1\n}\n")

    def test_fmt_error_raises_and_writes_nothing(self):
        a = self.put("a.charmi", "fn main( {\n")
        b = self.put("b.txt", "one\n")
        self.fails(f'sub("{b}", "one", "1")\nfmt("{a}")', "a.charmi: formatting: error[", "nothing written")
        self.assertEqual((self.disk("a.charmi"), self.disk("b.txt")), ("fn main( {\n", "one\n"))

    @gap("compiler/src/code/TODO.md", "`charmi code diag` of an injected error")
    def test_check_reports_an_injected_type_error(self):
        main, util = self.package()
        code, text = self.run_py(f'sub("{util}", "n > 0", "n")', check=True)
        self.assertEqual(code, 1, text)
        self.assertIn("  2 [is_integer 1-3] error T0001", text)  # `charmi code diag` format
        self.assertEqual(self.run_py(f'sub("{util}", "    n\\n", "    n > 0\\n")', check=True)[0], 0)


if __name__ == "__main__":
    unittest.main()

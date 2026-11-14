"""./x sub (tools/xcli/edit.py): checked literal replacement."""

import io
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import edit  # noqa: E402


class SubTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name: str, data: bytes) -> str:
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def read(self, path: str) -> bytes:
        with open(path, "rb") as f:
            return f.read()

    def sub(self, argv: list[str], stdin: str = "") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(stdin)), mock.patch.object(sys, "stdout", out), \
                mock.patch.object(sys, "stderr", err):
            code = edit.main("sub", argv)
        return code, out.getvalue(), err.getvalue()

    def test_unique_match(self):
        p = self.write("a.txt", b"one\ntwo\nthree\n")
        code, out, _ = self.sub([p, "two", "2\n2b"])
        self.assertEqual(code, 0)
        self.assertEqual(self.read(p), b"one\n2\n2b\nthree\n")
        self.assertEqual(out, f"{p}:2 replaced (1 lines -> 2 lines)\n")

    def test_zero_matches_leaves_file_and_names_closest_line(self):
        p = self.write("a.txt", b"let value = 1\nother\n")
        code, _, err = self.sub([p, "let valeu = 1", "x"])
        self.assertEqual(code, 1)
        self.assertEqual(self.read(p), b"let value = 1\nother\n")
        self.assertIn("not found", err)
        self.assertIn("closest line 1: let value = 1", err)

    def test_two_matches_without_all_is_an_error(self):
        p = self.write("a.txt", b"x\ny\nx\n")
        code, _, err = self.sub([p, "x", "z"])
        self.assertEqual(code, 1)
        self.assertIn("2 times (lines 1, 3)", err)
        self.assertEqual(self.read(p), b"x\ny\nx\n")

    def test_all_prints_the_count(self):
        p = self.write("a.txt", b"x\ny\nx\n")
        code, out, _ = self.sub(["-a", p, "x", "z"])
        self.assertEqual(code, 0)
        self.assertIn("replaced 2 occurrences", out)
        self.assertEqual(self.read(p), b"z\ny\nz\n")

    def test_all_with_zero_matches_is_an_error(self):
        p = self.write("a.txt", b"y\n")
        self.assertEqual(self.sub(["-a", p, "x", "z"])[0], 1)

    def test_multi_pair_is_atomic(self):
        p = self.write("a.txt", b"a\nb\n")
        code, _, err = self.sub([p, "a", "A", "missing", "M"])
        self.assertEqual(code, 1)
        self.assertIn("pair 2", err)
        self.assertEqual(self.read(p), b"a\nb\n")
        self.assertEqual(self.sub([p, "a", "A", "b", "B"])[0], 0)
        self.assertEqual(self.read(p), b"A\nB\n")

    def test_heredoc_blocks(self):
        p = self.write("a.txt", b"f(1)\nf(2)\n")
        blocks = "<<<<<<<\nf(1)\nf(2)\n=======\ng(1, 2)\n>>>>>>>\n"
        code, out, _ = self.sub([p], blocks)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read(p), b"g(1, 2)\n")

    def test_unterminated_block_is_an_error(self):
        p = self.write("a.txt", b"x\n")
        code, _, err = self.sub([p], "<<<<<<<\nx\n=======\ny\n")
        self.assertEqual(code, 1)
        self.assertIn("missing", err)

    def test_several_files_all_or_nothing(self):
        a, b = self.write("a.txt", b"a\n"), self.write("b.txt", b"b\n")
        code, out, _ = self.sub(["-f", a, "a", "A", "-f", b, "b", "B"])
        self.assertEqual(code, 0)
        self.assertEqual((self.read(a), self.read(b)), (b"A\n", b"B\n"))
        self.assertEqual(len(out.splitlines()), 2)
        code, _, _ = self.sub(["-f", a, "A", "1", "-f", b, "nope", "2"])
        self.assertEqual(code, 1)
        self.assertEqual((self.read(a), self.read(b)), (b"A\n", b"B\n"))

    def test_crlf_and_no_trailing_newline_are_kept(self):
        p = self.write("c.txt", b"a\r\nb\r\nc")
        self.assertEqual(self.sub([p, "a\nb", "x\ny\nz"])[0], 0)
        self.assertEqual(self.read(p), b"x\r\ny\r\nz\r\nc")
        q = self.write("d.txt", b"a\nb")
        self.assertEqual(self.sub([q, "b", "c"])[0], 0)
        self.assertEqual(self.read(q), b"a\nc")

    def test_missing_file_and_odd_arguments(self):
        self.assertEqual(self.sub([os.path.join(self.tmp.name, "none"), "a", "b"])[0], 1)
        p = self.write("a.txt", b"a\n")
        self.assertEqual(self.sub([p, "a"])[0], 1)

    def test_same_file_twice_keeps_both_edits(self):
        p = self.write("a.txt", b"a\nb\n")
        self.assertEqual(self.sub(["-f", p, "a", "A", "-f", p, "b", "B"])[0], 0)
        self.assertEqual(self.read(p), b"A\nB\n")

    def test_dangling_old_before_f_is_an_error(self):
        a, b = self.write("a.txt", b"a\n"), self.write("b.txt", b"b\n")
        self.assertEqual(self.sub(["-f", a, "a", "-f", b, "b", "B"])[0], 1)
        self.assertEqual((self.read(a), self.read(b)), (b"a\n", b"b\n"))

    def test_double_dash_makes_flags_text(self):
        p = self.write("a.sh", b"run -a -f\n")
        self.assertEqual(self.sub([p, "--", "-a", "--all", "-f", "-g"])[0], 0)
        self.assertEqual(self.read(p), b"run --all -g\n")

    def test_symlink_is_edited_through(self):
        p = self.write("real.txt", b"a\n")
        link = os.path.join(self.tmp.name, "link.txt")
        os.symlink(p, link)
        self.assertEqual(self.sub([link, "a", "b"])[0], 0)
        self.assertTrue(os.path.islink(link))
        self.assertEqual(self.read(p), b"b\n")

    def test_form_feed_in_a_block_is_kept(self):
        p = self.write("a.txt", b"x\x0cy\n")
        self.assertEqual(self.sub([p], "<<<<<<<\nx\x0cy\n=======\nz\n>>>>>>>\n")[0], 0)
        self.assertEqual(self.read(p), b"z\n")

    def test_binary_file_is_an_error_not_a_traceback(self):
        p = self.write("a.bin", b"\xff\xfe")
        self.assertEqual(self.sub([p, "a", "b"])[0], 1)

    def test_file_mode_is_kept(self):
        p = self.write("run.sh", b"a\n")
        os.chmod(p, 0o755)
        self.sub([p, "a", "b"])
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o755)


if __name__ == "__main__":
    unittest.main()

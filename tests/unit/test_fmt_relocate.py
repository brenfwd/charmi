"""Phase 5.2 item 12(b): tests/fmt_relocate.py, which formats the
repository and moves each test expectation with its diagnostic
(decisions D-316).  Small in-memory inputs; the script's real run is the
repository formatting itself, checked by ./ci.sh's `fmt --check` line and
the corpus."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import fmt_relocate as R  # noqa: E402


class NewLineTests(unittest.TestCase):
    def test_lines_follow_broken_statements(self) -> None:
        src = ("fn f() void {\n"
               "    g(aaaaaaaaaaaaaaaaaaaaaaaa, bbbbbbbbbbbbbbbbbbbbbbbbbbbbbb, cccccccccccccccccccccccccccc, ddddddddddd)\n"
               "    h()\n"
               "}\n")
        f = R.Formatted("<t>", src)
        self.assertEqual(f.status, "ok")
        self.assertEqual(f.new_line(2, 5), 2)  # `g`
        self.assertEqual(f.new_line(2, 33), 4)  # `bbb..`, now one argument per line
        self.assertEqual(f.new_line(3, 5), 8)  # `h`, after the closing `)`
        self.assertEqual(f.text.split("\n")[7], "    h()")

    def test_inside_a_token_and_skipped_files(self) -> None:
        f = R.Formatted("<t>", "fn f() void {\n  g(\"abc\")\n}\n")
        self.assertEqual(f.new_line(2, 6), 2)  # inside the string literal
        skipped = R.Formatted("<t>", "fn  f() void {}\n\n// fmt: ignore-file\n")
        self.assertEqual(skipped.status, "skipped")
        self.assertEqual(skipped.new_line(1, 1), 1)


class MarkerTests(unittest.TestCase):
    def test_marker_left_where_it_landed(self) -> None:
        text = "fn f() void {\n    x  // <- L001 the value\n}\n"
        self.assertEqual(R.move_markers(text, {2: {"L001"}}), text)

    def test_marker_moves_to_its_diagnostic_line(self) -> None:
        text = "fn f() void {\n    g(\n        a,\n        b,\n    )  // <- T001 here\n}\n"
        out = R.move_markers(text, {4: {"T001"}})
        self.assertEqual(out, "fn f() void {\n    g(\n        a,\n        b,  // <- T001 here\n    )\n}\n")

    def test_markers_split_and_join(self) -> None:
        text = "x  // <- L001, B001\ny\n"
        out = R.move_markers(text, {1: {"L001"}, 2: {"B001"}})
        self.assertEqual(out, "x  // <- L001\ny  // <- B001\n")

    def test_marker_lines_in_an_output_block_are_not_markers(self) -> None:
        text = "// expect-output:\n// a // <- L001\n\nx\n"
        self.assertEqual(R.move_markers(text, {4: {"L001"}}), "// expect-output:\n// a // <- L001\n\nx  // <- L001\n")


class HeaderTests(unittest.TestCase):
    def test_headers_get_their_new_lines(self) -> None:
        c = R.Case("t", "reject", "/x/t.charmi", "/x", R.ROOT, ["/x/t.charmi"], [], False)
        text = ("// expect-error: L001 at line 4\n// expect-warning: W001 at line 6\n"
                "// expect-error: C011 at line 245 in <std>/testing.charmi\n// expect-error: N001 at line 9\n")
        moves = {("error", "", "L001", 4): {5}, ("warning", "", "W001", 6): {9},
                 ("error", "<std>/testing.charmi", "C011", 245): {251}}
        out = R.rewrite_headers(c, text, moves)
        self.assertEqual(out, "// expect-error: L001 at line 5\n// expect-warning: W001 at line 9\n"
                              "// expect-error: C011 at line 251 in <std>/testing.charmi\n"
                              "// expect-error: N001 at line 9\n")


if __name__ == "__main__":
    unittest.main()

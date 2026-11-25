"""Structure of charmc's token and AST dumps (`debug tokens | ast`, docs/internals/index.md "charmc's dumps
and goldens") on a few small inputs: line shapes and tree nesting, not digests."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from tests import compiler  # noqa: E402

REQUIRES_CHARMC = True  # tests/run_tests.py: a skip here fails the gate

TOKEN_LINE = re.compile(r'^\d+:\d+ [a-z-]+ ".*"')  # line:col kind "text" [flags..]
SOURCE = 'pub fn main() void {\n    let x = 1\n}\n'


class DumpTests(unittest.TestCase):
    def test_an_unknown_view_is_a_usage_error(self) -> None:
        p = subprocess.run([*compiler.command(), "debug", "bytes"], capture_output=True, text=True, timeout=120,
                           stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("unknown debug view `bytes`", p.stderr)

    def dump(self, view: str, source: str = SOURCE) -> list[str]:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(source)
            p = subprocess.run([*compiler.command(), "debug", view, "a.charmi"], cwd=d, capture_output=True,
                               text=True, timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.splitlines()

    def test_tokens_are_one_line_each_with_position_kind_and_quoted_text(self) -> None:
        lines = self.dump("tokens")
        self.assertTrue(all(TOKEN_LINE.match(ln) for ln in lines), lines)
        self.assertEqual(lines[:3], ['1:1 kw "pub"', '1:5 kw "fn"', '1:8 ident "main"'])

    def test_a_token_that_ends_its_line_carries_the_nl_flag(self) -> None:
        lines = self.dump("tokens")
        self.assertEqual([ln for ln in lines if ln.endswith(" nl")][:1], ['2:5 kw "let" nl'])
        self.assertFalse(lines[0].endswith(" nl"))

    def test_the_ast_is_one_parenthesised_tree_with_positions(self) -> None:
        (tree,) = self.dump("ast")
        self.assertTrue(tree.startswith("(module@1:1 (fn@1:1 main pub "), tree)
        self.assertEqual(tree.count("("), tree.count(")"))
        self.assertIn("(let@2:5 x@2:9 _ 1@2:13)", tree)  # `_` is an absent optional child

    def test_a_long_tree_is_broken_over_lines_past_100_columns(self) -> None:
        body = "".join(f"    let v{i} = {i}\n" for i in range(12))
        lines = self.dump("ast", f"pub fn main() void {{\n{body}}}\n")
        self.assertGreater(len(lines), 1)
        self.assertEqual("".join(ln.strip() + " " for ln in lines).count("("),
                         "".join(lines).count(")"))


if __name__ == "__main__":
    unittest.main()

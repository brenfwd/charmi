"""tools/clones.py: which lines are data (rows) and add nothing to a clone's size."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import charmi_tokens as ct  # noqa: E402
import clones  # noqa: E402


def row(line: str) -> bool:
    tokens = ct.tokenize(line)
    return clones.is_row([t.text for t in tokens], [t.kind for t in tokens])


class Rows(unittest.TestCase):
    def test_a_field_declaration_is_a_row_with_or_without_attributes(self) -> None:
        self.assertTrue(row("pub name: []u8,"))
        self.assertTrue(row('@cli.arg("The file", short = \'o\') pub output: ?[]u8,'))
        self.assertTrue(row("@cli.arg(flatten) pub compile: CompileFlags,"))

    def test_an_attribute_on_its_own_line_is_a_row(self) -> None:
        self.assertTrue(row('@cli.arg("Compile FILE to an executable")'))

    def test_statements_and_declarations_still_count(self) -> None:
        self.assertFalse(row("pub const Build = struct {"))
        self.assertFalse(row("let x = f(a)"))
        self.assertFalse(row("@cli.arg(flatten) pub compile: CompileFlags = make()"))


if __name__ == "__main__":
    unittest.main()

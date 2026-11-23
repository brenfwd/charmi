"""The language server and phase 11i's string patterns (decisions D-1680), end to end over JSON-RPC: a program that
matches byte slices reports no error; hover on a string pattern shows the literal's type; a match without `_` and a
pattern on a `u32` report T0202 / T0201 as diagnostics."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
fn keyword(s: []u8) u32 {
    match s {
        "fn" | "let" => 1,
        "match" => 2,
        _ => 0,
    }
}

pub fn main() i32 {
    if keyword("fn") is 1 and "x" is "x" | "y" { 0 } else { 1 }
}
"""

BROKEN = """\
fn keyword(s: []u8) u32 {
    match s {
        "fn" => 1,
    }
}

fn number(n: u32) u32 {
    match n {
        "1" => 1,
        _ => 0,
    }
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class StringPatternFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("string_patterns.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)
        cls.broken_uri = uri_for("string_patterns_broken.charmi")
        cls.broken = cls.c.open(cls.broken_uri, BROKEN)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_a_string_pattern_shows_its_type(self):
        line, ch = find(PROGRAM, '"match" =>', 0, 1)
        text = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))
        self.assertIn("[5]u8", text)

    def test_errors_are_diagnostics(self):
        codes = sorted(d.get("code") for d in self.broken)
        self.assertEqual(codes, ["T0201", "T0202"], self.broken)
        t0202 = next(d for d in self.broken if d.get("code") == "T0202")
        self.assertIn("add `_ => ..`", t0202["message"])


if __name__ == "__main__":
    unittest.main()

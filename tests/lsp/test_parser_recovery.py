"""Unclosed-brace recovery (decisions D-3150): one missing `}` costs one
diagnostic, and the items after it keep their symbols, hover and
diagnostics in the language server."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import Doc, LspClient

# The `if` in `first` is never closed: the `}` on line 5 closes it, and the
# item in column 1 on line 7 ends `first`'s body.
UNCLOSED = """\
fn first(a: i32) i32 {
    if a > 0 {
        return 1
    return 0
}

pub fn second() i32 { 2 }

pub fn third() i32 { second() +% 1; }

pub const Pair = struct {
    a: i32,
}
"""


class UnclosedBraceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_one_diagnostic_for_the_unclosed_brace(self):
        doc = Doc(self.c, "unclosed.charmi", UNCLOSED)
        parse = [d for d in doc.diagnostics if d.get("code") == "S0002"]
        self.assertEqual([(d["code"], d["range"]["start"]["line"] + 1) for d in parse], [("S0002", 2)])
        self.assertNotIn("S0101", [d.get("code") for d in doc.diagnostics])
        message = parse[0]["message"].splitlines()
        self.assertEqual(message[0], "unclosed `{` opened at 2:14")
        self.assertIn("help: add the missing `}`; the `}` on line 5 closes this block instead of the one around it",
                      message)

    def test_later_items_keep_their_symbols(self):
        doc = Doc(self.c, "unclosed_symbols.charmi", UNCLOSED)
        names = [s["name"] for s in doc.symbols()]
        self.assertEqual(len(names), 4, names)
        self.assertEqual(sorted(names), ["Pair", "first", "second", "third"])

    def test_later_items_keep_hover_and_diagnostics(self):
        doc = Doc(self.c, "unclosed_hover.charmi", UNCLOSED)
        hover = doc.hover(doc.at("second()", 0, 1))
        self.assertIsNotNone(hover)
        self.assertIn("fn second() i32", hover[0])
        # A later syntax error is still found (before D-3150 `third` sat inside
        # `first`'s body, and its line was skipped after the S0101 for `pub`).
        self.assertEqual(doc.codes(), [("S0002", 2), ("S0001", 9)])

    def test_recovered_file_is_not_formatted(self):
        doc = Doc(self.c, "unclosed_fmt.charmi", UNCLOSED)
        options = {"tabSize": 4, "insertSpaces": True}
        r = self.c.request("textDocument/formatting", {"textDocument": {"uri": doc.uri}, "options": options})
        self.assertIsNone(r)


if __name__ == "__main__":
    unittest.main()

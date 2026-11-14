"""The language server and `@doc` (D-2610): `///` lines are sugar for `@doc("..")`, so hover shows the
doc of either form (joined in source order), of a variant, of a field and of a declaration a macro
emitted with `@doc`; the program checks clean; completion after `@` offers `doc`."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for
from tests.lsp.test_features import hover_text

PROGRAM = """\
import std.meta

@doc("Adds one.")
pub fn inc(n: u32) u32 { n +% 1 }

/// First line.
@doc("Second line.")
pub fn both() void {}

pub const Dir = enum {
    @doc("Upward.") Up,
    Down,
}

pub const P = struct {
    @doc("The column.") pub x: u32,
}

pub fn made(comptime name: []u8, comptime text: []u8) Tokens {
    let n = meta.ident(name)
    let d = meta.lit(text)
    quote { @doc($d) pub const $n = struct { pub v: i32 } }
}

made("Greeting", "A greeting.")

pub fn main() void {
    _ = inc(1)
    both()
    let d = Dir.Up
    _ = d
    let p = P { x: 1 }
    _ = p.x
    let g = Greeting { v: 1 }
    _ = g
}
"""


class DocAttributeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("doc_attribute.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        assert cls.c.shutdown_and_exit() == 0

    def hover(self, needle: str, nth: int = 0) -> str:
        line, ch = find(PROGRAM, needle, nth)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_attribute_doc(self):
        h = self.hover("inc(1)")
        self.assertIn("Adds one.", h)
        self.assertNotIn("@doc", h)

    def test_hover_joins_comment_and_attribute(self):
        self.assertIn("First line.\nSecond line.", self.hover("both()"))

    def test_hover_variant_and_field(self):
        self.assertIn("Upward.", self.hover("Up\n"))
        self.assertIn("The column.", self.hover("x\n"))

    def test_hover_macro_emitted_doc(self):
        self.assertIn("A greeting.", self.hover("Greeting {"))

    def test_completion_offers_doc(self):
        line, ch = find(PROGRAM, '@doc("Adds', 0, 1)
        res = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        items = res["items"] if isinstance(res, dict) else res
        self.assertIn("doc", [i["label"] for i in items])


if __name__ == "__main__":
    unittest.main()

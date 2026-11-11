"""The language server and `List` indexing (phase 11n, decisions D-1730..D-1732): `xs[i]` is checked as
`xs.as_slice()[i]`, so hover on `xs` must still show the list (not the method the compiler calls), the
element's hover shows its type, an index proven by `i < xs.len()` has no diagnostic, and the loop variables of
`for (i, x) in xs.enumerate()` hover as `usize` and the element."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.collections.List

fn at(xs: &List(u32), i: usize) u32 {
    if i < xs.len() { xs[i] } else { 0 }
}

fn bump(ys: &mut List(u32), i: usize) void {
    if i < ys.len() { ys[i] = 7 }
}

fn total(zs: &List(u32)) u32 {
    var t: u32 = 0
    for (k, z) in zs.enumerate() { t = t +% z +% k.truncate(u32) }
    t
}

pub fn main() void {}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    c = result["contents"]
    return c["value"] if isinstance(c, dict) else str(c)


class ListIndexTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("list_index.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def hover(self, needle, nth=0) -> str:
        line, ch = find(PROGRAM, needle, nth)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_proven_index_is_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_list_base_is_the_list(self):
        h = self.hover("xs[i]")
        self.assertIn("List(u32)", h)
        self.assertNotIn("as_slice", h)
        h = self.hover("ys[i] = 7")
        self.assertIn("List(u32)", h)
        self.assertNotIn("as_mut_slice", h)

    def test_hover_enumerate_variables(self):
        self.assertIn("usize", self.hover("k, z)"))
        self.assertIn("u32", self.hover("z) in"))


if __name__ == "__main__":
    unittest.main()

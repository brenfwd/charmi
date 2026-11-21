"""The language server and the method a `for` loop calls (decisions for-into-iter, backlog 42): hover on `for` / `in`
shows the loop as sema iterates it (`for x: u8 in bag.iter()`), and definition on them goes to that method: `iter`,
`iter_mut` for `&mut v`, `next` for an iterator (a `List`'s `as_slice` is shown; std's generic members have no
definition location yet, as for a written `xs.as_slice()`).

    uv run python -m unittest tests.lsp.test_for_iter
"""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.collections.List

const BagIter = struct {
    i: u8,
    pub fn next(self: &mut Self) ?u8 {
        if self.i == 0 { return None }
        self.i = self.i - 1
        Some(self.i)
    }
}

const Bag = struct {
    n: u8,
    pub fn iter(self: &Self) BagIter { BagIter { i: self.n } }
    pub fn iter_mut(self: &mut Self) BagIter { BagIter { i: self.n } }
}

fn sum(xs: &List(u16)) u32 {
    var t: u32 = 0
    for w in xs { t = t +% (w as u32) }
    t
}

pub fn main() i32 {
    var bag = Bag { n: 3 }
    var total: u32 = 0
    for x in bag { total = total +% (x as u32) }
    for y in &mut bag { total = total +% (y as u32) }
    var it = BagIter { i: 2 }
    for z in &mut it { total = total +% (z as u32) }
    for i in 0..4 { total = total +% (i as u32) }
    total.truncate(i32)
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    c = result["contents"]
    return c["value"] if isinstance(c, dict) else str(c)


class ForIterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("for_iter.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def hover(self, needle, delta=0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def definition(self, needle, delta=0):
        line, ch = find(PROGRAM, needle, 0, delta)
        return self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch))

    def assert_goes_to(self, needle, delta, target):
        r = self.definition(needle, delta)
        self.assertEqual(len(r), 1, r)
        line, ch = find(PROGRAM, target)
        self.assertEqual(r[0]["range"]["start"], {"line": line, "character": ch})

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_shows_implicit_iter(self):
        for delta in (0, 6):  # `for`, `in`
            h = self.hover("for x in bag", delta)
            self.assertIn("for x: u8 in bag.iter()", h)
            self.assertIn("calls `iter()`", h)

    def test_hover_shows_iter_mut(self):
        self.assertIn("for y: u8 in bag.iter_mut()", self.hover("for y in"))

    def test_hover_iterator_and_range(self):
        h = self.hover("for z in", 6)
        self.assertIn("for z: u8 in &mut it", h)
        self.assertIn("calls `next()`", h)
        self.assertIn("for i: ", self.hover("for i in"))

    def test_hover_list(self):
        self.assertIn("for w: u16 in xs.as_slice()", self.hover("for w in"))

    def test_definition_goes_to_method(self):
        self.assert_goes_to("for x in bag", 0, "iter(self: &Self)")
        self.assert_goes_to("for x in bag", 6, "iter(self: &Self)")
        self.assert_goes_to("for y in", 0, "iter_mut(")
        self.assert_goes_to("for z in", 6, "next(self")


if __name__ == "__main__":
    unittest.main()

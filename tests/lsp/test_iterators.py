"""The language server and phase 5d's `for` protocols (decisions D-244):
hover on the loop variable of an `"iter"` / `"drain"` `for` shows the
element type `next()` yields, definition on it goes to its binding, and a
mistyped `next` is the T0001 `charmc check` reports."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
const Count = struct {
    n: u32,
    pub fn next(self: &mut Self) ?u32 {
        if self.n == 0 { return None }
        self.n = self.n - 1
        Some(self.n)
    }
}

const Step = enum { Item(u8, Bag), Done(u16) }

const Bag = struct {
    k: u8,
    pub fn next(self: Bag) Step {
        if self.k == 0 { return Step.Done(7) }
        Step.Item(self.k, Bag { k: self.k - 1 })
    }
}

pub fn main() i32 {
    var total: u32 = 0
    for cnt in (Count { n: 3 }) { total = total +% cnt }
    let done = for byte in (Bag { k: 2 }) { total = total +% (byte as u32) }
    total.truncate(i32) +% (done as i32)
}
"""

BAD = """\
const Odd = struct {
    n: u32,
    pub fn next(self: &mut Self) u32 { 0 }
}

pub fn main() void {
    for x in (Odd { n: 1 }) { }
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    c = result["contents"]
    return c["value"] if isinstance(c, dict) else str(c)


class IteratorForTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("iters.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def hover(self, needle, nth=0) -> str:
        line, ch = find(PROGRAM, needle, nth)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_loop_variables(self):
        self.assertIn("u32", self.hover("cnt in"))
        self.assertIn("u8", self.hover("byte in"))
        self.assertIn("u16", self.hover("done ="))

    def test_definition_of_use(self):
        line, ch = find(PROGRAM, "cnt }")
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch))
        self.assertEqual(len(r), 1, r)
        dl, dc = find(PROGRAM, "cnt in")
        self.assertEqual(r[0]["range"]["start"], {"line": dl, "character": dc})

    def test_mistyped_next_is_t0001(self):
        uri = uri_for("odd.charmi")
        diags = self.c.open(uri, BAD)
        codes = [d.get("code") for d in diags]
        self.assertIn("T0001", codes)


if __name__ == "__main__":
    unittest.main()

"""The language server on lane arrinfer's syntax (D-2650..D-2652): `[_]T`
hovers as the inferred `[N]T`, `+%=` checks clean, and a method named after a
built-in type (`fn i64`) hovers and completes after a `.`."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
const CODES: [_]u16 = [400, 404, 500]

const Builder = struct {
    pub v: i64,

    pub fn i64(self: &Self) i64 { self.v }
    pub fn u8(self: &mut Self, x: u8) void { self.v = x as i64 }
}

pub fn main() i32 {
    let grid: [_][_]u8 = [[1, 2], [3, 4], [5, 6]]
    var b = Builder { v: 1 }
    b.u8(7)
    var n: u32 = 4000000000
    n +%= 500000000
    n *%= 3
    let count = grid.len +% CODES.len
    let total = b.i64() +% (n as i64) +% count.truncate(i64)
    total.truncate(i32)
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    c = result["contents"]
    return c["value"] if isinstance(c, dict) else str(c)


class ArrinferLspTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("arrinfer.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def hover(self, text, needle, nth=0, delta=0) -> str:
        line, ch = find(text, needle, nth, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_clean_program_has_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_shows_the_inferred_length(self):
        self.assertIn("[3]u16", self.hover(PROGRAM, "CODES.len"))
        self.assertIn("[3][2]u8", self.hover(PROGRAM, "grid.len"))

    def test_method_named_after_a_builtin_type(self):
        self.assertIn("fn i64(self: &Builder) i64", self.hover(PROGRAM, "i64() +%"))
        text = PROGRAM.replace("    b.u8(7)\n", "    b.\n    b.u8(7)\n")
        self.c.change(self.uri, 2, [{"text": text}])
        line, ch = find(text, "    b.\n", 0, len("    b."))
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        items = r["items"] if isinstance(r, dict) else r
        labels = {i["label"] for i in items}
        self.assertTrue({"i64", "u8", "v"} <= labels, labels)
        self.c.change(self.uri, 3, [{"text": PROGRAM}])


if __name__ == "__main__":
    unittest.main()

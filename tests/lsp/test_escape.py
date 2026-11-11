"""The language server and phase 11m's inferred escape summaries (decisions
D-1720), end to end over JSON-RPC: hover on a function (its declaration or a
call) names, for each parameter that can hold a reference, whether a call
borrows it for the call only or the function may keep or return it; a
function whose parameters hold no reference and a generic get no such line."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
const Lexer = struct {
    pub last: []u8,
    pub pos: usize,

    pub fn skip(self: &mut Self, chars: []u8) void {
        if chars.len > 0 { self.pos = self.pos +% 1 }
    }

    pub fn remember(self: &mut Self, chars: []u8) void {
        self.last = chars
    }
}

fn first(a: []u8, b: []u8) []u8 {
    if b.len > a.len { return a }
    a
}

fn count(n: u32) u32 { n +% 1 }

fn size(comptime T: type, xs: []T) usize { xs.len }

pub fn main() void {
    var lx = Lexer { last: "", pos: 0 }
    lx.skip(" ;")
    lx.remember("ab")
    let f = first("x", "yz")
    let n = count(2)
    let m = size(u8, f)
    lx.pos = lx.pos +% (n as usize) +% m
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class EscapeHoverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("escape_hover.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_read_only_parameter_is_borrowed_for_the_call(self):
        text = self.hover("fn skip", 3)
        self.assertIn("inferred (D-1720):", text)
        self.assertIn("`chars` is borrowed for the call only", text)

    def test_stored_parameter_may_be_kept(self):
        text = self.hover("lx.remember", 3)
        self.assertIn("`chars` may be kept beyond the call", text)
        self.assertIn("`self` is borrowed for the call only", text)

    def test_returned_parameter(self):
        text = self.hover("fn first", 3)
        self.assertIn("`a` may be returned", text)
        self.assertIn("`b` is borrowed for the call only", text)

    def test_no_reference_parameters_no_line(self):
        self.assertNotIn("inferred (D-1720)", self.hover("fn count", 3))

    def test_generic_no_line(self):
        self.assertNotIn("inferred (D-1720)", self.hover("fn size", 3))


if __name__ == "__main__":
    unittest.main()

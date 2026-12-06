"""The language server and std.pipe: hover on a constant bound to a `pipe.Stack(..)` lists the stack's layers
by level, lowest first."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.collections.List
import std.heap
import std.pipe
import std.wire.*

const MC = Protocol { endian: .Big, varint: VarKind.LEB_LENIENT, bools: .Strict, prefix: .Varint, max_len: 32767 }
const FRAME = Framing { prefix: .Varint, max_bytes: Some(3), min: 1, max: 2097151 }

// A user layer: not in the language server's table of std's layers, it declares its own `LEVEL`.
pub const Sum = struct {
    pub const LEVEL: pipe.Level = .Frames
    pub const NAME: []u8 = "sum"

    pub fn init() Sum { Sum {} }

    pub fn encode(self: &mut Self, frame: &mut List(u8)) pipe.Reject!void { Ok() }

    pub fn decode(self: &mut Self, frame: &mut List(u8)) pipe.Reject!void { Ok() }
}

const Link = pipe.Stack(
    struct {
        pub framing: pipe.Framed(MC, FRAME),
        pub crc: pipe.Crc32,
        pub compress: pipe.Zlib(pipe.Leb128),
        pub sum: Sum,
    },
)

const Plain: type = i32

pub fn main() i32 {
    0
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    return contents.get("value", "") if isinstance(contents, dict) else str(contents)


class PipeStackHoverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("pipe_stack_hover.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str) -> str:
        line, ch = find(PROGRAM, needle, 0, 0)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_program_is_clean(self) -> None:
        self.assertEqual(self.diags, [])

    def test_layers_by_level(self) -> None:
        text = self.hover("Link =")
        self.assertIn("stack layers, lowest first:", text)
        self.assertIn("`crc`: frames layer `std.pipe.Crc32`", text)
        self.assertIn("`compress`: frames layer `std.pipe.Zlib`", text)
        self.assertIn("`framing`: framer layer `std.pipe.Framed(", text)

    def test_user_layer_shows_its_level(self) -> None:
        self.assertIn("`sum`: frames layer `Sum`", self.hover("Link ="))

    def test_other_types_have_no_layers(self) -> None:
        self.assertNotIn("stack layers", self.hover("Plain:"))


if __name__ == "__main__":
    unittest.main()

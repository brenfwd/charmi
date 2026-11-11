"""The language server and phase 11s's composite map keys (D-2201): hover on a `Map(K, V)` / `Set(K)` type
expression names the key kind (how the key is hashed and compared)."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.collections.Map
import std.collections.Set
import std.heap

pub fn main() i32 {
    var pairs = Map((u32, u32), u8).init(heap.page())
    defer pairs.deinit()
    var names = Set([]u8).init(heap.page())
    defer names.deinit()
    var ids = Map(u64, u8).init(heap.page())
    defer ids.deinit()
    0
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    return contents.get("value", "") if isinstance(contents, dict) else str(contents)


class MapKeyHoverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("map_key_hover.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str) -> str:
        line, ch = find(PROGRAM, needle, 0, 1)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_program_is_clean(self) -> None:
        self.assertEqual(self.diags, [])

    def test_tuple_key(self) -> None:
        text = self.hover("Map((u32")
        self.assertIn("key kind: `(u32, u32)` is a tuple: its parts are hashed and compared in order", text)
        self.assertIn("made by `Map` (a type constructor)", text)

    def test_byte_string_key(self) -> None:
        self.assertIn("key kind: `[]u8` is a byte string", self.hover("Set([]u8"))

    def test_integer_key(self) -> None:
        self.assertIn("key kind: `u64` is a primitive", self.hover("Map(u64"))


if __name__ == "__main__":
    unittest.main()

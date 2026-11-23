"""The language server and std.meta.text (phase 11p, decisions D-1751, D-1752): a constant built by `text.fmt` hovers
with its evaluated string, a call of `text.concat` hovers with the intrinsic's signature, and a bad `text.fmt` is a C0101
diagnostic at the call."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.meta.text

const Point = struct { pub x: i32 }

const LABEL: []u8 = text.fmt("{} has {} field", (Point, Point.fields.len))

pub fn main() void {
    let a = text.concat("a", "b")
    let b = text.fmt("{} {}", "one")
    _ = a
    _ = b
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    c = result["contents"]
    return c["value"] if isinstance(c, dict) else str(c)


class MetaTextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("meta_text.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_the_bad_fmt_is_c0101(self):
        self.assertEqual([d["code"] for d in self.diags], ["C0101"])
        self.assertIn("the format has 2 placeholders `{}` but 1 value was given", self.diags[0]["message"])
        self.assertEqual(self.diags[0]["range"]["start"]["line"], 8)

    def test_hover_shows_the_built_string(self):
        self.assertIn('const LABEL: []u8 = "Point has 1 field"', self.hover("LABEL"))

    def test_hover_on_concat(self):
        self.assertIn("fn concat(comptime a: []u8, comptime b: []u8) []u8", self.hover("concat(", 1))


if __name__ == "__main__":
    unittest.main()

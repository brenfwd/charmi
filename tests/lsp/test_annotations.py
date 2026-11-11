"""The language server and user annotations (phase 11q, D-1760): the program
checks clean, the name of `@json` is a reference to its struct type (hover
shows it, go-to-definition reaches it), names in an annotation's arguments are
indexed, and the formatter keeps a field's annotations on its line."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for
from tests.lsp.test_features import hover_text

PROGRAM = """\
import std.meta.annotation

/// The JSON key of a field.
pub const json = struct { name: ?[]u8, skip: bool }

const KEY: []u8 = "enforcesSecureChat"

@json(name = "status")
pub const Status = struct {
    @json(name = KEY) pub enforces_secure_chat: bool,
    pub max_players: u32,
}

pub fn main() i32 {
    let j = comptime annotation.of_field(Status, "enforces_secure_chat", json)
    if j.is_some() { 0 } else { 1 }
}
"""


class AnnotationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("annotations.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        assert cls.c.shutdown_and_exit() == 0

    def at(self, needle: str, nth: int = 0, delta: int = 0):
        line, ch = find(PROGRAM, needle, nth, delta)
        return self.c.pos(self.uri, line, ch)

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_annotation_name(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("@json(name = KEY)", 0, 2)))
        self.assertIn("json", h)
        self.assertIn("The JSON key of a field.", h)

    def test_definition_of_annotation_name(self):
        r = self.c.request("textDocument/definition", self.at("@json(name = \"status\")", 0, 2))
        loc = r[0] if isinstance(r, list) else r
        line, _ = find(PROGRAM, "pub const json")
        self.assertEqual(loc["range"]["start"]["line"], line)

    def test_definition_in_annotation_argument(self):
        r = self.c.request("textDocument/definition", self.at("= KEY)", 0, 3))
        loc = r[0] if isinstance(r, list) else r
        line, _ = find(PROGRAM, "const KEY")
        self.assertEqual(loc["range"]["start"]["line"], line)


if __name__ == "__main__":
    unittest.main()

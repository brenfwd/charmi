"""The language server and field defaults (`name: T = value`, D-3265): the
program checks clean, hover on a defaulted field shows its default, names in
a default are references (go-to-definition reaches the constant), the
struct's hover lists it, and completion after `.` offers the field."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for
from tests.lsp.test_features import hover_text

PROGRAM = """\
const LEVEL: u8 = 6

/// A zlib stream's settings.
pub const Zlib = struct {
    pub window: u8,
    /// The compression level.
    pub level: u8 = LEVEL,
}

pub fn main() i32 {
    let z = Zlib { window: 15 }
    z.level as i32 - 6
}
"""


class FieldDefaultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("field_defaults.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        assert cls.c.shutdown_and_exit() == 0

    def at(self, needle: str, nth: int = 0, delta: int = 0):
        line, ch = find(PROGRAM, needle, nth, delta)
        return self.c.pos(self.uri, line, ch)

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_shows_default(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("pub level", 0, 4)))
        self.assertIn("level: u8 = LEVEL", h)
        self.assertIn("The compression level.", h)

    def test_hover_on_use_shows_default(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("z.level", 0, 2)))
        self.assertIn("level: u8 = LEVEL", h)

    def test_definition_in_default(self):
        r = self.c.request("textDocument/definition", self.at("= LEVEL", 0, 2))
        loc = r[0] if isinstance(r, list) else r
        line, _ = find(PROGRAM, "const LEVEL")
        self.assertEqual(loc["range"]["start"]["line"], line)

    def test_hover_on_struct_lists_default(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("pub const Zlib", 0, 10)))
        self.assertIn("pub level: u8 = LEVEL,", h)

    def test_completion_after_dot(self):
        r = self.c.request("textDocument/completion", self.at("z.level", 0, 2))
        items = r["items"] if isinstance(r, dict) else r
        self.assertIn("level", [i["label"] for i in items])


if __name__ == "__main__":
    unittest.main()

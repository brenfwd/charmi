"""The language server and parameter defaults (`name: T = value`, D-3061):
the program checks clean, hover on the function and on a call shows each
default, signature help shows it in the parameter's label, and names in a
default are references (go-to-definition reaches the constant)."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for
from tests.lsp.test_features import hover_text

PROGRAM = """\
const SEP: []u8 = ", "

/// Joins two words.
pub fn join(a: []u8, b: []u8, sep: []u8 = SEP, times: u8 = 1) u8 {
    _ = a
    _ = b
    _ = sep
    times
}

pub fn main() i32 {
    let n = join("a", "b")
    n as i32 - 1
}
"""


class ParamDefaultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("param_defaults.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        assert cls.c.shutdown_and_exit() == 0

    def at(self, needle: str, nth: int = 0, delta: int = 0):
        line, ch = find(PROGRAM, needle, nth, delta)
        return self.c.pos(self.uri, line, ch)

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_shows_defaults(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("pub fn join", 0, 7)))
        self.assertIn("sep: []u8 = SEP, times: u8 = 1", h)

    def test_hover_on_call_shows_defaults(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("join(\"a\"", 0, 1)))
        self.assertIn("times: u8 = 1", h)

    def test_signature_help_shows_default(self):
        sh = self.c.request("textDocument/signatureHelp", self.at('"b")', 0, 0))
        sig = sh["signatures"][sh["activeSignature"]]
        self.assertIn("sep: []u8 = SEP", sig["label"])
        labels = [sig["label"][p["label"][0] : p["label"][1]] for p in sig["parameters"]]
        self.assertIn("times: u8 = 1", labels)

    def test_definition_in_default(self):
        r = self.c.request("textDocument/definition", self.at("= SEP", 0, 2))
        loc = r[0] if isinstance(r, list) else r
        line, _ = find(PROGRAM, "const SEP")
        self.assertEqual(loc["range"]["start"]["line"], line)


if __name__ == "__main__":
    unittest.main()

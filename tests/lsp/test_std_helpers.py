"""The language server and phase 11r's option / result conversions (D-1771): after `o.` on a `?T` value completion
lists `ok_or` and `ok_or_else` (not `ok`), after `r.` on an `E!T` value `ok`, `err` and `map_err`; hover on
`ok_or` shows its signature and linear rule."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
const LookupError = enum { NotFound }

fn find(id: u32) ?u32 {
    if id == 7 { return Some(20) }
    None
}

fn hp(id: u32) LookupError!u32 {
    let o = find(id)
    let r = o.ok_or(.NotFound)
    let v = r
    v
}

pub fn main() i32 { 0 }
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    return contents.get("value", "") if isinstance(contents, dict) else str(contents)


class StdHelpersFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("std_helpers.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def complete(self, old: str, new: str, at: str, version: int) -> set[str]:
        text = PROGRAM.replace(old, new)
        self.c.change(self.uri, version, [{"text": text}])
        self.c.diagnostics_for(self.uri, version)
        try:
            line, ch = find(text, at, 0, len(at))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            return {i["label"] for i in r["items"]}
        finally:
            self.c.change(self.uri, version + 1, [{"text": PROGRAM}])
            self.c.diagnostics_for(self.uri, version + 1)

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_option_methods(self):
        labels = self.complete("    let v = r\n", "    let v = r\n    let q = o.\n", "let q = o.", 10)
        for m in ("is_some", "is_none", "map", "ok_or", "ok_or_else", "as_ref", "as_mut"):
            self.assertIn(m, labels)
        self.assertNotIn("ok", labels)
        self.assertNotIn("map_err", labels)

    def test_result_methods(self):
        labels = self.complete("    let v = r\n", "    let v = r\n    let w = hp(1)\n    let q = w.\n", "let q = w.", 20)
        for m in ("is_ok", "is_err", "map", "map_err", "ok", "err"):
            self.assertIn(m, labels)
        self.assertNotIn("ok_or", labels)

    def test_hover(self):
        line, ch = find(PROGRAM, "o.ok_or(", 0, 3)
        h = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))
        self.assertIn("ok_or(e) E!T", h)
        self.assertIn("must be free", h)


if __name__ == "__main__":
    unittest.main()

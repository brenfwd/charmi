"""The language server and the reflection members `T.niche` / `T.private_fields` and a distinct type's typed
`MIN` / `MAX` (lane reflect, decisions D-2840..D-2842): hover shows each member's type and value, and `niche`
completes on an integer type."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
const NodeId = distinct(.niche = u32.MAX) u32
const Point = struct { pub x: i32, pub y: i32 }

fn last() NodeId { NodeId.MAX }

pub fn main() i32 {
    let n = NodeId.niche
    let p = Point.private_fields
    _ = (n, p, last())
    0
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class ReflectNicheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("reflect_niche.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def complete(self, old: str, new: str, at: str, version: int) -> list[dict]:
        text = PROGRAM.replace(old, new)
        self.c.change(self.uri, version, [{"text": text}])
        self.c.diagnostics_for(self.uri, version)
        try:
            line, ch = find(text, at, 0, len(at))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            return r["items"]
        finally:
            self.c.change(self.uri, version + 1, [{"text": PROGRAM}])
            self.c.diagnostics_for(self.uri, version + 1)

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_typed_max(self):
        h = self.hover("NodeId.MAX", 8)
        self.assertIn("NodeId = 4294967294", h)

    def test_hover_niche(self):
        h = self.hover("NodeId.niche", 8)
        self.assertIn("Some(4294967295)", h)
        self.assertIn("?B", h)

    def test_hover_private_fields(self):
        self.assertIn("usize = 0", self.hover("Point.private_fields", 7))

    def test_complete_niche(self):
        labels = {i["label"] for i in self.complete("let n = NodeId.niche", "let n = u32.", "let n = u32.", 20)}
        self.assertIn("niche", labels)

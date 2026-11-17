"""The language server and method families (decision method-family): after `x.` on a type with
`fn [name in S]`, completion offers one method per field of `S` (not the hidden `[]` members), and hover on
`x.get` shows the field of `S` that gives the method, with its doc."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
const KvService = struct {
    /// Reads one key.
    pub get: fn(u32) u32,
    pub put: fn(u32, u32) u32,
}

fn Args(comptime name: []u8) type { if name == "get" { (u32,) } else { (u32, u32) } }

const Kv = struct {
    n: u32,
    pub fn [name in KvService](self: &Self, args: ..Args(name)) u32 { self.n }
    pub fn size(self: &Self) u32 { self.n }
}

pub fn main() i32 {
    let kv = Kv { n: 1 }
    let _ = kv.get(3) +% kv.size()
    0
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    return contents.get("value", "") if isinstance(contents, dict) else str(contents)


class MethodFamilyLspTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("method_family.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def test_program_is_clean(self) -> None:
        self.assertEqual([d for d in self.diags if d.get("severity") == 1], [])

    def test_completion_offers_family_methods(self) -> None:
        line, ch = find(PROGRAM, "kv.get(3)", 0, 3)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        labels = {i["label"] for i in (r["items"] if isinstance(r, dict) else r)}
        self.assertTrue({"get", "put", "size"} <= labels, labels)
        self.assertNotIn("[]", labels)
        self.assertNotIn("[]in", labels)

    def test_hover_shows_the_service_field(self) -> None:
        line, ch = find(PROGRAM, "kv.get(3)", 0, 4)
        text = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))
        self.assertIn("get", text)
        self.assertIn("Reads one key.", text)


if __name__ == "__main__":
    unittest.main()

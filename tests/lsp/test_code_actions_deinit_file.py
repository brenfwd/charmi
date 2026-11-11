"""Phase 11aa item 3 (lane 11aa-b): "Generate `deinit` for every linear type in this file", one
action writing the release of each linear struct or enum of the document that has none; not offered
when the single-type action (which recurses into the types a struct holds) already writes them all."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
const A = linear struct {
    n: u32,
}

const B = linear struct {
    m: u32,
}

const Outer = linear struct {
    inner: Inner,
}

const Inner = linear struct {
    k: u32,
}

pub fn main() void {}
"""

TITLE = "Generate `deinit` for every linear type in this file"


class DeinitFileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_deinit_file.charmi")
        cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def titles_at(self, needle: str) -> list:
        pos = offset_to_pos(PROGRAM, PROGRAM.index(needle) + 2)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})
        self.acts = acts
        return [a["title"] for a in acts]

    def test_offered_on_any_type(self):
        self.assertIn(TITLE, self.titles_at("const A"))

    def test_writes_every_type_and_compiles(self):
        self.titles_at("const A")
        act = [a for a in self.acts if a["title"] == TITLE][0]
        edits = act["edit"]["changes"][self.uri]
        self.assertEqual(len(edits), 4)
        text = apply_edits(PROGRAM, edits)
        self.assertEqual(text.count("pub fn deinit(self: Self) void {"), 4)
        diags = self.c.open(uri_for("code_actions_deinit_file_after.charmi"), text)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], [])

    def test_not_a_duplicate_of_the_recursive_action(self):
        titles = self.titles_at("const Outer")
        self.assertIn("Generate `deinit` for `Outer` and `Inner`", titles)
        self.assertEqual([t for t in titles if "every linear type" in t], [TITLE])  # Outer+Inner+A+B: more


if __name__ == "__main__":
    unittest.main()

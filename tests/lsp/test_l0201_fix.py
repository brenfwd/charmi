"""L0201 quick fix: `defer { if o is Some(v) { v.m() } }` around a linear `?T` becomes `defer o.m()`
(decisions D-option-release).  Other L0201 blocks get no such fix."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import Doc, Shared
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
const Key = linear struct {
    id: u32,
    pub fn deinit(self: Self) void { let Key { id: _ } = self }
}

fn load() ?Key { Some(Key { id: 1 }) }

fn optional() void {
    let o = load()
    defer { if o is Some(v) { v.deinit() } }
}

fn other() void {
    let k = Key { id: 2 }
    defer { k.deinit() }
}

pub fn main() void {}
"""

TITLE = "Release the optional directly (`defer x.m()`)"


class L0201FixTest(Shared, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = cls.start()
        cls.doc = Doc(cls.client, "l0201_fix.charmi", PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.shutdown_and_exit()

    def actions(self, d: dict) -> list:
        return self.client.request("textDocument/codeAction", {
            "textDocument": {"uri": self.doc.uri}, "range": d["range"], "context": {"diagnostics": [d]}})

    def test_optional_block_is_rewritten_to_the_call(self):
        found = [d for d in self.doc.diagnostics if d.get("code") == "L0201"]
        self.assertEqual(len(found), 3, self.doc.diagnostics)
        acts = [a for a in self.actions(found[0]) if a["title"] == TITLE]
        self.assertEqual(len(acts), 1)
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.doc.uri])
        self.assertIn("    defer o.deinit()\n}", text)
        fixed = Doc(self.client, "l0201_fixed.charmi", text.replace("defer { k.deinit() }", "defer k.deinit()"))
        self.assertEqual([d["code"] for d in fixed.diagnostics], [])

    def test_a_plain_linear_block_has_no_fix(self):
        found = [d for d in self.doc.diagnostics if d.get("code") == "L0201"]
        self.assertNotIn(TITLE, [a["title"] for a in self.actions(found[2])])


if __name__ == "__main__":
    unittest.main()

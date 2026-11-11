"""Item-5 refactor (phase 11aa, D-1866): `let x = match e { P(x) => x, _ => return .. }` becomes
`let P(x) = e else { return .. }` (11e); not where the other arm's pattern binds a name the arm uses,
nor where the first arm does more than return the binding."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
fn first(o: ?u32) u32 {
    let v = match o { Some(v) => v, None => return 0 }
    v +% 1
}

fn again(o: ?u32) u32 {
    let w = match o {
        Some(w) => w,
        _ => { return 7 },
    }
    w
}

fn more(o: ?u32) u32 {
    let k = match o { Some(x) => x +% 1, None => return 0 }
    k
}

pub fn main() void {}
"""

TITLE = "Replace `match` with `let .. else`"


class LetElseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_let_else.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def actions_at(self, needle: str) -> list:
        pos = offset_to_pos(PROGRAM, PROGRAM.index(needle) + 2)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})
        return [a for a in acts if a["title"] == TITLE]

    def test_clean(self):
        self.assertEqual([d for d in self.diags if d.get("severity") == 1], [])

    def test_return_arm(self):
        acts = self.actions_at("let v = match")
        self.assertEqual(len(acts), 1)
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("    let Some(v) = o else { return 0 }\n    v +% 1\n", text)

    def test_block_arm_multi_line(self):
        acts = self.actions_at("let w = match")
        self.assertEqual(len(acts), 1)
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("    let Some(w) = o else { return 7 }\n    w\n", text)

    def test_first_arm_computes(self):
        self.assertEqual(self.actions_at("let k = match"), [])


if __name__ == "__main__":
    unittest.main()

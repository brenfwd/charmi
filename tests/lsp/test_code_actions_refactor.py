"""The language server's item-5 refactors (phase 11aa, decision D-1866): a user-written
two-arm `match` whose second arm is an empty block becomes `if .. is` (11d).  Offered at the
`match` head only, never over a comment (the rewrite would drop it), and like every action
only when the edited document still checks (D-1862)."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
const Color = enum { Red, Green }

fn pick(o: ?u32, c: Color) u32 {
    var n: u32 = 0
    match o {
        Some(v) => { n = v },
        None => {},
    }
    match c {
        Color.Red => { n = n +% 1 },
        Color.Green => {},
    }
    match o {
        // keep this note
        Some(v) => { n = v },
        None => {},
    }
    match o {
        Some(v) => { n = v },
        None => { n = 0 },
    }
    match o {
        Some(v) => v,
        None => 0,
    }
    n
}

fn missing(c: Color) void {
    match c {
        Color.Red => { let _ = 1 },
    }
}

pub fn main() void {}
"""

TITLE = "Replace `match` with `if .. is`"


class RefactorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_refactor.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def actions_at(self, needle: str, delta: int = 0) -> list:
        pos = offset_to_pos(PROGRAM, PROGRAM.index(needle) + delta)
        return self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})

    def test_program_has_only_the_t0202(self):
        self.assertEqual([d.get("code") for d in self.diags if d.get("severity") == 1], ["T0202"])

    def test_not_offered_on_a_non_exhaustive_match(self):
        acts = self.actions_at("match c {\n        Color.Red => { let _ = 1 }", 2)
        self.assertNotIn(TITLE, [a["title"] for a in acts])

    def test_option_match(self):
        acts = self.actions_at("match o {\n        Some(v) => { n = v },\n        None => {},", 2)
        self.assertEqual([a["title"] for a in acts], [TITLE])
        self.assertEqual(acts[0]["kind"], "refactor.rewrite")
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("    if o is Some(v) { n = v }\n    match c {", text)

    def test_enum_match(self):
        acts = self.actions_at("match c {", 2)
        self.assertEqual([a["title"] for a in acts], [TITLE])
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("    if c is Color.Red { n = n +% 1 }\n", text)

    def test_not_offered_inside_the_arms(self):
        self.assertEqual(self.actions_at("Color.Green => {}", 3), [])

    def test_comment_blocks_the_rewrite(self):
        self.assertEqual(self.actions_at("match o {\n        // keep", 2), [])

    def test_non_empty_second_arm_and_value_match(self):
        self.assertEqual(self.actions_at("match o {\n        Some(v) => { n = v },\n        None => { n = 0 }", 2), [])
        self.assertEqual(self.actions_at("match o {\n        Some(v) => v,", 2), [])


if __name__ == "__main__":
    unittest.main()

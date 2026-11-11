"""Item-5 refactor (phase 11aa, D-1866): `mem.eql(u8, a, b)` becomes `a == b` (11h), `not mem.eql(..)`
becomes `a != b`; only where the operands and the surroundings need no parentheses."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
import std.mem

fn same(a: []u8, b: []u8) bool {
    mem.eql(u8, a, b)
}

fn lit(a: []u8) bool {
    if mem.eql(u8, a, "fn") { return true }
    false
}

fn diff(a: []u8, b: []u8) bool {
    if not mem.eql(u8, a, b) { return true }
    false
}

fn both(a: []u8, b: []u8, c: bool) bool {
    c and mem.eql(u8, a, b)
}

fn compound(a: []u8, b: []u8) bool {
    mem.eql(u8, a, b) == true
}

fn other(a: []u16, b: []u16) bool {
    mem.eql(u16, a, b)
}

pub fn main() void {}
"""

TITLE = "Replace `mem.eql(u8, a, b)` with `a == b`"


class EqlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_eql.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def after(self, needle: str) -> str:
        pos = offset_to_pos(PROGRAM, PROGRAM.index(needle) + needle.index("mem.") + 2)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})
        acts = [a for a in acts if a["title"] == TITLE]
        if not acts:
            return ""
        return apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])

    def test_clean(self):
        self.assertEqual([d for d in self.diags if d.get("severity") == 1], [])

    def test_tail(self):
        self.assertIn("    a == b\n}", self.after("mem.eql(u8, a, b)\n}"))

    def test_literal_in_if(self):
        self.assertIn('if a == "fn" {', self.after('mem.eql(u8, a, "fn")'))

    def test_not_becomes_ne(self):
        self.assertIn("if a != b {", self.after("not mem.eql(u8, a, b)"))

    def test_after_and(self):
        self.assertIn("c and a == b", self.after("c and mem.eql"))

    def test_not_offered(self):
        self.assertEqual(self.after("mem.eql(u8, a, b) == true"), "")
        self.assertEqual(self.after("mem.eql(u16, a, b)"), "")


if __name__ == "__main__":
    unittest.main()

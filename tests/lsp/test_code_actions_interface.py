"""C005 interface stubs (phase 11aa item 4, decision D-2275): a type that declares
`@satisfies(I)` but lacks members gets "Add the missing members of `I`": each missing
method with the signature as the interface declares it and a placeholder body (the zero of
its return type, `loop {}` where it has none), each missing constant with a zero.  The
placeholders mean the action is never `isPreferred` and `charmc fix` leaves it.  Like every
action, the edited document is re-checked."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for
from tests.lsp.test_code_actions import apply_edits

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import compiler  # noqa: E402

PROGRAM = """\
const Point = struct { x: i32 }

const Writer = interface {
    const MAX: u32
    fn write(self: &mut Self, n: i32) i32
    fn flush(self: &Self) bool
    fn done(self: Self) void
    fn point(self: &Self) Point
    fn show(self: &Self) void {}
}

const Broken = @satisfies(Writer) struct {
    total: i32,
}

const Partial = @satisfies(Writer) struct {
    const MAX: u32 = 4
    fn write(self: &mut Self, n: i32) i32 { n }
    fn flush(self: &Self) bool { true }
    fn done(self: Self) void {}
}

pub fn main() i32 { 0 }
"""

AFTER_MEMBERS = """\
    total: i32,
    const MAX: u32 = 0
    fn write(self: &mut Self, n: i32) i32 { 0 }
    fn flush(self: &Self) bool { false }
    fn done(self: Self) void {}
    fn point(self: &Self) Point { loop {} }
}
"""


class InterfaceStubTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_interface.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def actions_at(self, needle: str, delta: int = 0) -> list:
        pos = offset_to_pos(PROGRAM, PROGRAM.index(needle) + delta)
        return self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})

    def test_before(self):
        codes = [(d.get("code"), d["range"]["start"]["line"]) for d in self.diags if d.get("severity") == 1]
        self.assertEqual([c for c, _ in codes], ["C005", "C005"])

    def test_stub_every_missing_member(self):
        acts = self.actions_at("@satisfies(Writer) struct", 12)
        titles = [a["title"] for a in acts]
        self.assertIn("Add the missing members of `Writer` (placeholder bodies)", titles)
        act = acts[titles.index("Add the missing members of `Writer` (placeholder bodies)")]
        self.assertFalse(act.get("isPreferred"))
        text = apply_edits(PROGRAM, act["edit"]["changes"][self.uri])
        self.assertIn("const Broken = @satisfies(Writer) struct {\n" + AFTER_MEMBERS, text)
        diags = self.c.open(uri_for("code_actions_interface_after.charmi"), text)
        errors = [d.get("code") for d in diags if d.get("severity") == 1]
        self.assertEqual(errors, ["C005"])  # `Partial` stays: it needs `point`

    def test_partial_type_gets_only_what_is_missing(self):
        acts = self.actions_at("@satisfies(Writer) struct {\n    const MAX: u32 = 4", 12)
        act = next(a for a in acts if a["title"].startswith("Add the missing members of"))
        text = apply_edits(PROGRAM, act["edit"]["changes"][self.uri])
        self.assertIn("    fn done(self: Self) void {}\n    fn point(self: &Self) Point { loop {} }\n}\n", text)
        self.assertEqual(text.count("fn point"), 2)

    def test_charmc_fix_leaves_it_to_the_user(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "iface.charmi")
            with open(path, "w") as f:
                f.write(PROGRAM)
            r = subprocess.run([compiler.charmc_binary(), "fix", "--dry-run", path], capture_output=True, text=True,
                               timeout=300)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("+    fn write", r.stdout)


if __name__ == "__main__":
    unittest.main()

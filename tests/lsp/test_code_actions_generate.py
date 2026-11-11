"""The language server's item-4 quick fixes (phase 11aa, decision D-1864): T008 (a struct
literal without some fields) offers "Add the missing `a: 0`, `b: None`" (each field's zero
value: the user replaces it); T022 (a `match` that misses a pattern) offers "Add the arm
`P => {}`" for the pattern the diagnostic names.  Like every action they are checked by
re-analysing the edited document (D-1862): no new error, and fewer errors."""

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
const Color = enum { Red, Green, Blue }

const Point = struct {
    x: i32,
    y: i32,
    label: ?u8,
    on: bool,
}

const Holder = struct {
    p: Point,
    n: u32,
}

fn origin() Point {
    Point { x: 0 }
}

fn tall() Point {
    Point {
        x: 1,
        y: 2
    }
}

fn holder(p: Point) Holder {
    Holder { p: p }
}

fn nested() Holder {
    Holder { n: 1 }
}

fn show(c: Color) void {
    match c {
        Color.Red => {},
        Color.Green => {},
    }
}

fn value(c: Color) u32 {
    match c {
        Color.Red => 1,
        Color.Green => 2,
    }
}

pub fn main() void {}
"""


class GenerateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_generate.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)
        cls.n = 0

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def actions_at(self, needle: str, delta: int = 0) -> list:
        pos = offset_to_pos(PROGRAM, PROGRAM.index(needle) + delta)
        return self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})

    def after(self, action: dict) -> tuple[str, list]:
        text = apply_edits(PROGRAM, action["edit"]["changes"][self.uri])
        GenerateTest.n += 1
        diags = self.c.open(uri_for(f"code_actions_generate_after_{self.n}.charmi"), text)
        return text, [d.get("code") for d in diags if d.get("severity") == 1]

    def codes(self) -> list:
        return sorted(d.get("code") for d in self.diags if d.get("severity") == 1)

    def test_before(self):
        self.assertEqual(self.codes(), ["T008", "T008", "T008", "T008", "T022", "T022"])

    def test_missing_fields_one_line(self):
        acts = self.actions_at("Point { x: 0 }", 3)
        self.assertEqual([a["title"] for a in acts],
                         ["Add the missing `y: 0`, `label: None`, `on: false`"])
        self.assertTrue(acts[0].get("isPreferred"))
        text, errors = self.after(acts[0])
        self.assertIn("    Point { x: 0, y: 0, label: None, on: false }\n", text)
        self.assertEqual(sorted(errors), ["T008", "T008", "T008", "T022", "T022"])

    def test_missing_fields_multi_line(self):
        acts = self.actions_at("        y: 2", 4)
        self.assertEqual([a["title"] for a in acts], ["Add the missing `label: None`, `on: false`"])
        text, _ = self.after(acts[0])
        self.assertIn("    Point {\n        x: 1,\n        y: 2,\n        label: None,\n        on: false,\n    }\n",
                      text)

    def test_field_without_zero_not_offered(self):
        # `p: Point` has no zero value to write: no fix (the user writes it).
        self.assertEqual(self.actions_at("Holder { n: 1 }", 3), [])
        # `n: u32` has one.
        acts = self.actions_at("Holder { p: p }", 3)
        self.assertEqual([a["title"] for a in acts], ["Add the missing `n: 0`"])
        text, _ = self.after(acts[0])
        self.assertIn("Holder { p: p, n: 0 }", text)

    def test_missing_arm(self):
        acts = self.actions_at("    match c {\n        Color.Red => {},", 6)
        self.assertEqual([a["title"] for a in acts], ["Add the arm `Color.Blue => {}`"])
        text, errors = self.after(acts[0])
        self.assertIn("        Color.Green => {},\n        Color.Blue => {},\n    }\n", text)
        self.assertEqual(errors.count("T022"), 1)

    def test_missing_arm_with_value_not_offered(self):
        # An empty arm in a `match` that yields a `u32` would not compile: the check drops it.
        self.assertEqual(self.actions_at("    match c {\n        Color.Red => 1,", 6), [])

    def test_charmc_fix_leaves_placeholders_to_the_user(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "gen.charmi")
            with open(path, "w") as f:
                f.write(PROGRAM)
            r = subprocess.run([compiler.charmc_binary(), "fix", "--dry-run", path], capture_output=True, text=True,
                               timeout=300)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("would apply 0 fixes to", r.stderr)


if __name__ == "__main__":
    unittest.main()

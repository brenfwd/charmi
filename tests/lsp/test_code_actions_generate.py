"""The language server's item-4 quick fixes (phase 11aa, decision D-1864): T0404 (a struct
literal without some fields) offers "Add the missing `a: 0`, `b: None`" (each field's zero
value: the user replaces it); T0202 (a `match` that misses a pattern) offers "Add the arm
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

const Mixed = struct {
    a: u8,
    p: Point,
    b: bool,
}

fn mixed() Mixed {
    Mixed { b: true }
}

fn commented() Point {
    Point {
        x: 1,
        y: 2 // the height
    }
}

fn mk(p: Point) Color { Color.Red }

fn scrutinee() void {
    match mk(Point { x: 0, y: 0, label: None, on: false }) {
        Color.Red => {},
        Color.Blue => {},
    }
}

fn two_missing(c: Color) void {
    match c {
        Color.Red => {},
    }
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

IMPORTS = """\
import std.collections.List
import std.mem

fn count(a: mem.Allocator) usize {
    var m = Map(u32, u32).init(a)
    let n = m.len()
    m.deinit()
    n + nowhere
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
        self.assertEqual(self.codes(), ["T0404"] * 6 + ["T0202"] * 4)

    def test_missing_fields_one_line(self):
        acts = self.actions_at("Point { x: 0 }", 3)
        self.assertEqual([a["title"] for a in acts],
                         ["Add the missing `y: 0`, `label: None`, `on: false`"])
        self.assertFalse(acts[0].get("isPreferred"))  # placeholders: never applied silently
        text, errors = self.after(acts[0])
        self.assertIn("    Point { x: 0, y: 0, label: None, on: false }\n", text)
        self.assertEqual(sorted(errors), ["T0404"] * 5 + ["T0202"] * 4)

    def test_missing_fields_multi_line(self):
        acts = self.actions_at("        y: 2\n    }", 4)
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

    def test_partial_fill_in_declaration_order(self):
        # `p: Point` has no zero: left to the user; `a` and `b`... `b` is given, `a` filled.
        acts = self.actions_at("Mixed { b: true }", 3)
        self.assertEqual([a["title"] for a in acts], ["Add the missing `a: 0`"])
        text, _ = self.after(acts[0])
        self.assertIn("Mixed { b: true, a: 0 }", text)

    def test_comment_after_last_field(self):
        acts = self.actions_at("        y: 2 // the height", 4)
        self.assertEqual([a["title"] for a in acts], ["Add the missing `label: None`, `on: false`"])
        text, _ = self.after(acts[0])
        self.assertIn("        y: 2, // the height\n        label: None,\n        on: false,\n    }\n", text)

    def test_literal_in_scrutinee(self):
        acts = self.actions_at("match mk(Point", 2)  # no `if .. is` refactor beside a T0202
        self.assertEqual([a["title"] for a in acts], ["Add the arm `Color.Green => {}`"])
        text, _ = self.after(acts[0])
        self.assertIn("        Color.Blue => {},\n        Color.Green => {},\n    }\n", text)

    def test_two_missing_arms_one_at_a_time(self):
        acts = self.actions_at("    match c {\n        Color.Red => {},\n    }", 6)
        self.assertEqual([a["title"] for a in acts], ["Add the arm `Color.Green => {}`", "Add all missing arms"])
        text, errors = self.after(acts[0])
        self.assertIn("        Color.Red => {},\n        Color.Green => {},\n    }\n", text)
        all_text, all_errors = self.after(acts[1])
        self.assertIn(
            "        Color.Red => {},\n        Color.Green => {},\n        Color.Blue => {},\n    }\n",
            all_text,
        )
        self.assertEqual(all_errors.count("T0202"), 3)  # only the other three incomplete matches stay

    def test_missing_arm(self):
        acts = self.actions_at("Color.Green => {},\n    }")
        self.assertEqual([a["title"] for a in acts], ["Add the arm `Color.Blue => {}`"])
        text, errors = self.after(acts[0])
        self.assertIn("        Color.Green => {},\n        Color.Blue => {},\n    }\n", text)
        self.assertEqual(errors.count("T0202"), 3)

    def test_missing_arm_with_value_not_offered(self):
        # An empty arm in a `match` that yields a `u32` would not compile: the check drops it.
        self.assertEqual(self.actions_at("    match c {\n        Color.Red => 1,", 6), [])

    def test_crlf_and_tabs_kept(self):
        text = "const P = struct {\r\n\ta: u8,\r\n\tb: bool,\r\n}\r\n\r\nfn f() P {\r\n\tP {\r\n\t\ta: 1\r\n\t}\r\n}\r\n\r\npub fn main() void {}\r\n"
        uri = uri_for("code_actions_generate_crlf.charmi")
        self.c.open(uri, text)
        pos = offset_to_pos(text, text.index("\t\ta: 1"))
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos}, "context": {"diagnostics": []}})
        self.assertEqual([a["title"] for a in acts], ["Add the missing `b: false`"])
        after = apply_edits(text, acts[0]["edit"]["changes"][uri])
        self.assertIn("\t\ta: 1,\r\n\t\tb: false,\r\n\t}\r\n", after)

    def test_import_unknown_name(self):
        text = IMPORTS
        uri = uri_for("code_actions_generate_import.charmi")
        self.c.open(uri, text)
        pos = offset_to_pos(text, text.index("Map(") + 1)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos}, "context": {"diagnostics": []}})
        self.assertEqual([a["title"] for a in acts], ["Import `std.collections.Map`"])
        self.assertTrue(acts[0].get("isPreferred"))
        after = apply_edits(text, acts[0]["edit"]["changes"][uri])
        self.assertTrue(after.startswith(
            "import std.collections.List\nimport std.collections.Map\nimport std.mem\n"), after)
        diags = self.c.open(uri_for("code_actions_generate_import_after.charmi"), after)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], ["N0001"])  # `nowhere` stays
        # A name no loaded module exports: nothing to import.
        pos = offset_to_pos(text, text.index("nowhere") + 1)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos}, "context": {"diagnostics": []}})
        self.assertEqual(acts, [])

    def test_member_used_unqualified_gets_self(self):
        # A struct's member named without `Self.` (D-023): N0001's help and the quick fix write `Self.make`
        # (lane macro-ergo).
        text = ("const Q = struct {\n    fn make() i32 { 7 }\n    pub fn run() i32 { make() }\n}\n\n"
                "pub fn main() i32 { Q.run() }\n")
        uri = uri_for("code_actions_member_self.charmi")
        self.c.open(uri, text)
        pos = offset_to_pos(text, text.index("make() }") + 1)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos}, "context": {"diagnostics": []}})
        self.assertEqual([a["title"] for a in acts], ["Write `Self.make`"])
        after = apply_edits(text, acts[0]["edit"]["changes"][uri])
        self.assertIn("pub fn run() i32 { Self.make() }", after)
        diags = self.c.open(uri_for("code_actions_member_self_after.charmi"), after)
        self.assertEqual([d for d in diags if d.get("severity") == 1], [])

    def test_charmc_fix_imports(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "imp.charmi")
            with open(path, "w") as f:
                f.write(IMPORTS)
            r = subprocess.run([compiler.charmc_binary(), "fix", "--dry-run", path], capture_output=True, text=True,
                               timeout=300)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("+import std.collections.Map\n", r.stdout)
            self.assertIn("would apply 1 fix to", r.stderr)

    def test_charmc_fix_leaves_placeholders_to_the_user(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "gen.charmi")
            with open(path, "w") as f:
                f.write(PROGRAM)
            r = subprocess.run([compiler.charmc_binary(), "fix", "--dry-run", path], capture_output=True, text=True,
                               timeout=300)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("would apply 0 fixes to", r.stderr)

    def test_import_unloaded_std_symbol_and_module(self):
        src = (
            "import std.mem\n\n"
            "fn f(a: mem.Allocator, d: &fs.Dir) u32 {\n"
            "    let _ = a\n"
            "    let _ = d\n"
            "    crc32(\"ab\")\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        uri = uri_for("code_actions_generate_std_tree.charmi")
        self.c.open(uri, src)
        # Symbol from unloaded `std.hash.crc32.crc32`
        pos = offset_to_pos(src, src.index("crc32") + 1)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos}, "context": {"diagnostics": []}})
        self.assertEqual([a["title"] for a in acts], ["Import `std.hash.crc32.crc32`"])
        after1 = apply_edits(src, acts[0]["edit"]["changes"][uri])
        self.assertIn("import std.hash.crc32.crc32\nimport std.mem\n", after1)
        # Std module fallback `std.fs` for `fs.Dir`
        pos2 = offset_to_pos(after1, after1.index("fs.Dir"))
        uri2 = uri_for("code_actions_generate_std_tree_2.charmi")
        self.c.open(uri2, after1)
        acts2 = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri2}, "range": {"start": pos2, "end": pos2}, "context": {"diagnostics": []}})
        self.assertEqual([a["title"] for a in acts2], ["Import `std.fs`"])
        after2 = apply_edits(after1, acts2[0]["edit"]["changes"][uri2])
        self.assertIn("import std.fs\nimport std.hash.crc32.crc32\nimport std.mem\n", after2)
        diags = self.c.open(uri_for("code_actions_generate_std_tree_after.charmi"), after2)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], [])


if __name__ == "__main__":
    unittest.main()

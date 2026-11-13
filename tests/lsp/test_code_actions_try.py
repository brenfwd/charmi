"""Item-5 refactor (phase 11aa, D-2278): `match r { Ok(v) => v, Err(e) => return Err(.V(e)) }` becomes `r?`
where `V` is a `@from` variant (11f); not for an unmarked variant (`?` would not lift it)."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
const IoError = enum { Closed }
const ConnError = enum {
    @from Io(IoError),
    Plain(IoError),
    Done,
}

fn read(n: u8) IoError!u8 { if n == 0 { Err(IoError.Closed) } else { Ok(n) } }

fn lifted(n: u8) ConnError!u8 {
    let b = match read(n) { Ok(v) => v, Err(e) => return Err(.Io(e)) }
    Ok(b)
}

fn qualified(n: u8) ConnError!u8 {
    let b = match read(n) {
        Err(e) => { return Err(ConnError.Io(e)) },
        Ok(b) => b,
    }
    Ok(b)
}

fn unmarked(n: u8) ConnError!u8 {
    let b = match read(n) { Ok(v) => v, Err(e) => return Err(.Plain(e)) }
    Ok(b)
}

fn other_value(n: u8) ConnError!u8 {
    let b = match read(n) { Ok(v) => v +% 1, Err(e) => return Err(.Io(e)) }
    Ok(b)
}

const OtherConnError = enum {
    @from Io(IoError),
    Other,
}

fn second_enum(n: u8) OtherConnError!u8 {
    let b = match read(n) { Ok(v) => v, Err(e) => return Err(.Io(e)) }
    Ok(b)
}

fn direct_err(n: u8) IoError!u8 {
    let b = match read(n) { Ok(v) => v, Err(e) => return Err(e) }
    Ok(b)
}

fn tail_ok_err(n: u8) ConnError!u8 {
    match read(n) {
        Ok(v) => Ok(v),
        Err(e) => Err(.Io(e)),
    }
}

fn non_tail_ok_err(n: u8) IoError!u8 {
    let x: IoError!u8 = match read(n) {
        Ok(v) => Ok(v),
        Err(e) => Err(e),
    }
    x
}

fn check_read(n: u8) IoError!void {
    if n == 0 { Err(IoError.Closed) } else { Ok() }
}

fn stmt_ok(n: u8) ConnError!void {
    match check_read(n) {
        Ok(_) => {},
        Err(e) => return Err(.Io(e)),
    }
    Ok()
}

pub fn main() void {}
"""

TITLE = "Replace `match` with `?` (the `@from` variant lifts the error)"


class TryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_try.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def titles_at(self, needle: str, delta: int = 0) -> list:
        return [a["title"] for a in self.actions_at(needle, delta)]

    def actions_at(self, needle: str, delta: int = 0) -> list:
        pos = offset_to_pos(PROGRAM, PROGRAM.index(needle) + delta)
        return self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})

    def test_before_compiles(self):
        self.assertEqual(self.diags, [])

    def test_one_line_match(self):
        acts = self.actions_at("match read(n) { Ok(v)", 2)
        self.assertEqual([a["title"] for a in acts], [TITLE])
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("    let b = read(n)?\n    Ok(b)\n", text)
        diags = self.c.open(uri_for("code_actions_try_after.charmi"), text)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], [])

    def test_qualified_variant_and_braced_arm_in_either_order(self):
        acts = self.actions_at("match read(n) {\n        Err(e)", 2)
        self.assertEqual([a["title"] for a in acts], [TITLE])
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("fn qualified(n: u8) ConnError!u8 {\n    let b = read(n)?\n    Ok(b)\n}", text)

    def test_unmarked_variant_is_left(self):
        self.assertEqual(self.titles_at("match read(n) { Ok(v) => v, Err(e) => return Err(.Plain"), [])

    def test_ok_arm_that_changes_the_value_is_left(self):
        self.assertEqual(self.titles_at("match read(n) { Ok(v) => v +% 1"), [])

    def test_two_enums_with_same_from_variant(self):
        acts = self.actions_at("match read(n) { Ok(v) => v, Err(e) => return Err(.Io(e)) }\n    Ok(b)\n}\n\nfn direct_err", 2)
        self.assertEqual([a["title"] for a in acts], [TITLE])
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("fn second_enum(n: u8) OtherConnError!u8 {\n    let b = read(n)?\n", text)

    def test_direct_err_propagation(self):
        acts = self.actions_at("match read(n) { Ok(v) => v, Err(e) => return Err(e)", 2)
        self.assertEqual([a["title"] for a in acts], ["Replace `match` with `?`"])
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("fn direct_err(n: u8) IoError!u8 {\n    let b = read(n)?\n", text)
        diags = self.c.open(uri_for("code_actions_try_direct.charmi"), text)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], [])

    def test_tail_ok_err_and_non_tail_guard(self):
        acts = self.actions_at("match read(n) {\n        Ok(v) => Ok(v),\n        Err(e) => Err(.Io", 2)
        self.assertEqual([a["title"] for a in acts], [TITLE])
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("fn tail_ok_err(n: u8) ConnError!u8 {\n    Ok(read(n)?)\n}", text)
        diags = self.c.open(uri_for("code_actions_try_tail.charmi"), text)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], [])
        self.assertEqual(self.titles_at("match read(n) {\n        Ok(v) => Ok(v),\n        Err(e) => Err(e)", 2), [])

    def test_statement_form(self):
        acts = self.actions_at("match check_read(n)", 2)
        self.assertEqual([a["title"] for a in acts], [TITLE])
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("fn stmt_ok(n: u8) ConnError!void {\n    check_read(n)?\n    Ok()\n}", text)
        diags = self.c.open(uri_for("code_actions_try_stmt.charmi"), text)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], [])


if __name__ == "__main__":
    unittest.main()

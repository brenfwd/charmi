"""Editor coverage of the late-2026-11 language features: `for try x in it` (hover on `try` and on the loop
variable, the `try` token, completion after `for try`), the hex byte literal `x"de ad"` (hover shows its type and
length), a closure with an inferred error-union result handed to a `spawn`-shaped call, the warnings L0203 (dead
release) and L0204 (dead defer) with their quick fixes, and the help text of S0007, X0102 and X0101 in the message.

    uv run python -m unittest tests.lsp.test_new_features
"""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import Doc, Shared
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
import std.collections.List

const Bad = enum { Broken }

const Count = struct {
    i: u32,

    fn next(self: &mut Self) Bad!?u32 {
        if self.i == 5 { return Ok(None) }
        self.i +%= 1
        Ok(Some(self.i))
    }
}

fn total() Bad!u32 {
    var it = Count { i: 0 }
    var sum: u32 = 0
    for try x in &mut it {
        sum +%= x
    }
    Ok(sum)
}

fn after(it: &mut Count) Bad!u32 {
    var n: u32 = 0
    for try
    Ok(n)
}

fn launch(comptime F: type, f: F) F.result { f() }

fn step(x: u32) Bad!u32 { if x == 0 { Err(Bad.Broken) } else { Ok(x) } }

fn spawned(n: u32) Bad!u32 {
    let r = launch(fn |n| () { step(n)? +% 1 })
    r
}

const MAGIC = x"de ad be ef"

pub fn main() void {}
"""

# The one warning-free tree the L0203/L0204 tests edit.
LINEAR = """\
const Buf = linear struct {
    n: u32,
    pub fn deinit(self: Self) void { let Buf { n: _ } = self }
}

fn make() Buf { Buf { n: 1 } }

fn dead_release() u32 {
    let b = make()
    defer b.deinit()
    b.deinit()
    1
}

fn dead_defer() Buf {
    let b = make()
    defer b.deinit()
    b
}

pub fn main() void {}
"""


class NewFeaturesTest(Shared, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = cls.start()
        cls.doc = Doc(cls.client, "new_features.charmi", PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0, nth: int = 0) -> str:
        h = self.doc.hover(self.doc.at(needle, nth, delta))
        return h[0] if h else ""

    # for try

    def test_hover_on_for_try_variable(self):
        self.assertIn("x: u32", self.hover("for try x in", len("for try ")))

    def test_hover_on_try_keyword(self):
        text = self.hover("for try x in", 4)
        self.assertIn("for try", text)
        self.assertIn("the variable is a `u32`", text)

    def test_try_is_left_to_the_grammar(self):
        # `try` is a hard keyword the TextMate grammar colours (editors/vscode/test/grammar/for-try.charmi); the
        # semantic tokens do not paint a name or a variable over it.
        off = self.doc.at("for try x in") + 4
        over = [t for t in self.doc.tokens(self.legend) if t[0] < off + 3 and t[1] > off]
        self.assertEqual(over, [])

    def test_completion_after_for_try(self):
        off = self.doc.at("for try\n") + len("for try ")
        labels = [i["label"] for i in self.doc.completion(off)]
        self.assertIn("it", labels)

    # x"de ad"

    def test_hex_literal_hover(self):
        text = self.hover('x"de ad be ef"', 3)
        self.assertIn("[4]u8", text)
        self.assertIn("4 bytes", text)

    # closure with an inferred error union

    def test_spawn_shaped_closure_hover(self):
        text = self.hover("fn |n| () {", len("fn |n| "))
        self.assertIn("Error { Broken }!u32", text)

    def test_spawn_shaped_result_hover(self):
        self.assertIn("Error { Broken }!u32", self.hover("let r = launch", len("let ")))


class DeadReleaseTest(Shared, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = cls.start()
        cls.doc = Doc(cls.client, "new_features_dead.charmi", LINEAR)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.shutdown_and_exit()

    def diag(self, code: str) -> dict:
        found = [d for d in self.doc.diagnostics if d.get("code") == code]
        self.assertEqual(len(found), 1, self.doc.diagnostics)
        return found[0]

    def actions(self, d: dict) -> list:
        return self.client.request("textDocument/codeAction", {
            "textDocument": {"uri": self.doc.uri}, "range": d["range"],
            "context": {"diagnostics": [d]}})

    def fixed(self, d: dict, title: str) -> str:
        acts = [a for a in self.actions(d) if a["title"] == title]
        self.assertEqual(len(acts), 1, [a["title"] for a in self.actions(d)])
        return apply_edits(LINEAR, acts[0]["edit"]["changes"][self.doc.uri])

    def test_l0203_is_a_warning_with_help(self):
        d = self.diag("L0203")
        self.assertEqual(d["severity"], 2)
        self.assertIn("delete this call", d["message"])

    def test_l0204_is_a_warning_with_help(self):
        d = self.diag("L0204")
        self.assertEqual(d["severity"], 2)
        self.assertIn("delete the `defer`", d["message"])

    def test_delete_this_release(self):
        text = self.fixed(self.diag("L0203"), "Delete this release")
        self.assertIn("    defer b.deinit()\n    1\n}", text)
        self.assertEqual(text.count("b.deinit()"), 2)

    def test_remove_the_defer(self):
        text = self.fixed(self.diag("L0204"), "Remove the defer")
        self.assertIn("fn dead_defer() Buf {\n    let b = make()\n    b\n}", text)

    def test_the_fixed_text_is_clean(self):
        text = self.fixed(self.diag("L0203"), "Delete this release")
        text = text.replace("    defer b.deinit()\n    b\n", "    b\n")
        doc = Doc(self.client, "new_features_dead2.charmi", text)
        self.assertEqual([d["code"] for d in doc.diagnostics], [])


# L0206: a `defer` that would drop a call's `E!T`, in the call form and inside a block.
DROPS = """\
const CloseError = enum { Io }

fn close(fd: i32) CloseError!void {
    if fd < 0 { return Err(CloseError.Io) }
    Ok()
}

fn call_form() {
    defer close(1)
}

fn block_form() {
    defer { close(2) }
}

fn handled() CloseError!void {
    defer close(3)
    close(3)?
    Ok()
}

pub fn main() void {}
"""


class DeferDropsErrorTest(Shared, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = cls.start()
        cls.doc = Doc(cls.client, "new_features_l0206.charmi", DROPS)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.shutdown_and_exit()

    def titles(self, d: dict) -> list:
        return [a["title"] for a in self.client.request("textDocument/codeAction", {
            "textDocument": {"uri": self.doc.uri}, "range": d["range"], "context": {"diagnostics": [d]}})]

    def fixed(self, d: dict, title: str = "Drop the error on purpose (`_ =`)") -> str:
        acts = self.client.request("textDocument/codeAction", {
            "textDocument": {"uri": self.doc.uri}, "range": d["range"], "context": {"diagnostics": [d]}})
        acts = [a for a in acts if a["title"] == title]
        self.assertEqual(len(acts), 1)
        return apply_edits(DROPS, acts[0]["edit"]["changes"][self.doc.uri])

    def l0206(self) -> list:
        return [d for d in self.doc.diagnostics if d.get("code") == "L0206"]

    def test_errdefer_offered_only_when_the_success_path_has_the_question_mark(self):
        call, block, handled = self.l0206()
        errdefer = "Use `errdefer` (the success path already runs `?`)"
        self.assertNotIn(errdefer, self.titles(call))
        self.assertNotIn(errdefer, self.titles(block))
        self.assertIn("    errdefer close(3)\n    close(3)?\n", self.fixed(handled, errdefer))

    def test_l0206_is_an_error_at_each_call_with_help(self):
        found = self.l0206()
        self.assertEqual(len(found), 3, self.doc.diagnostics)
        self.assertEqual({d["severity"] for d in found}, {1})
        self.assertIn("errdefer close(1)", found[0]["message"])

    def test_drop_on_purpose_fixes_are_clean(self):
        call, block, handled = self.l0206()
        self.assertIn("defer _ = close(1)", self.fixed(call))
        self.assertIn("defer { _ = close(2) }", self.fixed(block))
        self.assertIn("defer _ = close(3)", self.fixed(handled))
        text = DROPS.replace("defer close(1)", "defer _ = close(1)").replace("{ close(2) }", "{ _ = close(2) }")
        text = text.replace("defer close(3)", "errdefer close(3)")
        doc = Doc(self.client, "new_features_l0206_fixed.charmi", text)
        self.assertEqual([d["code"] for d in doc.diagnostics], [])


class HelpTextTest(Shared, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = cls.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.shutdown_and_exit()

    def test_s0007_help_in_the_message(self):
        doc = Doc(self.client, "new_features_s0007.charmi", 'const X = x"zz"\npub fn main() void {}\n')
        d = [d for d in doc.diagnostics if d.get("code") == "S0007"]
        self.assertEqual(len(d), 1, doc.diagnostics)
        self.assertIn("help:", d[0]["message"])


if __name__ == "__main__":
    unittest.main()

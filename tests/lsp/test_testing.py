"""The language server and `test` blocks (phase 5a, decisions D-211,
D-214, D-218), end to end over JSON-RPC: diagnostics inside test bodies
(as `charmi0 check` reports them), hover on a test (its name, error set and
docs), definition into std/testing.charmi, completion after `testing.`
(the API with its docs) and after `u32.` / `T.` (phase 5a's reflection
members), and the "Run test" / "Run all tests" code lenses."""

from __future__ import annotations

import os
import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROGRAM = """\
import std.testing

const Ticket = linear struct {
    id: u32,

    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self
        id
    }
}

fn digit(c: u8) !u32 {
    if c < 48 { return Err(error.BadDigit) }
    Ok((c -% 48) as u32)
}

/// Digits parse.
test "digits" {
    let d = digit(55)?
    testing.expect_eq(u32, 7, d)?
}

test "leaks" {
    let t = Ticket { id: 1 }
    testing.expect(t.id == 1)?
    let _n = t.redeem()
}

fn width(comptime T: type) comptime_int { T.BITS }

pub fn main() i32 { 0 }
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class TestingFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.init = cls.c.initialize()
        cls.uri = uri_for("testing_features.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def test_code_lens_capability(self):
        self.assertEqual(self.init["capabilities"]["codeLensProvider"], {"resolveProvider": False})

    def test_diagnostics_in_test_bodies(self):
        # `?` with the live ticket is L001, as `charmi0 check` reports it.
        got = [(d["code"], d["range"]["start"]["line"]) for d in self.diags]
        line, _ = find(PROGRAM, "testing.expect(t.id == 1)?")
        self.assertEqual(got, [("L001", line)])

    def test_hover_on_a_test(self):
        line, ch = find(PROGRAM, '"digits"')
        h = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch + 2)))
        self.assertIn('test "digits"', h)
        self.assertIn('test "digits".Error { BadDigit, TestFailed }!void', h)
        self.assertIn("Digits parse.", h)
        line, ch = find(PROGRAM, 'test "digits"')
        h2 = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch + 1)))
        self.assertIn('test "digits"', h2)

    def test_hover_and_definition_inside_a_test(self):
        line, ch = find(PROGRAM, "expect_eq(u32, 7")
        h = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch + 3)))
        self.assertIn("expect_eq", h)
        self.assertIn("TestError!void", h)
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch + 3))
        self.assertEqual(len(r), 1)
        self.assertTrue(r[0]["uri"].endswith("/std/testing.charmi"), r)
        line, ch = find(PROGRAM, "let d = digit")
        h = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch + 4)))
        self.assertIn("u32", h)

    def test_completion_after_testing(self):
        text = PROGRAM.replace("    testing.expect_eq(u32, 7, d)?\n", "    testing.\n")
        self.c.change(self.uri, 2, [{"text": text}])
        self.c.diagnostics_for(self.uri, 2)
        try:
            line, ch = find(text, "    testing.\n", 0, len("    testing."))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            items = {i["label"]: i for i in r["items"]}
            for name in ("expect", "expect_msg", "expect_eq", "expect_some", "expect_ok", "expect_err", "fail",
                         "Failure", "TestError"):
                self.assertIn(name, items)
            for private in ("runner_pass", "runner_fail", "runner_error", "Text", "HasEq"):
                self.assertNotIn(private, items)
            doc = items["expect"].get("documentation", "")
            if isinstance(doc, dict):
                doc = doc.get("value", "")
            self.assertIn("Passes when `cond` is true", doc)
        finally:
            self.c.change(self.uri, 3, [{"text": PROGRAM}])
            self.c.diagnostics_for(self.uri, 3)

    def test_completion_of_the_new_reflection_members(self):
        text = PROGRAM.replace("fn width(comptime T: type) comptime_int { T.BITS }",
                               "fn width(comptime T: type) comptime_int {\n    let a = u32.\n    let c = T.\n}")
        self.c.change(self.uri, 4, [{"text": text}])
        self.c.diagnostics_for(self.uri, 4)
        try:
            line, ch = find(text, "u32.\n", 0, len("u32."))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            labels = [i["label"] for i in r["items"]]
            for m in ("MIN", "MAX", "BITS", "signed"):
                self.assertIn(m, labels)
            self.assertNotIn("child", labels)
            line, ch = find(text, "let c = T.\n", 0, len("let c = T."))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            items = {i["label"]: i for i in r["items"]}
            for m in ("child", "MIN", "MAX", "BITS", "signed"):
                self.assertIn(m, items)
            self.assertEqual(items["child"]["detail"], "type")
            self.assertIn("element of an array or slice", items["child"]["documentation"])
        finally:
            self.c.change(self.uri, 5, [{"text": PROGRAM}])
            self.c.diagnostics_for(self.uri, 5)

    def test_completion_after_a_type_constant(self):
        """Review 5a #6: `R.` for `const R = Range(u8, 3, 10)` lists the
        integer members and `child`; `A.` for `const A = [4]u16` lists
        `child` but no integer member."""
        text = PROGRAM.replace("pub fn main() i32 { 0 }",
                               "const R = Range(u8, 3, 10)\nconst A = [4]u16\n"
                               "pub fn main() i32 {\n    let r = R.\n    let a = A.\n    0\n}")
        self.c.change(self.uri, 8, [{"text": text}])
        self.c.diagnostics_for(self.uri, 8)
        try:
            line, ch = find(text, "let r = R.\n", 0, len("let r = R."))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            labels = [i["label"] for i in r["items"]]
            for m in ("MIN", "MAX", "BITS", "signed", "child", "size", "name"):
                self.assertIn(m, labels)
            line, ch = find(text, "let a = A.\n", 0, len("let a = A."))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            labels = [i["label"] for i in r["items"]]
            for m in ("child", "size", "name"):
                self.assertIn(m, labels)
            for m in ("MIN", "MAX", "BITS", "signed"):
                self.assertNotIn(m, labels)
        finally:
            self.c.change(self.uri, 9, [{"text": PROGRAM}])
            self.c.diagnostics_for(self.uri, 9)

    def test_hover_on_an_integer_member(self):
        text = PROGRAM.replace("pub fn main() i32 { 0 }", "pub fn main() i32 {\n    let m = u8.MAX\n    0\n}")
        self.c.change(self.uri, 6, [{"text": text}])
        try:
            self.c.diagnostics_for(self.uri, 6)
            line, ch = find(text, "u8.MAX", 0, 4)
            h = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))
            self.assertIn("comptime_int = 255", h)
        finally:
            self.c.change(self.uri, 7, [{"text": PROGRAM}])
            self.c.diagnostics_for(self.uri, 7)

    def test_code_lenses(self):
        lenses = self.c.request("textDocument/codeLens", {"textDocument": {"uri": self.uri}})
        titles = [(x["command"]["title"], x["command"]["command"], x["range"]["start"]["line"]) for x in lenses]
        line1, _ = find(PROGRAM, 'test "digits"')
        line2, _ = find(PROGRAM, 'test "leaks"')
        self.assertEqual(titles, [("Run all tests", "charmi.runTests", line1),
                                  ("Run test", "charmi.runTest", line1),
                                  ("Run test", "charmi.runTest", line2)])
        path = lenses[1]["command"]["arguments"][0]
        self.assertTrue(path.endswith("testing_features.charmi"))
        self.assertEqual(lenses[1]["command"]["arguments"][1], "digits")
        self.assertEqual(lenses[0]["command"]["arguments"], [path])

    def test_document_symbol_of_a_test(self):
        syms = self.c.request("textDocument/documentSymbol", {"textDocument": {"uri": self.uri}})
        names = [s["name"] for s in syms]
        self.assertIn('test "digits"', names)
        self.assertIn('test "leaks"', names)


class NoTestsLensTest(unittest.TestCase):
    def test_no_lenses_without_tests(self):
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("no_tests.charmi")
            c.open(uri, "pub fn main() i32 { 0 }\n")
            self.assertEqual(c.request("textDocument/codeLens", {"textDocument": {"uri": uri}}), [])
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()


if __name__ == "__main__":
    unittest.main()

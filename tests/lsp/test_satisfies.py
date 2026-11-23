"""The language server and phase 5.1c (decisions D-292..D-294): a failed
`@satisfies` is published at the attribute's argument; a type's hover lists
the interfaces it declares ("satisfies (declared): `Writer`"); the
attribute's arguments are walked like any code (definition, references,
rename, semantic tokens); a macro's variadic parameter is shown as written
(`comptime args: ..Ast(.Expr)`), and the arguments of a variadic `fmt` call
hover with their types."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.str.fmt
import std.meta

const Writer = interface {
    fn write(self: &mut Self, n: i32) i32
}

const Counter = @satisfies(Writer) struct {
    total: i32,
    fn write(self: &mut Self, n: i32) i32 {
        self.total = self.total +% n
        self.total
    }
}

fn twice(comptime xs: ..Ast(.Expr)) Tokens { quote { 0 $( + $xs + $xs )* } }

fn use_it(comptime W: Writer, w: &mut W) i32 { w.write(2) }

pub fn main() i32 {
    var c = Counter { total: 1 }
    let width = 7
    let n = fmt("{} {:>4}", width, true).len()
    use_it(Counter, &mut c) +% twice(width, 1) +% n.truncate(i32)
}
"""

BAD = """\
const Writer = interface {
    fn write(self: &mut Self, n: i32) i32
}

const Broken = @satisfies(Writer) struct {
    total: i32,
}

pub fn main() i32 { 0 }
"""


class SatisfiesFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.init = cls.c.initialize()
        cls.uri = uri_for("satisfies.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def at(self, needle: str, nth: int = 0, delta: int = 0) -> dict:
        line, ch = find(PROGRAM, needle, nth, delta)
        return self.c.pos(self.uri, line, ch)

    def hover(self, needle: str, nth: int = 0, delta: int = 0) -> str:
        r = self.c.request("textDocument/hover", self.at(needle, nth, delta))
        if not r:
            return ""
        return r["contents"]["value"]

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_lists_the_declared_interfaces(self):
        h = self.hover("Counter = @satisfies")
        self.assertIn("satisfies (declared): `Writer`", h)

    def test_attribute_argument_is_a_reference(self):
        r = self.c.request("textDocument/definition", self.at("Writer) struct"))
        self.assertTrue(r)
        loc = r[0] if isinstance(r, list) else r
        self.assertEqual(loc["range"]["start"]["line"], find(PROGRAM, "Writer = interface")[0])
        refs = self.c.request("textDocument/references", {**self.at("Writer = interface"),
                                                          "context": {"includeDeclaration": True}})
        lines = sorted(x["range"]["start"]["line"] for x in refs)
        self.assertIn(find(PROGRAM, "Writer) struct")[0], lines)

    def test_rename_reaches_the_attribute(self):
        edit = self.c.request("textDocument/rename", {**self.at("Writer = interface"), "newName": "Sink"})
        edits = edit["changes"][self.uri]
        starts = [(e["range"]["start"]["line"], e["range"]["start"]["character"]) for e in edits]
        self.assertIn(find(PROGRAM, "Writer) struct"), starts)

    def test_semantic_token_on_the_argument(self):
        legend = self.init["capabilities"]["semanticTokensProvider"]["legend"]
        types = legend["tokenTypes"]
        data = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})["data"]
        line, ch = find(PROGRAM, "Writer) struct")
        cur_line = 0
        cur_ch = 0
        found = None
        i = 0
        while i < len(data):
            if data[i] > 0:
                cur_line += data[i]
                cur_ch = data[i + 1]
            else:
                cur_ch += data[i + 1]
            if cur_line == line and cur_ch == ch:
                found = types[data[i + 3]]
            i += 5
        self.assertEqual(found, "interface")

    def test_variadic_parameter_signature(self):
        h = self.hover("twice(width", delta=1)
        self.assertIn("comptime xs: ..Ast(.Expr)", h)

    def test_fmt_argument_hover(self):
        h = self.hover("width, true", delta=1)
        self.assertIn("i32", h)
        call = self.hover("fmt(\"{} {:>4}\"", delta=1)
        self.assertIn("comptime args: ..Ast(.Expr)", call)
        self.assertIn("placeholder 1 `{}`: `i32`", call)
        self.assertIn("placeholder 2 `{:>4}`: `bool`", call)


class SatisfiesDiagnosticsTest(unittest.TestCase):
    def test_t0301_at_the_attribute(self):
        c = LspClient()
        try:
            c.initialize()
            diags = c.open(uri_for("satisfies_bad.charmi"), BAD)
            self.assertEqual([d["code"] for d in diags], ["T0301"], diags)
            d = diags[0]
            line, ch = find(BAD, "Writer) struct")
            self.assertEqual(d["range"]["start"], {"line": line, "character": ch})
            self.assertIn("`Broken` does not satisfy the interface `Writer`", d["message"])
        finally:
            self.assertEqual(c.shutdown_and_exit(), 0)


if __name__ == "__main__":
    unittest.main()

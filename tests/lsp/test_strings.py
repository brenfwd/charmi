"""The language server and phase 11w's strings and printing (decisions D-1821..D-1828), end to end over JSON-RPC:
a program using the literal-to-`Str` coercion, `==` on strings, `String` patterns, `.len` and `io.println` reports
no error; hover on a literal coerced to `Str` shows `Str`; hover on `xs.len` shows `usize` and the method it calls;
hover on `io.println` shows the macro's doc; completion after a `Str`, a `String` and a `List` offers the naming
table's methods and `len`."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.collections.List
import std.env.Env
import std.io
import std.str.Str
import std.str.String

fn kind(cmd: Str) u32 {
    match cmd {
        "GET" => 1,
        _ => 0,
    }
}

pub fn main(env: Env) !void {
    defer env.finish()
    let name: Str = "charmi"
    var owned = String.from(env.allocator(), name)?
    defer owned.deinit()
    var xs = List(u32).init(env.allocator())
    defer xs.deinit()
    xs.push(1)?
    let n = xs.len
    let k = kind("GET")
    let same = owned == "charmi" and name == "charmi"
    let o = match owned {
        "charmi" => 1,
        _ => 0,
    }
    io.println(&mut env.stdout(), "{} {} {} {} {}", n, k, same, o, name.trim())
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class StringsFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("strings.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0, nth: int = 0) -> str:
        line, ch = find(PROGRAM, needle, nth, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def complete(self, old: str, new: str, at: str, version: int) -> list[str]:
        text = PROGRAM.replace(old, new)
        self.c.change(self.uri, version, [{"text": text}])
        self.c.diagnostics_for(self.uri, version)
        try:
            line, ch = find(text, at, 0, len(at))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            return [i["label"] for i in r["items"]]
        finally:
            self.c.change(self.uri, version + 1, [{"text": PROGRAM}])
            self.c.diagnostics_for(self.uri, version + 1)

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_a_coerced_literal_shows_str(self):
        text = self.hover('kind("GET")', 6)
        self.assertIn("Str", text)
        self.assertNotIn("[3]u8", text)
        text = self.hover('let name: Str = "charmi"', 18)
        self.assertIn("Str", text)

    def test_hover_on_len_without_parentheses(self):
        text = self.hover("xs.len", 4)
        self.assertIn("usize", text)
        self.assertIn("fn len(", text)  # the method it calls, from std's `List`

    def test_hover_on_println(self):
        text = self.hover("io.println", 4)
        self.assertIn("println", text)
        self.assertIn("fmt", text)

    def test_completion_on_str(self):
        labels = self.complete("    let n = xs.len\n", "    let n = xs.len\n    name.\n", "    name.", 10)
        for m in ("as_bytes", "len", "trim", "split_once", "starts_with", "contains", "parse_int"):
            self.assertIn(m, labels)

    def test_completion_on_string(self):
        labels = self.complete("    let n = xs.len\n", "    let n = xs.len\n    owned.\n", "    owned.", 20)
        for m in ("as_bytes", "as_str", "len", "trim", "contains", "parse_int"):
            self.assertIn(m, labels)

    def test_completion_on_list_offers_len(self):
        labels = self.complete("    let n = xs.len\n", "    let n = xs.len\n    xs.\n", "    xs.", 30)
        self.assertIn("len", labels)


if __name__ == "__main__":
    unittest.main()

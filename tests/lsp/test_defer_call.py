"""The language server and phase 11c's `defer <call>` (decisions D-1620), end to
end over JSON-RPC: a program with call-form defers reports no error; hover on
the `defer` keyword says that its call runs at every exit and names the linear
values the call names (or that it names none); names inside the call have hover
and definition; no semantic token covers the keyword, while the receiver in the
call gets one."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
const E = enum { Bad }

const Res = linear struct {
    id: u32,
    pub fn drop(self: Self) void { let Res { id: _ } = self }
}

fn step(fail: bool) E!u32 {
    if fail { return Err(E.Bad) }
    Ok(1)
}

fn note(n: &mut u32) void { *n = 1 }

fn run(fail: bool, n: &mut u32) E!Res {
    let res = Res { id: 1 }
    defer res.drop()
    defer note(n)
    _ = step(fail)?
    Ok(res)
}

pub fn main() void {
    var n: u32 = 0
    if run(true, &mut n) is Ok(r) { r.drop() }
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class DeferCallFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("defer_call_features.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0, nth: int = 0) -> dict | None:
        line, ch = find(PROGRAM, needle, nth, delta)
        return self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_the_keyword_names_the_values(self):
        h = self.hover("defer res.drop()", 2)
        text = hover_text(h)
        self.assertIn("defer", text)
        self.assertIn("runs at every exit of its block", text)
        self.assertIn("names `res`", text)
        self.assertIn("skipped where they were consumed already", text)
        line, ch = find(PROGRAM, "defer res.drop()")
        self.assertEqual(h["range"], {"start": {"line": line, "character": ch},
                                      "end": {"line": line, "character": ch + 5}})

    def test_hover_on_a_defer_naming_nothing(self):
        text = hover_text(self.hover("defer note(n)", 1))
        self.assertIn("names no linear value: runs at every exit", text)

    def test_names_inside_the_call_are_indexed(self):
        text = hover_text(self.hover("res.drop()\n    defer note", 0))
        self.assertIn("res", text)
        self.assertIn("Res", text)
        line, ch = find(PROGRAM, "note(n)\n    _ =")
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch + 1))
        self.assertEqual(len(r), 1, r)
        dline, _ = find(PROGRAM, "fn note")
        self.assertEqual(r[0]["range"]["start"]["line"], dline)

    def test_no_semantic_token_on_the_keyword(self):
        data = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})["data"]
        line = ch = 0
        words: list[tuple[int, int, str]] = []
        lines = PROGRAM.split("\n")
        for i in range(0, len(data), 5):
            dl, dc, n, _t, _m = data[i:i + 5]
            line += dl
            ch = ch + dc if dl == 0 else dc
            words.append((line, ch, lines[line][ch:ch + n]))
        kline, kch = find(PROGRAM, "defer res.drop()")
        self.assertNotIn("defer", [w for (_l, _c, w) in words])
        self.assertIn((kline, kch + 6, "res"), words)


if __name__ == "__main__":
    unittest.main()

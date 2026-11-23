"""The language server and `defer let x = e` / `errdefer let x = e` (decisions
D-defer-let), end to end over JSON-RPC: no diagnostics; hover on the keyword says
the statement binds the name and releases it where it is still live; the bound
name has hover and its uses resolve to it."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import Doc, LspClient, Shared, find, uri_for
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
const E = enum { Bad }

const Handle = linear struct {
    id: u32,
    @release
    pub fn close(self: Self) void { let Handle { id: _ } = self }
}

fn open(fail: bool) E!Handle {
    errdefer let h = Handle { id: 2 }
    if fail { return Err(E.Bad) }
    Ok(h)
}

fn use_it(h: &Handle) u32 { h.id }

pub fn main() void {
    defer let handle = Handle { id: 1 }
    let _ = use_it(&handle)
    if open(false) is Ok(h) { h.close() }
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class DeferLetFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("defer_let_features.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0, nth: int = 0) -> dict | None:
        line, ch = find(PROGRAM, needle, nth, delta)
        return self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_defer_let(self):
        h = self.hover("defer let handle", 2)
        text = hover_text(h)
        self.assertIn("defer let", text)
        self.assertIn("binds `handle` and releases it at every exit", text)
        self.assertIn("`@release` method, else `deinit`", text)
        line, ch = find(PROGRAM, "defer let handle")
        self.assertEqual(h["range"], {"start": {"line": line, "character": ch},
                                      "end": {"line": line, "character": ch + 5}})

    def test_hover_on_errdefer_let(self):
        text = hover_text(self.hover("errdefer let h", 3))
        self.assertIn("errdefer let", text)
        self.assertIn("binds `h` and releases it at the error exits", text)

    def test_bound_name_is_indexed(self):
        text = hover_text(self.hover("handle = Handle", 1))
        self.assertIn("Handle", text)
        line, ch = find(PROGRAM, "handle)")
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch + 1))
        self.assertEqual(len(r), 1, r)
        dline, _ = find(PROGRAM, "defer let handle")
        self.assertEqual(r[0]["range"]["start"]["line"], dline)


DEAD = """\
const Res = linear struct {
    id: u32,
    pub fn deinit(self: Self) void { let Res { id: _ } = self }
}

fn handed_on() Res {
    defer let r = Res { id: 1 }
    r
}

pub fn main() void {
    handed_on().deinit()
}
"""


class DeadDeferLetTest(Shared, unittest.TestCase):
    """L0204 on a `defer let` whose value is handed on: the help and the quick fix keep the binding."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.client = cls.start()
        cls.doc = Doc(cls.client, "defer_let_dead.charmi", DEAD)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.shutdown_and_exit()

    def l0204(self) -> dict:
        found = [d for d in self.doc.diagnostics if d.get("code") == "L0204"]
        self.assertEqual(len(found), 1, self.doc.diagnostics)
        return found[0]

    def test_help_says_bind_with_let(self):
        self.assertIn("bind with a plain `let`", self.l0204()["message"])

    def test_quick_fix_keeps_the_binding(self):
        d = self.l0204()
        acts = self.client.request("textDocument/codeAction", {
            "textDocument": {"uri": self.doc.uri}, "range": d["range"],
            "context": {"diagnostics": [d]}})
        fix = [a for a in acts if a["title"] == "Remove the defer, keep the binding"]
        self.assertEqual(len(fix), 1, [a["title"] for a in acts])
        text = apply_edits(DEAD, fix[0]["edit"]["changes"][self.doc.uri])
        self.assertIn("fn handed_on() Res {\n    let r = Res { id: 1 }\n    r\n}", text)


if __name__ == "__main__":
    unittest.main()

"""The language server's code actions are cheap to ask for again (decision D-1863): each
action's check (D-1862, one analysis of the edited document) is remembered by the edited
text and the other open documents, so the editor's repeated requests at one document
version (VS Code asks on every cursor move) analyse nothing; a check analyses without
building the index; and `context.only` skips the actions of other kinds before any
check.  Times are the server's CPU seconds, so a loaded host does not fail them."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for

PROGRAM = """\
import std.collections.List
import std.collections.Map
import std.json

const Buf = linear struct {
    n: u32,
    pub fn deinit(self: Self) void { let Buf { n: _ } = self }
}

const Bag = linear struct {
    items: List(Buf),
    name: Buf,
}

fn early(stop: bool) u32 {
    let b = Buf { n: 1 }
    if stop { return 0 }
    b.deinit()
    1
}

pub fn main() void {}
"""


class CodeActionLatencyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.c = LspClient()
        self.c.initialize()
        self.uri = uri_for("code_actions_latency.charmi")
        self.c.open(self.uri, PROGRAM)

    def tearDown(self) -> None:
        self.c.shutdown_and_exit()

    def ask(self, needle: str, only: list | None = None, text: str = PROGRAM) -> tuple[list, float]:
        """The actions at `needle` and the server's CPU seconds for the request."""
        pos = offset_to_pos(text, text.index(needle) + 4)
        context: dict = {"diagnostics": []}
        if only is not None:
            context["only"] = only
        t0 = self.c.server_cpu_time()
        r = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos}, "context": context})
        return [a["title"] for a in r], self.c.server_cpu_time() - t0

    def test_repeated_request_is_remembered(self):
        first, t_first = self.ask("let b")
        self.assertEqual(first, ["Add `defer b.deinit()`"])
        again, t_again = self.ask("let b")
        self.assertEqual(again, first)
        # The first request analyses the document once per action (~0.25 s at -O2,
        # ~0.8 s at -O0, with std imported); the second analyses nothing.
        self.assertLess(t_again, max(0.05, t_first / 4), f"first {t_first:.3f} s, again {t_again:.3f} s")

    def test_generator_remembered(self):
        first, t_first = self.ask("const Bag")
        self.assertEqual(first, ["Generate `deinit` for `Bag`"])
        again, t_again = self.ask("const Bag")
        self.assertEqual(again, first)
        self.assertLess(t_again, max(0.05, t_first / 4), f"first {t_first:.3f} s, again {t_again:.3f} s")

    def test_edit_checks_again(self):
        self.assertEqual(self.ask("let b")[0], ["Add `defer b.deinit()`"])
        # The release written by hand: the fix is gone, not served from memory.
        fixed = PROGRAM.replace("    if stop { return 0 }\n    b.deinit()\n",
                                "    defer b.deinit()\n    if stop { return 0 }\n")
        self.c.change(self.uri, 2, [{"text": fixed}])
        self.c.diagnostics_for(self.uri, 2)
        self.assertEqual(self.ask("let b", text=fixed)[0], [])
        # And back: the first text's verdict holds again.
        self.c.change(self.uri, 3, [{"text": PROGRAM}])
        self.c.diagnostics_for(self.uri, 3)
        self.assertEqual(self.ask("let b")[0], ["Add `defer b.deinit()`"])

    def test_only_skips_other_kinds(self):
        titles, t_none = self.ask("let b", only=["source.organizeImports"])
        self.assertEqual(titles, [])
        self.assertLess(t_none, 0.05, f"{t_none:.3f} s for no wanted action")
        self.assertEqual(self.ask("const Bag", only=["quickfix"])[0], [])
        self.assertEqual(self.ask("const Bag", only=["refactor"])[0], ["Generate `deinit` for `Bag`"])
        self.assertEqual(self.ask("let b", only=["quickfix"])[0], ["Add `defer b.deinit()`"])


if __name__ == "__main__":
    unittest.main()

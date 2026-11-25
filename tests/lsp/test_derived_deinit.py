"""The language server and a derived `deinit` (spec 4.9): a data struct with no `deinit` of its own is clean when
released with `defer m.deinit()`, completion on a value lists `deinit`, and hover on the call answers.

    uv run python -m unittest tests.lsp.test_derived_deinit
"""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.heap
import std.mem
import std.str.String

const Message = struct {
    sender: String,
    text: String,
}

fn make(alloc: mem.Allocator) mem.AllocError!void {
    errdefer let sender = String.from(alloc, "ada")?
    let text = String.from(alloc, "hi")?
    let m = Message { sender: sender, text: text }
    defer m.deinit()
    Ok()
}

pub fn main() i32 {
    if make(heap.page()).is_err() { return 1 }
    0
}
"""


class DerivedDeinitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("derived_deinit.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_completion_lists_derived_deinit(self):
        line, ch = find(PROGRAM, "m.deinit", 0, 2)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        labels = [i["label"] for i in (r["items"] if isinstance(r, dict) else r)]
        self.assertIn("deinit", labels)

    def test_hover_on_derived_deinit(self):
        line, ch = find(PROGRAM, "m.deinit", 0, 3)
        r = self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch))
        # The call's type; the derived signature in hover is magic plan item 13 (generated members in the LSP).
        self.assertIsNotNone(r)


if __name__ == "__main__":
    unittest.main()

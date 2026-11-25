"""The language server and `?T`'s forwarded release methods (decisions D-option-release): after `k.` on a
`?Key` of a linear `Key`, completion lists `Key`'s release methods (`deinit`), not its other methods."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
const Key = linear struct {
    id: u32,
    pub fn deinit(self: Self) void {
        let Key { id } = self
        let _ = id
    }
    pub fn number(self: &Self) u32 { self.id }
}

fn load() ?Key { Some(Key { id: 1 }) }

pub fn main() void {
    let k = load()
    k.deinit()
}
"""


class OptionReleaseCompletionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("option_release.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_release_methods_complete_on_the_option(self):
        text = PROGRAM.replace("    k.deinit()\n", "    k.\n    k.deinit()\n")
        self.c.change(self.uri, 10, [{"text": text}])
        self.c.diagnostics_for(self.uri, 10)
        line, ch = find(text, "    k.\n", 0, 6)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        labels = {i["label"] for i in r["items"]}
        self.assertIn("deinit", labels)
        self.assertIn("is_some", labels)
        self.assertNotIn("number", labels)


if __name__ == "__main__":
    unittest.main()

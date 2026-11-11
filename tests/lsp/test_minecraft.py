"""The language server over examples/minecraft (slice 6.1a, decisions
D-409; the bots' package from 6.1c, D-421): opening each of the
packages' modules publishes no diagnostics --
the application's code is clean in the editor as on the command line (its
macros, comptime codec and `test` blocks included) -- and hover on the
codec's `encode` shows its `///` docs."""

from __future__ import annotations

import glob
import os
import unittest
import urllib.parse

from tests.lsp.lsp_client import LspClient, find

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.path.join(ROOT, "examples", "minecraft", "src")
BOT_SRC = os.path.join(ROOT, "examples", "minecraft", "bot", "src")


def uri_of(path: str) -> str:
    return "file://" + urllib.parse.quote(path)


class MinecraftTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def test_every_module_is_clean(self):
        files = sorted(glob.glob(os.path.join(SRC, "**", "*.charmi"), recursive=True))
        self.assertGreaterEqual(len(files), 18)
        self.assertIn(os.path.join(SRC, "mc", "world", "anvil.charmi"), files)
        # the bots' package (6.1c): its modules, with ../src on its path
        bots = sorted(glob.glob(os.path.join(BOT_SRC, "**", "*.charmi"), recursive=True))
        self.assertEqual(len(bots), 3)
        for path in files + bots:
            with open(path, encoding="utf-8") as f:
                diags = self.c.open(uri_of(path), f.read())
            self.assertEqual(diags, [], os.path.relpath(path, ROOT))

    def test_hover_on_the_codec(self):
        path = os.path.join(SRC, "mc", "game", "tick.charmi")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        uri = uri_of(path)
        self.c.open(uri, text)
        line, ch = find(text, "codec.encode_packet(", 0, len("codec."))
        r = self.c.request("textDocument/hover", self.c.pos(uri, line, ch))
        self.assertIsInstance(r, dict)
        self.assertIn("Appends the packet `*p`: its id as a VarInt", str(r.get("contents")))


if __name__ == "__main__":
    unittest.main()

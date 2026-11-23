"""The language server and phase 5.1b's warning T0905 (decisions D-291): a
bare `xs.push(1)` (an `AllocError!void` thrown away) is published with
warning severity (2) at the call; `_ = xs.push(1)` publishes nothing."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, uri_for

BARE = """\
import std.heap
import std.collections.List

pub fn main() i32 {
    var xs = List(u32).init(heap.page())
    xs.push(1)
    xs.deinit()
    0
}
"""

DISCARDED = BARE.replace("    xs.push(1)\n", "    _ = xs.push(1)\n")


class W001Test(unittest.TestCase):
    def setUp(self):
        self.c = LspClient()
        self.c.initialize()

    def tearDown(self):
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_bare_push_is_a_warning(self):
        diags = self.c.open(uri_for("t0905_bare.charmi"), BARE)
        self.assertEqual([d["code"] for d in diags], ["T0905"], diags)
        d = diags[0]
        self.assertEqual(d["severity"], 2)
        self.assertEqual(d["source"], "charmc")
        self.assertEqual(d["range"]["start"], {"line": 5, "character": 4})
        self.assertEqual(d["range"]["end"], {"line": 5, "character": 14})
        self.assertIn("never used", d["message"] + str(d.get("relatedInformation", "")))

    def test_discarded_push_is_silent(self):
        diags = self.c.open(uri_for("t0905_discarded.charmi"), DISCARDED)
        self.assertEqual(diags, [])


if __name__ == "__main__":
    unittest.main()

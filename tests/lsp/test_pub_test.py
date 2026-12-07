"""LSP hover and completion for `pub(test)` items, fields, and enum variants."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
pub const MintReason = enum(u8) {
    Loot,
    pub(test) Test,
}

pub const Ledger = struct {
    pub id: u32,
    pub(test) mint_count: u64,

    pub fn init(id: u32) Ledger { Ledger { id: id, mint_count: 0 } }
    pub(test) fn init_for_test() Ledger { Ledger { id: 9, mint_count: 1 } }
}

pub(test) const TEST_LIMIT: u32 = 4

pub(test) fn test_helper() u32 { TEST_LIMIT }

fn prod(led: &Ledger) u32 {
    let _ = MintReason.Loot
    let _ = Ledger.init(1)
    led.id
}

test "in test" {
    let led = Ledger.init_for_test()
    let _ = MintReason.Test
    let _ = led.mint_count
    let _ = test_helper()
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    c = result["contents"]
    return c["value"] if isinstance(c, dict) else str(c)


def comp_labels(result) -> set[str]:
    if result is None:
        return set()
    items = result["items"] if isinstance(result, dict) else result
    return {it["label"] for it in items}


class PubTestLspTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("pub_test_lsp.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_shows_pub_test(self):
        for needle, want in [
            ("init_for_test()", "pub(test) fn init_for_test"),
            ("MintReason.Test", "pub(test) MintReason.Test"),
            ("led.mint_count", "pub(test) Ledger.mint_count"),
            ("test_helper()", "pub(test) fn test_helper"),
        ]:
            # Point at the member / function name itself.
            line, col = find(PROGRAM, needle)
            if "." in needle:
                col += needle.index(".") + 1
            text = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, col)))
            self.assertIn(want, text, f"hover on {needle!r}: {text!r}")

    def test_completion_hides_pub_test_in_prod_and_shows_in_test(self):
        # Prod context: `MintReason.` should show Loot, not Test; `Ledger.` should show init, not init_for_test.
        line, col = find(PROGRAM, "MintReason.Loot")
        prod_enum = comp_labels(
            self.c.request("textDocument/completion", self.c.pos(self.uri, line, col + len("MintReason.")))
        )
        self.assertIn("Loot", prod_enum)
        self.assertNotIn("Test", prod_enum)

        line, col = find(PROGRAM, "Ledger.init(1)")
        prod_type = comp_labels(
            self.c.request("textDocument/completion", self.c.pos(self.uri, line, col + len("Ledger.")))
        )
        self.assertIn("init", prod_type)
        self.assertNotIn("init_for_test", prod_type)

        # Test block context: `MintReason.` shows Test; `Ledger.` shows init_for_test; `led.` shows mint_count.
        line, col = find(PROGRAM, "MintReason.Test")
        test_enum = comp_labels(
            self.c.request("textDocument/completion", self.c.pos(self.uri, line, col + len("MintReason.")))
        )
        self.assertIn("Test", test_enum)

        line, col = find(PROGRAM, "Ledger.init_for_test()")
        test_type = comp_labels(
            self.c.request("textDocument/completion", self.c.pos(self.uri, line, col + len("Ledger.")))
        )
        self.assertIn("init_for_test", test_type)

        line, col = find(PROGRAM, "led.mint_count")
        test_field = comp_labels(
            self.c.request("textDocument/completion", self.c.pos(self.uri, line, col + len("led.")))
        )
        self.assertIn("mint_count", test_field)


if __name__ == "__main__":
    unittest.main()

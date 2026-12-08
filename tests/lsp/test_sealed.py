"""Hover for `@sealed` and `@sealed(package)` on structs and enums."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for
from tests.lsp.test_features import hover_text

PROGRAM = """\
pub const Written = @sealed linear struct {
    pub epoch: u64,
    pub fn ack(self: Self) void { let Written { .. } = self }
}

@sealed(package)
pub const PkgToken = linear struct {}

pub const Outcome = @sealed pub destructure linear enum {
    Landed(u64),
    Refused,
}
"""


class SealedLspTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("sealed.charmi")
        cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        assert cls.c.shutdown_and_exit() == 0

    def hover_at(self, needle: str) -> str:
        line, ch = find(PROGRAM, needle)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_hover_shows_sealed_notes(self) -> None:
        self.assertIn("sealed: constructible only in its defining module", self.hover_at("Written"))
        self.assertIn("sealed: constructible only in its defining package", self.hover_at("PkgToken"))
        self.assertIn("sealed: constructible only in its defining module", self.hover_at("Outcome"))


if __name__ == "__main__":
    unittest.main()

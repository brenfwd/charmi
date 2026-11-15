"""The language server and `f64 in m/s` (decision si-unit-symbols): the program
checks clean without importing std.units, hover prints the unit as written,
and completion after `in` offers the SI symbols."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for
from tests.lsp.test_features import hover_text

PROGRAM = """\
fn speed(d: f64 in m, t: f64 in s) f64 in m/s { d / t }

pub fn main() i32 {
    let v = speed(3.0, 2.0)
    let a: f64 in m/s^2 = v / (f64 in s).from(1.0)
    let _ = a
    0
}
"""


class UnitsSiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("units_si.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        assert cls.c.shutdown_and_exit() == 0

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def labels_at(self, text: str, needle: str, delta: int) -> list[str]:
        self.c.change(self.uri, 2, [{"text": text}])
        line, ch = find(text, needle, 0, delta)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        self.c.change(self.uri, 3, [{"text": PROGRAM}])
        return [i["label"] for i in r["items"]]

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_prints_the_unit_as_written(self):
        self.assertIn("let v: f64 in m/s", self.hover("v = speed"))
        self.assertIn("let a: f64 in m/s^2", self.hover("a: f64"))

    def test_completion_of_symbols_after_in(self):
        text = PROGRAM.replace("let _ = a", "let b: f64 in k")
        labels = self.labels_at(text, "f64 in k", len("f64 in k"))
        self.assertIn("kg", labels)
        self.assertIn("km", labels)
        self.assertIn("N", labels)
        text = PROGRAM.replace("let _ = a", "let b: f64 in kg*m/")
        self.assertIn("s", self.labels_at(text, "kg*m/", len("kg*m/")))
        # `(f64 in m) / x`: the unit ended at its `)`.
        text = PROGRAM.replace("let _ = a", "let c = (f64 in m).from(1.0) / ")
        self.assertNotIn("kg", self.labels_at(text, "(1.0) / ", len("(1.0) / ")))
        # `for x in` is no unit.
        text = PROGRAM.replace("let _ = a", "for x in ")
        self.assertNotIn("kg", self.labels_at(text, "for x in ", len("for x in ")))


if __name__ == "__main__":
    unittest.main()

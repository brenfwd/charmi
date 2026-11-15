"""The language server and `f64 in m/s` (decision si-unit-symbols): the program
checks clean without importing std.units, hover prints the unit as written,
and completion after `in` offers the SI symbols."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for
from tests.lsp.test_features import hover_text

PROGRAM = """\
fn speed(d: f64 in m, t: f64 in s) f64 in m/s { d / t }

@unit_symbol("nmi")
const NauticalMiles = distinct(.additive) f64

fn force(f: f64 in kN, x: f64 in nmi, t: i64 in µs) f64 in kN { f }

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

    def completion(self, text: str, needle: str, delta: int) -> dict:
        self.c.change(self.uri, 2, [{"text": text}])
        line, ch = find(text, needle, 0, delta)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        self.c.change(self.uri, 3, [{"text": PROGRAM}])
        return r

    def labels_at(self, text: str, needle: str, delta: int) -> list[str]:
        return [i["label"] for i in self.completion(text, needle, delta)["items"]]

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_prints_the_unit_as_written(self):
        self.assertIn("let v: f64 in m/s", self.hover("v = speed"))
        self.assertIn("let a: f64 in m/s^2", self.hover("a: f64"))

    def test_hover_on_a_symbol(self):
        m = self.hover("in m,", len("in "))
        self.assertIn("m: std.units.Meters", m)
        k = self.hover("in kN,", len("in "))
        self.assertIn("kN: std.units.Newtons * 1000", k)
        self.assertIn("SI prefix `k` on `N`", k)
        u = self.hover("in µs", len("in "))
        self.assertIn("µs: std.units.Microseconds", u)
        n = self.hover("in nmi", len("in "))
        self.assertIn("const NauticalMiles = distinct(.additive) f64", n)
        self.assertIn('@unit_symbol("nmi")', n)

    def test_unit_values(self):
        text = PROGRAM.replace("let _ = a", "let _ = force(2.0 in kN, 1.0 in nmi, 3 in µs)")
        self.c.change(self.uri, 4, [{"text": text}])
        r = self.c.request("textDocument/hover", self.c.pos(self.uri, *find(text, "2.0 in kN", 0, len("2.0 in "))))
        self.c.change(self.uri, 5, [{"text": PROGRAM}])
        self.assertIn("kN: std.units.Newtons * 1000", hover_text(r))
        text = PROGRAM.replace("let _ = a", "let _ = 3.0 in k")
        self.assertIn("km", self.labels_at(text, "3.0 in k", len("3.0 in k")))

    def test_completion_of_symbols_after_in(self):
        text = PROGRAM.replace("let _ = a", "let b: f64 in k")
        labels = self.labels_at(text, "f64 in k", len("f64 in k"))
        self.assertIn("kg", labels)
        self.assertIn("km", labels)
        self.assertIn("N", labels)
        # The prefixed symbols of the prefix typed (decision si-unit-prefixes):
        # `kN` after `k`, not `MN`; `km` once, from the table.
        self.assertIn("kN", labels)
        self.assertIn("kHz", labels)
        self.assertNotIn("MN", labels)
        self.assertEqual(labels.count("km"), 1)
        self.assertIn("MN", self.labels_at(text.replace("in k", "in M"), "f64 in M", len("f64 in M")))
        # Incomplete, so typing a prefix after `in ` asks again for its symbols.
        text = PROGRAM.replace("let _ = a", "let b: f64 in ")
        self.assertTrue(self.completion(text, "f64 in ", len("f64 in "))["isIncomplete"])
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

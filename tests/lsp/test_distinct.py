"""The language server and `distinct` types (phase 11k, D-1700, D-1701): hover
on the constant names the operator set (and, phase 11l, the niche; units-2, the scale, D-3110) and a derived unit's factors (D-3022),
completion offers `distinct` and the options after `distinct(.`, and the program checks clean."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for
from tests.lsp.test_features import hover_text

PROGRAM = """\
const NodeId = distinct u32
const Meters = distinct(.additive) f64
const EdgeId = distinct(.niche = u32.MAX) u32
const Seconds = distinct(.additive) f64
const Speed = Meters / Seconds
const Millis = distinct(.additive, .scale = Seconds / 1000) i64

fn twice(d: Meters) Meters { d * 2.0 }
fn speed(d: Meters, t: Seconds) Speed { d / t }

pub fn main() i32 {
    let n: NodeId = 3
    let d = twice(1.5)
    let v = speed(d, 2.0)
    let _ = v
    let s = Millis.from(1500).to(Seconds)
    let _ = s
    if n == 3 and d > 2.0 { return 0 }
    1
}
"""


class DistinctTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("distinct.charmi")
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

    def test_hover_names_the_operator_set(self):
        h = self.hover("NodeId = distinct")
        self.assertIn("const NodeId = distinct u32", h)
        self.assertIn("comparison and hashing", h)
        h = self.hover("Meters = distinct")
        self.assertIn("distinct(.additive) f64", h)
        self.assertIn("scaling by the base", h)
        self.assertIn("let n: NodeId", self.hover("n == 3"))

    def test_hover_on_a_derived_unit(self):
        # Units of measure (D-3021, D-3022): the alias's hover shows the product
        # as its factors; a value of the alias type prints the alias by name.
        self.assertIn("const Speed: type = Meters/Seconds", self.hover("Speed = Meters"))
        self.assertIn("let v: Speed", self.hover("v = speed"))

    def test_hover_on_a_niche_type(self):
        h = self.hover("EdgeId = distinct")
        self.assertIn("const EdgeId = distinct(.niche = u32.MAX) u32", h)
        self.assertIn("`?EdgeId` has the size of `EdgeId` (niche)", h)

    def test_hover_on_a_scaled_unit(self):
        # D-3110: the declaration with its scale, and `.to(U)` named.
        h = self.hover("Millis = distinct")
        self.assertIn("const Millis = distinct(.additive, .scale = Seconds / 1000) i64", h)
        self.assertIn("a scaled unit: `x.to(U)` converts it", h)
        self.assertIn("let s: Seconds", self.hover("s = Millis"))

    def test_completion_of_options(self):
        text = PROGRAM.replace("distinct(.additive)", "distinct(.)")
        labels = self.labels_at(text, "distinct(.)", len("distinct(."))
        self.assertEqual(sorted(labels), ["additive", "all", "niche", "scale"])
        self.assertIn("distinct", self.labels_at(PROGRAM, "    1\n", 4))


if __name__ == "__main__":
    unittest.main()

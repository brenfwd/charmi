"""The language server and phase 5.3's vectors (decisions D-319, D-324),
end to end over JSON-RPC: a program using `Vector(4, f32)`, its methods,
`T.lanes`, std.simd, std.arch and std.target publishes no diagnostics (the
server checks for the build default: the host triple and the generic
CPU); hover over `Vector` names the built-in type constructor, over a vector
local its type, over a method its signature, over `.lanes` the reflection
member; opening std/simd.charmi publishes no diagnostics."""

from __future__ import annotations

import os
import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROGRAM = """\
import std.arch
import std.simd
import std.target

const V = Vector(4, f32)

fn dot(a: V, b: V) f32 {
    let prod = a * b
    prod.reduce_add()
}

fn width(comptime T: type) usize { T.lanes }

pub fn main() i32 {
    let a = V.splat(2.0)
    let n = width(V)
    let fast = arch.cpu_has("avx2") or target.has_feature("sse2")
    let xs = [1u8, 2, 3]
    let s = simd.sum_wrapping(u8, &xs)
    let d = dot(a, a)
    if d > 15.0 and n == 4 and s == 6 and (fast or not fast) { 0 } else { 1 }
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class SimdFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("simd.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_vector_constructor(self):
        h = self.hover("Vector(4", 1)
        self.assertIn("fn Vector(comptime N: usize, comptime T: type) type", h)
        self.assertIn("built-in type constructor", h)

    def test_hover_vector_local(self):
        self.assertIn("let prod: Vector(4, f32)", self.hover("prod =", 1))

    def test_hover_method(self):
        h = self.hover("reduce_add", 2)
        self.assertIn("reduce_add() T", h)
        self.assertIn("member of `Vector(4, f32)`", h)
        self.assertIn("no reassociation", h)

    def test_hover_lanes(self):
        h = self.hover("T.lanes", 3)
        self.assertIn("usize = 4", h)
        self.assertIn("reflection member `lanes` of `Vector(4, f32)`", h)

    def test_hover_splat(self):
        h = self.hover("splat", 1)
        self.assertIn("V.splat(x: T) V", h)
        self.assertIn("member of `Vector(4, f32)`", h)

    def test_hover_shadowed_vector_is_the_users(self):
        uri = uri_for("shadow.charmi")
        text = "const Vector = u8\nfn f(x: Vector) Vector { x }\npub fn main() i32 { 0 }\n"
        self.assertEqual(self.c.open(uri, text), [])
        line, ch = find(text, "x: Vector", 0, 4)
        r = self.c.request("textDocument/hover", self.c.pos(uri, line, ch))
        h = hover_text(r)
        self.assertNotIn("built-in type constructor", h)

    def test_complete_vector_methods(self):
        text = PROGRAM.replace("prod.reduce_add()", "prod.re")
        self.c.change(self.uri, 2, [{"text": text}])
        self.c.diagnostics_for(self.uri, 2)
        try:
            line, ch = find(text, "prod.re", 0, len("prod.re"))
            items = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))["items"]
            labels = [i["label"] for i in items]
            self.assertIn("reduce_add", labels)
            self.assertIn("sqrt", labels)
            self.assertNotIn("reduce_add_wrapping", labels)  # an integer method
        finally:
            self.c.change(self.uri, 3, [{"text": PROGRAM}])
            self.c.diagnostics_for(self.uri, 3)

    def test_std_simd_opens_clean(self):
        path = os.path.join(ROOT, "std", "simd.charmi")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        uri = "file://" + path
        self.assertEqual(self.c.open(uri, text), [])


if __name__ == "__main__":
    unittest.main()

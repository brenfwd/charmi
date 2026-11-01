"""The language server and phase 5g's std.math / std.hash (decisions D-267,
D-268, D-269, D-273), end to end over JSON-RPC: hover shows the `///` docs of
`math.isqrt`, `float.sqrt` and `sha256.Sha256.update`; definition opens
std/math.charmi and std/hash/sha256.charmi; completion after `import std.`
lists `math` and `hash`, after `import std.hash.` the seven modules (`hasher` since 5.1c); the
float constants `f64.INF` ... complete and hover as read-only properties;
`bit_cast`, `round_from` and `try_from` complete and hover with their
signatures; opening a std file publishes no diagnostics."""

from __future__ import annotations

import os
import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROGRAM = """\
import std.math
import std.math.float
import std.hash
import std.hash.sha256

fn demo(x: f64, n: u64) f64 {
    let r = math.isqrt(u64, n)
    let s = float.sqrt(x)
    var h = hash.sha256.Sha256.init()
    h.update("abc")
    let m = f64.MAX
    let b = x.bit_cast(u64)
    let t = i32.try_from(x)
    let f = f32.round_from(n)
    let e = f64.EPSILON
    s + m + e
}

pub fn main() i32 { 0 }
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class MathHashFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("math_hash.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def complete(self, old: str, new: str, at: str, version: int) -> list[dict]:
        text = PROGRAM.replace(old, new)
        self.c.change(self.uri, version, [{"text": text}])
        self.c.diagnostics_for(self.uri, version)
        try:
            line, ch = find(text, at, 0, len(at))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            return r["items"]
        finally:
            self.c.change(self.uri, version + 1, [{"text": PROGRAM}])
            self.c.diagnostics_for(self.uri, version + 1)

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_docs_of_std_functions(self):
        h = self.hover("math.isqrt", 6)
        self.assertIn("isqrt", h)
        self.assertIn("integer square root", h)
        h = self.hover("float.sqrt(x)", 7)
        self.assertIn("sqrt", h)
        self.assertIn("square root", h)
        h = self.hover("h.update(", 3)
        self.assertIn("update", h)
        self.assertIn("An empty slice is a no-op", h)

    def test_definition_opens_std_files(self):
        line, ch = find(PROGRAM, "math.isqrt", 0, 6)
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch))
        self.assertEqual(len(r), 1, r)
        self.assertTrue(r[0]["uri"].endswith("/std/math.charmi"), r)
        line, ch = find(PROGRAM, "h.update(", 0, 3)
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch))
        self.assertEqual(len(r), 1, r)
        self.assertTrue(r[0]["uri"].endswith("/std/hash/sha256.charmi"), r)

    def test_completion_after_import_std(self):
        items = self.complete("import std.math\n", "import std.\n", "import std.", 10)
        labels = [i["label"] for i in items]
        self.assertIn("math", labels)
        self.assertIn("hash", labels)
        items = self.complete("import std.hash\n", "import std.hash.\n", "import std.hash.", 20)
        labels = sorted(i["label"] for i in items if i["label"] != "*")
        for m in ("crc32", "fxhash", "hasher", "md5", "sha1", "sha256", "siphash"):
            self.assertIn(m, labels)

    def test_float_constants(self):
        items = {i["label"]: i for i in self.complete("let e = f64.EPSILON", "let e = f64.", "let e = f64.", 30)}
        for m in ("INF", "NAN", "EPSILON", "MAX", "MIN_POSITIVE"):
            self.assertIn(m, items)
        self.assertNotIn("MIN", items)
        self.assertNotIn("BITS", items)
        self.assertIn("try_from", items)
        self.assertIn("round_from", items)
        self.assertIn("f64.round_from(x) F", items["round_from"]["detail"])
        h = self.hover("f64.MAX", 5)
        self.assertIn("f64", h)
        h = self.hover("f64.EPSILON", 5)
        self.assertIn("EPSILON", h)
        self.assertIn("f64", h)
        ints = {i["label"] for i in self.complete("let e = f64.EPSILON", "let e = u32.", "let e = u32.", 40)}
        self.assertNotIn("INF", ints)
        self.assertIn("MAX", ints)
        self.assertIn("try_from", ints)
        self.assertNotIn("round_from", ints)

    def test_numeric_methods(self):
        items = {i["label"]: i for i in self.complete("let b = x.bit_cast(u64)", "let b = x.", "let b = x.", 50)}
        self.assertIn("bit_cast", items)
        self.assertIn("bit_cast(U) U", items["bit_cast"]["detail"])
        self.assertNotIn("checked_add", items)  # x is an f64
        ints = {i["label"] for i in self.complete("let b = x.bit_cast(u64)", "let b = n.", "let b = n.", 60)}
        for m in ("bit_cast", "truncate", "checked_add", "min", "clamp"):
            self.assertIn(m, ints)
        h = self.hover("x.bit_cast(u64)", 3)
        self.assertIn("bit_cast(U) U", h)
        self.assertIn("every bit pattern is valid", h)
        h = self.hover("i32.try_from(x)", 6)
        self.assertIn("try_from(x) ?U", h)


class StdFilesPublishNothingTest(unittest.TestCase):
    def test_opening_std_math_and_hash_files(self):
        c = LspClient()
        try:
            c.initialize()
            for rel in ("std/math.charmi", "std/math/float.charmi", "std/math/libm.charmi", "std/hash.charmi",
                        "std/hash/sha256.charmi", "std/hash/sha1.charmi", "std/hash/md5.charmi",
                        "std/hash/crc32.charmi", "std/hash/siphash.charmi", "std/hash/fxhash.charmi"):
                path = os.path.join(ROOT, rel)
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                self.assertEqual(c.open("file://" + path, text), [], rel)
        finally:
            c.shutdown_and_exit()


if __name__ == "__main__":
    unittest.main()

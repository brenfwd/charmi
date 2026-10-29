"""The language server and comptime (phase 4a, decisions D-135..D-143), end
to end: hovers show the evaluated value of every kind of constant and the
instance a call of a function with comptime parameters resolves to,
completion after `@` offers the builtins, comptime errors carry their frame
labels as related information, and one whose primary span is in another
module is anchored at the evaluation site in this document."""

from __future__ import annotations

import os
import shutil
import tempfile
import textwrap
import unittest
import urllib.parse

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
fn crc_table() [256]u32 {
    var t: [256]u32 = [0] ** 256
    for (i, slot) in (&mut t).enumerate() {
        var c = i.truncate(u32)
        for _ in 0..8 {
            if c & 1 == 1 { c = 0xEDB88320 ^ (c >> 1) } else { c = c >> 1 }
        }
        *slot = c
    }
    t
}

fn fib(n: u64) comptime_int {
    if n < 2 { n as comptime_int } else { fib(n - 1) + fib(n - 2) }
}

const Pair = struct { a: u32, b: bool }

const TABLE: [256]u32 = crc_table()
const F = fib(20)
const P = Pair { a: 3, b: true }
const NAME: []u8 = "charmi"
const MAYBE: ?u32 = Some(7)

fn zeros(comptime n: usize) [n]u8 { [0] ** n }

pub fn main() i32 {
    let z = zeros(4)
    let w = @bit_cast(u32, 1.0f32)
    0
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    c = result["contents"]
    return c["value"] if isinstance(c, dict) else str(c)


class ComptimeFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("comptime.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_only_the_unsafe_bit_cast_is_reported(self):
        self.assertEqual([d["code"] for d in self.diags], ["U001"])

    def test_hover_shows_evaluated_values(self):
        self.assertIn("const TABLE: [256]u32 = [0, 1996959894, 3993919788, 2567524794, ...]", self.hover("TABLE"))
        self.assertIn("const F: comptime_int = 6765", self.hover("F = fib"))
        self.assertIn("const P: Pair = Pair { a: 3, b: true }", self.hover("P = Pair"))
        self.assertIn('const NAME: []u8 = "charmi"', self.hover("NAME"))
        self.assertIn("const MAYBE: ?u32 = Some(7)", self.hover("MAYBE"))

    def test_hover_on_an_instance_call(self):
        h = self.hover("zeros(4)")
        self.assertIn("fn zeros(comptime n: usize = 4) [4]u8", h)
        self.assertIn("instance of `zeros`", h)

    def test_completion_after_at(self):
        line, ch = find(PROGRAM, "bit_cast(u32")
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        labels = [i["label"] for i in r["items"]]
        for name in ("bit_cast", "set_eval_quota", "comptime_alloc", "comptime_free", "comptime_slice"):
            self.assertIn(name, labels)


ERRORS = """\
fn add(a: u32, b: u32) u32 {
    var s = a
    s = s + b
    s
}

const BIG: u32 = {
    let x: u32 = 4000000000
    add(x, 1000000000)
}

pub fn main() i32 { 0 }
"""


class ComptimeDiagnosticsTest(unittest.TestCase):
    def test_frame_labels_are_related_information(self):
        c = LspClient()
        c.initialize()
        try:
            uri = uri_for("comptime_errors.charmi")
            diags = c.open(uri, ERRORS)
            self.assertEqual([d["code"] for d in diags], ["C009"])
            d = diags[0]
            self.assertEqual(d["range"]["start"]["line"], 2)
            msgs = [r["message"] for r in d["relatedInformation"]]
            self.assertIn("evaluating the constant `BIG`", msgs)
            self.assertIn("in this call, evaluated at compile time", msgs)
        finally:
            c.shutdown_and_exit()


FILES = {
    "charmi.toml": '[package]\nname = "ctdemo"\n',
    "src/main.charmi": """\
        import util

        const TOTAL = util.total(5)

        pub fn main() i32 { 0 }
        """,
    "src/util.charmi": """\
        pub fn total(n: u32) u32 {
            let xs = [1u32, 2, 3]
            xs[n as usize]
        }
        """,
}


def uri_of(path: str) -> str:
    return "file://" + urllib.parse.quote(os.path.abspath(path))


class CrossModuleAnchorTest(unittest.TestCase):
    def test_anchored_at_the_evaluation_site(self):
        tmp = tempfile.mkdtemp(prefix="charmi-lsp-ct-")
        texts: dict[str, str] = {}
        for rel, text in FILES.items():
            path = os.path.join(tmp, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            body = textwrap.dedent(text)
            texts[rel] = body
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
        c = LspClient()
        c.initialize()
        try:
            diags = c.open(uri_of(os.path.join(tmp, "src/main.charmi")), texts["src/main.charmi"])
            self.assertEqual([d["code"] for d in diags], ["C009"])
            d = diags[0]
            line, ch = find(texts["src/main.charmi"], "util.total(5)")
            self.assertEqual(d["range"]["start"], {"line": line, "character": ch})
            self.assertIn("util.charmi:3:", d["message"])
            uris = [r["location"]["uri"] for r in d["relatedInformation"]]
            self.assertIn(uri_of(os.path.join(tmp, "src/util.charmi")), uris)
        finally:
            c.shutdown_and_exit()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()


def dag_program(levels: int) -> str:
    """A constant built from ``levels + 1`` nodes, each pointing twice at the
    one below (2^levels paths through 41 nodes)."""
    lines = ["const N = struct { v: u32, l: ?&N, r: ?&N }", "const TOP: N = {",
             "    let n0 = N { v: 0, l: None, r: None }"]
    k = 1
    while k <= levels:
        lines.append(f"    let n{k} = N {{ v: {k}, l: Some(&n{k - 1}), r: Some(&n{k - 1}) }}")
        k += 1
    lines.append(f"    n{levels}")
    lines.append("}")
    lines.append("pub fn main() i32 { 0 }")
    return "\n".join(lines) + "\n"


class SharedDataTest(unittest.TestCase):
    def test_a_dag_constant_is_checked_and_hovered_quickly(self):
        # Shared referents are walked once (decisions D-144): diagnostics are
        # published and the hover answered, with a bounded text.
        text = dag_program(40)
        c = LspClient()
        c.initialize()
        try:
            uri = uri_for("dag.charmi")
            diags = c.open(uri, text)
            self.assertEqual(diags, [])
            line, ch = find(text, "TOP", 0, 0)
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line, ch), timeout=20))
            self.assertIn("const TOP: N = N { v: 40,", h)
            self.assertLess(len(h), 4000)
        finally:
            c.shutdown_and_exit()

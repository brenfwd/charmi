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
        self.assertEqual([d["code"] for d in self.diags], ["F0001"])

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
            self.assertEqual([d["code"] for d in diags], ["C0004"])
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
            self.assertEqual([d["code"] for d in diags], ["C0004"])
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


UNTAKEN = """\
const S = struct { a: u8, b: u16 }
const SCALE: usize = 2

fn each(comptime T: type) usize {
    var n: usize = 0
    comptime for f in T.fields {
        comptime if false { n = n +% SCALE +% f.offset +% typo_in_loop } else { n = n +% f.ty.size }
    }
    n
}

pub fn width(comptime T: type) usize {
    comptime if T.size != 0 { T.size *% SCALE } else { no_such_width(T) }
}

pub fn main() i32 {
    (each(S) +% width(u8) +% width(u32)).truncate(i32)
}
"""


class UntakenComptimeTest(unittest.TestCase):
    """Phase 4i (decisions D-208): an untaken branch inside an unrolled
    `comptime for` resolves with the iteration's loop names bound, and a
    `pub` generic's untaken `else` is resolved by its instances and its
    pre-check -- each unknown name published once, like `charmc check`, and
    the names that resolve linked (definition, references)."""

    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("untaken.charmi")
        cls.diags = cls.c.open(cls.uri, UNTAKEN)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def test_errors_once(self):
        got = sorted((d["code"], d["range"]["start"]["line"], d["range"]["start"]["character"]) for d in self.diags)
        tl, tch = find(UNTAKEN, "typo_in_loop")
        wl, wch = find(UNTAKEN, "no_such_width")
        self.assertEqual(got, sorted([("N0001", tl, tch), ("N0001", wl, wch)]))
        for d in self.diags:
            self.assertNotIn("relatedInformation", d)  # no instance or iteration notes with locations

    def test_names_in_the_unrolled_branch_are_linked(self):
        line, ch = find(UNTAKEN, "SCALE +% f.offset")
        d = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch))
        dl, dch = find(UNTAKEN, "SCALE: usize")
        self.assertEqual(d[0]["range"]["start"], {"line": dl, "character": dch})
        refs = self.c.request("textDocument/references", {**self.c.pos(self.uri, dl, dch),
                                                          "context": {"includeDeclaration": False}})
        gl, _ = find(UNTAKEN, "T.size *% SCALE")
        self.assertEqual(sorted(r["range"]["start"]["line"] for r in refs), sorted([line, gl]))
        nl, nch = find(UNTAKEN, "n +% SCALE")
        h = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, nl, nch + 5)))
        self.assertIn("untaken `comptime if` branch: not type-checked", h)



PICK_TEMPLATE = """\
fn helper2(x: u32) u32 {{ x }}
fn pick(comptime n: u32) u32 {{
    let helper: u32 = 3
    comptime if n == 0 {{ helper2(1) +% helper }} else {{ n }}
}}
pub fn main() i32 {{
    {first}
    {second}
    (a +% b).truncate(i32)
}}
"""


class CheckedElsewhereTest(unittest.TestCase):
    """Phase 4i review (decisions D-208): a branch one instance takes and
    another does not is checked code, so hover shows the names in it
    without the untaken note, whichever instance comes first (the language
    server links one instance's body), and references and rename edit
    each name once (``HProgram.untaken_checked``)."""

    def check_order(self, first: str, second: str, name: str) -> None:
        text = PICK_TEMPLATE.format(first=first, second=second)
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for(name)
            diags = c.open(uri, text)
            self.assertEqual(diags, [])
            for needle, want in (("helper2(1)", "fn helper2(x: u32) u32"), ("helper }", "let helper: u32")):
                line, ch = find(text, needle)
                h = hover_text(c.request("textDocument/hover", c.pos(uri, line, ch)))
                self.assertIn(want, h)
                self.assertNotIn("untaken", h)
            dl, dch = find(text, "helper2(x")
            refs = c.request("textDocument/references", {**c.pos(uri, dl, dch),
                                                        "context": {"includeDeclaration": True}})
            ul, uch = find(text, "helper2(1)")
            self.assertEqual(sorted((r["range"]["start"]["line"], r["range"]["start"]["character"]) for r in refs),
                             [(dl, dch), (ul, uch)])
            ed = c.request("textDocument/rename", {**c.pos(uri, ul, uch), "newName": "zz"})
            self.assertEqual(len(ed["changes"][uri]), 2)
        finally:
            code = c.shutdown_and_exit()
            self.assertEqual(code, 0)

    def test_untaking_instance_first(self):
        self.check_order("let a = pick(1)", "let b = pick(0)", "elsewhere1.charmi")

    def test_taking_instance_first(self):
        self.check_order("let b = pick(0)", "let a = pick(1)", "elsewhere2.charmi")

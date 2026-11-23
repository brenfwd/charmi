"""Language features, end to end: the server runs as a subprocess and every
request goes through real JSON-RPC (didOpen -> publishDiagnostics, hover,
definition, documentSymbol, completion, references, rename, ...)."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
import urllib.parse

from tests.lsp.lsp_client import ROOT, LspClient, ResponseError, find, uri_for

PROGRAM = """\
/// A plain 2D point.
const Point = struct {
    /// Horizontal coordinate.
    x: i32,
    y: i32,

    fn sum(self: &Self) i32 { self.x +% self.y }

    fn origin() Point { Point { x: 0, y: 0 } }
}

/// A ticket that must be redeemed exactly once.
const Ticket = linear struct {
    id: i32,

    pub fn new(id: i32) Ticket { Ticket { id } }

    pub fn redeem(self: Ticket) i32 {
        let Ticket { id } = self
        id
    }
}

const LIMIT: i32 = 10

/// Adds two numbers, wrapping on overflow.
fn add(a: i32, b: i32) i32 {
    a +% b
}

pub fn main() i32 {
    let p = Point { x: 1, y: 2 }
    let total = add(p.x, LIMIT)
    let t = Ticket.new(total)
    let s = p.sum()
    t.redeem() +% s
}
"""

LEAK = """\
const Ticket = linear struct {
    id: i32,

    pub fn new(id: i32) Ticket { Ticket { id: id } }
}

pub fn main() i32 {
    let t = Ticket.new(7)
    0
}
"""

BROKEN = """\
const Point = struct {
    x: i32,
}

fn helper(p: Point) i32 {
    p.x
}

fn broken() i32 {
    let a = (1 +
}

pub fn main() i32 {
    let q = Point { x: 3 }
    helper(q)
}
"""


def apply_edits(text: str, edits: list[dict]) -> str:
    """``text`` with the LSP ``TextEdit``s applied (ASCII-only text)."""
    lines = text.split("\n")
    offs = []
    acc = 0
    for ln in lines:
        offs.append(acc)
        acc += len(ln) + 1

    def off(p):
        return offs[p["line"]] + p["character"]
    for e in sorted(edits, key=lambda e: off(e["range"]["start"]), reverse=True):
        s = off(e["range"]["start"])
        t = off(e["range"]["end"])
        text = text[:s] + e["newText"] + text[t:]
    return text


def hover_text(result) -> str:
    if result is None:
        return ""
    c = result["contents"]
    return c["value"] if isinstance(c, dict) else str(c)


class FeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("program.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def at(self, needle, nth=0, delta=0):
        line, ch = find(PROGRAM, needle, nth, delta)
        return self.c.pos(self.uri, line, ch)

    def hover(self, needle, nth=0, delta=0) -> str:
        return hover_text(self.c.request("textDocument/hover", self.at(needle, nth, delta)))

    def definition(self, needle, nth=0, delta=0):
        r = self.c.request("textDocument/definition", self.at(needle, nth, delta))
        self.assertEqual(len(r), 1, r)
        self.assertEqual(r[0]["uri"], self.uri)
        return r[0]["range"]

    def range_of(self, needle, nth=0, delta=0, length=None):
        line, ch = find(PROGRAM, needle, nth, delta)
        n = len(needle) - delta if length is None else length
        return {"start": {"line": line, "character": ch}, "end": {"line": line, "character": ch + n}}

    # -- diagnostics --------------------------------------------------------

    def test_clean_program_has_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    # -- hover --------------------------------------------------------------------

    def test_hover_struct_with_kind_and_doc(self):
        h = self.hover("Point = struct")
        self.assertIn("const Point = struct {", h)
        self.assertIn("x: i32,", h)
        self.assertIn("kind: **free**", h)
        self.assertIn("A plain 2D point.", h)
        h = self.hover("Ticket = linear")
        self.assertIn("const Ticket = linear struct {", h)
        self.assertIn("kind: **linear**", h)
        self.assertIn("redeemed exactly once", h)

    def test_hover_function_signature_and_doc(self):
        h = self.hover("add(p.x")
        self.assertIn("fn add(a: i32, b: i32) i32", h)
        self.assertIn("Adds two numbers", h)
        h = self.hover("sum()")
        self.assertIn("fn sum(self: &Point) i32", h)
        self.assertIn("method of `Point`", h)
        h = self.hover("new(total)")
        self.assertIn("pub fn new(id: i32) Ticket", h)

    def test_hover_local_types_from_hir(self):
        self.assertIn("let p: Point", self.hover("p.x"))
        self.assertIn("let total: i32", self.hover("total)"))
        h = self.hover("t.redeem")
        self.assertIn("let t: Ticket", h)
        self.assertIn("linear value", h)
        self.assertIn("self: &Point", self.hover("self.x"))

    def test_hover_field_const_and_expression(self):
        h = self.hover("x, LIMIT", delta=0)
        self.assertIn("Point.x: i32", h)
        self.assertIn("Horizontal coordinate.", h)
        self.assertIn("const LIMIT: i32 = 10", self.hover("LIMIT)"))
        # An operator: the type of the innermost HIR expression.
        r = self.c.request("textDocument/hover", self.at("+% s\n"))
        self.assertIn("i32", hover_text(r))
        self.assertEqual(r["range"]["start"]["line"], find(PROGRAM, "t.redeem() +% s")[0])

    def test_hover_primitive_and_nothing(self):
        self.assertIn("32-bit signed integer", self.hover("i32 {\n    a +%"))
        r = self.c.request("textDocument/hover", self.c.pos(self.uri, 11, 0))  # blank line
        self.assertIsNone(r)

    # -- definition -----------------------------------------------------------

    def test_definition_local_and_param(self):
        self.assertEqual(self.definition("p.sum"), self.range_of("p = Point", length=1))
        self.assertEqual(self.definition("a +% b"), self.range_of("a: i32, b", length=1))
        self.assertEqual(self.definition("id\n    }"), self.range_of("id } = self", length=2))

    def test_definition_items(self):
        self.assertEqual(self.definition("add(p.x"), self.range_of("add(a", length=3))
        self.assertEqual(self.definition("Point { x: 1"), self.range_of("Point = struct", length=5))
        self.assertEqual(self.definition("LIMIT)"), self.range_of("LIMIT: i32", length=5))
        self.assertEqual(self.definition("Ticket.new"), self.range_of("Ticket = linear", length=6))
        self.assertEqual(self.definition("Self) i32"), self.range_of("Point = struct", length=5))

    def test_definition_fields_and_methods(self):
        x_decl = self.range_of("x: i32", length=1)
        self.assertEqual(self.definition("x, LIMIT"), x_decl)
        self.assertEqual(self.definition("x +% self"), x_decl)
        self.assertEqual(self.definition("x: 1"), x_decl)
        self.assertEqual(self.definition("sum()"), self.range_of("sum(self", length=3))
        self.assertEqual(self.definition("new(total)"), self.range_of("new(id", length=3))
        self.assertEqual(self.definition("redeem() +%"), self.range_of("redeem(self", length=6))

    def test_definition_nothing(self):
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, 11, 0))
        self.assertEqual(r, [])

    # -- symbols -------------------------------------------------------------

    def test_document_symbols_hierarchical(self):
        syms = self.c.request("textDocument/documentSymbol", {"textDocument": {"uri": self.uri}})
        names = [(s["name"], s["kind"]) for s in syms]
        self.assertEqual(names, [("Point", 23), ("Ticket", 23), ("LIMIT", 14), ("add", 12), ("main", 12)])
        point = syms[0]
        kids = [(k["name"], k["kind"]) for k in point["children"]]
        self.assertEqual(kids, [("x", 8), ("y", 8), ("sum", 6), ("origin", 12)])
        self.assertEqual(point["selectionRange"], self.range_of("Point = struct", length=5))
        self.assertEqual(point["range"]["start"], {"line": 1, "character": 0})
        self.assertIn("linear", syms[1]["detail"])
        self.assertEqual(syms[3]["detail"], "(a: i32, b: i32) i32")

    def test_semantic_tokens(self):
        legend_caps = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})
        data = legend_caps["data"]
        self.assertEqual(len(data) % 5, 0)
        types = ["namespace", "type", "struct", "enum", "parameter", "variable", "property",
                 "enumMember", "function", "method", "operator", "typeParameter"]
        mods = ["declaration", "readonly", "linear", "mutable"]
        toks = {}
        line = ch = 0
        lines = PROGRAM.split("\n")
        for i in range(0, len(data), 5):
            dl, dc, n, t, m = data[i:i + 5]
            line += dl
            ch = ch + dc if dl == 0 else dc
            word = lines[line][ch:ch + n]
            names = {mods[b] for b in range(len(mods)) if m & (1 << b)}
            toks.setdefault(word, []).append((line, types[t], names))
        self.assertEqual(toks["Ticket"][0], (12, "struct", {"declaration", "linear"}))
        self.assertEqual(toks["Point"][0], (1, "struct", {"declaration"}))
        self.assertIn((33, "variable", {"declaration", "readonly", "linear"}), toks["t"])
        self.assertIn((34, "method", set()), toks["sum"])
        self.assertIn((3, "property", {"declaration"}), toks["x"])
        self.assertIn((26, "parameter", {"declaration", "readonly"}), toks["a"])

    def test_coalesce_hover_and_semantic_token(self):
        # Phase 2.2 (decisions D-111), end to end over JSON-RPC.
        text = PROGRAM.replace("    let s = p.sum()\n", "    let s = Some(p.sum()) ?? LIMIT\n")
        try:
            self.c.change(self.uri, self.version_bump(), [{"text": text}])
            line, ch = find(text, "?? LIMIT")
            h = self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch + 1))
            self.assertIn("?i32 ?? i32", hover_text(h))
            self.assertIn("result: `i32`", hover_text(h))
            self.assertEqual(h["range"], {"start": {"line": line, "character": ch},
                                          "end": {"line": line, "character": ch + 2}})
            data = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})["data"]
            ops = []
            tl = tc = 0
            for i in range(0, len(data), 5):
                dl, dc, n, t, _m = data[i:i + 5]
                tl += dl
                tc = tc + dc if dl == 0 else dc
                if t == 10:  # "operator" in the legend
                    ops.append((tl, tc, n))
            self.assertEqual(ops, [(line, ch, 2)])
        finally:
            self.restore()

    def test_pub_mut_field_hover(self):
        # Phase 11j (decisions D-1690): hover on a `pub mut` field and the struct summary show `pub mut`.
        text = PROGRAM.replace("    id: i32,\n\n    pub fn new", "    pub mut id: i32,\n\n    pub fn new")
        try:
            version = self.version_bump()
            self.c.change(self.uri, version, [{"text": text}])
            self.assertEqual(self.c.diagnostics_for(self.uri, version), [])
            line, ch = find(text, "id: i32,\n\n    pub fn new")
            h = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))
            self.assertIn("pub mut Ticket.id: i32", h)
            line, ch = find(text, "Ticket = linear")
            h = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))
            self.assertIn("pub mut id: i32,", h)
        finally:
            self.restore()

    def test_pipeline_hover_definition_and_semantic_tokens(self):
        # Phase 2.3 (decisions D-133), end to end over JSON-RPC.
        text = PROGRAM.replace("    let s = p.sum()\n", "    let s = p |> _.sum() |> add(_, _)\n")
        try:
            version = self.version_bump()
            self.c.change(self.uri, version, [{"text": text}])
            self.assertEqual(self.c.diagnostics_for(self.uri, version), [])
            line, ch = find(text, "|> add")
            h = self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch))
            self.assertIn("i32 |> i32", hover_text(h))
            self.assertEqual(h["range"], {"start": {"line": line, "character": ch},
                                          "end": {"line": line, "character": ch + 2}})
            uline, uch = find(text, "_.sum")
            h = self.c.request("textDocument/hover", self.c.pos(self.uri, uline, uch))
            self.assertIn("_: Point", hover_text(h))
            d = self.c.request("textDocument/definition", self.c.pos(self.uri, uline, uch))
            pline, pch = find(text, "p |> _.sum")
            self.assertEqual(d[0]["range"], {"start": {"line": pline, "character": pch},
                                             "end": {"line": pline, "character": pch + 1}})
            aline, ach = find(text, "add(_, _)")
            hl = self.c.request("textDocument/documentHighlight", self.c.pos(self.uri, aline, ach + 4))
            self.assertEqual([r["range"]["start"]["character"] for r in hl], [ach + 4, ach + 7])
            data = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})["data"]
            ops = []
            tl = tc = 0
            for i in range(0, len(data), 5):
                dl, dc, n, t, _m = data[i:i + 5]
                tl += dl
                tc = tc + dc if dl == 0 else dc
                if t == 10:  # "operator" in the legend
                    ops.append((tl, tc, n))
            self.assertEqual(ops, [(pline, pch + 2, 2), (line, ch, 2)])
        finally:
            self.restore()

    # -- completion ---------------------------------------------------------

    def completion_at(self, text, needle, delta):
        """Replace the document with ``text`` and complete at needle+delta."""
        self.c.change(self.uri, self.version_bump(), [{"text": text}])
        line, ch = find(text, needle, 0, delta)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        items = r["items"] if isinstance(r, dict) else r
        return {i["label"]: i for i in items}

    _version = [10]

    def version_bump(self):
        self._version[0] += 1
        return self._version[0]

    def restore(self):
        self.c.change(self.uri, self.version_bump(), [{"text": PROGRAM}])

    def test_completion_scope(self):
        try:
            text = PROGRAM.replace("    t.redeem() +% s\n", "    let z = to\n    t.redeem() +% s\n")
            items = self.completion_at(text, "let z = to", len("let z = to"))
            for want in ("p", "total", "t", "s", "Point", "Ticket", "add", "LIMIT", "main",
                         "let", "while", "linear", "i32"):
                self.assertIn(want, items)
            self.assertNotIn("id", items)  # not in scope here
            self.assertNotIn("a", items)
            self.assertEqual(items["p"]["kind"], 6)
            self.assertEqual(items["p"]["detail"], "Point")
            self.assertEqual(items["add"]["kind"], 3)
            self.assertEqual(items["Point"]["kind"], 22)
            self.assertEqual(items["let"]["kind"], 14)
        finally:
            self.restore()

    def test_completion_members_after_dot(self):
        try:
            text = PROGRAM.replace("    t.redeem() +% s\n", "    p.\n    t.redeem() +% s\n")
            items = self.completion_at(text, "    p.\n", 6)
            self.assertEqual(sorted(items), ["sum", "x", "y"])
            self.assertEqual(items["x"]["kind"], 5)
            self.assertEqual(items["x"]["detail"], "i32")
            self.assertEqual(items["sum"]["kind"], 2)
            text = PROGRAM.replace("    t.redeem() +% s\n", "    let w = t.\n    t.redeem() +% s\n")
            items = self.completion_at(text, "let w = t.\n", len("let w = t."))
            self.assertEqual(sorted(items), ["id", "redeem"])
            text = PROGRAM.replace("    t.redeem() +% s\n", "    Ticket.\n    t.redeem() +% s\n")
            items = self.completion_at(text, "Ticket.\n", 7)
            # The associated fns, then the reflection members (phase 4c, D-154;
            # `send` / `sync` phase 6d, D-350).
            self.assertEqual(sorted(items), sorted(["new", "redeem", "linear", "view", "size", "align", "name",
                                                    "kind_of", "fields", "variants", "decls", "has", "copyable",
                                                    "send", "sync"]))
            self.assertLess(items["new"]["sortText"], items["size"]["sortText"])
            text = PROGRAM.replace("self.x +% self.y", "self.x +% self.")
            items = self.completion_at(text, "self.x +% self.", len("self.x +% self."))
            self.assertIn("y", items)
            # Inside a comment: nothing.
            text = PROGRAM.replace("/// Adds two", "/// p. Adds two")
            items = self.completion_at(text, "/// p.", 6)
            self.assertEqual(items, {})
        finally:
            self.restore()

    # -- references / rename / highlight ------------------------------------

    def test_references(self):
        refs = self.c.request("textDocument/references", {**self.at("add(p.x"),
                                                          "context": {"includeDeclaration": True}})
        self.assertEqual(sorted(r["range"]["start"]["line"] for r in refs), [26, 32])
        refs = self.c.request("textDocument/references", {**self.at("p = Point"),
                                                          "context": {"includeDeclaration": False}})
        self.assertEqual(len(refs), 2)  # p.x, p.sum()
        refs = self.c.request("textDocument/references", {**self.at("x: i32"),
                                                          "context": {"includeDeclaration": True}})
        self.assertEqual(len(refs), 5)  # decl, self.x, x: 0, x: 1, p.x

    def test_highlight(self):
        hl = self.c.request("textDocument/documentHighlight", self.at("total)"))
        self.assertEqual(len(hl), 2)  # `let total` (write) and the use (read)
        self.assertEqual(sorted(h["kind"] for h in hl), [2, 3])

    def apply(self, text, edits):
        lines = text.split("\n")
        offs = []
        acc = 0
        for ln in lines:
            offs.append(acc)
            acc += len(ln) + 1

        def off(p):
            return offs[p["line"]] + p["character"]  # ASCII-only program
        for e in sorted(edits, key=lambda e: off(e["range"]["start"]), reverse=True):
            s = off(e["range"]["start"])
            t = off(e["range"]["end"])
            text = text[:s] + e["newText"] + text[t:]
        return text

    def test_rename_local_and_item(self):
        prep = self.c.request("textDocument/prepareRename", self.at("p.sum"))
        self.assertEqual(prep["placeholder"], "p")
        edit = self.c.request("textDocument/rename", {**self.at("p.sum"), "newName": "pt"})
        edits = edit["changes"][self.uri]
        self.assertEqual(len(edits), 3)
        new = self.apply(PROGRAM, edits)
        self.assertIn("let pt = Point", new)
        self.assertIn("add(pt.x, LIMIT)", new)
        edit = self.c.request("textDocument/rename", {**self.at("Point = struct"), "newName": "Vec2"})
        new = self.apply(PROGRAM, edit["changes"][self.uri])
        self.assertNotIn("Point", new)
        self.assertIn("fn sum(self: &Self)", new)  # `Self` is left alone
        self.assertIn("let p = Vec2 { x: 1, y: 2 }", new)

    def test_rename_field_with_shorthand_compiles(self):
        edit = self.c.request("textDocument/rename", {**self.at("id: i32"), "newName": "serial"})
        new = self.apply(PROGRAM, edit["changes"][self.uri])
        self.assertIn("Ticket { serial: id }", new)
        self.assertIn("let Ticket { serial: id } = self", new)
        try:
            self.c.change(self.uri, self.version_bump(), [{"text": new}])
            v = self._version[0]
            self.assertEqual(self.c.request("textDocument/documentSymbol",
                                            {"textDocument": {"uri": self.uri}})[1]["children"][0]["name"],
                             "serial")
            self.assertEqual(self.c.diagnostics_for(self.uri, v), [])
        finally:
            self.restore()
        # Renaming the parameter `id` of `new` expands the other half.
        edit = self.c.request("textDocument/rename", {**self.at("id: i32) Ticket"), "newName": "n"})
        new = self.apply(PROGRAM, edit["changes"][self.uri])
        self.assertIn("pub fn new(n: i32) Ticket { Ticket { id: n } }", new)

    def test_rename_rejects_bad_names(self):
        for bad in ("while", "1x", "i32", "a-b"):
            with self.assertRaises(ResponseError) as cm:
                self.c.request("textDocument/rename", {**self.at("p.sum"), "newName": bad})
            self.assertEqual(cm.exception.code, -32803)  # RequestFailed, with the reason
            self.assertIn(bad, cm.exception.message)
        self.assertIsNone(self.c.request("textDocument/prepareRename", self.at("self.x")))
        self.assertIsNone(self.c.request("textDocument/prepareRename", self.c.pos(self.uri, 11, 0)))


class DiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.c = LspClient()
        self.c.initialize()

    def tearDown(self):
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_l0001_with_range_and_related_information(self):
        uri = uri_for("leak.charmi")
        diags = self.c.open(uri, LEAK)
        self.assertEqual(len(diags), 1, diags)
        d = diags[0]
        self.assertEqual(d["code"], "L0001")
        self.assertEqual(d["severity"], 1)
        self.assertEqual(d["source"], "charmc")
        self.assertIn("`t`", d["message"])
        # Primary span: the `}` closing main's body (line 10, column 1).
        self.assertEqual(d["range"], {"start": {"line": 9, "character": 0}, "end": {"line": 9, "character": 1}})
        rel = d["relatedInformation"]
        self.assertEqual(rel[0]["location"]["uri"], uri)
        self.assertEqual(rel[0]["location"]["range"]["start"], {"line": 7, "character": 8})
        self.assertIn("created here", rel[0]["message"])

    def test_generic_precheck_and_instance_notes(self):
        # Phase 4b (decisions D-148..D-150): L0006, T0304 and the instance
        # notes are published as `charmc check` reports them.
        text = "pub fn keep(comptime T: type, a: T, b: T) T { a }\npub fn main() i32 { 0 }\n"
        diags = self.c.open(uri_for("generic.charmi"), text)
        self.assertEqual([d["code"] for d in diags], ["L0006"], diags)
        self.assertIn("`keep` fails the linear pre-check (L0001)", diags[0]["message"])
        self.assertIn("pre-checked with `T` linear", [r["message"] for r in diags[0]["relatedInformation"]])
        text = (LEAK.replace("pub fn main() i32 {",
                             "fn dup(comptime T: type, x: T) (T, T) {\n    comptime assert_free(T)\n    (x, x)\n}\n"
                             "pub fn main() i32 {\n    let d = dup(Ticket, Ticket.new(1))"))
        diags = self.c.open(uri_for("generic2.charmi"), text)
        self.assertEqual([d["code"] for d in diags], ["T0304"], diags)
        self.assertIn("in the instance `dup(T = Ticket)`", diags[0]["message"])
        self.assertIn("required free by this `assert_free`", [r["message"] for r in diags[0]["relatedInformation"]])

    def test_syntax_and_name_errors(self):
        uri = uri_for("errors.charmi")
        diags = self.c.open(uri, "pub fn main() i32 {\n    let = 5\n    0\n}\n")
        self.assertEqual([d["code"] for d in diags], ["S0001"])
        self.assertEqual(diags[0]["range"]["start"]["line"], 1)
        diags = self.c.open(uri_for("n0001.charmi"), "pub fn main() i32 {\n    nope +% 1\n}\n")
        self.assertEqual([d["code"] for d in diags], ["N0001"])
        self.assertEqual(diags[0]["range"], {"start": {"line": 1, "character": 4},
                                             "end": {"line": 1, "character": 8}})

    def test_utf16_positions(self):
        uri = uri_for("utf16.charmi")
        text = ("pub fn main() i32 {\n"
                "    let c: u32 = '😀' +% nope\n"
                "    0\n"
                "}\n")
        diags = self.c.open(uri, text)
        self.assertEqual([d["code"] for d in diags], ["N0001"])
        # `nope` starts after the emoji (2 UTF-16 code units, 1 code point).
        line, ch = find(text, "nope")
        self.assertEqual(ch, 25)
        self.assertEqual(diags[0]["range"], {"start": {"line": 1, "character": ch},
                                             "end": {"line": 1, "character": ch + 4}})
        # Incremental edit addressed in UTF-16 units: replace `nope` with `c2`
        # after declaring c2 -- positions after the emoji must line up.
        self.c.change(uri, 2, [{"range": {"start": {"line": 1, "character": ch},
                                          "end": {"line": 1, "character": ch + 4}}, "text": "k"},
                               {"range": {"start": {"line": 1, "character": 0},
                                          "end": {"line": 1, "character": 0}},
                                "text": "    let k: u32 = 1\n"}])
        self.assertEqual(self.c.diagnostics_for(uri, 2), [])
        # Hover and definition on `k` after the emoji.
        h = self.c.request("textDocument/hover", self.c.pos(uri, 2, ch))
        self.assertIn("let k: u32", hover_text(h))
        self.assertEqual(h["range"], {"start": {"line": 2, "character": ch},
                                      "end": {"line": 2, "character": ch + 1}})
        r = self.c.request("textDocument/definition", self.c.pos(uri, 2, ch))
        self.assertEqual(r[0]["range"]["start"], {"line": 1, "character": 8})

    def test_debounce_coalesces_changes(self):
        c2 = LspClient()
        try:
            c2.initialize(options={})  # default delay (~200 ms)
            uri = uri_for("debounce.charmi")
            c2.open(uri, "pub fn main() i32 { 0 }\n")
            for v in (2, 3, 4):
                c2.change(uri, v, [{"text": f"pub fn main() i32 {{ nope{v} }}\n"}])
            # the first publish already holds the last text (nope4): the earlier versions were coalesced
            diags = c2.diagnostics_for(uri)
            self.assertEqual([d["code"] for d in diags], ["N0001"])
            self.assertIn("nope4", diags[0]["message"])
            c2.sync()
            stale = [n for n in c2.notifications if n.get("method") == "textDocument/publishDiagnostics"]
            self.assertEqual(stale, [])
            self.assertEqual(c2.shutdown_and_exit(), 0)
        finally:
            c2.close()

    def test_did_save_analyzes_immediately(self):
        c2 = LspClient()
        try:
            c2.initialize(options={"diagnosticsDelayMs": 30000})  # debounce effectively off
            uri = uri_for("save.charmi")
            self.assertEqual(c2.open(uri, "pub fn main() i32 { 0 }\n"), [])
            c2.change(uri, 2, [{"text": "pub fn main() i32 { missing }\n"}])
            # With the 30 s debounce the publish below can only come from the save.
            c2.notify("textDocument/didSave", {"textDocument": {"uri": uri}})
            diags = c2.diagnostics_for(uri, 2, timeout=10)
            self.assertEqual([d["code"] for d in diags], ["N0001"])
            # didSave with `text` (includeText clients) replaces the content.
            c2.notify("textDocument/didSave", {"textDocument": {"uri": uri},
                                               "text": "pub fn main() i32 { 1 }\n"})
            self.assertEqual(c2.diagnostics_for(uri, timeout=10), [])
            # A request on a stale document analyzes it first (and publishes).
            c2.change(uri, 3, [{"text": "pub fn main() i32 { gone }\n"}])
            h = c2.request("textDocument/hover", c2.pos(uri, 0, 21))
            self.assertIsNone(h)
            self.assertEqual([d["code"] for d in c2.diagnostics_for(uri, 3, timeout=10)], ["N0001"])
            self.assertEqual(c2.shutdown_and_exit(), 0)
        finally:
            c2.close()

    def test_partially_broken_file(self):
        uri = uri_for("broken.charmi")
        diags = self.c.open(uri, BROKEN)
        self.assertTrue(diags)
        self.assertTrue(all(d["code"].startswith("S") for d in diags), diags)
        syms = self.c.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
        names = [s["name"] for s in syms]
        for want in ("Point", "helper", "main"):
            self.assertIn(want, names)
        line, ch = find(BROKEN, "helper(q)")
        r = self.c.request("textDocument/definition", self.c.pos(uri, line, ch))
        self.assertEqual(r[0]["range"]["start"], {"line": 4, "character": 3})
        line, ch = find(BROKEN, "q)")
        r = self.c.request("textDocument/definition", self.c.pos(uri, line, ch))
        self.assertEqual(r[0]["range"]["start"]["line"], 13)
        line, ch = find(BROKEN, "x\n}")
        r = self.c.request("textDocument/definition", self.c.pos(uri, line, ch))
        self.assertEqual(r[0]["range"]["start"], {"line": 1, "character": 4})
        h = self.c.request("textDocument/hover", self.c.pos(uri, line, ch))
        self.assertIn("Point.x: i32", hover_text(h))

    def test_flat_symbols_for_old_clients(self):
        c2 = LspClient()
        try:
            c2.initialize(capabilities={"textDocument": {"documentSymbol": {}}})
            uri = uri_for("flat.charmi")
            c2.open(uri, PROGRAM)
            syms = c2.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
            self.assertIn("location", syms[0])
            pairs = [(s["name"], s.get("containerName")) for s in syms]
            self.assertIn(("x", "Point"), pairs)
            self.assertIn(("main", None), pairs)
            self.assertEqual(c2.shutdown_and_exit(), 0)
        finally:
            c2.close()


ITEMS = """\
import std.io

extern "c" {
    /// C's printf.
    fn printf(fmt: *u8, ...) i32
    fn abs(x: i32) i32
}

const Color = enum(u8) {
    Red,
    Green,

    fn is_red(self: Color) bool { true }
}

const Pair = struct { a: i32, b: i32 }

const MAX = 3

test "pairs" {
    let p = Pair { a: 1, b: 2 }
}

pub fn main() i32 { 0 }
"""


class ItemSymbolsTest(unittest.TestCase):
    """Items that sema rejects or does not support yet (imports, tests, enums
    before phase 2b) still appear as symbols (from the AST)."""

    def test_symbols_for_all_item_kinds(self):
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("items.charmi")
            c.open(uri, ITEMS)
            syms = c.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
            top = [(s["name"], s["kind"]) for s in syms]
            self.assertEqual(top, [("io", 2), ('extern "c"', 3), ("Color", 10), ("Pair", 23),
                                   ("MAX", 14), ('test "pairs"', 24), ("main", 12)])
            ext = syms[1]
            self.assertEqual([(k["name"], k["kind"]) for k in ext["children"]], [("printf", 12), ("abs", 12)])
            self.assertEqual(ext["children"][0]["detail"], "(fmt: *u8, ...) i32")
            color = syms[2]
            self.assertEqual([(k["name"], k["kind"]) for k in color["children"]],
                             [("Red", 22), ("Green", 22), ("is_red", 6)])
            line, ch = find(ITEMS, "printf(fmt")
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line, ch)))
            self.assertIn('extern "c" fn printf(fmt: *u8, ...) i32', h)
            self.assertIn("C's printf.", h)
            line, ch = find(ITEMS, "io")
            self.assertIsNone(c.request("textDocument/prepareRename", c.pos(uri, line, ch)))
            line, ch = find(ITEMS, "Pair { a")
            r = c.request("textDocument/definition", c.pos(uri, line, ch))
            self.assertEqual(r[0]["range"]["start"], {"line": 15, "character": 6})
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()


class TypingSimulationTest(unittest.TestCase):
    """Type PROGRAM into an empty document in small incremental edits, with
    hover/completion/symbol requests in between (most intermediate states do
    not parse).  Every request must succeed and the server log must show no
    handler failure."""

    def test_type_program(self):
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("typing.charmi")
            c.open(uri, "")
            text = ""
            version = 1
            step = 11
            while len(text) < len(PROGRAM):
                chunk = PROGRAM[len(text):len(text) + step]
                line = text.count("\n")
                ch = len(text) - (text.rfind("\n") + 1)
                version += 1
                c.change(uri, version, [{"range": {"start": {"line": line, "character": ch},
                                                   "end": {"line": line, "character": ch}},
                                         "text": chunk}])
                text += chunk
                line = text.count("\n")
                ch = len(text) - (text.rfind("\n") + 1)
                c.request("textDocument/hover", c.pos(uri, line, max(0, ch - 1)))
                r = c.request("textDocument/completion", c.pos(uri, line, ch))
                self.assertIn("items", r)
                c.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
                c.request("textDocument/definition", c.pos(uri, line, max(0, ch - 2)))
            self.assertEqual(c.diagnostics_for(uri, version), [])
            syms = c.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
            self.assertEqual([s["name"] for s in syms], ["Point", "Ticket", "LIMIT", "add", "main"])
            self.assertEqual(c.shutdown_and_exit(), 0)
            log = "".join(c.stderr_lines)
            self.assertNotIn("failed", log)
            self.assertNotIn("Traceback", log)
        finally:
            c.close()


class CompilerFailureTest(unittest.TestCase):
    """A failure inside a compiler stage is an I0001 diagnostic; the
    server survives and the AST index still answers."""

    def test_injected_sema_crash(self):
        c = LspClient(env={"CHARMI_LSP_INJECT_FAULT": "sema"})
        try:
            c.initialize()
            uri = uri_for("crash.charmi")
            diags = c.open(uri, PROGRAM)
            self.assertEqual([d["code"] for d in diags], ["I0001"])
            self.assertIn("internal compiler error in stage `sema`", diags[0]["message"])
            self.assertIn("fault injected", diags[0]["message"])
            log = c.wait_notification("window/logMessage",
                                      lambda p: p["type"] == 1 and "compiler failure" in p["message"])
            # charmc has no Python traceback: the log carries the I0001 text (D-1470).
            self.assertIn("internal compiler error in stage `sema`", log["message"])
            self.assertIn("fault injected", log["message"])
            line, ch = find(PROGRAM, "add(p.x")
            r = c.request("textDocument/definition", c.pos(uri, line, ch))
            self.assertEqual(r[0]["range"]["start"]["line"], 26)
            line, ch = find(PROGRAM, "x, LIMIT")
            r = c.request("textDocument/definition", c.pos(uri, line, ch))
            self.assertEqual(r[0]["range"]["start"], {"line": 3, "character": 4})
            h = c.request("textDocument/hover", c.pos(uri, line, ch))
            self.assertIn("Point.x: i32", hover_text(h))
            line, ch = find(PROGRAM, "t.redeem")
            self.assertIn("redeem", [i["label"] for i in c.request(
                "textDocument/completion", c.pos(uri, line, ch + 2))["items"]])
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()

    def test_injected_parse_crash(self):
        c = LspClient(env={"CHARMI_LSP_INJECT_FAULT": "parse"})
        try:
            c.initialize()
            uri = uri_for("crash2.charmi")
            diags = c.open(uri, PROGRAM)
            self.assertEqual([d["code"] for d in diags], ["I0001"])
            self.assertEqual(c.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}}), [])
            self.assertIsNone(c.request("textDocument/hover", c.pos(uri, 1, 7)))
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()


REFLECT = """\
const Point = struct {
    x: i32,
    y: u8,
    const Self = @This()
    pub fn new() Self { Self { x: 1, y: 2 } }
}
const Sized = struct {
    n: u32,
    pub fn size(self: &Sized) u32 { self.n }
}
const Rec = struct { a: u8, b: u16, c: u32 }

fn width(comptime T: type) usize {
    comptime if T.linear { @compile_error("no linear types") }
    T.size
}

fn untaken() u32 {
    let helper: u32 = 3
    comptime if false {
        let inner = helper
        inner +% missing_name +% LIMIT
    } else { helper }
}

const LIMIT: u32 = 4

fn guard(comptime T: type) void {
    comptime if T.size > 2 { @compile_error("too big") }
}

pub fn main() i32 {
    let s = Point.size
    var n: usize = 0
    comptime for f in Rec.fields {
        let v: f.ty = 1
        n = n +% f.offset
        n = n +% (v as usize)
    }
    let w = width(u8) +% width(u64)
    guard(u32)
    0
}
"""


class ReflectionFeatureTest(unittest.TestCase):
    """Phase 4c (decisions D-154..D-160) over JSON-RPC: hovers on reflection
    members, `@This()` and `@compile_error`, the types of an unrolled `comptime
    for` body, completion of reflection members and the new builtins, their
    semantic tokens, C0005's instance notes as related information, and an
    untaken `comptime if` branch (definition works, nothing crashes)."""

    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("reflect.charmi")
        cls.diags = cls.c.open(cls.uri, REFLECT)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(REFLECT, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_c0005_with_instance_note_as_related_information(self):
        # The untaken branch's unknown name is N0001 (phase 4i, D-208).
        self.assertEqual(sorted(d["code"] for d in self.diags), ["C0005", "N0001"])
        n0001 = [d for d in self.diags if d["code"] == "N0001"][0]
        mline, mch = find(REFLECT, "missing_name")
        self.assertEqual(n0001["range"]["start"], {"line": mline, "character": mch})
        d = [d for d in self.diags if d["code"] == "C0005"][0]
        self.assertTrue(d["message"].startswith("too big"))
        line, ch = find(REFLECT, "guard(u32)")
        starts = [r["location"]["range"]["start"] for r in d["relatedInformation"]]
        self.assertIn({"line": line, "character": ch}, starts)

    def test_reflection_member_hovers(self):
        h = self.hover("Point.size", 7)
        self.assertIn("usize = 8", h)
        self.assertIn("reflection member `size` of `Point`", h)
        h = self.hover("Rec.fields", 5)
        self.assertIn("[]Field", h)
        self.assertIn("comptime-only, 3 entries", h)
        h = self.hover("T.size\n", 3)  # one answer per instance
        self.assertIn("`u8.size` = 1", h)
        self.assertIn("`u64.size` = 8", h)

    def test_this_and_compile_error_hovers(self):
        h = self.hover("@This()", 2)
        self.assertIn("struct Point", h)
        self.assertIn("TypeKind.Struct", h)
        h = self.hover("@compile_error(\"too", 3)
        self.assertIn("@compile_error(\"too big\")", h)
        self.assertIn("evaluated here: error C0005", h)
        h = self.hover("@compile_error(\"no", 3)
        self.assertIn("not evaluated here", h)

    def test_unrolled_body_lists_the_types_of_each_iteration(self):
        h = self.hover("= 1\n", 2)
        self.assertIn("in the `comptime for` iterations: `u8`, `u16`, `u32`", h)

    def test_unrolled_binding_hovers(self):
        # A local of an unrolled body: its type in each iteration, at the
        # declaration and at a use; the loop pattern's name: its element
        # type and the iterations (decisions D-161).
        for needle, delta in (("v: f.ty", 0), ("v as usize", 0)):
            h = self.hover(needle, delta)
            self.assertIn("let v: u8 / u16 / u32", h)
            self.assertIn("in the `comptime for` iterations: `u8`, `u16`, `u32`", h)
        h = self.hover("f in Rec", 0)
        self.assertIn("let f: Field", h)
        self.assertIn("`f = a`, `f = b`, `f = c`", h)

    def test_untaken_branch(self):
        # Phase 4i (decisions D-208): sema resolves the names of an untaken
        # branch (`HProgram.untaken_uses`), so definition, references,
        # highlight and rename include them; hover says it is not
        # type-checked; an unknown name has no hover (and is N0001).
        line, ch = find(REFLECT, "helper\n")
        d = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch))
        dl, dch = find(REFLECT, "helper: u32")
        self.assertEqual(d[0]["range"]["start"], {"line": dl, "character": dch})
        mline, mch = find(REFLECT, "missing_name")
        self.assertIsNone(self.c.request("textDocument/hover", self.c.pos(self.uri, mline, mch)))
        h = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))
        self.assertIn("untaken `comptime if` branch: not type-checked", h)
        self.assertIn("helper", h)
        # References of `helper`: its declaration, the untaken use and the
        # taken one; highlight the same.
        refs = self.c.request("textDocument/references", {**self.c.pos(self.uri, dl, dch),
                                                          "context": {"includeDeclaration": True}})
        tl, _ = find(REFLECT, "{ helper }")
        self.assertEqual(sorted(r["range"]["start"]["line"] for r in refs), [dl, line, tl])
        hl = self.c.request("textDocument/documentHighlight", self.c.pos(self.uri, line, ch))
        self.assertEqual(len(hl), 3)
        # Rename across a taken and an untaken branch.
        edit = self.c.request("textDocument/rename", {**self.c.pos(self.uri, tl, 13), "newName": "aid"})
        self.assertEqual(len(edit["changes"][self.uri]), 3)
        new = apply_edits(REFLECT, edit["changes"][self.uri])
        self.assertIn("let aid: u32 = 3", new)
        self.assertIn("let inner = aid\n", new)
        self.assertIn("} else { aid }", new)
        # A local declared in the untaken branch renames within it.
        il, ich = find(REFLECT, "inner +%")
        edit = self.c.request("textDocument/rename", {**self.c.pos(self.uri, il, ich), "newName": "first"})
        new = apply_edits(REFLECT, edit["changes"][self.uri])
        self.assertIn("let first = helper", new)
        self.assertIn("first +% missing_name", new)
        # An item used only in the untaken branch: its references and a
        # rename reach the use there.
        cl, cch = find(REFLECT, "const LIMIT")
        refs = self.c.request("textDocument/references", {**self.c.pos(self.uri, cl, cch + 6),
                                                          "context": {"includeDeclaration": False}})
        self.assertEqual([r["range"]["start"]["line"] for r in refs], [il])
        edit = self.c.request("textDocument/rename", {**self.c.pos(self.uri, cl, cch + 6), "newName": "CAP"})
        new = apply_edits(REFLECT, edit["changes"][self.uri])
        self.assertIn("inner +% missing_name +% CAP", new)
        self.assertIn("const CAP: u32 = 4", new)
        # Semantic tokens classify the names there.
        toks = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})["data"]
        starts = set()
        row = 0
        col = 0
        k = 0
        while k < len(toks):
            if toks[k] != 0:
                col = 0
            row += toks[k]
            col += toks[k + 1]
            starts.add((row, col))
            k += 5
        lpos = find(REFLECT, "LIMIT\n")
        self.assertIn(lpos, starts)
        self.assertIn((line, ch), starts)

    def completion(self, text: str, needle: str, delta: int) -> list[dict]:
        line, ch = find(text, needle, 0, delta)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        return r["items"]

    def test_completion_of_reflection_members(self):
        text = REFLECT.replace("    let s = Point.size\n", "    let s = Point.size\n    let q = Point.\n"
                                                           "    let r = Sized.\n    let k = u8.\n")
        try:
            self.c.change(self.uri, 2, [{"text": text}])
            labels = [i["label"] for i in self.completion(text, "Point.\n", 6)]
            self.assertIn("new", labels)
            self.assertIn("size", labels)
            self.assertIn("fields", labels)
            self.assertLess(labels.index("new"), labels.index("linear"))
            sized = [i["label"] for i in self.completion(text, "Sized.\n", 6)]
            self.assertIn("size", sized)  # the method, which hides the member
            self.assertEqual(len([x for x in sized if x == "size"]), 1)
            self.assertIn("align", sized)
            prim = [i["label"] for i in self.completion(text, "u8.\n", 3)]
            # An integer type also has phase 5a's members (D-214), not `child`.
            self.assertEqual(prim, ["linear", "view", "size", "align", "name", "kind_of", "fields", "variants",
                                    "decls", "has", "MIN", "MAX", "BITS", "signed", "copyable", "send", "sync",
                                    "niche", "try_from"])
        finally:
            self.c.change(self.uri, 3, [{"text": REFLECT}])

    def test_completion_of_type_kind_variants(self):
        # `T.kind_of == .` and `TypeKind.` list the kinds (D-3017).
        text = REFLECT.replace("    let s = Point.size\n", "    let s = Point.size\n    let a = Point.kind_of == .\n"
                                                           "    let b = Point.kind_of != TypeKind.\n")
        try:
            self.c.change(self.uri, 2, [{"text": text}])
            for needle in ("kind_of == .\n", "TypeKind.\n"):
                items = self.completion(text, needle, len(needle) - 1)
                labels = [i["label"] for i in items]
                self.assertIn("Struct", labels)
                self.assertIn("Enum", labels)
                self.assertIn("Int", labels)
                self.assertEqual(len(labels), 23)
                self.assertEqual(items[0]["detail"], "TypeKind.Bool")
        finally:
            self.c.change(self.uri, 3, [{"text": REFLECT}])

    def test_completion_after_at_offers_the_new_builtins(self):
        line, ch = find(REFLECT, "This()", 0, 0)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        labels = [i["label"] for i in r["items"]]
        self.assertIn("This", labels)
        self.assertIn("compile_error", labels)

    def test_semantic_tokens_mark_members_readonly_properties(self):
        data = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})["data"]
        lines = REFLECT.split("\n")
        found = []
        line = ch = 0
        for i in range(0, len(data), 5):
            dl, dc, n, t, m = data[i:i + 5]
            line += dl
            ch = ch + dc if dl == 0 else dc
            if lines[line][ch:ch + n] == "size" and t == 6 and m & 2:  # property, readonly
                found.append(line)
        sline, _ = find(REFLECT, "Point.size")
        self.assertIn(sline, found)



EMBED = """\
const TABLE = @embed_file("data/table.txt")

fn rows() usize { TABLE.len }

pub fn main() i32 {
    let missing = @embed_file("data/missing.txt")
    (rows() +% missing.len).truncate(i32)
}
"""


class EmbedFeatureTest(unittest.TestCase):
    """Phase 4d (decisions D-167) over JSON-RPC: C0201 at the literal, the
    hover on `@embed_file(..)` (its type `&[N]u8` and the file), go to
    definition on the path literal (the embedded file), completion after
    `@`."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-embed-"))
        os.makedirs(os.path.join(cls.tmp, "data"))
        with open(os.path.join(cls.tmp, "data", "table.txt"), "w") as f:
            f.write("a,1\nb,2\n")
        cls.path = os.path.join(cls.tmp, "main.charmi")
        with open(cls.path, "w") as f:
            f.write(EMBED)
        cls.uri = "file://" + urllib.parse.quote(cls.path)
        cls.c = LspClient()
        cls.c.initialize()
        cls.diags = cls.c.open(cls.uri, EMBED)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        assert code == 0, code

    def at(self, needle: str, delta: int = 0) -> dict:
        line, ch = find(EMBED, needle, 0, delta)
        return self.c.pos(self.uri, line, ch)

    def test_c0201_at_the_literal(self):
        self.assertEqual([(d["code"], d["range"]["start"]) for d in self.diags],
                         [("C0201", {"line": 5, "character": 30})])
        self.assertIn("cannot embed `", self.diags[0]["message"])

    def test_hover_shows_the_type_and_the_file(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("@embed_file(\"data/table", 3)))
        self.assertIn("&[8]u8", h)
        self.assertIn("data/table.txt", h)
        self.assertIn("8 bytes", h)
        h = hover_text(self.c.request("textDocument/hover", self.at("@embed_file(\"data/missing", 3)))
        self.assertIn("not embedded here", h)

    def test_definition_on_the_path_opens_the_file(self):
        r = self.c.request("textDocument/definition", self.at("data/table.txt", 4))
        self.assertEqual(len(r), 1, r)
        self.assertEqual(urllib.parse.unquote(r[0]["uri"]), "file://" + os.path.join(self.tmp, "data", "table.txt"))
        self.assertEqual(r[0]["range"]["start"], {"line": 0, "character": 0})
        self.assertEqual(self.c.request("textDocument/definition", self.at("data/missing.txt", 4)), [])

    def test_completion_after_at(self):
        r = self.c.request("textDocument/completion", self.at("@embed_file(\"data/table", 1))
        items = [i for i in r["items"] if i["label"] == "embed_file"]
        self.assertEqual(len(items), 1)
        self.assertIn("&[N]u8", items[0]["detail"])
        # Phase 5e (decisions D-249): `@type_of` is completed too.
        tys = [i for i in r["items"] if i["label"] == "type_of"]
        self.assertEqual(len(tys), 1)
        self.assertIn("@type_of(e) type", tys[0]["detail"])
        # decision in-comptime: `@in_comptime` is completed with its signature.
        ics = [i for i in r["items"] if i["label"] == "in_comptime"]
        self.assertEqual(len(ics), 1)
        self.assertIn("@in_comptime() bool", ics[0]["detail"])



EMBED_DIR = """\
const SITE = @embed_dir("site")

pub fn main() i32 {
    let css = SITE.get("css/a.css") ?? ""
    let hit = SITE.entry("") ?? return 1
    (css.len +% hit.size).truncate(i32)
}
"""


class EmbedDirFeatureTest(unittest.TestCase):
    """Phase 9a (decisions D-1909) over JSON-RPC: no diagnostics for a tree
    `@embed_dir` reads (the language server needs no import for `std.embed`),
    the hover on `@embed_dir(..)` (its type and how many files and bytes),
    completion after `@`, and completion of the paths inside
    `SITE.get("`."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-embed-dir-"))
        for rel, data in (("site/index.html", "<p>\n"), ("site/css/a.css", "a {}\n"),
                          ("site/css/b.css", "b {}\n"), ("site/.hidden", "x\n")):
            p = os.path.join(cls.tmp, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(data)
        cls.path = os.path.join(cls.tmp, "main.charmi")
        with open(cls.path, "w") as f:
            f.write(EMBED_DIR)
        cls.uri = "file://" + urllib.parse.quote(cls.path)
        cls.c = LspClient()
        cls.c.initialize()
        cls.diags = cls.c.open(cls.uri, EMBED_DIR)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        assert code == 0, code

    def at(self, needle: str, delta: int = 0) -> dict:
        line, ch = find(EMBED_DIR, needle, 0, delta)
        return self.c.pos(self.uri, line, ch)

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_shows_the_type_and_the_tree(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("@embed_dir(\"site", 3)))
        self.assertIn("std.embed.Dir", h)
        self.assertIn("embeds `", h)
        self.assertIn("site` (3 files", h)  # index.html, css/a.css, css/b.css: the dot-file is left out

    def test_completion_after_at(self):
        r = self.c.request("textDocument/completion", self.at("@embed_dir(\"site", 1))
        items = [i for i in r["items"] if i["label"] == "embed_dir"]
        self.assertEqual(len(items), 1)
        self.assertIn("std.embed.Dir", items[0]["detail"])

    def test_completion_inside_get(self):
        text = EMBED_DIR.replace('SITE.get("css/a.css")', 'SITE.get("css/")')
        line, ch = find(text, 'SITE.get("css/', 0, len('SITE.get("css/'))
        path = os.path.join(self.tmp, "main2.charmi")
        with open(path, "w") as f:
            f.write(text)
        uri = "file://" + urllib.parse.quote(path)
        self.c.open(uri, text)
        r = self.c.request("textDocument/completion", self.c.pos(uri, line, ch))
        self.assertEqual(sorted(i["label"] for i in r["items"]), ["css/a.css", "css/b.css"])



QUOTED = """\
fn bad(comptime t: Tokens) Tokens {
    let n = 5
    quote { $t + $n }
}

fn zip(comptime a: []Tokens, comptime b: []Tokens) Tokens {
    quote { $( $a $b )* }
}

const X = [quote { x }]
const Y = [quote { y }, quote { z }]
const Z = zip(&X, &Y).len()

pub fn main() i32 { 0 }
"""


class QuoteFeatureTest(unittest.TestCase):
    """Phase 4e (decisions D-172) over JSON-RPC: M0004 found when the quote is
    checked and when it is evaluated are published with ranges inside the
    quote; a splice name is a reference of its binding."""

    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("quoted.charmi")
        cls.diags = cls.c.open(cls.uri, QUOTED)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def test_m0004_ranges_are_inside_the_quote(self):
        got = sorted([(d["range"]["start"]["line"], d["code"], d["range"]["start"], d["range"]["end"])
                      for d in self.diags])
        self.assertEqual(got, [(2, "M0004", {"line": 2, "character": 17}, {"line": 2, "character": 19}),
                               (6, "M0004", {"line": 6, "character": 12}, {"line": 6, "character": 14})])
        msgs = " ".join(d["message"] for d in self.diags)
        self.assertIn("cannot splice `$n`", msgs)
        self.assertIn("different lengths", msgs)

    def test_definition_of_a_splice(self):
        line, ch = find(QUOTED, "$t", 0, 1)
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch))
        self.assertEqual(r[0]["range"]["start"], {"line": 0, "character": 16})


class IsTestFeatureTest(unittest.TestCase):
    """Phase 11d (D-1630) over JSON-RPC: a name bound by `if e is PAT` has a hover and a definition inside the
    branch, the contextual `is` is a `keyword` semantic token, and `fn is()` stays an ordinary function."""

    PROGRAM = """\
fn is(n: i32) i32 { n }

fn pick(o: ?i32) i32 {
    if o is Some(found) and found > 1 {
        return found
    }
    is(1)
}
"""

    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("is_test.charmi")
        cls.diags = cls.c.open(cls.uri, cls.PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_of_a_bound_name(self):
        line, ch = find(self.PROGRAM, "found\n")
        r = self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch))
        text = iface_hover_text(r)
        self.assertIn("i32", text)

    def test_definition_of_a_bound_name(self):
        line, ch = find(self.PROGRAM, "found > 1")
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch))
        self.assertEqual(r[0]["range"]["start"], {"line": 3, "character": 17})

    def test_is_is_a_keyword_token_only_as_the_operator(self):
        legend = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})
        data = legend["data"]
        types = ["namespace", "type", "struct", "enum", "parameter", "variable", "property", "enumMember",
                 "function", "method", "operator", "typeParameter", "interface", "keyword"]
        line = ch = 0
        keywords = []
        for i in range(0, len(data), 5):
            dl, dc, ln, tt, _m = data[i:i + 5]
            line += dl
            ch = dc if dl else ch + dc
            if types[tt] == "keyword":
                keywords.append((line, ch, ln))
        self.assertEqual(keywords, [(3, 9, 2)])


class LetElseFeatureTest(unittest.TestCase):
    """Phase 11e (D-1640) over JSON-RPC: the names a `let P = e else { .. }` binds have a hover and a definition after
    the statement, and `else |other|` binds a name inside the block."""

    PROGRAM = """\
const Msg = enum { Pair(i32, u8), Ping }

fn pick(m: Msg) i32 {
    let .Pair(left, small) = m else |other| {
        _ = other
        return 0
    }
    left +% (small as i32)
}
"""

    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("let_else.charmi")
        cls.diags = cls.c.open(cls.uri, cls.PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_of_a_bound_name(self):
        line, ch = find(self.PROGRAM, "small as")
        r = self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch))
        self.assertIn("u8", iface_hover_text(r))

    def test_definition_of_a_bound_name(self):
        line, ch = find(self.PROGRAM, "left +%")
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch))
        self.assertEqual(r[0]["range"]["start"], {"line": 3, "character": 14})

    def test_hover_of_the_other_value(self):
        line, ch = find(self.PROGRAM, "other\n")
        r = self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch))
        self.assertIn("Msg", iface_hover_text(r))


# ---------------------------------------------------------------------------
# Interfaces (phase 4g, spec 3.5; decisions D-191..D-198): hovers on an
# interface, a constrained parameter and a member called in a constrained
# body; definition from `w.write`, `W.BUFFERED`, `Writer.write_all` and an
# embedded `Reader`; completion after `w.` / `W.` / `Writer.`; document
# symbols (`SymbolKind.Interface`); the `interface` semantic token; T0301's
# notes and labels.


def iface_hover_text(result) -> str:
    if result is None:
        return ""
    c = result["contents"]
    return c["value"] if isinstance(c, dict) else str(c)


IFACE_PROGRAM = """\
const IoError = enum { Short }

/// Something bytes can be read from.
const Reader = interface {
    fn read(self: &mut Self, buf: []u8) IoError!usize
}

/// Something bytes can be written to.
const Writer = interface {
    const BUFFERED: bool = false
    fn write(self: &mut Self, buf: []u8) IoError!usize
    fn flush(self: &mut Self) IoError!void
    fn write_all(self: &mut Self, buf: []u8) IoError!void {
        _ = self.write(buf)?
        Ok({})
    }
}

const Stream = interface { Reader, Writer }

const File = struct {
    n: usize,
    pub fn write(self: &mut File, buf: []u8) IoError!usize { Ok(buf.len) }
    pub fn flush(self: &mut File) IoError!void { Ok({}) }
    pub fn read(self: &mut File, buf: []u8) IoError!usize { Ok(0) }
}

fn greet(comptime W: Writer, w: &mut W) IoError!void {
    w.write_all("hi")?
    let b = W.BUFFERED
    w.flush()
}

fn pump(comptime S: Stream, s: &mut S) IoError!usize {
    var buf: [4]u8 = [0] ** 4
    s.read(&mut buf)
}

pub fn main() i32 {
    var f = File { n: 0 }
    if greet(File, &mut f).is_err() { return 1 }
    if Writer.write_all(&mut f, "x").is_err() { return 1 }
    if pump(File, &mut f).is_err() { return 1 }
    0
}
"""

IFACE_BAD = """\
const Writer = interface {
    fn write(self: &mut Self, b: u8) u32
    fn flush(self: &mut Self) void
}
const Console = struct {
    pub fn write(self: Console, b: u8) u32 { 1 }
}
fn use_it(comptime W: Writer, w: &mut W) void {}
pub fn main() i32 {
    var c = Console {}
    use_it(Console, &mut c)
    0
}
"""


class InterfaceFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.init = cls.c.initialize()
        cls.uri = uri_for("ifaces.charmi")
        cls.diags = cls.c.open(cls.uri, IFACE_PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def at(self, needle: str, nth: int = 0, delta: int = 0) -> dict:
        line, ch = find(IFACE_PROGRAM, needle, nth, delta)
        return self.c.pos(self.uri, line, ch)

    def hover(self, needle: str, nth: int = 0, delta: int = 0) -> str:
        return iface_hover_text(self.c.request("textDocument/hover", self.at(needle, nth, delta)))

    def definition_line(self, needle: str, nth: int = 0, delta: int = 0) -> int:
        r = self.c.request("textDocument/definition", self.at(needle, nth, delta))
        self.assertTrue(r, needle)
        loc = r[0] if isinstance(r, list) else r
        return loc["range"]["start"]["line"]

    def line_of(self, needle: str) -> int:
        return find(IFACE_PROGRAM, needle)[0]

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_an_interface(self):
        h = self.hover("Writer = interface")
        self.assertIn("const Writer = interface {", h)
        self.assertIn("fn write(self: &mut Self, buf: []u8) IoError!usize", h)
        self.assertIn("fn write_all(self: &mut Self, buf: []u8) IoError!void { .. }  // default", h)
        self.assertIn("const BUFFERED: bool = false  // default", h)
        self.assertIn("Something bytes can be written to.", h)
        s = self.hover("Stream = interface")
        self.assertIn("Reader,", s)
        self.assertIn("embeds `Reader`, `Writer`", s)

    def test_hover_on_a_constrained_parameter(self):
        h = self.hover("W: Writer")
        self.assertIn("comptime W: Writer", h)
        self.assertIn("type parameter satisfying `Writer`", h)

    def test_hover_on_a_member_in_a_constrained_body(self):
        h = self.hover("write_all(\"hi\")")
        self.assertIn("fn write_all(self: &mut Self, buf: []u8) IoError!void", h)
        self.assertIn("default method of the interface `Writer`", h)
        h2 = self.hover("flush()", 0)
        self.assertIn("required method of the interface `Writer`", h2)

    def test_definitions(self):
        self.assertEqual(self.definition_line("write_all(\"hi\")"), self.line_of("fn write_all("))
        self.assertEqual(self.definition_line("BUFFERED", 1), self.line_of("const BUFFERED"))
        self.assertEqual(self.definition_line("write_all(&mut f"), self.line_of("fn write_all("))
        self.assertEqual(self.definition_line("Reader, Writer }"), self.line_of("const Reader"))
        # A member reached through an embedded interface.
        self.assertEqual(self.definition_line("read(&mut buf"), self.line_of("fn read(self: &mut Self"))

    def completion_labels(self, needle: str) -> list[str]:
        r = self.c.request("textDocument/completion", self.at(needle))
        return [i["label"] for i in r["items"]]

    def test_completion_of_members(self):
        after_w = self.completion_labels("write_all(\"hi\")")
        for name in ("write", "flush", "write_all"):
            self.assertIn(name, after_w)
        after_t = self.completion_labels("BUFFERED\n")
        self.assertIn("BUFFERED", after_t)
        self.assertIn("write_all", after_t)
        after_iface = self.completion_labels("write_all(&mut f")
        self.assertIn("write_all", after_iface)
        self.assertIn("flush", after_iface)
        self.assertNotIn("BUFFERED", after_iface)  # v1 has no `I.CONST`
        after_s = self.completion_labels("read(&mut buf")
        for name in ("read", "write", "write_all"):
            self.assertIn(name, after_s)  # embedded members too

    def test_document_symbols(self):
        r = self.c.request("textDocument/documentSymbol", {"textDocument": {"uri": self.uri}})
        by_name = {s["name"]: s for s in r}
        self.assertEqual(by_name["Writer"]["kind"], 11)
        kids = [k["name"] for k in by_name["Writer"].get("children", [])]
        self.assertEqual(kids, ["BUFFERED", "write", "flush", "write_all"])

    def test_semantic_token(self):
        legend = self.init["capabilities"]["semanticTokensProvider"]["legend"]
        types = legend["tokenTypes"]
        self.assertEqual(types.index("interface"), 12)
        self.assertEqual(types.index("typeParameter"), 11)  # older indices unchanged
        r = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})
        data = r["data"]
        kinds = [data[i + 3] for i in range(0, len(data), 5)]
        self.assertIn(types.index("interface"), kinds)


class InterfaceDiagnosticsTest(unittest.TestCase):
    def test_t0301_notes_and_related_information(self):
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("bad.charmi")
            diags = c.open(uri, IFACE_BAD)
            self.assertEqual([d["code"] for d in diags], ["T0301"])
            d = diags[0]
            self.assertIn("`Console` does not satisfy the interface `Writer`", d["message"])
            self.assertIn("missing method `fn flush(self: &mut Self) void`", d["message"])
            self.assertIn("`write` takes `self: Console`", d["message"])
            labels = [ri["message"] for ri in d.get("relatedInformation", [])]
            self.assertIn("required here", labels)
            self.assertIn("declared here", labels)
            self.assertEqual(d["range"]["start"]["line"], find(IFACE_BAD, "Console, &mut c")[0])
        finally:
            self.assertEqual(c.shutdown_and_exit(), 0)


DYN_PROGRAM = """\
const IoError = enum { Short }

const Writer = interface {
    const BUFFERED: bool = false
    fn write(self: &mut Self, buf: []u8) IoError!usize
    fn size(self: &Self) usize
    fn close(self: Self) void
    fn write_all(self: &mut Self, buf: []u8) IoError!void { Ok({}) }
}

const File = struct {
    n: usize,
    pub fn write(self: &mut File, buf: []u8) IoError!usize { Ok(buf.len) }
    pub fn size(self: &File) usize { self.n }
    pub fn close(self: File) void {}
}

fn log(w: dyn Writer) IoError!void {
    let b = w.BUFFERED
    w.write_all("x")
}

fn peek(s: dyn &Writer) usize {
    s.size()
}

pub fn main() i32 {
    var f = File { n: 0 }
    if log(dyn Writer(&mut f)).is_err() { return 1 }
    let v = dyn Writer(&f)
    _ = v.size() +% peek(v)
    0
}
"""

DYN_BAD = """\
const Shape = interface {
    fn area(self: &Self) u32
    fn grow(self: &mut Self) void
}
const Sq = struct {
    side: u32,
    pub fn area(self: &Sq) u32 { self.side }
    pub fn grow(self: &mut Sq) void {}
}
pub fn main() i32 {
    let q = Sq { side: 1 }
    let v = dyn Shape(&q)
    v.grow()
    0
}
"""


class DynViewFeatureTest(unittest.TestCase):
    """Phase 4h (decisions D-204): hover on a conversion and on a call
    through a view, definition of a member called through one, completion
    of what a view can use, `dyn` as a keyword, a published T0303."""

    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.init = cls.c.initialize()
        cls.uri = uri_for("views.charmi")
        cls.diags = cls.c.open(cls.uri, DYN_PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def at(self, needle: str, nth: int = 0, delta: int = 0) -> dict:
        line, ch = find(DYN_PROGRAM, needle, nth, delta)
        return self.c.pos(self.uri, line, ch)

    def hover(self, needle: str, nth: int = 0, delta: int = 0) -> str:
        return iface_hover_text(self.c.request("textDocument/hover", self.at(needle, nth, delta)))

    def completion_labels(self, needle: str) -> list[str]:
        r = self.c.request("textDocument/completion", self.at(needle))
        return [i["label"] for i in r["items"]]

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_a_conversion(self):
        h = self.hover("dyn Writer(&mut f)", 0, 1)
        self.assertIn("dyn Writer", h)
        self.assertIn("a view of `File` (erased)", h)
        self.assertIn("borrows `f` mutably while the view lives", h)
        h2 = self.hover("dyn Writer(&f)", 0, 1)
        self.assertIn("dyn &Writer", h2)
        self.assertIn("borrows `f` (shared)", h2)

    def test_hover_on_a_call_through_a_view(self):
        h = self.hover("write_all(\"x\")")
        self.assertIn("fn write_all(self: &mut Self, buf: []u8) IoError!void", h)
        self.assertIn("dynamic call through the function table of `dyn Writer`", h)
        h2 = self.hover("BUFFERED\n")
        self.assertIn("read from the function table of `dyn Writer`", h2)

    def test_definition_of_a_member_through_a_view(self):
        r = self.c.request("textDocument/definition", self.at("write_all(\"x\")"))
        self.assertTrue(r)
        loc = r[0] if isinstance(r, list) else r
        self.assertEqual(loc["range"]["start"]["line"], find(DYN_PROGRAM, "fn write_all(")[0])

    def test_completion_after_a_view(self):
        after_w = self.completion_labels("write_all(\"x\")")
        self.assertEqual(sorted(after_w), ["BUFFERED", "size", "write", "write_all"])  # no `close`
        after_s = self.completion_labels("size()\n}")
        self.assertEqual(sorted(after_s), ["BUFFERED", "size"])  # no `&mut Self` methods

    def test_dyn_is_a_keyword(self):
        r = self.c.request("textDocument/completion", self.at("0\n}"))
        labels = [i["label"] for i in r["items"]]
        self.assertIn("dyn", labels)
        pos = self.at("dyn Writer(&f)", 0, 1)
        r2 = self.c.request("textDocument/prepareRename", pos)
        self.assertIsNone(r2)


class DynViewDiagnosticsTest(unittest.TestCase):
    def test_t0303_is_published(self):
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("bad_view.charmi")
            diags = c.open(uri, DYN_BAD)
            self.assertEqual([d["code"] for d in diags], ["T0303"])
            d = diags[0]
            self.assertIn("`grow` takes `self: &mut Self`, so it cannot be called through `dyn &Shape`", d["message"])
            self.assertEqual(d["range"]["start"]["line"], find(DYN_BAD, "grow()")[0])
            labels = [ri["message"] for ri in d.get("relatedInformation", [])]
            self.assertIn("the receiver is declared here", labels)
        finally:
            self.assertEqual(c.shutdown_and_exit(), 0)


FFI_PROGRAM = """\
const Point = @repr(c) struct { x: i32, y: f64 }

const Wire = @repr(c, packed) struct { tag: u8, len: u32 }

const Num = union { i: i64, f: f64 }

const Cmp = extern "c" fn(*u8, *u8) i32

@link("m")
extern "c" {
    fn qsort(base: *mut u8, n: usize, size: usize, cmp: extern "c" fn(*u8, *u8) i32) void
    fn printf(fmt: *u8, ...) i32
}

extern "c" fn by_byte(a: *u8, b: *u8) i32 { 0 }

@export("ffi_norm")
pub fn norm(p: Point) f64 { p.y }

pub fn main() i32 {
    let w = Wire { tag: 1, len: 2 }
    let n = Num { i: 3 }
    let cmp: extern "c" fn(*u8, *u8) i32 = by_byte
    let alias: Cmp = cmp
    let r = unsafe { alias("a".ptr, "b".ptr) }
    unsafe { printf("%d %d\\n".ptr, r, 2) }
    let p = norm(Point { x: 1, y: 2.0 })
    if w.tag == 1 and p > 1.0 { 0 } else { 1 }
}
"""


def ffi_hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class FfiFeatureTest(unittest.TestCase):
    """Phase 6a's FFI (decisions D-330..D-338): a program with a `@repr(c)`
    struct, a packed struct, a union, an `@export` function, an item-level
    `extern "c" fn` callback and C function pointer types publishes no
    diagnostics; hover over a C-layout type names its C size, alignment and
    field offsets; hover over `@repr`, `@export` and `@link` explains the
    attribute; completion after `@` offers the attributes and inside
    `@repr(` its arguments; the callback's hover and its use show
    `extern "c" fn`; its name is a function semantic token; signature help
    covers C functions, variadic externs and C function pointer values."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.init = cls.c.initialize()
        cls.uri = uri_for("ffi_features.charmi")
        cls.diags = cls.c.open(cls.uri, FFI_PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(FFI_PROGRAM, needle, 0, delta)
        return ffi_hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def complete(self, text: str, needle: str) -> list[str]:
        self.c.change(self.uri, 2, [{"text": text}])
        self.c.diagnostics_for(self.uri, 2)
        try:
            line, ch = find(text, needle, 0, len(needle))
            items = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))["items"]
            return [i["label"] for i in items]
        finally:
            self.c.change(self.uri, 3, [{"text": FFI_PROGRAM}])
            self.c.diagnostics_for(self.uri, 3)

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_repr_c_layout(self):
        h = self.hover("Point =")
        self.assertIn("C layout (`@repr(c)`): size 16, align 8", h)
        self.assertIn("`x` @0, `y` @8", h)

    def test_hover_packed_layout(self):
        h = self.hover("Wire =")
        self.assertIn("C layout (packed): size 5, align 1", h)
        self.assertIn("`len` @1", h)

    def test_hover_union_layout(self):
        h = self.hover("Num =")
        self.assertIn("C layout (union): size 8, align 8", h)
        self.assertIn("`i` @0, `f` @0", h)

    def test_hover_attributes(self):
        self.assertIn("C layout for a struct or union", self.hover("@repr(c) struct", 2))
        self.assertIn("C symbol", self.hover("@export", 2))
        self.assertIn("-lname", self.hover("@link", 2))

    def test_hover_callback_signature(self):
        h = self.hover("fn by_byte", 4)
        self.assertIn('extern "c" fn by_byte(a: *u8, b: *u8) i32', h)

    def test_hover_c_fn_pointer_local(self):
        self.assertIn('extern "c" fn(*u8, *u8) i32', self.hover("cmp:", 1))

    def test_complete_attributes_after_at(self):
        text = FFI_PROGRAM.replace('@export("ffi_norm")', "@ex")
        labels = self.complete(text, "@ex")
        self.assertIn("export", labels)
        self.assertIn("repr", labels)
        self.assertIn("bit_cast", labels)  # the builtins too

    def test_complete_repr_arguments(self):
        text = FFI_PROGRAM.replace("@repr(c, packed)", "@repr(c, pa")
        labels = self.complete(text, "@repr(c, pa")
        self.assertEqual(sorted(labels), ["c", "packed"])

    def test_callback_name_is_a_function_token(self):
        types = self.init["capabilities"]["semanticTokensProvider"]["legend"]["tokenTypes"]
        data = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})["data"]
        line, ch = find(FFI_PROGRAM, "by_byte(a")
        cur_line = 0
        cur_ch = 0
        found = None
        i = 0
        while i < len(data):
            if data[i] > 0:
                cur_line += data[i]
                cur_ch = data[i + 1]
            else:
                cur_ch += data[i + 1]
            if cur_line == line and cur_ch == ch:
                found = types[data[i + 3]]
            i += 5
        self.assertEqual(found, "function")

    def signature(self, needle: str, delta: int):
        line, ch = find(FFI_PROGRAM, needle, 0, delta)
        return self.c.request("textDocument/signatureHelp", self.c.pos(self.uri, line, ch))

    def active_label(self, sh) -> str:
        sig = sh["signatures"][sh["activeSignature"]]
        s, e = sig["parameters"][sh["activeParameter"]]["label"]
        return sig["label"][s:e]

    def test_signature_help_export_fn(self):
        sh = self.signature("norm(Point", 5)
        self.assertEqual(sh["signatures"][0]["label"], "pub fn norm(p: Point) f64")
        self.assertEqual(self.active_label(sh), "p: Point")

    def test_signature_help_c_fn_pointer_through_alias(self):
        sh = self.signature('alias("a"', 6)
        self.assertEqual(sh["signatures"][0]["label"], 'extern "c" fn(*u8, *u8) i32')
        self.assertEqual(self.active_label(sh), "*u8")
        sh = self.signature('"b".ptr) }', 0)
        self.assertEqual(sh["activeParameter"], 1)

    def test_signature_help_variadic_extern(self):
        sh = self.signature("printf(", 7)
        self.assertEqual(sh["signatures"][0]["label"], 'extern "c" fn printf(fmt: *u8, ...) i32')
        self.assertEqual(self.active_label(sh), "fmt: *u8")
        # Every extra argument keeps the `...` active.
        sh = self.signature("r, 2)", 3)
        self.assertEqual(self.active_label(sh), "...")

    def test_signature_help_item_level_callback(self):
        text = FFI_PROGRAM.replace("let p = norm(", "let q = by_byte(\"x\".ptr, \n    let p = norm(")
        self.c.change(self.uri, 2, [{"text": text}])
        self.c.diagnostics_for(self.uri, 2)
        try:
            line, ch = find(text, '"x".ptr, ', 0, 9)
            sh = self.c.request("textDocument/signatureHelp", self.c.pos(self.uri, line, ch))
            self.assertEqual(sh["signatures"][0]["label"], 'extern "c" fn by_byte(a: *u8, b: *u8) i32')
            self.assertEqual(sh["activeParameter"], 1)
        finally:
            self.c.change(self.uri, 3, [{"text": FFI_PROGRAM}])
            self.c.diagnostics_for(self.uri, 3)

    def test_signature_help_while_typing(self):
        # The call does not parse yet: the function is found by its name.
        text = FFI_PROGRAM.replace("    let p = norm(Point { x: 1, y: 2.0 })\n", "    let p = norm(\n")
        self.c.change(self.uri, 2, [{"text": text}])
        self.c.diagnostics_for(self.uri, 2)
        try:
            line, ch = find(text, "norm(\n", 0, 5)
            sh = self.c.request("textDocument/signatureHelp", self.c.pos(self.uri, line, ch))
            self.assertEqual(sh["signatures"][0]["label"], "pub fn norm(p: Point) f64")
            self.assertEqual(sh["activeParameter"], 0)
        finally:
            self.c.change(self.uri, 3, [{"text": FFI_PROGRAM}])
            self.c.diagnostics_for(self.uri, 3)

    def test_signature_help_method_receiver(self):
        text = FFI_PROGRAM.replace("const Point = @repr(c) struct { x: i32, y: f64 }",
                                   "const Point = @repr(c) struct {\n    x: i32,\n    y: f64,\n\n"
                                   "    fn scale(self: &Self, k: f64) f64 { self.y * k }\n}")
        text = text.replace("    if w.tag", "    let s1 = p0.scale(2.0)\n    let s2 = Point.scale(&p0, 2.0)\n    if w.tag")
        text = text.replace("    let w = Wire", "    let p0 = Point { x: 1, y: 2.0 }\n    let w = Wire")
        self.c.change(self.uri, 2, [{"text": text}])
        diags = self.c.diagnostics_for(self.uri, 2)
        try:
            self.assertEqual(diags, [])
            line, ch = find(text, "scale(2.0", 0, 6)
            sh = self.c.request("textDocument/signatureHelp", self.c.pos(self.uri, line, ch))
            self.assertEqual(sh["signatures"][0]["label"], "fn scale(k: f64) f64")
            line, ch = find(text, "scale(&p0", 0, 6)
            sh = self.c.request("textDocument/signatureHelp", self.c.pos(self.uri, line, ch))
            self.assertEqual(sh["signatures"][0]["label"], "fn scale(self: &Point, k: f64) f64")
        finally:
            self.c.change(self.uri, 3, [{"text": FFI_PROGRAM}])
            self.c.diagnostics_for(self.uri, 3)

    def test_no_signature_help_outside_calls(self):
        self.assertIsNone(self.signature("Wire { tag", 6))  # a struct literal
        self.assertIsNone(self.signature('"%d %d', 2))  # a string

    def token_type(self, needle: str, delta: int = 0) -> str | None:
        types = self.init["capabilities"]["semanticTokensProvider"]["legend"]["tokenTypes"]
        data = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})["data"]
        line, ch = find(FFI_PROGRAM, needle, 0, delta)
        cur_line = 0
        cur_ch = 0
        i = 0
        while i < len(data):
            if data[i] > 0:
                cur_line += data[i]
                cur_ch = data[i + 1]
            else:
                cur_ch += data[i + 1]
            if cur_line == line and cur_ch == ch:
                return types[data[i + 3]]
            i += 5
        return None

    def test_c_fn_type_semantic_tokens(self):
        self.assertEqual(self.token_type("by_byte\n", 0), "function")  # the callback as a value
        self.assertEqual(self.token_type("Cmp ="), "type")  # an `extern "c" fn` type alias
        self.assertEqual(self.token_type("Cmp = cmp", 0), "type")


if __name__ == "__main__":
    unittest.main()


HEAP = """\
import std.heap
import std.mem

fn fill(s: []mut u8) void { if s.len > 0 { s[0] = 1 } }

fn work(a: mem.Allocator) mem.AllocError!u32 {
    let b = mem.Box(u32).new(a, 7)?
    let v = *b.get()
    b.deinit()
    Ok(v)
}

pub fn main() void {
    var ar = match heap.Arena.init(heap.page()) { Ok(x) => x, Err(_) => return }
    let _ = work(ar.allocator())
    ar.deinit()
}
"""


class StdHeapTest(unittest.TestCase):
    """Hover, definition and completion into std.mem / std.heap (phase 5b)."""

    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("heap_prog.charmi")
        cls.diags = cls.c.open(cls.uri, HEAP)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def at(self, needle: str, delta: int = 0) -> dict:
        line, ch = find(HEAP, needle, 0, delta)
        return self.c.pos(self.uri, line, ch)

    def hover(self, needle: str, delta: int = 0) -> str:
        return hover_text(self.c.request("textDocument/hover", self.at(needle, delta)))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_mut_slice_and_std_items(self):
        self.assertIn("[]mut u8", self.hover("s[0]"))
        self.assertIn("Box(u32)", self.hover("b.get", 0))
        self.assertIn("pub fn page() std.mem.Allocator", self.hover("page()", 0))
        self.assertIn("The page allocator", self.hover("page()", 0))

    def test_definition_into_std(self):
        r = self.c.request("textDocument/definition", self.at("page()", 0))
        self.assertEqual(len(r), 1, r)
        self.assertTrue(urllib.parse.unquote(r[0]["uri"]).endswith("std/heap.charmi"), r)
        r = self.c.request("textDocument/definition", self.at("init(heap", 0))
        self.assertEqual(len(r), 1, r)
        self.assertTrue(urllib.parse.unquote(r[0]["uri"]).endswith("std/heap.charmi"), r)

    def completion_at(self, text: str, needle: str, delta: int) -> dict:
        self.c.change(self.uri, self.version_bump(), [{"text": text}])
        line, ch = find(text, needle, 0, delta)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        items = r["items"] if isinstance(r, dict) else r
        return {i["label"]: i for i in items}

    _version = [10]

    def version_bump(self) -> int:
        self._version[0] += 1
        return self._version[0]

    def test_completion_after_mem_and_heap(self):
        try:
            text = HEAP.replace("    ar.deinit()\n", "    mem.\n    ar.deinit()\n")
            items = self.completion_at(text, "    mem.\n", 8)
            for name in ["Box", "Allocator", "RawAllocator", "Deinit", "swap", "replace", "copy", "dangling"]:
                self.assertIn(name, items)
            self.assertNotIn("padding_free", items)  # private
            text = HEAP.replace("    ar.deinit()\n", "    heap.\n    ar.deinit()\n")
            items = self.completion_at(text, "    heap.\n", 9)
            for name in ["page", "Arena", "Gpa", "FixedBuffer", "GpaStats"]:
                self.assertIn(name, items)
        finally:
            self.c.change(self.uri, self.version_bump(), [{"text": HEAP}])

    def test_hover_std_targets(self):
        self.assertIn("std.mem.AllocError!std.mem.Box(u32)", self.hover("new(a, 7)", 0))
        self.assertIn("Allocator", self.hover("mem.Allocator)", 4))


HEAP_DOCS = """\
import std.heap
import std.mem
import std.mem.Deinit

fn needs(comptime T: type) bool {
    T.satisfies(mem.Deinit)
}

fn grab(n: usize) mem.AllocError!u32 {
    let a: mem.Allocator = heap.page()
    let p = a.alloc(u32, 4)?
    let q = mem.Allocator.alloc(a, u32, n)?
    unsafe { a.free(u32, p, 4) }
    unsafe { a.free(u32, q, n) }
    Ok(1)
}

pub fn main() void {
    let _ = needs(u32)
    let _ = grab(2)
}
"""


class StdDocsHoverTest(unittest.TestCase):
    """Hover and definition on `mem.Deinit` and `Allocator.alloc` (phase 5h,
    closing 5b's tooling item)."""

    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("heap_docs.charmi")
        cls.diags = cls.c.open(cls.uri, HEAP_DOCS)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def at(self, needle: str, delta: int = 0) -> dict:
        line, ch = find(HEAP_DOCS, needle, 0, delta)
        return self.c.pos(self.uri, line, ch)

    def hover(self, needle: str, delta: int = 0) -> str:
        return hover_text(self.c.request("textDocument/hover", self.at(needle, delta)))

    def definition_line(self, needle: str, delta: int, file_suffix: str, decl: str) -> None:
        r = self.c.request("textDocument/definition", self.at(needle, delta))
        self.assertEqual(len(r), 1, r)
        self.assertTrue(urllib.parse.unquote(r[0]["uri"]).endswith(file_suffix), r)
        path = urllib.parse.unquote(r[0]["uri"])[len("file://"):]
        with open(path, encoding="utf-8") as f:
            lines = f.read().split("\n")
        want = [i for i, ln in enumerate(lines) if decl in ln]
        self.assertEqual(len(want) > 0, True, decl)
        self.assertIn(r[0]["range"]["start"]["line"], want, (r, decl))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_deinit_in_satisfies(self):
        h = self.hover("mem.Deinit)", 4)
        self.assertIn("Deinit", h)
        self.assertIn("fn deinit(self: Self) void", h)
        self.assertIn("What a linear type declares to be destroyable", h)

    def test_hover_deinit_at_import(self):
        h = self.hover("import std.mem.Deinit", len("import std.mem."))
        self.assertIn("Deinit", h)
        self.assertIn("fn deinit(self: Self) void", h)
        self.assertIn("What a linear type declares to be destroyable", h)

    def test_hover_allocator_alloc_on_local(self):
        h = self.hover("a.alloc(u32, 4)", 2)
        self.assertIn("comptime T: type", h)
        self.assertIn("alloc", h)
        self.assertIn("Room for `n` uninitialized `T`s", h)

    def test_hover_allocator_alloc_qualified(self):
        h = self.hover("mem.Allocator.alloc(", len("mem.Allocator."))
        self.assertIn("comptime T: type", h)
        self.assertIn("Room for `n` uninitialized `T`s", h)

    def test_definition_deinit(self):
        self.definition_line("mem.Deinit)", 4, "std/mem.charmi", "pub const Deinit = interface")
        self.definition_line("import std.mem.Deinit", len("import std.mem."), "std/mem.charmi",
                             "pub const Deinit = interface")

    def test_definition_alloc(self):
        decl = "pub fn alloc(self: Allocator, comptime T: type, n: usize)"
        self.definition_line("a.alloc(u32, 4)", 2, "std/mem.charmi", decl)
        self.definition_line("mem.Allocator.alloc(", len("mem.Allocator."), "std/mem.charmi", decl)


LINEAR_DYN = """\
import std.heap
import std.io
import std.mem

const Task = interface {
    const K: u32 = 1
    fn id(self: &Self) u32
    fn close(self: Self) u32
}

const Job = struct {
    n: u32,
    pub fn id(self: &Job) u32 { self.n }
    pub fn close(self: Job) u32 { self.n }
}

const Sink = struct {
    pub fn write(self: &mut Sink, b: []u8) io.IoError!usize { Ok(b.len) }
    pub fn flush(self: &mut Sink) io.IoError!void { Ok({}) }
}

fn run(t: linear dyn Task) u32 {
    let k = t.id()
    k +% t.close()
}

fn out(w: dyn io.Writer) io.IoError!void {
    w.write_all("x")
}

pub fn main() void {
    match mem.Box(Job).new(heap.page(), Job { n: 1 }) {
        Ok(b) => { let _ = run(linear dyn Task(b)) },
        Err(_) => {},
    }
    var s = Sink {}
    let _ = out(dyn io.Writer(&mut s))
}
"""

LINEAR_DYN_BAD = """\
import std.mem

const Show = interface {
    fn show(self: &Self) u32
}

fn f(x: linear dyn Show) void {}

const Task = interface {
    fn close(self: Self) void
}

fn g(t: linear dyn Task) void {}

pub fn main() void {}
"""


class LinearDynFeatureTest(unittest.TestCase):
    """Phase 5c (decisions D-235..D-239): hover on a conversion and on a
    consuming call, completion of a `linear dyn`'s members, std.io's docs
    and definitions, a published T0303 and L0001."""

    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("ldyn.charmi")
        cls.diags = cls.c.open(cls.uri, LINEAR_DYN)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def at(self, needle: str, delta: int = 0) -> dict:
        line, ch = find(LINEAR_DYN, needle, 0, delta)
        return self.c.pos(self.uri, line, ch)

    def hover(self, needle: str, delta: int = 0) -> str:
        return hover_text(self.c.request("textDocument/hover", self.at(needle, delta)))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_a_conversion(self):
        h = self.hover("linear dyn Task(b)", 1)
        self.assertIn("linear dyn Task", h)
        self.assertIn("owns the erased `std.mem.Box(Job)`", h)
        self.assertIn("consumed exactly once by `close`", h)

    def test_hover_on_a_consuming_call(self):
        h = self.hover("close()")
        self.assertIn("consumes `t`: unboxes through the function table", h)

    def test_completion_lists_every_member(self):
        r = self.c.request("textDocument/completion", self.at("id()"))
        items = {i["label"]: i for i in r["items"]}
        self.assertEqual(sorted(items), ["K", "close", "id"])
        self.assertIn("consumes", items["close"].get("detail", ""))
        self.assertNotIn("consumes", items["id"].get("detail", ""))

    def test_std_io_docs_and_definition(self):
        h = self.hover("write_all(\"x\")")
        self.assertIn("Writes all of `buf`", h)
        r = self.c.request("textDocument/definition", self.at("write_all(\"x\")"))
        self.assertTrue(r)
        loc = r[0] if isinstance(r, list) else r
        self.assertTrue(loc["uri"].endswith("/std/io.charmi"), loc["uri"])


class LinearDynDiagnosticsTest(unittest.TestCase):
    def test_t0303_and_l0001_are_published(self):
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("bad_ldyn.charmi")
            diags = c.open(uri, LINEAR_DYN_BAD)
            self.assertEqual([d["code"] for d in diags], ["T0303"])
            self.assertIn("could never be consumed", diags[0]["message"])
            uri2 = uri_for("bad_ldyn2.charmi")
            diags2 = c.open(uri2, LINEAR_DYN_BAD.replace("fn f(x: linear dyn Show) void {}\n", ""))
            self.assertEqual([d["code"] for d in diags2], ["L0001"])
        finally:
            self.assertEqual(c.shutdown_and_exit(), 0)


# Phase 5e (decisions D-249, D-252, D-293): hover on `@type_of(e)` and a
# `fmt(..)` call (variadic since phase 5.1c); fmt's C0005 is published at the call with the
# expansion label as related information.
STR_PROGRAM = """\
import std.str.fmt

fn width(x: i32, ok: bool) usize {
    let t = (x, ok)
    let n: @type_of(t.0) = 3
    fmt("{} and {:>5}", x, ok).len() +% n.truncate(usize)
}

pub fn main() i32 {
    let _ = width(1, true)
    0
}
"""

STR_BAD = """\
import std.str.fmt

pub fn main() i32 {
    let n = fmt("{:x}", 2.5).len()
    n.truncate(i32)
}
"""


class StrFmtFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.init = cls.c.initialize()
        cls.uri = uri_for("strfmt.charmi")
        cls.diags = cls.c.open(cls.uri, STR_PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def hover(self, needle: str, nth: int = 0, delta: int = 0) -> str:
        line, ch = find(STR_PROGRAM, needle, nth, delta)
        return iface_hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_type_of(self):
        h = self.hover("@type_of", delta=1)
        self.assertIn("type i32", h)

    def test_hover_on_a_fmt_call(self):
        h = self.hover("fmt(\"{}", delta=1)
        self.assertIn("pub fn fmt(comptime f: []u8, comptime args: ..Ast(.Expr)) Tokens", h)
        self.assertIn("placeholder 1 `{}`: `i32`", h)
        self.assertIn("placeholder 2 `{:>5}`: `bool`", h)
        self.assertIn("expands to:", h)

    def test_fmt_error_at_the_call_with_related_information(self):
        c = LspClient()
        try:
            c.initialize()
            diags = c.open(uri_for("strfmt_bad.charmi"), STR_BAD)
            self.assertEqual([d["code"] for d in diags], ["C0005"])
            d = diags[0]
            self.assertEqual(d["range"]["start"], {"line": 3, "character": 12})
            self.assertIn("fmt: placeholder 1 (column 1) with an argument of type `f64`", d["message"])
            rel = [r["message"] for r in d.get("relatedInformation", [])]
            self.assertIn("`std.str.fmt` made this code", rel)
        finally:
            self.assertEqual(c.shutdown_and_exit(), 0)

    def test_library_compile_error_at_the_users_token(self):
        # A comptime generator's error is published at the user's token (the
        # field std.wire rejects, the call std.pipe rejects), with the
        # generator's line as related information (backlog 6).
        src = """\
import std.pipe
import std.wire.*

const P = Protocol { endian: .Big, varint: VarKind.LEB, bools: .Strict, prefix: .Varint, max_len: 64 }

pub const Shape = enum { Dot, Line(u8) }
pub const M = struct {
    pub s: Shape,
}

pub fn main() void {
    match decode(P, M, "\\x00") { Ok(_) => {}, Err(_) => {} }
    let _ = pipe.Pass(pipe.Level.Framer)
}
"""
        c = LspClient()
        try:
            c.initialize()
            diags = c.open(uri_for("lib_error_at_user.charmi"), src)
            self.assertEqual([d["code"] for d in diags], ["C0005", "C0005"])
            field, call = sorted(diags, key=lambda d: d["range"]["start"]["line"])
            self.assertEqual(field["range"]["start"]["line"], 7)
            self.assertIn("an enum with payloads", field["message"])
            self.assertEqual(call["range"]["start"], {"line": 12, "character": 12})
            self.assertIn("`pipe.Pass(.Framer)` is not a layer", call["message"])
            rel = call.get("relatedInformation", [])
            gen = [r for r in rel if r["message"].startswith("reported by `@compile_error` in `std.pipe.Pass")]
            self.assertEqual(len(gen), 1, rel)
            self.assertTrue(gen[0]["location"]["uri"].endswith("std/pipe.charmi"), gen[0])
        finally:
            self.assertEqual(c.shutdown_and_exit(), 0)


class BindgenFeatureTest(unittest.TestCase):
    """Phase 6b (decisions D-340): modules `charmc bindgen` generated --
    the zlib bindings fixture of tests/bindgen/ and a golden with structs,
    unions and their `comptime` layout assertions -- open with no
    diagnostics, and hover over generated declarations shows their doc
    comment and signature (and the C layout for a struct)."""

    @classmethod
    def setUpClass(cls) -> None:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        with open(os.path.join(root, "tests", "bindgen", "zlib.x86_64.charmi"), encoding="utf-8") as f:
            cls.zlib = f.read()
        with open(os.path.join(root, "tests", "bindgen", "structs.x86_64.charmi"), encoding="utf-8") as f:
            cls.structs = f.read()
        cls.c = LspClient()
        cls.init = cls.c.initialize()
        cls.zuri = uri_for("bindgen_zlib.charmi")
        cls.suri = uri_for("bindgen_structs.charmi")
        cls.zdiags = cls.c.open(cls.zuri, cls.zlib)
        cls.sdiags = cls.c.open(cls.suri, cls.structs)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, uri: str, text: str, needle: str, delta: int = 0) -> str:
        line, ch = find(text, needle, 0, delta)
        return ffi_hover_text(self.c.request("textDocument/hover", self.c.pos(uri, line, ch)))

    def test_no_diagnostics(self):
        self.assertEqual(self.zdiags, [])
        self.assertEqual(self.sdiags, [])

    def test_hover_generated_function(self):
        h = self.hover(self.zuri, self.zlib, "fn crc32", 3)
        self.assertIn('extern "c" fn crc32(crc: u64, buf: *u8, len: u32) u64', h)

    def test_hover_generated_alias_and_macro(self):
        self.assertIn("C `typedef uLong`", self.hover(self.zuri, self.zlib, "const uLong", 6))
        self.assertIn("C `#define Z_OK`", self.hover(self.zuri, self.zlib, "const Z_OK", 6))

    def test_hover_generated_struct_layout(self):
        h = self.hover(self.suri, self.structs, "const wire", 6)
        self.assertIn("C `struct wire`", h)
        self.assertIn("C layout (packed): size 7, align 1", h)


NET_PROGRAM = """\
import std.event
import std.event.Events
import std.event.Interest
import std.event.Poller
import std.io.IoError
import std.net
import std.net.TcpListener
import std.net.TcpStream

fn serve(n: &net.Net) IoError!void {
    var l = TcpListener.bind(n, "127.0.0.1:0")?
    errdefer l.close()
    var p = Poller.init()?
    errdefer p.close()
    p.register(TcpListener, &l, 1, Interest.READABLE)?
    var evs = Events(8).new()
    let k = p.poll(8, &mut evs, None)?
    let a = net.SocketAddr.parse("127.0.0.1:80")
    p.close()
    l.close()
    Ok({})
}

pub fn main(env: Env) !void {
    errdefer env.finish()
    let n = env.net()
    serve(n)?
    env.finish()
    Ok({})
}
"""


class NetEventFeatureTest(unittest.TestCase):
    """Phase 6c (decisions D-343, D-347): `env.net()`, std.net and std.event
    in the editor -- no diagnostics, hover with the `///` docs and the types,
    completion after `env.`, `net.` and `event.`."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("net_event.charmi")
        cls.diags = cls.c.open(cls.uri, NET_PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(NET_PROGRAM, needle, 0, delta)
        return ffi_hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def complete(self, old: str, new: str, at: str, version: int) -> list[str]:
        text = NET_PROGRAM.replace(old, new)
        self.c.change(self.uri, version, [{"text": text}])
        self.c.diagnostics_for(self.uri, version)
        try:
            line, ch = find(text, at, 0, len(at))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            return [i["label"] for i in r["items"]]
        finally:
            self.c.change(self.uri, version + 1, [{"text": NET_PROGRAM}])
            self.c.diagnostics_for(self.uri, version + 1)

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_env_net(self):
        h = self.hover("env.net()", 5)
        self.assertIn("pub fn net(self: &std.env.Env) &std.netcap.Net", h)
        self.assertIn("network capability", h)
        self.assertIn("&std.netcap.Net", self.hover("let n = env", 4))

    def test_hover_net_items(self):
        h = self.hover("TcpListener.bind(", 13)
        self.assertIn("fn bind(net: &std.netcap.Net, addr: []u8)", h)
        self.assertIn("no name lookup", h)
        h = self.hover("SocketAddr.parse(", 12)
        self.assertIn("fn parse(s: []u8) ?std.net.SocketAddr", h)
        self.assertIn("linear", self.hover("var l = TcpListener", 4))

    def test_hover_event_items(self):
        h = self.hover("p.register(", 3)
        self.assertIn("comptime S: type = std.net.TcpListener, src: &std.net.TcpListener, token: u64", h)
        self.assertIn("keeps no loan", h)
        h = self.hover("p.poll(", 3)
        self.assertIn("rounded up to whole milliseconds", h)
        self.assertIn("Events(8)", self.hover("var evs", 4))

    def test_completion_env_net_event(self):
        labels = self.complete("    let n = env.net()\n", "    let n = env.\n", "let n = env.", 10)
        self.assertIn("net", labels)
        self.assertIn("fs", labels)
        labels = self.complete('    let a = net.SocketAddr.parse("127.0.0.1:80")\n', "    let a = net.\n",
                               "let a = net.", 20)
        for name in ("TcpListener", "TcpStream", "UdpSocket", "SocketAddr", "resolve", "LOCALHOST_V4"):
            self.assertIn(name, labels)
        self.assertNotIn("make_net", labels)
        labels = self.complete('    let a = net.SocketAddr.parse("127.0.0.1:80")\n', "    let a = event.\n",
                               "let a = event.", 30)
        for name in ("Poller", "Events", "Interest", "Waker", "Source"):
            self.assertIn(name, labels)
        self.assertNotIn("backend_wait", labels)


THREAD_PROGRAM = """\
import std.heap
import std.sync
import std.sync.Atomic
import std.sync.Mutex
import std.thread

const Raw = struct { p: *u8 }

fn ask(comptime T: type) bool {
    comptime if T.send { return true }
    false
}

pub fn main(env: Env) !void {
    let c = Atomic(u32).init(0)
    let m = Mutex(u32).init(1)
    let k: u32 = 2
    let r = match thread.spawn(heap.page(), 65536, fn |k| () u32 { k }) {
        Ok(h) => h.join(),
        Err((_, f)) => f(),
    }
    let s1 = Raw.send
    let s2 = u32.sync
    let f = fn || () u8 { 1 }
    comptime if @type_of(f).result == u8 { sync.fence(.SeqCst) }
    let _ = c.fetch_add(r, .SeqCst)
    c.deinit()
    m.deinit()
    let _ = ask(u8)
    env.finish()
    Ok({})
}
"""


class ThreadSyncFeatureTest(unittest.TestCase):
    """Phase 6d (decisions D-350..D-358): `T.send`, `T.sync`, `T.result`,
    std.thread and std.sync in the editor -- no diagnostics, hover with the
    docs and the reflected values, completion after `thread.` / `sync.` and
    after a type's `.`, and the new members as read-only properties."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("thread_sync.charmi")
        cls.diags = cls.c.open(cls.uri, THREAD_PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(THREAD_PROGRAM, needle, 0, delta)
        return ffi_hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def complete(self, old: str, new: str, at: str, version: int) -> list[str]:
        text = THREAD_PROGRAM.replace(old, new)
        self.c.change(self.uri, version, [{"text": text}])
        self.c.diagnostics_for(self.uri, version)
        try:
            line, ch = find(text, at, 0, len(at))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            return [i["label"] for i in r["items"]]
        finally:
            self.c.change(self.uri, version + 1, [{"text": THREAD_PROGRAM}])
            self.c.diagnostics_for(self.uri, version + 1)

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_reflection(self):
        self.assertIn("false", self.hover("Raw.send", 5))
        self.assertIn("true", self.hover("u32.sync", 5))
        self.assertIn("u8", self.hover(".result ==", 2))

    def test_hover_thread_and_sync(self):
        h = self.hover("thread.spawn(", 8)
        self.assertIn("fn std.thread.spawn(comptime F: type = {closure@", h)
        self.assertIn("JoinHandle(u32)", h)
        self.assertIn("comes back unrun", h)
        h = self.hover("Atomic(u32)", 1)
        self.assertIn("Atomic", h)
        h = self.hover("sync.fence(", 6)
        self.assertIn("fn std.sync.fence(", h)
        self.assertIn("orders nothing", h)

    def test_completion(self):
        labels = self.complete("    let r = match thread.spawn(", "    let r = match thread.\n    let r0 = match thread.spawn(",
                               "let r = match thread.", 10)
        for name in ("spawn", "Scope", "JoinHandle", "ScopedHandle", "SpawnError", "available_parallelism",
                     "yield_now"):
            self.assertIn(name, labels)
        self.assertNotIn("thread_main", labels)
        labels = self.complete("    let s2 = u32.sync\n", "    let s2 = sync.\n", "let s2 = sync.", 20)
        for name in ("Mutex", "RwLock", "Atomic", "Channel", "Ordering", "fence"):
            self.assertIn(name, labels)
        labels = self.complete("    let s2 = u32.sync\n", "    let s2 = Raw.\n", "let s2 = Raw.", 30)
        self.assertIn("send", labels)
        self.assertIn("sync", labels)

    def test_semantic_tokens(self):
        data = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})["data"]
        types = ["namespace", "type", "struct", "enum", "parameter", "variable", "property",
                 "enumMember", "function", "method", "operator", "typeParameter"]
        lines = THREAD_PROGRAM.split("\n")
        found = set()
        line = ch = 0
        for i in range(0, len(data), 5):
            dl, dc, n, t, m = data[i:i + 5]
            line += dl
            ch = ch + dc if dl == 0 else dc
            word = lines[line][ch:ch + n]
            if word in ("send", "sync", "result") and types[t] == "property":
                found.add(word)
        self.assertEqual(found, {"send", "sync", "result"})


CRYPTO_PROGRAM = """\
import std.collections.List
import std.crypto
import std.crypto.aead
import std.crypto.ct
import std.crypto.secret.Secret
import std.crypto.unauthenticated
import std.heap

fn wrap(r: &crypto.Random, buf: []mut u8) !bool {
    let key = Secret(16).from(&([1u8] ** 16))
    defer key.deinit()
    var c = unauthenticated.Aes128Cfb8.encryptor(&key, key.expose())?
    errdefer c.deinit()
    var out: [4]u8 = [0u8] ** 4
    c.update("abcd", &mut out)?
    c.deinit()
    let k32: [32]u8 = [2u8] ** 32
    let g = aead.Key(aead.Algo.Aes256Gcm).from_bytes(&k32)?
    errdefer g.deinit()
    let nonce: [12]u8 = [3u8] ** 12
    var xs = List(u8).from_slice(heap.page(), &out)?
    defer xs.deinit()
    g.seal(aead.Nonce(aead.Algo.Aes256Gcm).from_wire_unchecked(&nonce), "", &mut xs)?
    let opened = g.open(nonce, "", &mut xs)
    g.deinit()
    let _ = (r, buf)
    Ok(opened.is_ok() and crypto.ct.eq(xs.as_slice(), &out))
}

pub fn main(env: Env) !void {
    errdefer env.finish()
    let r = env.random()
    var b: [4]u8 = [0u8] ** 4
    let _ = wrap(r, &mut b)?
    env.finish()
    Ok({})
}
"""


class CryptoFeatureTest(unittest.TestCase):
    """Phase 6f (decisions D-368..D-374): hover and completion for
    `env.random()`, `crypto.ct.eq`, `Aes128Cfb8.update` and
    `aead.Key.open`; completion after `import std.crypto.`; the
    `crypto.secure_zero` intrinsic and std.crypto's package-private items
    are not offered to user code; opening a std/crypto file publishes
    nothing."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("crypto_demo.charmi")
        cls.diags = cls.c.open(cls.uri, CRYPTO_PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(CRYPTO_PROGRAM, needle, 0, delta)
        return ffi_hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def complete(self, old: str, new: str, at: str, version: int) -> list[str]:
        self.assertIn(old, CRYPTO_PROGRAM, "a stale anchor sends unchanged text and no diagnostics come back")
        text = CRYPTO_PROGRAM.replace(old, new)
        self.c.change(self.uri, version, [{"text": text}])
        self.c.diagnostics_for(self.uri, version)
        try:
            line, ch = find(text, at, 0, len(at))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            return [i["label"] for i in r["items"]]
        finally:
            self.c.change(self.uri, version + 1, [{"text": CRYPTO_PROGRAM}])
            self.c.diagnostics_for(self.uri, version + 1)

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover(self):
        h = self.hover("env.random()", 5)
        self.assertIn("pub fn random(self: &std.env.Env) &std.crypto.random.Random", h)
        self.assertIn("secure-random capability", h)
        h = self.hover("crypto.ct.eq", 10)
        self.assertIn("fn eq(a: []u8, b: []u8) bool", h)
        self.assertIn("depends only on", h)
        h = self.hover("c.update(", 2)
        self.assertIn("fn update(self: &mut std.crypto.unauthenticated.Aes128Cfb8,", h)
        self.assertIn("InvalidLength", h)
        h = self.hover("g.open(", 2)
        self.assertIn("fn open(", h)
        self.assertIn("any altered byte is `BadTag`", h)

    def test_completion(self):
        labels = self.complete("    let r = env.random()\n", "    let r = env.\n", "let r = env.", 10)
        self.assertIn("random", labels)
        self.assertIn("clock", labels)
        labels = self.complete("import std.crypto.ct\n", "import std.crypto.\n", "import std.crypto.", 20)
        for m in ("aead", "ct", "random"):
            self.assertIn(m, labels)
        labels = self.complete("    let _ = (r, buf)\n", "    let _ = (r, buf)\n    let _ = ct.\n", "let _ = ct.", 30)
        for name in ("eq", "select_u8", "zero"):
            self.assertIn(name, labels)
        self.assertNotIn("secure_zero", labels)
        labels = self.complete("    let _ = (r, buf)\n", "    let _ = (r, buf)\n    let _ = crypto.\n", "let _ = crypto.", 40)
        for name in ("Random", "CryptoError", "ct", "aead", "unauthenticated"):
            self.assertIn(name, labels)
        labels = self.complete("import std.crypto.ct\n", "import std.crypto.ct\nimport std.crypto.random\n"
                               "const X = random.\n", "const X = random.", 50)
        self.assertIn("Random", labels)
        self.assertNotIn("make_random", labels)
        self.assertNotIn("retire_random", labels)

    def test_opening_std_crypto_files(self):
        for rel in ("std/crypto.charmi", "std/crypto/random.charmi", "std/crypto/ct.charmi", "std/crypto/aead.charmi",
                    "std/crypto/unauthenticated.charmi", "std/crypto/secret.charmi"):
            path = os.path.join(ROOT, rel)
            with open(path, encoding="utf-8") as f:
                text = f.read()
            self.assertEqual(self.c.open("file://" + path, text), [], rel)


JSON_PROGRAM = """\
import std.json
import std.heap

const Job = struct { pub id: u32, pub next: *u8 }

fn first(doc: &json.Document) bool {
    let v = doc.root().get("a")
    v.is_some()
}

fn dump(j: &Job, w: &mut json.Writer) json.WriteError!void {
    json.encode(Job, j, w)
}

pub fn main() i32 { 0 }
"""


class JsonFeatureTest(unittest.TestCase):
    """Phase 6g (decisions D-376..D-381): hover on `json.encode` and
    `JsonRef.get` shows their `///` docs, the C0005 of a type with a pointer
    field names the field path in its related information, completion after
    `import std.json.` and `json.`, and opening each std/json file publishes
    nothing."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("json_demo.charmi")
        cls.diags = cls.c.open(cls.uri, JSON_PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(JSON_PROGRAM, needle, 0, delta)
        return ffi_hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def complete(self, old: str, new: str, at: str, version: int) -> list[str]:
        text = JSON_PROGRAM.replace(old, new)
        self.c.change(self.uri, version, [{"text": text}])
        self.c.diagnostics_for(self.uri, version)
        try:
            line, ch = find(text, at, 0, len(at))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            return [i["label"] for i in r["items"]]
        finally:
            self.c.change(self.uri, version + 1, [{"text": JSON_PROGRAM}])
            self.c.diagnostics_for(self.uri, version + 1)

    def test_c0005_names_the_field_path(self):
        self.assertEqual([d["code"] for d in self.diags], ["C0005"])
        d = self.diags[0]
        self.assertIn("Job.next", d["message"])
        msgs = [r["message"] for r in d["relatedInformation"]]
        self.assertTrue(any("`Job.next`" in m and "no JSON form" in m for m in msgs), msgs)
        self.assertTrue(any("instance" in m for m in msgs), msgs)

    def test_hover(self):
        h = self.hover("json.encode", 6)
        self.assertIn("fn std.json.encode(comptime T: type", h)
        self.assertIn("by reflection over `T`", h)
        h = self.hover('.get("a")', 2)
        self.assertIn("fn get(self: std.json.JsonRef, key: []u8) ?std.json.JsonRef", h)
        self.assertIn("first member of an object", h)

    def test_completion(self):
        labels = self.complete("import std.heap\n", "import std.json.\n", "import std.json.", 10)
        for m in ("write", "derive"):
            self.assertIn(m, labels)
        labels = self.complete("    v.is_some()\n", "    json.\n", "    json.", 20)
        for name in ("parse", "Document", "JsonRef", "Writer", "encode", "decode", "ParseOptions", "write"):
            self.assertIn(name, labels)

    def test_opening_std_json_files(self):
        for rel in ("std/json.charmi", "std/json/write.charmi", "std/json/derive.charmi"):
            path = os.path.join(ROOT, rel)
            with open(path, encoding="utf-8") as f:
                text = f.read()
            self.assertEqual(self.c.open("file://" + path, text), [], rel)


FIBER_PROGRAM = """\
import std.fiber
import std.fiber.Conn
import std.fiber.InboxReceiver
import std.fiber.Scheduler

fn next(c: &Conn, rx: &mut InboxReceiver(u32)) u32 {
    match fiber.select(Conn, c, u32, rx) {
        Ok(.Message(v)) => v,
        Ok(.Readable) => 1,
        Ok(.Closed) => 2,
        Err(_) => 3,
    }
}

fn serve(env: &Env) !u32 {
    let s = Scheduler.init(env.allocator(), env.clock())?
    let h = s.spawn(65536, fn || () u32 {
        fiber.yield_now()
        7
    })
    let r = match h {
        Ok(h) => h.join(),
        Err((_, f)) => f(),
    }
    s.close()
    Ok(r)
}

pub fn main(env: Env) !void {
    let r = serve(&env)
    env.finish()
    let _ = r?
    Ok({})
}
"""


class FiberFeatureTest(unittest.TestCase):
    """Phase 6i (decisions D-391..D-398): std.fiber in the editor -- no
    diagnostics, hover with the docs, completion after `fiber.` and after a
    `Scheduler` value's `.`."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("fibers.charmi")
        cls.diags = cls.c.open(cls.uri, FIBER_PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(FIBER_PROGRAM, needle, 0, delta)
        return ffi_hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def complete(self, old: str, new: str, at: str, version: int) -> list[str]:
        text = FIBER_PROGRAM.replace(old, new)
        self.c.change(self.uri, version, [{"text": text}])
        self.c.diagnostics_for(self.uri, version)
        try:
            line, ch = find(text, at, 0, len(at))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            return [i["label"] for i in r["items"]]
        finally:
            self.c.change(self.uri, version + 1, [{"text": FIBER_PROGRAM}])
            self.c.diagnostics_for(self.uri, version + 1)

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover(self):
        h = self.hover("s.spawn(", 3)
        self.assertIn("fn std.fiber.Scheduler.spawn(", h)
        self.assertIn("JoinHandle(u32)", h)
        self.assertIn("comes", h)
        h = self.hover("fiber.yield_now(", 7)
        self.assertIn("fn yield_now() void", h)
        self.assertIn("queued fibers", h)
        h = self.hover("Scheduler.init(", 11)
        self.assertIn("InitError!", h)
        # fiber-select (D-2950): the signature and the doc's wake-up order
        h = self.hover("fiber.select(", 7)
        self.assertIn("fn std.fiber.select(", h)
        self.assertIn("std.fiber.Selected(u32)", h)
        self.assertIn("A waiting value wins", h)

    def test_completion(self):
        labels = self.complete("        fiber.yield_now()\n", "        fiber.\n        fiber.yield_now()\n",
                               "        fiber.", 10)
        for name in ("Scheduler", "JoinHandle", "Conn", "Listener", "Inbox", "InboxSender", "InboxReceiver",
                     "SpawnError", "InitError", "spawn", "yield_now", "sleep", "wait_readable", "wait_writable",
                     "connect", "send", "lock", "select", "Selected"):
            self.assertIn(name, labels)
        for hidden in ("switch", "tls_slot", "Context", "State", "drive", "park"):
            self.assertNotIn(hidden, labels)
        labels = self.complete("    s.close()\n", "    s.\n    s.close()\n", "    s.", 20)
        for name in ("spawn", "run", "live", "close"):
            self.assertIn(name, labels)


UNSAFE_PROGRAM = """\
extern "c" { fn puts(s: *u8) i32 }

fn shout() Tokens {
    // SAFETY: a literal string is NUL-terminated.
    quote { unsafe { puts("a".ptr) } }
}

// SAFETY: puts reads a NUL-terminated string.
unsafe fn raw() i32 { 0 }

fn poke(comptime T: type, x: T) i32 {
    // SAFETY: as above.
    unsafe { puts("p".ptr) }
}

pub fn main() i32 {
    let a = shout()
    // SAFETY: as above.
    let b = unsafe { puts("b".ptr) }
    a +% b +% poke(u8, 1) +% poke(i32, 2) +% unsafe { raw() }
}

test "t" {
    // SAFETY: as above.
    let _ = unsafe { puts("t".ptr) }
}
"""


class UnsafeAuditFeatureTest(unittest.TestCase):
    """Phase 7b (decisions D-437): the "N unsafe (M macro-made)" code lens
    and the hover of a macro call that makes an `unsafe` (the same sites
    `charmc audit` lists: ``hir.unsafe_sites``)."""

    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("unsafe_audit.charmi")
        cls.diags = cls.c.open(cls.uri, UNSAFE_PROGRAM)

    @classmethod
    def tearDownClass(cls):
        cls.c.shutdown_and_exit()

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_lens_counts_the_sites_the_audit_lists(self):
        lenses = self.c.request("textDocument/codeLens", {"textDocument": {"uri": self.uri}})
        titles = [(x["command"]["title"], x["command"]["command"], x["range"]["start"]["line"]) for x in lenses]
        # raw, poke (one site, two instances), the block in main, `unsafe { raw() }`, the macro-made one in
        # main, the test's: six sites, one of them macro-made; beside "Run all tests" / "Run test".
        self.assertEqual(titles[0], ("6 unsafe (1 macro-made)", "charmi.audit", 0))
        self.assertEqual([t[1] for t in titles[1:]], ["charmi.runTests", "charmi.runTest"])
        self.assertTrue(lenses[0]["command"]["arguments"][0].endswith("unsafe_audit.charmi"))

    def test_hover_on_a_macro_that_makes_unsafe(self):
        line, ch = find(UNSAFE_PROGRAM, "shout()\n    // SAFETY")
        h = self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch + 2))
        text = h["contents"]["value"]
        self.assertIn("expands to", text)
        self.assertIn("This call makes an `unsafe` block, attributed to the macro `shout`", text)
        self.assertIn("unsafe_audit.charmi:3", text)

    def test_no_lens_without_unsafe(self):
        text = UNSAFE_PROGRAM.replace("unsafe { puts", "{ puts").replace("unsafe fn", "fn").replace(
            "quote { unsafe {", "quote { {").replace("unsafe { raw() }", "{ raw() }")
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("unsafe_none.charmi")
            c.open(uri, text)
            lenses = c.request("textDocument/codeLens", {"textDocument": {"uri": uri}})
            self.assertEqual([x["command"]["command"] for x in lenses], ["charmi.runTests", "charmi.runTest"])
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()


SUGAR_PROGRAM = """\
const Bad = enum { Broken }

fn count(xs: []u32) usize { xs.len }

fn finish() Bad!void { Ok() }

pub fn main() i32 {
    let empty: []u32 = &[]
    let n = count(&[])
    let word = if n == 0 { "" } else { "s" }
    let _ = finish()
    0
}
"""


class Phase11bSugarTest(unittest.TestCase):
    """D-1610: `Ok()`, `&[]` from the expected type and the literal-branch join check without
    errors; hover on the bindings shows the inferred types."""

    def test_sugar_checks_and_hovers(self):
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("sugar.charmi")
            diags = c.open(uri, SUGAR_PROGRAM)
            self.assertEqual([d for d in diags if d.get("severity") == 1], [], diags)
            line, ch = find(SUGAR_PROGRAM, "empty:")
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line, ch)))
            self.assertIn("let empty: []u32", h)
            line, ch = find(SUGAR_PROGRAM, "word =")
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line, ch)))
            self.assertIn("let word: []u8", h)
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()


EQUALITY_PROGRAM = """\
const Op = enum(u8) { Add = 1, Sub = 2, Mul }

fn same(a: Op, b: Op) bool { a == b }

fn word(s: []u8, o: ?u32) bool { s == "fn" and o == Some(3) }

pub fn main() i32 {
    let m = Op.Mul as u8
    let back = Op.try_from(m)
    if same(Op.Add, Op.Sub) or word("x", None) { return 1 }
    if back == Some(Op.Mul) { return 0 }
    2
}
"""


class Phase11hEqualityTest(unittest.TestCase):
    """D-1670, D-1671: `==` on enums, options and slices and the explicit discriminants check without errors;
    hover on a variant shows its discriminant, on the cast result its type."""

    def test_equality_checks_and_hovers(self):
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("equality.charmi")
            diags = c.open(uri, EQUALITY_PROGRAM)
            self.assertEqual([d for d in diags if d.get("severity") == 1], [], diags)
            line, ch = find(EQUALITY_PROGRAM, "Sub = 2")
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line, ch)))
            self.assertIn("Op.Sub = 2", h)
            line, ch = find(EQUALITY_PROGRAM, "back =")
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line, ch)))
            self.assertIn("let back: ?Op", h)
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()

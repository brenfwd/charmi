"""In-process unit tests for the language server's building blocks: UTF-16
positions, framing, the analysis pipeline (same diagnostics as ``charmi0
check``) and the symbol index (generic over unknown node classes)."""

from __future__ import annotations

import dataclasses
import glob
import io
import os
import unittest

from charmi0 import ast as A
from charmi0 import diagnostics as D
from charmi0 import driver
from charmi0.lsp import analysis, index
from charmi0.lsp import jsonrpc as J
from charmi0.lsp.documents import LineIndex, TextDocument, uri_to_path, path_to_uri

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class LineIndexTest(unittest.TestCase):
    def test_ascii(self):
        li = LineIndex("ab\ncd\n")
        self.assertEqual(li.position_at(0), {"line": 0, "character": 0})
        self.assertEqual(li.position_at(4), {"line": 1, "character": 1})
        self.assertEqual(li.offset_at(1, 1), 4)
        self.assertEqual(li.position_at(6), {"line": 2, "character": 0})

    def test_utf16_surrogates(self):
        text = "a😀b\nü😀😀x"
        li = LineIndex(text)
        # 'b' is code point 2 but UTF-16 unit 3.
        self.assertEqual(li.position_at(2), {"line": 0, "character": 3})
        self.assertEqual(li.offset_at(0, 3), 2)
        # A position inside the surrogate pair snaps to the code point start.
        self.assertEqual(li.offset_at(0, 2), 1)
        x = text.index("x")
        self.assertEqual(li.position_at(x), {"line": 1, "character": 5})
        self.assertEqual(li.offset_at(1, 5), x)
        for off in range(len(text) + 1):
            p = li.position_at(off)
            self.assertEqual(li.offset_at(p["line"], p["character"]), off)

    def test_line_terminators_and_clamping(self):
        text = "ab\r\ncd\ref\n"
        li = LineIndex(text)
        self.assertEqual(li.line_count, 4)
        self.assertEqual(li.offset_at(1, 0), 4)
        self.assertEqual(li.offset_at(2, 1), 8)
        self.assertEqual(li.offset_at(0, 99), 2)  # past the line end: end of line
        self.assertEqual(li.offset_at(99, 0), len(text))  # past the end: end of document
        self.assertEqual(li.position_at(3), {"line": 0, "character": 2})  # inside \r\n

    def test_incremental_changes(self):
        doc = TextDocument("file:///tmp/x.charmi", "let a = '😀' +% b\n", 1)
        doc.apply_change({"range": {"start": {"line": 0, "character": 16},
                                    "end": {"line": 0, "character": 17}}, "text": "c"})
        self.assertEqual(doc.text, "let a = '😀' +% c\n")
        doc.apply_change({"text": "new"})
        self.assertEqual(doc.text, "new")

    def test_uris(self):
        self.assertEqual(uri_to_path("file:///home/me/a%20b.charmi"), "/home/me/a b.charmi")
        self.assertEqual(uri_to_path("untitled:Untitled-1"), "untitled:Untitled-1")
        self.assertEqual(path_to_uri("/home/me/a b.charmi"), "file:///home/me/a%20b.charmi")


class Trickle(io.RawIOBase):
    """A stream that returns at most ``n`` bytes per read."""

    def __init__(self, data: bytes, n: int):
        self.data = data
        self.pos = 0
        self.n = n

    def readable(self):
        return True

    def readinto(self, b):
        chunk = self.data[self.pos:self.pos + min(self.n, len(b))]
        b[:len(chunk)] = chunk
        self.pos += len(chunk)
        return len(chunk)


class FramingTest(unittest.TestCase):
    def reader(self, data: bytes, n: int = 3):
        return J.MessageReader(io.BufferedReader(Trickle(data, n), buffer_size=4))

    def test_chunked_messages(self):
        data = J.encode_message({"a": "😀"}) + J.encode_message([1, 2])
        r = self.reader(data, 1)
        self.assertEqual(r.read(), {"a": "😀"})
        self.assertEqual(r.read(), [1, 2])
        self.assertIsNone(r.read())

    def test_bad_frames_are_skipped(self):
        data = (b"Content-Type: x\r\n\r\n" + b"Content-Length: 3\r\n\r\n{x}" +
                J.encode_message({"ok": True}))
        r = self.reader(data)
        with self.assertRaises(J.FramingError):
            r.read()
        with self.assertRaises(J.ParseError):
            r.read()
        self.assertEqual(r.read(), {"ok": True})

    def test_truncated_body_is_eof(self):
        r = self.reader(b"Content-Length: 10\r\n\r\n{}")
        self.assertIsNone(r.read())


def corpus() -> list[str]:
    files = sorted(glob.glob(os.path.join(ROOT, "tests", "run", "**", "*.charmi"), recursive=True))
    files += sorted(glob.glob(os.path.join(ROOT, "tests", "reject", "**", "*.charmi"), recursive=True))
    return files


def summary(items) -> list[tuple]:
    return sorted((d.code, d.span.start if d.span else -1, d.span.end if d.span else -1) for d in items)


class PipelineTest(unittest.TestCase):
    def test_same_diagnostics_as_charmi0_check(self):
        """For every corpus file, the published diagnostics are exactly those
        of `charmi0 check` (same codes and spans).  A module of a package
        that is not its entry module is checked as a library module (its
        `main` is not the program's; phase 2.1), as the driver does with
        `entry_main=False`."""
        files = corpus()
        self.assertTrue(files)
        for path in files:
            with self.subTest(path=os.path.relpath(path, ROOT)):
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                diags = D.Diagnostics()
                entry = analysis.is_entry_module(path)
                driver.compile_file(path, driver.Options(check_only=True, entry_main=entry), diags)
                a = analysis.analyze(path, text)
                want = [(d.code, d.span.line if d.span else 0) for d in diags.items]
                got = [(d.code, d.span.line if d.span else 0) for d in a.diagnostics]
                self.assertEqual(sorted(got), sorted(want))
                self.assertEqual(summary(a.diagnostics), summary(diags.items))

    def test_index_builds_cleanly_on_corpus(self):
        for path in corpus():
            with self.subTest(path=os.path.relpath(path, ROOT)):
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                a = analysis.analyze(path, text)
                idx = index.build_index(a)
                self.assertEqual(idx.errors, [])
                if a.module is not None and a.module.items:
                    self.assertTrue(idx.top)
                # Every occurrence covers exactly its def's name (or `Self`);
                # a module's def is named by its last segment (phase 2.1).
                for o in idx.occ_list:
                    t = text[o.start:o.end]
                    self.assertIn(t, (o.defn.name, "Self", "extern", "test"), (o, t))
                # The other modules of the analysis index cleanly too.
                if idx.program is not None:
                    for other in idx.program.all_indexes():
                        self.assertEqual(other.errors, [], other.path)
                        for o in other.occ_list:
                            t = other.text[o.start:o.end]
                            self.assertIn(t, (o.defn.name, "Self", "extern", "test"), (other.path, o, t))

    def test_too_many_errors_truncates_like_driver(self):
        text = "pub fn main() i32 {\n" + "".join(f"    nope{i} +% 1\n" for i in range(80)) + "    0\n}\n"
        a = analysis.analyze("many.charmi", text)
        self.assertEqual(len(a.diagnostics), D.MAX_ERRORS)
        self.assertTrue(all(d.code == "N001" for d in a.diagnostics))

    def test_stray_stage_exception_is_i001(self):
        os.environ[analysis.FAULT_ENV] = "lower"
        try:
            a = analysis.analyze("x.charmi", "pub fn main() i32 { 0 }\n")
        finally:
            del os.environ[analysis.FAULT_ENV]
        self.assertEqual([d.code for d in a.diagnostics], ["I001"])
        self.assertIsNotNone(a.hprog)
        self.assertEqual(a.failures[0].stage, "lower")

    def test_range_analysis_is_the_third_cir_checker(self):
        # Phase 3a (decisions D-113, D-114): P001 comes from the range
        # analysis on CIR, next to a linearity error, and only for what it
        # cannot prove (`b + 1` after `b < 10` is fine).
        text = ("const T = linear struct { id: u32 }\n"
                "fn f(a: u32, b: u32) u32 {\n"
                "    let t = T { id: 1 }\n"
                "    if b < 10 { return b + 1 }\n"
                "    a + b\n"
                "}\n"
                "pub fn main() i32 { 0 }\n")
        a = analysis.analyze("r.charmi", text)
        got = sorted((d.code, d.span.line) for d in a.diagnostics)
        self.assertEqual(got, [("L001", 4), ("L001", 6), ("P001", 5)])
        self.assertEqual(a.stages_run[len(a.stages_run) - 4:], ["linearity", "borrow", "ranges", "callgraph"])
        os.environ[analysis.FAULT_ENV] = "ranges"
        try:
            a = analysis.analyze("r.charmi", "pub fn main() i32 { 0 }\n")
        finally:
            del os.environ[analysis.FAULT_ENV]
        self.assertEqual([d.code for d in a.diagnostics], ["I001"])
        self.assertEqual(a.failures[0].stage, "ranges")

    def test_recursion_is_the_fourth_cir_checker(self):
        # Phase 3d (decisions D-127): P006 comes from the call graph after
        # the other CIR checkers, as in `charmi0 check`; recursion through
        # an `@recursive` function is accepted, and P007 (after codegen) is
        # never published.
        text = ("fn f(n: u32) u32 {\n"
                "    if n == 0 { return 0 }\n"
                "    f(n - 1)\n"
                "}\n"
                "@recursive(max_depth = 3)\n"
                "fn g(n: u32) !u32 {\n"
                "    if n == 0 { return Ok(0) }\n"
                "    g(n - 1)\n"
                "}\n"
                "pub fn main() i32 {\n"
                "    var big = [0u8] ** 16000000\n"
                "    big[0] = 1\n"
                "    f(3) +% 1\n"
                "    0\n"
                "}\n")
        a = analysis.analyze("rec.charmi", text)
        self.assertEqual([(d.code, d.span.line) for d in a.diagnostics], [("P006", 3)])
        self.assertEqual(a.stages_run[len(a.stages_run) - 1], "callgraph")
        os.environ[analysis.FAULT_ENV] = "callgraph"
        try:
            a = analysis.analyze("rec.charmi", "pub fn main() i32 { 0 }\n")
        finally:
            del os.environ[analysis.FAULT_ENV]
        self.assertEqual([d.code for d in a.diagnostics], ["I001"])
        self.assertEqual(a.failures[0].stage, "callgraph")

    def test_constant_oob_move_publishes_p005_only(self):
        # Phase 3b (decisions D-119): a linear element moved out at a
        # constant index past the end is P005 alone; the HIR is not
        # lowerable, so the CIR checkers do not run (like the driver).
        text = ("const Fd = linear struct { n: i32 }\n"
                "fn a(xs: [3]Fd) Fd { xs[5] }\n"
                "pub fn main() i32 { 0 }\n")
        a = analysis.analyze("oob.charmi", text)
        self.assertEqual([(d.code, d.span.line) for d in a.diagnostics], [("P005", 2)])
        self.assertNotIn("lower", a.stages_run)


@dataclasses.dataclass(eq=False)
class FutureExpr(A.Expr):
    """An AST node class the index has never heard of."""

    inner: A.Expr
    extra: list


@dataclasses.dataclass(eq=False)
class FuturePat(A.Pattern):
    sub: A.Pattern


class GenericWalkTest(unittest.TestCase):
    def test_unknown_ast_nodes_are_walked(self):
        text = "pub fn main() i32 {\n    let a = 1\n    a\n}\n"
        a = analysis.analyze("w.charmi", text)
        # Wrap the tail `a` in an unknown node and add an unknown statement.
        body = a.module.items[0].body
        tail = body.tail
        body.tail = FutureExpr(tail.span, tail, [tail, (1, tail)])
        a.hprog = None  # AST-only index
        idx = index.build_index(a)
        self.assertEqual(idx.errors, [])
        o = idx.occurrence_at(text.index("a\n}"))
        self.assertIsNotNone(o)
        self.assertEqual(o.defn.kind, "let")

    def test_unknown_hir_nodes_are_walked(self):
        from charmi0 import hir as H

        @dataclasses.dataclass(eq=False)
        class HFuture(H.HExpr):
            operands: list

        HFuture.__module__ = H.__name__
        text = "pub fn main() i32 {\n    let a = 1\n    a\n}\n"
        a = analysis.analyze("h.charmi", text)
        fn = a.hprog.functions[0]
        tail = fn.body.tail
        fn.body.tail = HFuture(tail.ty, tail.span, [tail])
        idx = index.build_index(a)
        self.assertEqual(idx.errors, [])
        o = idx.occurrence_at(text.index("a\n}"))
        self.assertEqual(o.source, "hir")
        self.assertEqual(str(idx.type_at(text.index("a\n}"))[2]), "i32")


COALESCE = """\
const Ticket = linear struct {
    id: u32,
    pub fn new(id: u32) Ticket { Ticket { id: id } }
}
fn f(o: ??u8, d: u8) u8 { (o ?? None) ?? d }
fn g(o: ?Ticket) Ticket { o ?? Ticket.new(1) }
fn h(o: ?u32) ?u32 {
    let v = o
        ?? return None
    Some(v)
}
pub fn main() i32 { 0 }
"""


class CoalesceTest(unittest.TestCase):
    """Phase 2.2 (decisions D-111): hover and semantic tokens for `??`."""

    def setUp(self):
        from charmi0.lsp import features
        self.F = features
        self.a = analysis.analyze("c.charmi", COALESCE)
        self.idx = index.build_index(self.a)
        self.li = LineIndex(COALESCE)

    def ops(self) -> list[int]:
        return [i for i in range(len(COALESCE) - 2) if COALESCE[i:i + 3] == "?? "]

    def hover_at(self, idx, offset):
        h = self.F.hover(idx, self.li, offset)
        assert h is not None
        return h["contents"]["value"], h["range"]

    def test_operators_are_indexed_not_type_prefixes(self):
        self.assertEqual(self.idx.errors, [])
        # `??u8` in the signature is two option prefixes, not an operator
        self.assertEqual([s for (s, e) in self.idx.coalesce_ops], self.ops())
        self.assertEqual(len(self.idx.coalesce_types), 4)

    def test_hover_shows_operand_and_result_types(self):
        first, second, linear, diverging = self.ops()
        md, rng = self.hover_at(self.idx, first + 1)
        self.assertIn("??u8 ?? ?u8", md)
        self.assertIn("result: `?u8`", md)
        self.assertEqual(rng, self.li.range_of(first, first + 2))
        md, _ = self.hover_at(self.idx, second)
        self.assertIn("?u8 ?? u8", md)
        self.assertIn("result: `u8`", md)
        md, _ = self.hover_at(self.idx, linear)
        self.assertIn("?Ticket ?? Ticket", md)
        self.assertIn("consumed", md)
        md, _ = self.hover_at(self.idx, diverging)
        self.assertIn("?u32 ?? never", md)
        self.assertIn("leaves", md)
        # next to the operator, hover is unchanged: the type prefix and a name
        sig = COALESCE.index("??u8")
        md, _ = self.hover_at(self.idx, sig + 2)
        self.assertNotIn("option default", md)

    def test_hover_without_hir(self):
        self.a.hprog = None
        idx = index.build_index(self.a)
        first = self.ops()[0]
        md, _ = self.hover_at(idx, first)
        self.assertIn("option default", md)
        self.assertNotIn("result:", md)

    def test_semantic_tokens_mark_operators(self):
        data = self.F.semantic_tokens(self.idx, self.li)["data"]
        types = self.F.TOKEN_TYPES
        line = ch = 0
        lines = COALESCE.split("\n")
        found = []
        prev = (-1, -1)
        for i in range(0, len(data), 5):
            dl, dc, n, t, m = data[i:i + 5]
            line += dl
            ch = ch + dc if dl == 0 else dc
            self.assertGreater((line, ch), prev)  # sorted, as the relative encoding needs
            prev = (line, ch)
            if types[t] == "operator":
                found.append((line, lines[line][ch:ch + n]))
        self.assertEqual(found, [(4, "??"), (4, "??"), (5, "??"), (8, "??")])
        self.assertIn("operator", self.F.semantic_legend()["tokenTypes"])


if __name__ == "__main__":
    unittest.main()


ERROR_SETS = """\
const DigitError = enum { BadDigit(u8), Empty }
fn parse(s: []u8) !u32 {
    if s.len == 0 { return Err(DigitError.Empty) }
    if s.len > 4 { return Err(error.Huge) }
    Ok(1)
}
fn use(s: []u8) u32 {
    let r = parse(s)
    match r {
        Ok(v) => v,
        Err(e) => match e { .BadDigit(_) => 1, .Empty => 2, .Huge => 3 },
    }
}
pub fn main() i32 { 0 }
"""


class ErrorSetHoverTest(unittest.TestCase):
    """Phase 3c (decisions D-124): hovers show inferred error sets with their
    variants, like the compiler's diagnostics."""

    def test_hover_shows_the_variants(self):
        from charmi0.lsp import features
        a = analysis.analyze("e.charmi", ERROR_SETS)
        idx = index.build_index(a)
        li = LineIndex(ERROR_SETS)
        h = features.hover(idx, li, ERROR_SETS.index("r = parse"))
        self.assertIn("let r: parse.Error { BadDigit, Empty, Huge }!u32", h["contents"]["value"])
        h = features.hover(idx, li, ERROR_SETS.index("parse(s)\n"))
        self.assertIn("fn parse(s: []u8) parse.Error { BadDigit, Empty, Huge }!u32", h["contents"]["value"])


PIPELINE = """\
const Ticket = linear struct {
    id: u32,
    pub fn new(id: u32) Ticket { Ticket { id: id } }
    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self
        id
    }
}
fn double(x: u32) u32 { x *% 2 }
fn add(a: u32, b: u32) u32 { a +% b }
fn call0(f: fn() u32) u32 { f() }
fn unnamed(_: u32, b: u32) u32 { b }
pub fn main() i32 {
    let a: u32 = 5
    let b = a
        |> double(_)
        |> add(_, _)
    let c = Ticket.new(1) |> _.redeem()
    let d = 4 |> _ +% 1
    let e = b |> call0(fn || () u32 { 7 }) +% _
    _ = add(a, c)
    0
}
"""


class PipeOperatorTest(unittest.TestCase):
    """Phase 2.3 (decisions D-133): hover, definition, highlights, references
    and semantic tokens for `|>` and the topic `_`."""

    def setUp(self):
        from charmi0.lsp import features
        self.F = features
        self.a = analysis.analyze("p.charmi", PIPELINE)
        self.idx = index.build_index(self.a)
        self.li = LineIndex(PIPELINE)

    def pipes(self) -> list[int]:
        return [i for i in range(len(PIPELINE) - 1) if PIPELINE[i:i + 2] == "|>"]

    def hover_at(self, idx, offset):
        h = self.F.hover(idx, self.li, offset)
        assert h is not None
        return h["contents"]["value"], h["range"]

    def test_operators_and_topics_are_indexed(self):
        self.assertEqual(self.idx.errors, [])
        self.assertEqual([s for (s, e) in self.idx.pipe_ops], self.pipes())
        first, second, third, fourth, fifth = self.pipes()
        uses = {op[0]: len(self.idx.topic_uses(op)) for op in self.idx.pipe_ops}
        self.assertEqual(uses, {first: 1, second: 2, third: 1, fourth: 1, fifth: 1})
        # `_ = add(a, c)` discards and the unnamed parameter `_` is no topic
        discard = PIPELINE.index("_ = add")
        self.assertIsNone(self.idx.topic_at(discard))
        self.assertIsNone(self.idx.topic_at(PIPELINE.index("_: u32")))
        # pipelines with a hidden local are typed from the HIR block
        self.assertEqual(len(self.idx.pipe_types), 4)
        self.assertEqual(self.idx.pipe_literal, {(fourth, fourth + 2)})

    def test_hover_on_pipe_and_topic(self):
        first, second, third, fourth, _fifth = self.pipes()
        md, rng = self.hover_at(self.idx, first + 1)
        self.assertIn("u32 |> u32", md)
        self.assertIn("pipeline", md)
        self.assertEqual(rng, self.li.range_of(first, first + 2))
        md, _ = self.hover_at(self.idx, second)
        self.assertIn("(2 uses)", md)
        md, _ = self.hover_at(self.idx, third)
        self.assertIn("Ticket |> u32", md)
        self.assertIn("linear", md)
        md, _ = self.hover_at(self.idx, fourth)
        self.assertIn("the literal `4`", md)
        # `_`: the topic's type and its pipeline
        u = PIPELINE.index("_.redeem")
        md, rng = self.hover_at(self.idx, u)
        self.assertIn("_: Ticket", md)
        self.assertIn("`Ticket.new(1) |> ...`", md)
        self.assertIn("linear value", md)
        self.assertEqual(rng, self.li.range_of(u, u + 1))
        u = PIPELINE.index("add(_, _)") + 4
        md, _ = self.hover_at(self.idx, u)
        self.assertIn("_: u32", md)
        md, _ = self.hover_at(self.idx, PIPELINE.index("_ +% 1"))
        self.assertIn("_ = 4", md)

    def test_definition_highlights_references(self):
        u = PIPELINE.index("add(_, _)") + 4
        locs = self.F.definition(self.idx, self.li, "file:///p.charmi", u)
        # the left operand of the last stage: the whole `a |> double(_)` pipeline
        start = PIPELINE.index("a\n        |> double")
        end = PIPELINE.index("double(_)") + len("double(_)")
        self.assertEqual(locs, [{"uri": "file:///p.charmi", "range": self.li.range_of(start, end)}])
        hl = self.F.highlights(self.idx, self.li, u)
        first_u = PIPELINE.index("add(_, _)") + 4
        self.assertEqual([h["range"] for h in hl],
                         [self.li.range_of(first_u, first_u + 1), self.li.range_of(first_u + 3, first_u + 4)])
        refs = self.F.references(self.idx, self.li, "file:///p.charmi", first_u + 3, True)
        self.assertEqual(len(refs), 2)

    def test_hover_without_hir(self):
        self.a.hprog = None
        idx = index.build_index(self.a)
        first = self.pipes()[0]
        md, _ = self.hover_at(idx, first)
        self.assertIn("pipeline", md)
        self.assertNotIn("result:", md)
        md, _ = self.hover_at(idx, PIPELINE.index("_.redeem"))
        self.assertIn("`Ticket.new(1) |> ...`", md)

    def test_semantic_tokens(self):
        data = self.F.semantic_tokens(self.idx, self.li)["data"]
        types = self.F.TOKEN_TYPES
        mods = self.F.TOKEN_MODIFIERS
        line = ch = 0
        lines = PIPELINE.split("\n")
        ops = []
        topics = []
        for i in range(0, len(data), 5):
            dl, dc, n, t, m = data[i:i + 5]
            line += dl
            ch = ch + dc if dl == 0 else dc
            text = lines[line][ch:ch + n]
            if types[t] == "operator":
                ops.append(text)
            if text == "_":
                names = [mods[k] for k in range(len(mods)) if m & (1 << k)]
                topics.append((line, types[t], names))
        self.assertEqual(ops, ["|>"] * 5)
        self.assertEqual(topics, [(15, "variable", ["readonly"]), (16, "variable", ["readonly"]),
                                  (16, "variable", ["readonly"]), (17, "variable", ["readonly", "linear"]),
                                  (18, "variable", ["readonly"]), (19, "variable", ["readonly"])])

    def test_constant_topics(self):
        # Sema folds a constant left operand to a literal topic, which leaves
        # no HIR block: its type and value come from `HProgram.literal_topics`
        # (decisions D-134).
        text = ("const C: u32 = 4\n"
                "pub fn main() i32 {\n"
                "    let a = C |> _ *% 2\n"
                "    let b = (1 + 2) |> _ *% 2\n"
                "    if a == 8 { b } else { 1 }\n"
                "}\n")
        a = analysis.analyze("c.charmi", text)
        idx = index.build_index(a)
        li = LineIndex(text)
        self.assertEqual(idx.errors, [])
        self.assertEqual(len(idx.pipe_constants), 2)
        first = text.index("|>")
        second = text.index("|>", first + 1)
        md = self.F.hover(idx, li, first)["contents"]["value"]
        self.assertIn("u32 |> u32", md)
        self.assertIn("the constant `C` = `4`", md)
        md = self.F.hover(idx, li, first + 3)["contents"]["value"]
        self.assertIn("_: u32 = 4", md)
        md = self.F.hover(idx, li, second + 3)["contents"]["value"]
        self.assertIn("_ = 3", md)
        self.assertIn("comptime_int", md)
        locs = self.F.definition(idx, li, "file:///c.charmi", second + 3)
        start = text.index("(1 + 2)")
        self.assertEqual(locs, [{"uri": "file:///c.charmi", "range": li.range_of(start, start + 7)}])

    def test_underscore_outside_a_pipeline_is_not_a_topic(self):
        text = "fn f(_: u32) u32 {\n    let k = fn || () u32 { 1 }\n    k() |> fn || () u32 { _ }() +% _\n}\n"
        a = analysis.analyze("q.charmi", text)
        idx = index.build_index(a)
        # the `_` in the closure body is T035, not a topic; the last one is
        inner = text.index("{ _ }") + 2
        last = text.rindex("_")
        self.assertIsNone(idx.topic_at(inner))
        self.assertIsNotNone(idx.topic_at(last))

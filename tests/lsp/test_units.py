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
from tests.procs import corpus_wide, each_result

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
    files += sorted(glob.glob(os.path.join(ROOT, "tests", "test", "**", "*.charmi"), recursive=True))
    # files only: tests/reject/n009_module_is_dir has a directory named `data.charmi`
    return [f for f in files if os.path.isfile(f)]


def summary(items) -> list[tuple]:
    return sorted((d.code, d.span.start if d.span else -1, d.span.end if d.span else -1) for d in items)


def check_and_analyze(path: str, a: object = None) -> tuple[list, list, list, list]:
    """(got, want, summary got, summary want) of one corpus file: the
    server's diagnostics (of the analysis ``a``, None: a new one) and
    `charmi0 check`'s."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    diags = D.Diagnostics()
    entry = analysis.is_entry_module(path)
    driver.compile_file(path, driver.Options(check_only=True, entry_main=entry, tests=True), diags)
    if a is None:
        a = analysis.analyze(path, text)
    assert isinstance(a, analysis.Analysis)
    want = [(d.code, d.span.line if d.span else 0) for d in diags.items]
    got = [(d.code, d.span.line if d.span else 0) for d in a.diagnostics]
    return got, want, summary(a.diagnostics), summary(diags.items)


def index_failures(path: str, a: object = None) -> list[tuple]:
    """Index one corpus file (in a worker process, tests/procs.py) and
    return its first failing check as ("equal"|"true"|"in", assertion
    arguments...), or nothing: the index has no errors, a module with items
    has top-level defs, every occurrence covers exactly its def's name (or
    `Self`; a module's def is named by its last segment, phase 2.1), and
    the other modules of the analysis index cleanly too.  ``a``: the
    analysis to index (None: a new one)."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if a is None:
        a = analysis.analyze(path, text)
    assert isinstance(a, analysis.Analysis)
    idx = index.build_index(a)
    if idx.errors != []:
        return [("equal", idx.errors, [])]
    if a.module is not None and a.module.items and not idx.top:
        return [("true", bool(idx.top))]
    for o in idx.occ_list:
        t = text[o.start:o.end]
        names = (o.defn.name, "Self", "extern", "test")
        if t not in names:
            return [("in", t, names, str((o, t)))]
    if idx.program is not None:
        for other in idx.program.all_indexes():
            if other.errors != []:
                return [("equal", other.errors, [], other.path)]
            for o in other.occ_list:
                t = other.text[o.start:o.end]
                names = (o.defn.name, "Self", "extern", "test")
                if t not in names:
                    return [("in", t, names, str((other.path, o, t)))]
    return []


def corpus_file_results(path: str) -> tuple[object, object]:
    """Both corpus tests' part of one corpus file, from ONE analysis of it
    (in a worker process, tests/procs.py): (``check_and_analyze``'s result,
    ``index_failures``'s result), each the exception it raised instead if
    it raised.  The diagnostics are read before the index is built."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        a = analysis.analyze(path, text)
    except Exception as exc:
        return exc, exc
    results: list[object] = []
    for part in (check_and_analyze, index_failures):
        try:
            results.append(part(path, a))
        except Exception as exc:
            results.append(exc)
    return results[0], results[1]


_CORPUS_RESULTS: list[tuple[str, tuple[object, object]]] = []


def corpus_results() -> list[tuple[str, tuple[object, object]]]:
    """(path, ``corpus_file_results``) of every corpus file, computed once
    per process for the two tests of ``PipelineCorpusTest``."""
    if len(_CORPUS_RESULTS) == 0:
        for path, get in each_result(corpus_file_results, corpus()):
            _CORPUS_RESULTS.append((path, get()))
    return _CORPUS_RESULTS


def result_of(r: object) -> object:
    """A part of ``corpus_file_results``: the value, or raise what it raised."""
    if isinstance(r, BaseException):
        raise r
    return r


@corpus_wide
class PipelineCorpusTest(unittest.TestCase):
    """The two corpus-wide pipeline tests: one analysis per corpus file
    serves both (``corpus_results``), so they run in one process (one
    shard of tests/run_lsp.py)."""

    def test_same_diagnostics_as_charmi0_check(self):
        """For every corpus file, the published diagnostics are exactly those
        of `charmi0 check` (same codes and spans).  A module of a package
        that is not its entry module is checked as a library module (its
        `main` is not the program's; phase 2.1), as the driver does with
        `entry_main=False`.  Both check the file's `test` blocks (phase 5a,
        decisions D-211), also those of the `tests/test` corpus.  The files
        are checked in worker processes (tests/procs.py)."""
        files = corpus()
        self.assertTrue(files)
        for path, (diag_part, _index_part) in corpus_results():
            with self.subTest(path=os.path.relpath(path, ROOT)):
                got, want, summary_got, summary_want = result_of(diag_part)  # type: ignore[misc]
                self.assertEqual(sorted(got), sorted(want))
                self.assertEqual(summary_got, summary_want)

    def test_index_builds_cleanly_on_corpus(self):
        for path, (_diag_part, index_part) in corpus_results():
            with self.subTest(path=os.path.relpath(path, ROOT)):
                # The first failing check of index_failures, replayed.
                for kind, *args in result_of(index_part):  # type: ignore[attr-defined]
                    if kind == "equal":
                        self.assertEqual(*args)
                    elif kind == "true":
                        self.assertTrue(*args)
                    else:
                        self.assertIn(*args)


class PipelineTest(unittest.TestCase):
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


GENERICS = """\
const Ticket = linear struct {
    id: u32,
    pub fn new(id: u32) Ticket { Ticket { id: id } }
    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self
        id
    }
}
fn max(comptime T: type, a: T, b: T) T {
    if a > b { a } else { b }
}
pub fn keep(comptime T: type, x: T) T {
    let y = x
    y
}
fn List(comptime T: type) type {
    return struct {
        len: usize,
        pub fn init() Self { Self { len: 0 } }
        pub fn push(self: &mut Self, x: T) void { self.len = self.len +% 1 }
    }
}
fn Pair(comptime A: type, comptime B: type) type {
    return struct { first: A, second: B }
}
const P = Pair(i32, Ticket)
pub fn main() i32 {
    let m = max(i32, 1, 2)
    let n = max(u8, 3, 4)
    var l = List(u8).init()
    l.push(9)
    let q: Pair(i32, u8) = Pair(i32, u8) { first: 1, second: 2 }
    let p = P { first: 1, second: Ticket.new(2) }
    let P { first, second } = p
    let r = second.redeem()
    m
}
"""


class GenericsTest(unittest.TestCase):
    """Phase 4b (decisions D-145..D-150): one HIR body per generic, hovers
    of generics, instances and constructed types, uses of members of
    constructed types, `typeParameter` tokens."""

    @classmethod
    def setUpClass(cls):
        from charmi0.lsp import features
        cls.features = features
        cls.a = analysis.analyze("g.charmi", GENERICS)
        cls.idx = index.build_index(cls.a)
        cls.li = LineIndex(GENERICS)

    def hover(self, needle: str, delta: int = 0) -> str:
        h = self.features.hover(self.idx, self.li, GENERICS.index(needle) + delta)
        self.assertIsNotNone(h, needle)
        return h["contents"]["value"]

    def test_clean(self):
        self.assertEqual([d.code for d in self.a.diagnostics], [])
        self.assertEqual(self.idx.errors, [])

    def test_one_expression_type_per_span(self):
        # `max` has two instances; its body is linked once (the first).
        lo = GENERICS.index("if a > b")
        hi = GENERICS.index("pub fn keep")
        seen: set[tuple[int, int]] = set()
        n = 0
        for (s, e, _order, _ty) in self.idx.expr_types:
            if lo <= s and e <= hi:
                self.assertNotIn((s, e), seen, GENERICS[s:e])
                seen.add((s, e))
                n += 1
        self.assertGreater(n, 0)

    def test_generic_hover_lists_instances(self):
        h = self.hover("max(comptime")
        self.assertIn("fn max(comptime T: type, a: T, b: T) T", h)
        self.assertIn("instances: `max(i32)`, `max(u8)`", h)

    def test_body_of_first_instance_says_so(self):
        h = self.hover("a > b")
        self.assertIn("a: i32", h)
        self.assertIn("in instance `max(i32)`", h)

    def test_pre_checked_body_shows_the_parameter(self):
        h = self.hover("y = x")
        self.assertIn("let y: T", h)
        self.assertNotIn("in instance", h)

    def test_constructed_type_hovers(self):
        h = self.hover("Pair(i32, u8) =")
        self.assertIn("struct Pair(i32, u8) { first: i32, second: u8 }", h)
        self.assertIn("kind: **free**", h)
        h = self.hover("P = Pair")
        self.assertIn("struct Pair(i32, Ticket) { first: i32, second: Ticket }", h)
        self.assertIn("kind: **linear**", h)
        h = self.hover("Pair(i32, Ticket)")
        self.assertIn("made by `Pair`", h)

    def test_member_of_constructed_type(self):
        r = self.features.definition(self.idx, self.li, "file:///g.charmi", GENERICS.index("push(9)"))
        self.assertEqual(len(r), 1)
        line = r[0]["range"]["start"]["line"]
        self.assertIn("pub fn push(", GENERICS.split("\n")[line])
        r = self.features.definition(self.idx, self.li, "file:///g.charmi", GENERICS.index("init()"))
        self.assertEqual(len(r), 1)
        r = self.features.definition(self.idx, self.li, "file:///g.charmi", GENERICS.index("max(u8"))
        self.assertEqual(r[0]["range"]["start"]["line"], 8)

    def test_type_parameter_tokens(self):
        legend = self.features.semantic_legend()["tokenTypes"]
        self.assertEqual(legend.index("typeParameter"), 11)  # appended: older indices unchanged
        self.assertEqual(legend[-1], "interface")  # phase 4g appended after it
        self.assertEqual(legend.index("operator"), 10)
        tp = legend.index("typeParameter")
        data = self.features.semantic_tokens(self.idx, self.li)["data"]
        lines = GENERICS.split("\n")
        line = 0
        col = 0
        found: list[str] = []
        i = 0
        while i < len(data):
            dl, dc, n, tt = data[i], data[i + 1], data[i + 2], data[i + 3]
            line += dl
            col = dc if dl > 0 else col + dc
            if tt == tp:
                found.append(f"{line}:{lines[line][col:col + n]}")
            i += 5
        self.assertIn("8:T", found)  # `comptime T: type`
        self.assertEqual(len([f for f in found if f.startswith("8:")]), 4)  # and its 3 uses

    def test_precheck_and_assert_free_errors_publish_like_check(self):
        text = (GENERICS.replace("pub fn keep(comptime T: type, x: T) T {\n    let y = x\n    y\n}",
                                 "pub fn keep(comptime T: type, x: T) T {\n    let y = x\n    x\n}"))
        a = analysis.analyze("g2.charmi", text)
        # `x` used after the move (L002) and `y` not consumed (L001), each a C003.
        self.assertEqual([d.code for d in a.diagnostics], ["C003", "C003"])
        diags = D.Diagnostics()
        path = os.path.join(ROOT, "tests", "lsp", "g2_tmp.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        try:
            driver.compile_file(path, driver.Options(check_only=True), diags)
        finally:
            os.remove(path)
        self.assertEqual(summary(a.diagnostics), summary(diags.items))
        for d in a.diagnostics:
            self.assertIn("pre-checked with `T` linear", [lab.message for lab in d.secondary])


BOXES = """\
fn Box(comptime T: type) type {
    return struct {
        val: T,
        const K: usize = 7
        pub fn get(self: &Self) T { self.val }
    }
}
const S = struct {
    const K: usize = 7
}
pub fn main() i32 {
    let a = Box(u8) { val: 1 }
    let x = a.get()
    let b = Box(u64) { val: 2 }
    let k = Box(u8).K
    let j = S.K
    0
}
"""


class ConstructedMemberTest(unittest.TestCase):
    """Phase 4b review (decisions D-153): inside a constructed type's
    member, a field is typed like the instance whose body is linked there;
    an associated constant of a constructed type has a hover and a
    definition like one of a plain struct."""

    @classmethod
    def setUpClass(cls):
        from charmi0.lsp import features
        cls.features = features
        cls.a = analysis.analyze("b.charmi", BOXES)
        cls.idx = index.build_index(cls.a)
        cls.li = LineIndex(BOXES)

    def hover(self, needle: str, delta: int = 0) -> str:
        h = self.features.hover(self.idx, self.li, BOXES.index(needle) + delta)
        self.assertIsNotNone(h, needle)
        return h["contents"]["value"]

    def test_clean(self):
        self.assertEqual([d.code for d in self.a.diagnostics], [])
        self.assertEqual(self.idx.errors, [])

    def test_field_in_member_body_is_typed_like_its_instance(self):
        h = self.hover("self.val }", 5)
        self.assertIn("val: u8", h)
        self.assertNotIn("u64", h)
        self.assertIn("in instance `Box(u8).get`", self.hover("self.val }"))

    def test_associated_const_of_constructed_type(self):
        h = self.hover("Box(u8).K", 8)
        self.assertIn("const K: usize = 7", h)
        defs = self.features.definition(self.idx, self.li, "file:///b.charmi", BOXES.index("Box(u8).K") + 8)
        self.assertEqual(len(defs), 1)
        self.assertEqual(defs[0]["range"]["start"]["line"], 3)


QUOTE = """\
import std.meta

pub fn ensure(comptime cond: Ast(.Expr), comptime err: Ast(.Expr)) Tokens {
    return quote { if not ($cond) { return Err($err) } }
}

pub fn fields(comptime names: []Tokens) Tokens {
    let t: Tokens = quote { a b }
    quote { $( $names : u8, )* $t }
}

const L = std.meta.lit(5)

pub fn main() i32 { 0 }
"""


class QuoteIndexTest(unittest.TestCase):
    """Phase 4e (decisions D-170..D-178): splice names are references of
    their bindings; literal quote tokens are neither occurrences nor
    semantic tokens; the built-in types of macros and `std.meta.lit` hover;
    completion on code values and of `AstKind` variants."""

    def setUp(self):
        from charmi0.lsp import features
        self.F = features
        self.a = analysis.analyze("q.charmi", QUOTE)
        self.idx = index.build_index(self.a)
        self.li = LineIndex(QUOTE)

    def hover(self, needle: str, delta: int = 0) -> str:
        h = self.F.hover(self.idx, self.li, QUOTE.index(needle) + delta)
        assert h is not None, needle
        return h["contents"]["value"]

    def test_clean(self):
        self.assertEqual(self.idx.errors, [])
        self.assertEqual([d.code for d in self.a.diagnostics], [])

    def test_splices_are_references(self):
        decl = QUOTE.index("cond:")
        use = QUOTE.index("$cond") + 1
        locs = self.F.definition(self.idx, self.li, "file:///q.charmi", use)
        self.assertEqual(locs, [{"uri": "file:///q.charmi", "range": self.li.range_of(decl, decl + 4)}])
        self.assertIn("cond: Ast(.Expr)", self.hover("$cond", 1))
        refs = self.F.references(self.idx, self.li, "file:///q.charmi", decl, True)
        self.assertEqual(len(refs), 2)
        hl = self.F.highlights(self.idx, self.li, use)
        self.assertEqual(len(hl), 2)
        edit = self.F.rename(self.idx, self.li, "file:///q.charmi", decl, "c2")
        ranges = [e["range"] for e in edit["changes"]["file:///q.charmi"]]
        self.assertEqual(ranges, [self.li.range_of(decl, decl + 4), self.li.range_of(use, use + 4)])
        # a repetition's root renames with its parameter
        nd = QUOTE.index("names:")
        edit = self.F.rename(self.idx, self.li, "file:///q.charmi", nd, "ns")
        self.assertEqual(len(edit["changes"]["file:///q.charmi"]), 2)

    def test_field_uses_in_comptime_templates_are_references(self):
        # `rep` / `loop_` are templates over a `[]Field` (not code, so no
        # macro functions) whose instances are comptime-only: their bodies
        # are indexed too (`HProgram.comptime_fns`; decisions D-179), so
        # `$fs.name` in a repetition and `f.name` in a `for` over the slice
        # are uses of the field.
        src = (
            "const Field = struct { name: Tokens, ty: Tokens }\n"
            "fn rep(comptime fs: []Field) Tokens {\n"
            "    quote { $( $fs.name )* }\n"
            "}\n"
            "fn loop_(comptime fs: []Field) Tokens {\n"
            "    var out = quote {}\n"
            "    for f in fs { out = out.concat(f.name) }\n"
            "    out\n"
            "}\n"
            "const FS = [Field { name: quote { a }, ty: quote { b } }]\n"
            "const X = rep(&FS).len()\n"
            "const Y = loop_(&FS).len()\n"
            "pub fn main() i32 { 0 }\n"
        )
        a = analysis.analyze("r.charmi", src)
        self.assertEqual([d.code for d in a.diagnostics], [])
        idx = index.build_index(a)
        li = LineIndex(src)
        uri = "file:///r.charmi"
        edit = self.F.rename(idx, li, uri, src.index("name: Tokens"), "nm")
        starts = [(e["range"]["start"]["line"], e["range"]["start"]["character"]) for e in edit["changes"][uri]]
        self.assertEqual(starts, [(0, 23), (2, 19), (6, 37), (9, 20)])
        decl = src.index("name: Tokens")
        want = [{"uri": uri, "range": li.range_of(decl, decl + 4)}]
        self.assertEqual(self.F.definition(idx, li, uri, src.index("$fs.name") + 4), want)
        self.assertEqual(self.F.definition(idx, li, uri, src.index("f.name)") + 2), want)

    def test_literal_tokens_are_not_indexed(self):
        start = QUOTE.index("quote { if")
        end = QUOTE.index("} }", start) + 3
        names = []
        for o in self.idx.occ_list:
            if start <= o.start < end:
                names.append(QUOTE[o.start:o.end])
        self.assertEqual(names, ["cond", "err"])
        data = self.F.semantic_tokens(self.idx, self.li)["data"]
        lines = QUOTE.split("\n")
        line = ch = 0
        quoted = []
        for i in range(0, len(data), 5):
            dl, dc, n, t, m = data[i:i + 5]
            line += dl
            ch = ch + dc if dl == 0 else dc
            if line == 3:
                quoted.append(lines[line][ch:ch + n])
        self.assertEqual(quoted, ["cond", "err"])

    def test_hover_of_the_builtin_types(self):
        md = self.hover("Tokens {")
        self.assertIn("token tree", md)
        self.assertIn("fn push(self: &mut Tokens, t: TokenTree) void", md)
        md = self.hover("Ast(.Expr)")
        self.assertIn("Ast(K)", md)
        self.assertIn("fn as_call(self: &Self) ?CallNode", md)
        self.assertIn("kind_of: NodeKind", md)

    def test_hover_of_std_meta_lit_shows_its_docs(self):
        md = self.hover("lit(5)")
        self.assertIn("pub fn lit(comptime v: anytype) Tokens", md)
        self.assertIn("Makes one literal token", md)

    def test_types_inside_macros(self):
        # Comptime-only functions are linked too (`HProgram.comptime_fns`).
        self.assertIn("Tokens", self.hover("$t", 1))

    def complete(self, text: str, at: int) -> list[str]:
        a = analysis.analyze("c.charmi", text)
        idx = index.build_index(a)
        return [it["label"] for it in self.F.completion(idx, at)["items"]]

    def test_completion(self):
        text = QUOTE.replace("quote { $( $names", "t.\n    quote { $( $names")
        at = text.index("t.\n") + 2
        self.assertEqual(self.complete(text, at), ["len", "get", "slice", "concat", "push", "span", "parse",
                                                    "to_text"])
        text = QUOTE.replace("comptime err: Ast(.Expr)", "comptime err: Ast(.")
        at = text.index("Ast(.)") + 5
        self.assertEqual(self.complete(text, at), ["Expr", "Stmt", "Block", "Item", "Type", "Pattern"])
        text = QUOTE.replace("let t: Tokens = quote { a b }", "let t: Tokens = quote { a b }\n    let p = t.parse(.")
        at = text.index("parse(.") + 7
        self.assertEqual(self.complete(text, at)[:2], ["Expr", "Stmt"])



INTERFACES = """\
const Reader = interface { fn read(self: &mut Self) u8 }
const Writer = interface {
    const N: usize = 1
    fn write(self: &mut Self, b: u8) u32
    fn twice(self: &mut Self, b: u8) u32 { self.write(b) +% self.write(b) }
}
const Stream = interface { Reader, Writer }
fn go(comptime S: Stream, s: &mut S) u32 { s.twice(s.read()) }
pub fn main() i32 { 0 }
"""


class InterfaceIndexTest(unittest.TestCase):
    """Phase 4g (decisions D-194): an interface def (kind "interface") with
    member defs for its methods, defaults and constants, references for the
    embedded names, embedded members reached through the embedding one, and
    constrained parameters."""

    def setUp(self):
        self.a = analysis.analyze("i.charmi", INTERFACES)
        self.idx = index.build_index(self.a)

    def test_defs_members_and_embeds(self):
        self.assertEqual(self.idx.errors, [])
        w = self.idx.module_scope["Writer"]
        self.assertEqual(w.kind, "interface")
        self.assertEqual([(m.kind, m.name) for m in w.children],
                         [("assoc_const", "N"), ("method", "write"), ("method", "twice")])
        st = self.idx.module_scope["Stream"]
        self.assertEqual([e.name for e in st.embed_defs], ["Reader", "Writer"])
        self.assertEqual([m.name for m in self.idx.all_members(st)], ["read", "N", "write", "twice"])
        self.assertIs(self.idx.member_lookup(st, "twice"), w.members["twice"])
        # `Reader, Writer` in `Stream` are references to the interfaces.
        at = INTERFACES.index("Reader, Writer")
        o = self.idx.occurrence_at(at)
        self.assertIsNotNone(o)
        assert o is not None
        self.assertIs(o.defn, self.idx.module_scope["Reader"])

    def test_constrained_parameter_members(self):
        at = INTERFACES.index("twice(s.read")
        o = self.idx.occurrence_at(at)
        assert o is not None
        self.assertIs(o.defn, self.idx.module_scope["Writer"].members["twice"])
        at = INTERFACES.index("read())")
        o = self.idx.occurrence_at(at)
        assert o is not None
        self.assertIs(o.defn, self.idx.module_scope["Reader"].members["read"])
        sp = INTERFACES.index("S: Stream")
        o = self.idx.occurrence_at(sp)
        assert o is not None
        self.assertIs(o.defn.constraint, self.idx.module_scope["Stream"])


DYN_VIEWS = """\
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
fn log(w: dyn Writer) IoError!void { w.write_all("x") }
fn peek(s: dyn &Writer) usize { s.size() }
pub fn main() i32 {
    var f = File { n: 0 }
    if log(dyn Writer(&mut f)).is_err() { return 1 }
    let v = dyn Writer(&f)
    _ = v.size() +% peek(v)
    0
}
"""


class DynViewTest(unittest.TestCase):
    """Phase 4h (decisions D-204): names inside `dyn I` / `dyn I(e)` are
    indexed, a view has its interface's members, and the conversions and
    member uses sema saw are linked for hovers."""

    def setUp(self):
        self.a = analysis.analyze("v.charmi", DYN_VIEWS)
        self.idx = index.build_index(self.a)

    def test_names_inside_dyn_are_references(self):
        self.assertEqual(self.idx.errors, [])
        w = self.idx.module_scope["Writer"]
        for needle in ("Writer) IoError", "Writer(&mut f)", "Writer(&f)", "Writer) usize"):
            at = DYN_VIEWS.index(needle)
            o = self.idx.occurrence_at(at)
            assert o is not None, needle
            self.assertIs(o.defn, w, needle)
        at = DYN_VIEWS.index("f)).is_err")
        o = self.idx.occurrence_at(at)
        assert o is not None
        self.assertEqual(o.defn.name, "f")

    def test_members_through_a_view(self):
        w = self.idx.module_scope["Writer"]
        at = DYN_VIEWS.index("write_all(\"x\")")
        o = self.idx.occurrence_at(at)
        assert o is not None
        self.assertIs(o.defn, w.members["write_all"])
        at2 = DYN_VIEWS.index("size() +%")
        o2 = self.idx.occurrence_at(at2)
        assert o2 is not None
        self.assertIs(o2.defn, w.members["size"])
        w_param = self.idx.occurrence_at(DYN_VIEWS.index("w: dyn"))
        s_param = self.idx.occurrence_at(DYN_VIEWS.index("s: dyn"))
        v_local = self.idx.occurrence_at(DYN_VIEWS.index("v = dyn"))
        assert w_param is not None and s_param is not None and v_local is not None
        self.assertEqual(self.idx.view_of(w_param.defn), "mut")
        self.assertEqual(self.idx.view_of(s_param.defn), "shared")
        self.assertEqual(self.idx.view_of(v_local.defn), "shared")

    def test_view_uses_are_linked(self):
        conv = DYN_VIEWS.index("dyn Writer(&mut f)")
        found = None
        for key, val in self.idx.view_uses.items():
            if key[0] == conv:
                found = val
        assert found is not None
        self.assertEqual(str(found[0]), "dyn Writer")
        self.assertEqual(str(found[1]), "File")
        self.assertEqual(found[2], "borrows `f` mutably while the view lives")
        name = DYN_VIEWS.index("write_all(\"x\")")
        call = self.idx.view_uses.get((name, name + len("write_all")))
        assert call is not None
        self.assertEqual(call[2], "fn write_all(self: &mut Self, buf: []u8) IoError!void")


DYN_REVIEW = """\
const Bump = interface { fn bump(self: &mut Self) void, fn get(self: &Self) u32 }
const C = struct {
    n: u32,
    pub fn bump(self: &mut C) void { self.n = self.n +% 1 }
    pub fn get(self: &C) u32 { self.n }
}
const Sh = struct { v: dyn &Bump, m: dyn Bump }
fn pick(s: &Sh) dyn &Bump { s.v }
fn f(s: Sh, arr: [2]dyn &Bump) u32 {
    let a = s.v.get()
    let b = arr[0].get()
    a +% b +% pick(&s).get()
}
pub fn main() i32 {
    var c = C { n: 0 }
    let m = dyn Bump(&mut c)
    m.bump()
    let r = dyn Bump(&c)
    0
}
"""


class DynViewReviewTest(unittest.TestCase):
    """Phase 4h review (decisions D-205): completion through a field or a
    method result holding a `dyn &I` leaves out `&mut Self` methods, a
    member called through an indexed view is linked to the interface
    member, and the hover on a conversion tells a mutable view (affine)
    from a shared one (free)."""

    def labels_after(self, line: str) -> list[str]:
        from charmi0.lsp import features
        probe = DYN_REVIEW.replace("    a +% b +% pick(&s).get()\n", "    " + line + "\n    a +% b\n")
        idx = index.build_index(analysis.analyze("r.charmi", probe))
        off = probe.index("    " + line + "\n") + 4 + len(line)
        return sorted(i["label"] for i in features.completion(idx, off)["items"])

    def hover(self, needle: str, delta: int = 0) -> str:
        from charmi0.lsp import features
        from charmi0.lsp.documents import LineIndex
        idx = index.build_index(analysis.analyze("r.charmi", DYN_REVIEW))
        h = features.hover(idx, LineIndex(DYN_REVIEW), DYN_REVIEW.index(needle) + delta)
        assert h is not None, needle
        return h["contents"]["value"]

    def test_completion_through_a_view_field_or_result(self):
        self.assertEqual(self.labels_after("s.v."), ["get"])
        self.assertEqual(self.labels_after("s.m."), ["bump", "get"])
        self.assertEqual(self.labels_after("pick(&s)."), ["get"])

    def test_hover_on_a_call_through_an_indexed_view(self):
        h = self.hover("get()\n    a +% b")
        self.assertIn("fn get(self: &Self) u32", h)
        self.assertIn("dynamic call through the function table of `dyn &Bump`", h)

    def test_hover_tells_mutable_from_shared_views(self):
        m = self.hover("dyn Bump(&mut c)", 1)
        self.assertIn("affine like `&mut T`", m)
        self.assertNotIn("free", m)
        r = self.hover("dyn Bump(&c)", 1)
        self.assertIn("free and copyable like `&T`", r)


LINEAR_DYN = """\
import std.heap
import std.io
import std.mem

const Task = interface {
    fn id(self: &Self) u32
    fn close(self: Self) u32
}

const Job = struct {
    n: u32,
    pub fn id(self: &Job) u32 { self.n }
    pub fn close(self: Job) u32 { self.n }
}

fn run(t: linear dyn Task) u32 {
    let k = t.id()
    k +% t.close()
}

pub fn main() void {
    match mem.Box(Job).new(heap.page(), Job { n: 1 }) {
        Ok(b) => { let _ = run(linear dyn Task(b)) },
        Err(_) => {},
    }
}
"""


class LinearDynTest(unittest.TestCase):
    """Phase 5c (decisions D-235..D-238): names inside `linear dyn I` types
    and conversions are indexed; sema's conversions and consuming calls are
    linked for hovers."""

    def setUp(self):
        self.a = analysis.analyze("ld.charmi", LINEAR_DYN)
        self.idx = index.build_index(self.a)

    def test_names_inside_linear_dyn_are_references(self):
        self.assertEqual(self.idx.errors, [])
        t = self.idx.module_scope["Task"]
        for needle in ("Task) u32", "Task(b)"):
            o = self.idx.occurrence_at(LINEAR_DYN.index(needle))
            assert o is not None, needle
            self.assertIs(o.defn, t, needle)
        o2 = self.idx.occurrence_at(LINEAR_DYN.index("b)) },"))
        assert o2 is not None
        self.assertEqual(o2.defn.name, "b")

    def test_uses_are_recorded(self):
        conv = LINEAR_DYN.index("linear dyn Task(b)")
        found = [k for k in self.idx.ldyn_uses if k[0] == conv]
        self.assertEqual(len(found), 1)
        call = LINEAR_DYN.index("close()")
        self.assertEqual(self.idx.ldyn_uses[(call, call + 5)][2], "close")
        t = [d for d in self.idx.locals if d.name == "t"]
        self.assertEqual(len(t), 1)
        self.assertEqual(self.idx.view_of(t[0]), "linear")


class StrFmtHelperTest(unittest.TestCase):
    """Phase 5e (decisions D-252): the fmt hover's placeholder reading."""

    def test_placeholders(self):
        from charmi0.lsp import features as FT
        self.assertEqual(FT.fmt_placeholders("a {} {{}} {:>8.3} }} {:?}"), ["{}", "{:>8.3}", "{:?}"])
        self.assertEqual(FT.fmt_placeholders("no braces"), [])

    def test_unescape(self):
        from charmi0.lsp import features as FT
        self.assertEqual(FT.unescape_charmi('"a\\n{}\\u{e9}\\""'), 'a\n{}é"')

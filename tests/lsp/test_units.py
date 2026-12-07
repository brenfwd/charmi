"""Protocol-level tests of the language server's building blocks: UTF-16
positions and line terminators, framing, the analysis pipeline (same
diagnostics as ``charmc check``), the index (through hover, definition,
references and semantic tokens) and the hovers of operators and generics.

These used to call the Python server in-process; they now drive ``charmc lsp``
over real JSON-RPC."""

from __future__ import annotations

import glob
import os
import shutil
import re
import tempfile
import time
import unittest
import urllib.parse

from tests.lsp.lsp_client import (Doc, check_code, LspClient, ResponseError, Shared, charmc_check,
                                  frame, offset_to_pos, pos_to_offset, uri_for)
from tests.procs import corpus_wide, each_result

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAULT_ENV = "CHARMI_TEST_HOOKS"

# The driver's error limit (the Python diagnostics.MAX_ERRORS, charmc's
# diagnostics): the analysis stops where `check` aborts.
MAX_ERRORS = 50


class ServerTest(unittest.TestCase):
    """One initialized server per test class; documents get unique names."""

    env: dict | None = None
    n = 0

    @classmethod
    def setUpClass(cls):
        cls.c = Shared.start(cls.env)
        cls.legend = Shared.legend
        cls.modifiers = Shared.modifiers

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def doc(self, text: str, stem: str = "u") -> Doc:
        type(self).n += 1
        return Doc(self.c, f"{type(self).__name__}_{stem}{self.n}.charmi", text)


def file_uri(path: str) -> str:
    return "file://" + urllib.parse.quote(path)


# ---------------------------------------------------------------------------
# Positions (were LineIndex / TextDocument / uri unit tests)


class PositionTest(ServerTest):
    def test_utf16_surrogates(self):
        # `k` after astral characters on its line: its UTF-16 column differs
        # from its code point column, and every feature must agree on it.
        text = ("fn g(s: []u8, n: i32) i32 { n }\n"
                "pub fn main() i32 {\n"
                "    let k: i32 = 1\n"
                "    g(\"a😀b\", k) +% g(\"ü😀😀\", k)\n"
                "}\n")
        d = self.doc(text)
        self.assertEqual(d.diagnostics, [])
        decl = d.at("k: i32")
        first = d.at("k)")
        second = d.at("k)", 1)
        self.assertEqual(offset_to_pos(text, second)["character"], 31)  # 28 code points
        for use in (first, second):
            self.assertEqual(d.definition(use), [(d.uri, decl, decl + 1)])
            h = d.hover(use)
            self.assertIsNotNone(h)
            self.assertIn("k: i32", h[0])
            self.assertEqual(h[1], (use, use + 1))
        self.assertEqual(d.references(decl), [(decl, decl + 1), (first, first + 1), (second, second + 1)])
        # A position inside a surrogate pair snaps to the code point start:
        # no error, and the hover (if any) is not of `k`.
        emoji = text.index("😀")
        p = offset_to_pos(text, emoji)
        r = self.c.request("textDocument/hover", {"textDocument": {"uri": d.uri},
                                                  "position": {"line": p["line"], "character": p["character"] + 1}})
        if r is not None:
            self.assertNotIn("k: i32", r["contents"]["value"])

    def test_line_terminators_and_clamping(self):
        for nl in ("\r\n", "\r"):
            with self.subTest(nl=repr(nl)):
                text = nl.join(["pub fn main() i32 {", "    let x: i32 = 1", "    x", "}", ""])
                d = self.doc(text)
                self.assertEqual(d.diagnostics, [])
                h = self.c.request("textDocument/hover", self.c.pos(d.uri, 2, 4))
                self.assertIsNotNone(h)
                self.assertIn("x: i32", h["contents"]["value"])
                self.assertEqual(h["range"], {"start": {"line": 2, "character": 4},
                                              "end": {"line": 2, "character": 5}})
                loc = self.c.request("textDocument/definition", self.c.pos(d.uri, 2, 4))
                if isinstance(loc, list):
                    loc = loc[0]
                self.assertEqual(loc["range"], {"start": {"line": 1, "character": 8},
                                                "end": {"line": 1, "character": 9}})
                # Past the line end: the end of the line (no error); past the
                # end: the end of the document.
                self.c.request("textDocument/hover", self.c.pos(d.uri, 2, 99))
                self.c.request("textDocument/hover", self.c.pos(d.uri, 99, 0))

    def test_incremental_changes(self):
        text = "pub fn main() i32 {\n    let s = \"😀\" let b: i32 = 1\n    b\n}\n"
        d = self.doc(text)
        self.assertEqual(d.diagnostics, [])
        at = text.index("b: i32")
        # Rename the binding by a ranged edit after the astral character.
        rng = {"start": offset_to_pos(text, at), "end": offset_to_pos(text, at + 1)}
        self.c.change(d.uri, 2, [{"range": rng, "text": "c"}])
        diags = self.c.diagnostics_for(d.uri, 2)
        self.assertEqual([(x["code"], x["range"]["start"]["line"]) for x in diags], [("N0001", 2)], diags)
        self.c.change(d.uri, 3, [{"text": "pub fn other() i32 { 0 }\n"}])
        self.c.diagnostics_for(d.uri, 3)
        self.assertEqual([s["name"] for s in d.symbols()], ["other"])

    def test_uris(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-uri-"))
        try:
            base = os.path.join(tmp, "a b")
            os.makedirs(base)
            lib = os.path.join(base, "lib.charmi")
            with open(lib, "w") as f:
                f.write("pub fn f() i32 { 0 }\n")
            main = os.path.join(base, "main.charmi")
            text = "import lib\npub fn main() i32 { lib.f() }\n"
            with open(main, "w") as f:
                f.write(text)
            uri = file_uri(main)
            self.assertIn("a%20b", uri)
            d = Doc(self.c, "", text, uri=uri)
            self.assertEqual(d.diagnostics, [])
            locs = d.definition(d.at("f()"))
            self.assertEqual(len(locs), 1)
            self.assertEqual(locs[0][0], file_uri(lib))
            d.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        # A document that is not a file keeps its URI.
        diags = self.c.open("untitled:Untitled-1", "pub fn main() i32 { nope }\n")
        self.assertEqual([x["code"] for x in diags], ["N0001"])


# ---------------------------------------------------------------------------
# Framing (was a unit test of the Python MessageReader over a trickling stream)


class FramingTest(unittest.TestCase):
    def setUp(self):
        self.c = LspClient()
        self.c.initialize()

    def tearDown(self):
        self.c.close()

    def trickle(self, data: bytes, n: int) -> None:
        for i in range(0, len(data), n):
            self.c.write_raw(data[i:i + n])

    def test_chunked_messages(self):
        a = {"jsonrpc": "2.0", "id": 900, "method": "charmi/a", "params": {"a": "😀"}}
        b = {"jsonrpc": "2.0", "id": 901, "method": "charmi/b", "params": [1, 2]}
        self.trickle(frame(a) + frame(b), 1)
        self.assertEqual(self.c.wait_response(900)["error"]["code"], -32601)
        self.assertEqual(self.c.wait_response(901)["error"]["code"], -32601)

    def test_bad_frames_are_skipped(self):
        data = (b"Content-Type: x\r\n\r\n" + b"Content-Length: 3\r\n\r\n{x}" +
                frame({"jsonrpc": "2.0", "id": 902, "method": "charmi/ok"}))
        self.trickle(data, 3)
        self.assertEqual(self.c.wait_response(None)["error"]["code"], -32700)  # the `{x}` body
        self.assertEqual(self.c.wait_response(902)["error"]["code"], -32601)

    def test_truncated_body_is_eof(self):
        self.c.write_raw(b"Content-Length: 10\r\n\r\n{}")
        self.c.proc.stdin.close()
        # The server sees end of input inside the body and exits; it does not hang.
        self.c.proc.wait(30)


# ---------------------------------------------------------------------------
# The corpus: same diagnostics as `charmc check`, and an index that links
# every identifier to a definition with the same name


def corpus() -> list[str]:
    files = sorted(glob.glob(os.path.join(ROOT, "tests", "run", "**", "*.charmi"), recursive=True))
    files += sorted(glob.glob(os.path.join(ROOT, "tests", "reject", "**", "*.charmi"), recursive=True))
    files += sorted(glob.glob(os.path.join(ROOT, "tests", "test", "**", "*.charmi"), recursive=True))
    # files only: tests/reject/n0201_module_is_dir has a directory named `data.charmi`
    return [f for f in files if os.path.isfile(f)]


_WORKER: list = []


def worker_server() -> tuple[LspClient, list]:
    """The server of this (worker) process, started on first use."""
    if not _WORKER:
        c = Shared.start()
        _WORKER.append((c, Shared.legend))
    return _WORKER[0]


# Identifier token types whose definition must carry the token's name.
NAMED = ("namespace", "type", "struct", "enum", "interface", "typeParameter", "parameter", "variable",
         "property", "enumMember", "function", "method")
MAX_DEFINITIONS = 40  # definition requests per file


def corpus_file_results(path: str) -> tuple[object, object]:
    """One corpus file (in a worker process, tests/procs.py): ((got, want)
    diagnostics, the server's vs `charmc check`'s, as (code, line, column)),
    and the index failures (a list of messages); each the exception it
    raised instead if it raised."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        c, legend = worker_server()
        d = Doc(c, "", text, uri=file_uri(path))
    except Exception as exc:
        return exc, exc
    results: list[object] = []
    try:
        # A diagnostic in another file (std, another module) is published at
        # its first label in the document (else at the start) with a
        # `path:line:col: ` message prefix naming its primary span.
        real = os.path.realpath(path)
        got = []
        for x in d.diagnostics:
            m = re.match(r"(.+?):(\d+):(\d+): ", x.get("message", ""))
            if m and os.path.exists(m.group(1)):
                got.append((os.path.realpath(m.group(1)), check_code(x), int(m.group(2)), int(m.group(3))))
            else:
                got.append((real, check_code(x), x["range"]["start"]["line"] + 1,
                            x["range"]["start"]["character"] + 1))
        got.sort()
        # `charmc check FILE` makes FILE the entry; the server checks `main`
        # only in the package's entry module, so T0501 is not expected
        # of a package's other modules.
        entry = is_entry_module(path)
        # A fmt finding of another module is published when that module is open: only this file's are compared.
        want = sorted((os.path.realpath(os.path.join(ROOT, p)), code, line, col)
                      for (p, line, col, sev, code, _msg) in charmc_check(path)
                      if sev in ("error", "warning") and (entry or code != "T0501")
                      and (code not in ("X0102", "X0101") or os.path.realpath(os.path.join(ROOT, p)) == real))
        results.append((got, want))
    except Exception as exc:
        results.append(exc)
    try:
        fails: list[str] = []
        n = 0
        for (s, e, ty) in d.tokens(legend):
            if ty not in NAMED or n >= MAX_DEFINITIONS:
                continue
            n += 1
            t = text[s:e]
            for loc in d.definition(s):
                if loc[0] == d.uri and len(loc) == 3:
                    name = text[loc[1]:loc[2]]
                    # `_`: a topic goes to its pipeline's left side; a name a macro call declares goes to
                    # the call (`make_error()`, tests/run/from_macro_quote.charmi)
                    if t != name and t not in ("Self", "extern", "test", "_") and not re.fullmatch(r"\w+\(\)", name):
                        fails.append(f"`{t}` at {offset_to_pos(text, s)} goes to `{name}`")
        results.append(fails)
    except Exception as exc:
        results.append(exc)
    try:
        d.close()
    except Exception:
        pass
    return results[0], results[1]


_CORPUS_RESULTS: list[tuple[str, tuple[object, object]]] = []


def is_entry_module(path: str) -> bool:
    """Whether `path` is its package's entry module (`[package] main`,
    default `main`, under `src/` or the package root), or in no package."""
    d = os.path.dirname(os.path.realpath(path))
    while True:
        toml = os.path.join(d, "charmi.toml")
        if os.path.exists(toml):
            break
        up = os.path.dirname(d)
        if up == d:
            return True
        d = up
    with open(toml, encoding="utf-8") as f:
        m = re.search(r'^main\s*=\s*"([^"]+)"', f.read(), re.MULTILINE)
    rel = (m.group(1) if m else "main").replace(".", "/") + ".charmi"
    real = os.path.realpath(path)
    return real in (os.path.realpath(os.path.join(d, "src", rel)), os.path.realpath(os.path.join(d, rel)))


def corpus_results() -> list[tuple[str, tuple[object, object]]]:
    if len(_CORPUS_RESULTS) == 0:
        for path, get in each_result(corpus_file_results, corpus()):
            _CORPUS_RESULTS.append((path, get()))
    return _CORPUS_RESULTS


def result_of(r: object) -> object:
    if isinstance(r, BaseException):
        raise r
    return r


@corpus_wide
class PipelineCorpusTest(unittest.TestCase):
    """The two corpus-wide pipeline tests, from one analysis per corpus file
    (``corpus_results``) in worker processes, each with its own server."""

    @classmethod
    def tearDownClass(cls):
        for c, _ in _WORKER:
            c.close()

    def test_same_diagnostics_as_charmc_check(self):
        """For every corpus file, the published diagnostics are exactly those
        of `charmc check` of the file (same codes, lines and columns)."""
        self.assertTrue(corpus())
        for path, (diag_part, _index_part) in corpus_results():
            with self.subTest(path=os.path.relpath(path, ROOT)):
                got, want = result_of(diag_part)  # type: ignore[misc]
                self.assertEqual([(p, c, line) for (p, c, line, _) in got], [(p, c, line) for (p, c, line, _) in want])
                self.assertEqual(got, want)

    def test_index_builds_cleanly_on_corpus(self):
        """Every identifier's definition (first MAX_DEFINITIONS per file)
        covers exactly that name (or the token is `Self`)."""
        for path, (_diag_part, index_part) in corpus_results():
            with self.subTest(path=os.path.relpath(path, ROOT)):
                self.assertEqual(result_of(index_part), [])


# ---------------------------------------------------------------------------
# The pipeline


class PipelineTest(ServerTest):
    def test_too_many_errors_truncates_like_driver(self):
        text = "pub fn main() i32 {\n" + "".join(f"    nope{i} +% 1\n" for i in range(80)) + "    0\n}\n"
        d = self.doc(text)
        self.assertEqual(len(d.diagnostics), MAX_ERRORS)
        self.assertTrue(all(x["code"] == "N0001" for x in d.diagnostics))

    def test_range_analysis_is_the_third_cir_checker(self):
        # P0101 comes from the range
        # analysis on CIR, next to a linearity error, and only for what it
        # cannot prove (`b + 1` after `b < 10` is fine).
        text = ("const T = linear struct { id: u32 }\n"
                "@no_trap\n"
                "fn f(a: u32, b: u32) u32 {\n"
                "    let t = T { id: 1 }\n"
                "    if b < 10 { return b + 1 }\n"
                "    a + b\n"
                "}\n"
                "pub fn main() i32 { 0 }\n")
        d = self.doc(text)
        # One L0001 per value (diag-linear); its primary span is the earliest exit where `t` is live
        # (diag-misc): the early `return` on line 5, not the tail on line 7.
        self.assertEqual(sorted(d.codes()), [("L0001", 5), ("P0101", 6)])
        # (the order of the stages run, `a.stages_run`, has no protocol
        # equivalent: the fault injection below shows `ranges` runs.)

    def test_constant_oob_move_publishes_p0001_only(self):
        # A linear element moved out at a
        # constant index past the end is P0001 alone; the HIR is not
        # lowerable, so the CIR checkers do not run (like the driver).
        # (`"lower" not in a.stages_run` has no protocol equivalent.)
        text = ("const Fd = linear struct { n: i32 }\n"
                "fn a(xs: [3]Fd) Fd { xs[5] }\n"
                "pub fn main() i32 { 0 }\n")
        self.assertEqual(self.doc(text).codes(), [("P0001", 2)])

    def test_recursion_is_the_fourth_cir_checker(self):
        # P0201 comes from the call graph after
        # the other CIR checkers, as in `charmc check`; recursion through
        # an `@recursive` function is accepted, and P0202 (after codegen) is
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
        self.assertEqual(self.doc(text).codes(), [("P0201", 3)])

    def test_recursive_grow_accepted_and_hovered(self):
        text = (
            "@recursive(grow)\n"
            "fn down(n: u32) u32 {\n"
            "    if n == 0 { return 0 }\n"
            "    down(n - 1) +% 1\n"
            "}\n"
            "@recursive(grow, max_depth = 8)\n"
            "fn bounded(n: u32) !u32 {\n"
            "    if n == 0 { return Ok(0) }\n"
            "    bounded(n - 1)\n"
            "}\n"
            "pub fn main() i32 {\n"
            "    let _ = down(3)\n"
            "    let _ = bounded(3)\n"
            "    0\n"
            "}\n"
        )
        d = self.doc(text)
        self.assertEqual(d.codes(), [])
        h = d.hover(text.index("recursive"))
        self.assertIsNotNone(h)
        self.assertIn("@recursive(grow)", h[0])
        self.assertIn("stack segments on demand", h[0])


class FaultInjectionTest(unittest.TestCase):
    """A failure of the compiler inside a stage is an I0001 diagnostic naming
    the stage, and the server keeps answering (the lsp-fault test hook)."""

    def fault(self, stage: str) -> None:
        c = LspClient(env={FAULT_ENV: "lsp-fault=" + stage})
        try:
            c.initialize()
            text = "pub fn main() i32 { 0 }\n"
            d = Doc(c, f"fault_{stage}.charmi", text)
            self.assertEqual([x["code"] for x in d.diagnostics], ["I0001"], d.diagnostics)
            self.assertIn(f"stage `{stage}`", d.diagnostics[0]["message"])
            if stage == "lower":
                # The HIR before the failing stage still serves hovers.
                h = d.hover(d.at("main"))
                self.assertIsNotNone(h)
                self.assertIn("fn main() i32", h[0])
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()

    def test_stray_stage_exception_is_i0001(self):
        self.fault("lower")

    def test_ranges_stage(self):
        self.fault("ranges")

    def test_callgraph_stage(self):
        self.fault("callgraph")


# GenericWalkTest (an unknown AST / HIR node class is walked by the index)
# is deleted: it patched the Python AST in-process; charmc's index
# walks a closed set of node kinds, which its compiler (and the corpus test
# above) covers.


# ---------------------------------------------------------------------------
# `??`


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


def coalesce_ops() -> list[int]:
    return [i for i in range(len(COALESCE) - 2) if COALESCE[i:i + 3] == "?? "]


class CoalesceTest(ServerTest):
    """Hover and semantic tokens for `??`."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.d = Doc(cls.c, "coalesce.charmi", COALESCE)

    def hover_at(self, off):
        h = self.d.hover(off)
        self.assertIsNotNone(h, off)
        return h

    def test_operators_are_indexed_not_type_prefixes(self):
        # Each operator has a typed hover (`idx.coalesce_types` had 4);
        # `??u8` in the signature is two option prefixes, not an operator.
        for op in coalesce_ops():
            md, rng = self.hover_at(op)
            self.assertIn("result:", md)
            self.assertEqual(rng, (op, op + 2))

    def test_hover_shows_operand_and_result_types(self):
        first, second, linear, diverging = coalesce_ops()
        md, rng = self.hover_at(first + 1)
        self.assertIn("??u8 ?? ?u8", md)
        self.assertIn("result: `?u8`", md)
        self.assertEqual(rng, (first, first + 2))
        md, _ = self.hover_at(second)
        self.assertIn("?u8 ?? u8", md)
        self.assertIn("result: `u8`", md)
        md, _ = self.hover_at(linear)
        self.assertIn("?Ticket ?? Ticket", md)
        self.assertIn("consumed", md)
        md, _ = self.hover_at(diverging)
        self.assertIn("?u32 ?? never", md)
        self.assertIn("leaves", md)
        # next to the operator, hover is unchanged: the type prefix and a name
        sig = COALESCE.index("??u8")
        h = self.d.hover(sig + 2)
        if h is not None:
            self.assertNotIn("option default", h[0])

    def test_semantic_tokens_mark_operators(self):
        toks = self.d.tokens(self.legend)
        starts = [s for (s, _e, _t) in toks]
        self.assertEqual(starts, sorted(set(starts)))  # sorted, as the relative encoding needs
        found = [(offset_to_pos(COALESCE, s)["line"], COALESCE[s:e]) for (s, e, t) in toks if t == "operator"]
        self.assertEqual(found, [(4, "??"), (4, "??"), (5, "??"), (8, "??")])
        self.assertIn("operator", self.legend)


class CoalesceWithoutHirTest(ServerTest):
    """Without HIR (sema failed), `??` still hovers, untyped."""

    env = {FAULT_ENV: "lsp-fault=sema"}

    def test_hover_without_hir(self):
        d = self.doc(COALESCE)
        first = coalesce_ops()[0]
        h = d.hover(first)
        self.assertIsNotNone(h)
        self.assertIn("option default", h[0])
        self.assertNotIn("result:", h[0])


# ---------------------------------------------------------------------------
# Error sets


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


class ErrorSetHoverTest(ServerTest):
    """Hovers show inferred error sets with their
    variants, like the compiler's diagnostics."""

    def test_hover_shows_the_variants(self):
        d = self.doc(ERROR_SETS)
        h = d.hover(d.at("r = parse"))
        self.assertIsNotNone(h)
        self.assertIn("let r: parse.Error { BadDigit, Empty, Huge }!u32", h[0])
        h = d.hover(d.at("parse(s)\n"))
        self.assertIsNotNone(h)
        self.assertIn("fn parse(s: []u8) parse.Error { BadDigit, Empty, Huge }!u32", h[0])


# ---------------------------------------------------------------------------
# `|>` and the topic `_`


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


def pipes(text: str = PIPELINE) -> list[int]:
    return [i for i in range(len(text) - 1) if text[i:i + 2] == "|>"]


def is_topic_hover(h) -> bool:
    return h is not None and ("|> ...`" in h[0] or "pipeline" in h[0])


class PipeOperatorTest(ServerTest):
    """Hover, definition, highlights, references
    and semantic tokens for `|>` and the topic `_`."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.d = Doc(cls.c, "pipeline.charmi", PIPELINE)

    def hover_at(self, off):
        h = self.d.hover(off)
        self.assertIsNotNone(h, off)
        return h

    def test_operators_and_topics_are_indexed(self):
        self.assertEqual(self.d.diagnostics, [])
        first, second, third, fourth, fifth = pipes()
        # The uses of each pipeline's topic: highlights of one of its `_`s
        # (`idx.topic_uses`).
        topic_of = {first: PIPELINE.index("double(_)") + 7, second: PIPELINE.index("add(_, _)") + 4,
                    third: PIPELINE.index("_.redeem"), fourth: PIPELINE.index("_ +% 1"),
                    fifth: PIPELINE.rindex("+% _") + 3}
        uses = {op: len(self.d.highlights(u)) for op, u in topic_of.items()}
        self.assertEqual(uses, {first: 1, second: 2, third: 1, fourth: 1, fifth: 1})
        # `_ = add(a, c)` discards and the unnamed parameter `_` is no topic
        self.assertFalse(is_topic_hover(self.d.hover(PIPELINE.index("_ = add"))))
        self.assertFalse(is_topic_hover(self.d.hover(PIPELINE.index("_: u32"))))
        # (`idx.pipe_types` / `idx.pipe_literal` are checked through the
        # hovers of test_hover_on_pipe_and_topic.)

    def test_hover_on_pipe_and_topic(self):
        first, second, third, fourth, _fifth = pipes()
        md, rng = self.hover_at(first + 1)
        self.assertIn("u32 |> u32", md)
        self.assertIn("pipeline", md)
        self.assertEqual(rng, (first, first + 2))
        md, _ = self.hover_at(second)
        self.assertIn("(2 uses)", md)
        md, _ = self.hover_at(third)
        self.assertIn("Ticket |> u32", md)
        self.assertIn("linear", md)
        md, _ = self.hover_at(fourth)
        self.assertIn("the literal `4`", md)
        # `_`: the topic's type and its pipeline
        u = PIPELINE.index("_.redeem")
        md, rng = self.hover_at(u)
        self.assertIn("_: Ticket", md)
        self.assertIn("`Ticket.new(1) |> ...`", md)
        self.assertIn("linear value", md)
        self.assertEqual(rng, (u, u + 1))
        u = PIPELINE.index("add(_, _)") + 4
        md, _ = self.hover_at(u)
        self.assertIn("_: u32", md)
        md, _ = self.hover_at(PIPELINE.index("_ +% 1"))
        self.assertIn("_ = 4", md)

    def test_definition_highlights_references(self):
        u = PIPELINE.index("add(_, _)") + 4
        # the left operand of the last stage: the whole `a |> double(_)` pipeline
        start = PIPELINE.index("a\n        |> double")
        end = PIPELINE.index("double(_)") + len("double(_)")
        self.assertEqual(self.d.definition(u), [(self.d.uri, start, end)])
        self.assertEqual(self.d.highlights(u), [(u, u + 1), (u + 3, u + 4)])
        p = self.d._p(u + 3)
        p["context"] = {"includeDeclaration": True}
        self.assertEqual(len(self.c.request("textDocument/references", p) or []), 2)

    def test_semantic_tokens(self):
        toks = self.d.tokens(self.legend, self.modifiers)
        ops = [PIPELINE[s:e] for (s, e, t, _m) in toks if t == "operator"]
        topics = [(offset_to_pos(PIPELINE, s)["line"], t, m) for (s, e, t, m) in toks if PIPELINE[s:e] == "_"]
        self.assertEqual(ops, ["|>"] * 5)
        self.assertEqual(topics, [(15, "variable", ["readonly"]), (16, "variable", ["readonly"]),
                                  (16, "variable", ["readonly"]), (17, "variable", ["readonly", "linear"]),
                                  (18, "variable", ["readonly"]), (19, "variable", ["readonly"])])

    def test_constant_topics(self):
        # Sema folds a constant left operand to a literal topic, which leaves
        # no HIR block: its type and value come from `HProgram.literal_topics`
        #
        text = ("const C: u32 = 4\n"
                "pub fn main() i32 {\n"
                "    let a = C |> _ *% 2\n"
                "    let b = (1 + 2) |> _ *% 2\n"
                "    if a == 8 { b } else { 1 }\n"
                "}\n")
        d = self.doc(text, "const")
        self.assertEqual(d.diagnostics, [])
        first, second = pipes(text)
        md = self.hover_at_doc(d, first)
        self.assertIn("u32 |> u32", md)
        self.assertIn("the constant `C` = `4`", md)
        self.assertIn("_: u32 = 4", self.hover_at_doc(d, first + 3))
        md = self.hover_at_doc(d, second + 3)
        self.assertIn("_ = 3", md)
        self.assertIn("comptime_int", md)
        start = text.index("(1 + 2)")
        self.assertEqual(d.definition(second + 3), [(d.uri, start, start + 7)])

    def hover_at_doc(self, d: Doc, off: int) -> str:
        h = d.hover(off)
        self.assertIsNotNone(h, off)
        return h[0]

    def test_underscore_outside_a_pipeline_is_not_a_topic(self):
        text = "fn f(_: u32) u32 {\n    let k = fn || () u32 { 1 }\n    k() |> fn || () u32 { _ }() +% _\n}\n"
        d = self.doc(text, "q")
        # the `_` in the closure body is T0107, not a topic; the last one is
        inner = text.index("{ _ }") + 2
        last = text.rindex("_")
        self.assertFalse(is_topic_hover(d.hover(inner)))
        self.assertTrue(is_topic_hover(d.hover(last)))


class PipeWithoutHirTest(ServerTest):
    env = {FAULT_ENV: "lsp-fault=sema"}

    def test_hover_without_hir(self):
        d = self.doc(PIPELINE)
        h = d.hover(pipes()[0])
        self.assertIsNotNone(h)
        self.assertIn("pipeline", h[0])
        self.assertNotIn("result:", h[0])
        h = d.hover(PIPELINE.index("_.redeem"))
        self.assertIsNotNone(h)
        self.assertIn("`Ticket.new(1) |> ...`", h[0])


# ---------------------------------------------------------------------------
# Generics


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


class GenericsTest(ServerTest):
    """Hovers of generics, instances and
    constructed types, uses of members of constructed types,
    `typeParameter` tokens."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.d = Doc(cls.c, "generics.charmi", GENERICS)

    def hover(self, needle: str, delta: int = 0) -> str:
        h = self.d.hover(GENERICS.index(needle) + delta)
        self.assertIsNotNone(h, needle)
        return h[0]

    def test_clean(self):
        self.assertEqual(self.d.diagnostics, [])

    # test_one_expression_type_per_span (`idx.expr_types` holds one type
    # per span of a generic body) is deleted: internal to the index; the
    # observable part is test_body_of_first_instance_says_so.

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
        r = self.d.definition(GENERICS.index("push(9)"))
        self.assertEqual(len(r), 1)
        line = offset_to_pos(GENERICS, r[0][1])["line"]
        self.assertIn("pub fn push(", GENERICS.split("\n")[line])
        self.assertEqual(len(self.d.definition(GENERICS.index("init()"))), 1)
        r = self.d.definition(GENERICS.index("max(u8"))
        self.assertEqual(offset_to_pos(GENERICS, r[0][1])["line"], 8)

    def test_type_parameter_tokens(self):
        legend = self.legend
        self.assertEqual(legend.index("typeParameter"), 11)  # appended: older indices unchanged
        self.assertEqual(legend.index("interface"), 12)  # appended after it
        self.assertEqual(legend[-1], "keyword")  # after that
        self.assertEqual(legend.index("operator"), 10)
        found = [f"{offset_to_pos(GENERICS, s)['line']}:{GENERICS[s:e]}"
                 for (s, e, t) in self.d.tokens(legend) if t == "typeParameter"]
        self.assertIn("8:T", found)  # `comptime T: type`
        self.assertEqual(len([f for f in found if f.startswith("8:")]), 4)  # and its 3 uses

    def test_precheck_and_assert_free_errors_publish_like_check(self):
        text = (GENERICS.replace("pub fn keep(comptime T: type, x: T) T {\n    let y = x\n    y\n}",
                                 "pub fn keep(comptime T: type, x: T) T {\n    let y = x\n    x\n}"))
        d = self.doc(text, "g2")
        # `x` used after the move (L0101) and `y` not consumed (L0001), each a L0006.
        self.assertEqual([x["code"] for x in d.diagnostics], ["L0006", "L0006"])
        tmp = tempfile.mkdtemp(prefix="charmi-lsp-g2-")
        path = os.path.join(tmp, "g2.charmi")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            want = sorted((code, line, col) for (_p, line, col, _s, code, _m) in charmc_check(path))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        got = sorted((x["code"], x["range"]["start"]["line"] + 1, x["range"]["start"]["character"] + 1)
                     for x in d.diagnostics)
        self.assertEqual(got, want)
        for x in d.diagnostics:
            self.assertIn("pre-checked with `T` linear",
                          [r["message"] for r in x.get("relatedInformation", [])], x)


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


class ConstructedMemberTest(ServerTest):
    """Review: inside a constructed type's
    member, a field is typed like the instance whose body is linked there;
    an associated constant of a constructed type has a hover and a
    definition like one of a plain struct."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.d = Doc(cls.c, "boxes.charmi", BOXES)

    def hover(self, needle: str, delta: int = 0) -> str:
        h = self.d.hover(BOXES.index(needle) + delta)
        self.assertIsNotNone(h, needle)
        return h[0]

    def test_clean(self):
        self.assertEqual(self.d.diagnostics, [])

    def test_field_in_member_body_is_typed_like_its_instance(self):
        h = self.hover("self.val }", 5)
        self.assertIn("val: u8", h)
        self.assertNotIn("u64", h)
        self.assertIn("in instance `Box(u8).get`", self.hover("self.val }"))

    def test_associated_const_of_constructed_type(self):
        h = self.hover("Box(u8).K", 8)
        self.assertIn("const K: usize = 7", h)
        defs = self.d.definition(BOXES.index("Box(u8).K") + 8)
        self.assertEqual(len(defs), 1)
        self.assertEqual(offset_to_pos(BOXES, defs[0][1])["line"], 3)


# ---------------------------------------------------------------------------
# Macros' code values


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


class QuoteIndexTest(ServerTest):
    """Splice names are references of
    their bindings; literal quote tokens are neither occurrences nor
    semantic tokens; the built-in types of macros and `std.meta.lit` hover;
    completion on code values and of `AstKind` variants."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.d = Doc(cls.c, "quote.charmi", QUOTE)

    def hover(self, needle: str, delta: int = 0) -> str:
        h = self.d.hover(QUOTE.index(needle) + delta)
        self.assertIsNotNone(h, needle)
        return h[0]

    def edit_spans(self, d: Doc, edit) -> list:
        return [d.span(e["range"]) for e in edit["changes"][d.uri]]

    def test_clean(self):
        self.assertEqual(self.d.diagnostics, [])

    def test_splices_are_references(self):
        d = self.d
        decl = QUOTE.index("cond:")
        use = QUOTE.index("$cond") + 1
        self.assertEqual(d.definition(use), [(d.uri, decl, decl + 4)])
        self.assertIn("cond: Ast(.Expr)", self.hover("$cond", 1))
        self.assertEqual(len(d.references(decl)), 2)
        self.assertEqual(len(d.highlights(use)), 2)
        self.assertEqual(self.edit_spans(d, d.rename(decl, "c2")), [(decl, decl + 4), (use, use + 4)])
        # a repetition's root renames with its parameter
        nd = QUOTE.index("names:")
        self.assertEqual(len(d.rename(nd, "ns")["changes"][d.uri]), 2)

    def test_field_uses_in_comptime_templates_are_references(self):
        # `rep` / `loop_` are templates over a `[]Field` (not code, so no
        # macro functions) whose instances are comptime-only: their bodies
        # are indexed too, so `$fs.name` in a repetition
        # and `f.name` in a `for` over the slice are uses of the field.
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
        d = self.doc(src, "r")
        self.assertEqual(d.diagnostics, [])
        edit = d.rename(src.index("name: Tokens"), "nm")
        starts = [(e["range"]["start"]["line"], e["range"]["start"]["character"]) for e in edit["changes"][d.uri]]
        self.assertEqual(sorted(starts), [(0, 23), (2, 19), (6, 37), (9, 20)])
        decl = src.index("name: Tokens")
        want = [(d.uri, decl, decl + 4)]
        self.assertEqual(d.definition(src.index("$fs.name") + 4), want)
        self.assertEqual(d.definition(src.index("f.name)") + 2), want)

    def test_literal_tokens_are_not_indexed(self):
        # Of the names in `ensure`'s quote only the splices have a
        # definition (were: the occurrences in the quote) and semantic tokens.
        start = QUOTE.index("quote { if")
        end = QUOTE.index("} }", start) + 3
        for word in ("not", "return", "Err"):
            self.assertEqual(self.d.definition(QUOTE.index(word, start)), [], word)
        quoted = [QUOTE[s:e] for (s, e, _t) in self.d.tokens(self.legend) if start <= s < end]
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
        d = self.doc(text, "c")
        return [it["label"] for it in d.completion(at)]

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


# ---------------------------------------------------------------------------
# Interfaces and views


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

SK_METHOD = 6
SK_CONSTANT = 14


def line_of(text: str, loc: tuple) -> int:
    return offset_to_pos(text, loc[1])["line"]


class InterfaceIndexTest(ServerTest):
    """An interface def with member defs for its
    methods, defaults and constants, references for the embedded names,
    embedded members reached through the embedding one, and constrained
    parameters."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.d = Doc(cls.c, "interfaces.charmi", INTERFACES)

    def test_defs_members_and_embeds(self):
        self.assertEqual(self.d.diagnostics, [])
        syms = {s["name"]: s for s in self.d.symbols()}
        w = syms["Writer"]
        self.assertEqual(w["kind"], 11)  # Interface
        self.assertEqual([(m["kind"], m["name"]) for m in w.get("children", [])],
                         [(SK_CONSTANT, "N"), (SK_METHOD, "write"), (SK_METHOD, "twice")])
        # `Reader, Writer` in `Stream` are references to the interfaces.
        r = self.d.definition(self.d.at("Reader, Writer"))
        self.assertEqual([line_of(INTERFACES, x) for x in r], [0])
        r = self.d.definition(self.d.at("Writer }"))
        self.assertEqual([line_of(INTERFACES, x) for x in r], [1])
        # The members of `Stream` are those of its embeds, in order
        # (`idx.all_members`).
        text = INTERFACES.replace("{ s.twice(s.read()) }", "{ s.\n 0 }")
        d = self.doc(text, "members")
        labels = [i["label"] for i in d.completion(text.index("s.\n") + 2)]
        self.assertEqual([x for x in labels if x in ("read", "N", "write", "twice")], ["read", "write", "twice"])

    def test_constrained_parameter_members(self):
        r = self.d.definition(self.d.at("twice(s.read"))
        self.assertEqual([line_of(INTERFACES, x) for x in r], [4])
        r = self.d.definition(self.d.at("read())"))
        self.assertEqual([line_of(INTERFACES, x) for x in r], [0])
        h = self.d.hover(self.d.at("S: Stream"))
        self.assertIsNotNone(h)
        self.assertIn("Stream", h[0])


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


class DynViewTest(ServerTest):
    """Names inside `dyn I` / `dyn I(e)` are
    indexed, a view has its interface's members, and the conversions and
    member uses sema saw are linked for hovers."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.d = Doc(cls.c, "dyn_views.charmi", DYN_VIEWS)

    def test_names_inside_dyn_are_references(self):
        self.assertEqual(self.d.diagnostics, [])
        for needle in ("Writer) IoError", "Writer(&mut f)", "Writer(&f)", "Writer) usize"):
            r = self.d.definition(self.d.at(needle))
            self.assertEqual([line_of(DYN_VIEWS, x) for x in r], [1], needle)
        r = self.d.definition(self.d.at("f)).is_err"))
        self.assertEqual([DYN_VIEWS[x[1]:x[2]] for x in r], ["f"])
        self.assertEqual([line_of(DYN_VIEWS, x) for x in r], [17])

    def test_members_through_a_view(self):
        r = self.d.definition(self.d.at("write_all(\"x\")"))
        self.assertEqual([line_of(DYN_VIEWS, x) for x in r], [6])
        r = self.d.definition(self.d.at("size() +%"))
        self.assertEqual([line_of(DYN_VIEWS, x) for x in r], [4])
        # The kind of view of each binding (`idx.view_of`): mut, shared, shared.
        for needle, ty in (("w: dyn", "w: dyn Writer"), ("s: dyn", "s: dyn &Writer"), ("v = dyn", "dyn &Writer")):
            h = self.d.hover(self.d.at(needle))
            self.assertIsNotNone(h, needle)
            self.assertIn(ty, h[0])

    def test_view_uses_are_linked(self):
        h = self.d.hover(self.d.at("dyn Writer(&mut f)"))
        self.assertIsNotNone(h)
        self.assertIn("dyn Writer", h[0])
        self.assertIn("File", h[0])
        self.assertIn("borrows `f` mutably while the view lives", h[0])
        h = self.d.hover(self.d.at("write_all(\"x\")"))
        self.assertIsNotNone(h)
        self.assertIn("fn write_all(self: &mut Self, buf: []u8) IoError!void", h[0])
        self.assertIn("dynamic call through the function table of `dyn Writer`", h[0])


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


class DynViewReviewTest(ServerTest):
    """Review: completion through a field or a
    method result holding a `dyn &I` leaves out `&mut Self` methods, a
    member called through an indexed view is linked to the interface
    member, and the hover on a conversion tells a mutable view (affine)
    from a shared one (free)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.d = Doc(cls.c, "dyn_review.charmi", DYN_REVIEW)

    def labels_after(self, line: str) -> list[str]:
        probe = DYN_REVIEW.replace("    a +% b +% pick(&s).get()\n", "    " + line + "\n    a +% b\n")
        d = self.doc(probe, "probe")
        off = probe.index("    " + line + "\n") + 4 + len(line)
        return sorted(i["label"] for i in d.completion(off))

    def hover(self, needle: str, delta: int = 0) -> str:
        h = self.d.hover(DYN_REVIEW.index(needle) + delta)
        self.assertIsNotNone(h, needle)
        return h[0]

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
    match mem.Box(Job).init(heap.page(), Job { n: 1 }) {
        Ok(b) => { let _ = run(linear dyn Task(b)) },
        Err(_) => {},
    }
}
"""


class LinearDynTest(ServerTest):
    """Names inside `linear dyn I` types
    and conversions are indexed; sema's conversions and consuming calls are
    linked for hovers."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.d = Doc(cls.c, "linear_dyn.charmi", LINEAR_DYN)

    def test_names_inside_linear_dyn_are_references(self):
        self.assertEqual(self.d.diagnostics, [])
        for needle in ("Task) u32", "Task(b)"):
            r = self.d.definition(self.d.at(needle))
            self.assertEqual([line_of(LINEAR_DYN, x) for x in r], [4], needle)
        r = self.d.definition(self.d.at("b)) },"))
        self.assertEqual([LINEAR_DYN[x[1]:x[2]] for x in r], ["b"])

    def test_uses_are_recorded(self):
        h = self.d.hover(self.d.at("linear dyn Task(b)"))
        self.assertIsNotNone(h)
        self.assertIn("owns the erased `", h[0])
        h = self.d.hover(self.d.at("close()"))
        self.assertIsNotNone(h)
        self.assertIn("consumes `t`: unboxes through the function table of `linear dyn Task`", h[0])
        h = self.d.hover(self.d.at("t: linear"))
        self.assertIsNotNone(h)
        self.assertIn("t: linear dyn Task", h[0])


# StrFmtHelperTest (the Python `fmt_placeholders` / `unescape_charmi`
# helpers) is deleted: pure helpers with no protocol surface; the fmt
# hover tests in test_features.py cover their output.


if __name__ == "__main__":
    unittest.main()

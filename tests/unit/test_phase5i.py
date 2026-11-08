"""Phase 5i: compiler performance (docs/checklists/phase5i-compiler-perf.md;
decisions D-282..D-289).  Nothing here changes what charmi0 reports: the
tests check that the faster algorithms reach the old results -- the
worklists against the round-robin sweeps (``CHARMI0_DATAFLOW_CHECK``), the
new lexer against the old one's frozen token streams, the kind
caches against uncached answers, the std AST cache cold and warm -- and
that the dataflow stays linear in the size of the program."""

from __future__ import annotations

import glob
import hashlib
import json
import os
import pickle
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from charmi0 import borrow, buildcache, cir, driver, lexer, linearity, parser, phases, ranges, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile
from tests.procs import corpus_wide, each_result, performance

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def charmi0(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "charmi0"] + args, cwd=ROOT, capture_output=True, text=True,
                          env=env, timeout=600)


def every_charmi_file() -> list[str]:
    # files only: tests/reject/n009_module_is_dir has a directory named `data.charmi`
    return sorted(p for p in glob.glob(os.path.join(ROOT, "**", "*.charmi"), recursive=True) if os.path.isfile(p))


# ---------------------------------------------------------------------------
# Item 6: the lexer


def token_rows(mod: object, toks: list, src: SourceFile, out: list) -> None:
    """Every token's observable fields, groups flattened (iteratively)."""
    stack: list[list] = [list(toks)]
    while len(stack) > 0:
        top = stack[len(stack) - 1]
        if len(top) == 0:
            stack.pop()
            out.append(("end-group",))
            continue
        t = top.pop(0)
        deferred = None
        if t.deferred is not None:
            deferred = [(e.code, e.message, e.span.start, e.span.end, e.label) for e in t.deferred]
        value = t.value
        if t.kind == "group":
            value = None
        out.append((t.kind, t.span.start, t.span.end, value, t.nl_before, t.text, t.doc, t.suffix, t.is_byte,
                    t.is_raw, t.escaped, t.invalid, t.relex, deferred))
        if t.kind == "group":
            if t.relex:
                again = mod.relex_group(src, t)  # type: ignore[attr-defined]
                out.append(("relexed", again is None))
                if again is not None:
                    stack.append(list(again))
            stack.append(list(t.value))


def lex_with(mod: object, path: str) -> tuple[list, list]:
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    src = SourceFile(path, text)
    diags = Diagnostics()
    diags.limit_suspended = 1
    toks = mod.lex(src, diags)  # type: ignore[attr-defined]
    rows: list = []
    token_rows(mod, toks, src, rows)
    ds = [(d.code, d.message, d.span.start if d.span else -1, d.span.end if d.span else -1) for d in diags.items]
    return rows, ds


# The old lexer (kept as tests/unit/lexer_reference.py while slice 5i was
# open) gave the same token streams for every `.charmi` file of the
# repository; it was deleted when the slice was ticked.  These are its
# streams for the edge texts, frozen as sha256 digests of `token_rows` plus
# the diagnostics.
EDGE_TEXTS = [
    ("", "8064cbd5baa3fceb397776b277229d4028d2c1f7943aa299944e1b4f048809f8"),
    ("\ufefffn", "b5fe88e069ec50b8addf16ed5082e5ca31f2267245c2e6e9a88f9c09afeb7927"),
    ("a\r\n  b\t//x\n/// doc\n///  two\n//// no\nfn", "b82e1dbb06baf62a3a74e5d2ea9e8b2882c4a487fef7b1e93838ab855a69a9fa"),
    ("0x1F_u8 1.5e3 2f32 0o8 t.0.1 b'x'", "e25b56eecb9cfb439564d01590cd02c3f289c5312cd99c3371d371944630b425"),
    ("... .. ..= => -> :: += +% ** ?? |> $ @x @ \\{ \\} \\ # `",
     "72aaddfd9a56096c0fe48bfdf0ccac07c6b8bb803fcb0c1bec355d829f9e92ba"),
    ("\"a\\x41\\u{1F600}\" '\\n' 'ab' \"open", "73e0b8526a75cfe3df7b6eec5a8f9521b8cdcdafd819bbbd0737fcf99e580dfb"),
    ("\\\\ raw\n  \\\\ two\nf({ a \\\\ b { c } })", "96349d00e1198609fa8becd4b2f3bd99d6312452511082dd76891939f49623ab"),
    ("f(){ x }", "ead1460f9611e3a0c09adafde40d1520f979c44758a19f3856a5c9b63c245af1"),
    ("m!{ unclosed", "e014d4955b255e73134634408abc53cdf3b67c4516a51148f4d3bc05a3e9bb47"),
]


class LexerTests(unittest.TestCase):
    @corpus_wide
    def test_every_file_lexes(self) -> None:
        files = every_charmi_file()
        self.assertGreater(len(files), 900)
        for path in files:
            with self.subTest(path=os.path.relpath(path, ROOT)):
                rows, _ = lex_with(lexer, path)
                self.assertGreater(len(rows), 0)

    def test_edge_texts(self) -> None:
        for text, digest in EDGE_TEXTS:
            with self.subTest(text=text):
                src = SourceFile("t.charmi", text)
                diags = Diagnostics()
                diags.limit_suspended = 1
                toks = lexer.lex(src, diags)
                r: list = []
                token_rows(lexer, toks, src, r)
                got = repr((r, [(d.code, d.message) for d in diags.items]))
                self.assertEqual(hashlib.sha256(got.encode()).hexdigest(), digest)

    def test_tokens_have_slots(self) -> None:
        tok = lexer.lex(SourceFile("t.charmi", "x"), Diagnostics())[0]
        with self.assertRaises(AttributeError):
            tok.not_a_field = 1  # type: ignore[attr-defined]

    def test_line_starts(self) -> None:
        for text in ("", "\n", "a\nb", "a\n\nb\n", "\r\nx"):
            want = [0]
            for i, ch in enumerate(text):
                if ch == "\n":
                    want.append(i + 1)
            self.assertEqual(SourceFile("t", text).line_starts, want)


class ImportTests(unittest.TestCase):
    def test_check_does_not_load_llvm(self) -> None:
        code = ("import sys\nimport charmi0.__main__ as m\n"
                "rc = m.main(['check', 'tests/run/collections_linear.charmi'])\n"
                "rc2 = m.main(['check', 'tests/reject/b001_read_while_mut.charmi', '--error-format=short'])\n"
                "print(rc, rc2, 'llvmlite' in sys.modules, 'charmi0.codegen' in sys.modules)\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=600)
        self.assertEqual(r.stdout.strip().split("\n")[-1], "0 1 False False", r.stderr)


# ---------------------------------------------------------------------------
# Items 2, 3: the worklists


def dataflow_check(path: str) -> tuple[int, str]:
    env = dict(os.environ)
    env["CHARMI0_DATAFLOW_CHECK"] = "1"
    r = charmi0(["check", path, "--error-format=short"], env)
    return r.returncode, r.stdout + r.stderr


class WorklistTests(unittest.TestCase):
    def test_round_queue_visits_like_a_sweep(self) -> None:
        q = linearity.RoundQueue(4)
        got: list[tuple[int, int]] = []
        pushed = False
        while not q.empty():
            k = q.pop()
            got.append((q.round, k))
            if k == 2 and not pushed:
                pushed = True
                q.push(1)  # a back edge: next round
                q.push(3)  # still ahead: this round (already queued)
                q.push(1)  # queued once
        self.assertEqual(got, [(0, 0), (0, 1), (0, 2), (0, 3), (1, 1)])
        self.assertEqual(q.visits, 5)

    @corpus_wide
    def test_worklists_match_the_sweeps(self) -> None:
        names = []
        for p in sorted(glob.glob(os.path.join(ROOT, "tests", "run", "*.charmi"))):
            base = os.path.basename(p)
            if (base.startswith("collections_") or base.startswith("std_") or base.startswith("linear_dyn_")
                    or base.startswith("defer_") or "loop" in base or base in ("control_flow.charmi",
                                                                              "for_ranges.charmi")):
                names.append(os.path.relpath(p, ROOT))
        names.append(os.path.join("tests", "run", "perf_cfg", "src", "main.charmi"))
        names.append(os.path.join("tests", "reject", "perf_cfg_shapes.charmi"))
        self.assertGreater(len(names), 50)
        for path, get in each_result(dataflow_check, names):
            with self.subTest(path=path):
                rc, out = get()
                self.assertNotIn("I001", out)
                self.assertNotIn("disagree", out)
                self.assertIn(rc, (0, 1), out)


class CopyOnWriteTests(unittest.TestCase):
    """Item 4 / D-288: a copied ``FnState`` shares its rows until a write."""

    def state(self) -> linearity.FnState:
        return linearity.FnState([[0, 0], [2]], [False, False], [[None, None], [None]])

    def test_copy_shares_rows_until_written(self) -> None:
        a = self.state()
        b = a.copy()
        self.assertIs(a.status[0], b.status[0])
        self.assertIs(a.moved_at[1], b.moved_at[1])
        self.assertTrue(a.equals(b))
        b.own(0)
        b.status[0][1] = 2
        self.assertEqual(a.status[0], [0, 0])  # the original keeps its row
        self.assertIsNot(a.status[0], b.status[0])
        self.assertIs(a.status[1], b.status[1])  # untouched rows stay shared
        a.own(1)
        a.status[1][0] = 0
        self.assertEqual(b.status[1], [2])
        self.assertFalse(a.equals(b))

    def test_a_copy_of_a_copy(self) -> None:
        a = self.state()
        b = a.copy()
        c = b.copy()
        c.own(0)
        c.status[0][0] = 1
        b.own(0)
        b.status[0][0] = 2
        self.assertEqual((a.status[0][0], b.status[0][0], c.status[0][0]), (0, 2, 1))

    def test_no_op_writes_keep_sharing(self) -> None:
        path = os.path.join(ROOT, "tests", "run", "collections_linear.charmi")
        res = driver.compile_file(path, driver.Options(check_only=True), Diagnostics())
        fn = None
        for f in res.program.functions:
            if len(f.blocks) > 5:
                fn = f
                break
        assert fn is not None
        chk = linearity._FnChecker(fn, Diagnostics())
        if len(chk.tracked) == 0:
            self.skipTest("no tracked local")
        st = chk.initial_state()  # every row uniform: LIVE (a parameter) or UNINIT
        other = st.copy()
        ti = 0
        value = st.status[ti][0]
        chk.reset(st, ti, value)  # writes nothing new
        self.assertIs(st.status[ti], other.status[ti])
        chk.set_nodes(st, ti, chk.tracked[ti].subtree(()), value)
        self.assertIs(st.status[ti], other.status[ti])
        chk.mark_moved(st, ti, chk.tracked[ti].subtree(()), None)
        self.assertIsNot(st.status[ti], other.status[ti])
        self.assertEqual(other.status[ti], [value] * len(other.status[ti]))
        self.assertEqual(st.status[ti], [linearity.MOVED] * len(st.status[ti]))


class TypeMemoTests(unittest.TestCase):
    """D-288: borrow's type queries are shared by the program's functions
    and give what the unmemoized walks give."""

    def test_memos_agree_with_the_walks(self) -> None:
        path = os.path.join(ROOT, "tests", "run", "std_list_linear_dyn_drain_io.charmi")
        res = driver.compile_file(path, driver.Options(check_only=True), Diagnostics())
        memos = borrow.TypeMemos()
        tys: list = []
        seen: set[int] = set()
        for fn in res.program.functions:
            for loc in fn.locals:
                if id(loc.ty) not in seen and len(tys) < 300:
                    seen.add(id(loc.ty))
                    tys.append(loc.ty)
        chk = borrow._FnChecker(res.program.functions[0], Diagnostics(), memos)
        for t in tys:
            for w in (False, True):
                want: list = []
                borrow.writable_pointees(t, want, set(), w)
                self.assertEqual(chk.writable_of(t, w), want)
                self.assertEqual(chk.writable_of(t, w), want)  # from the memo
            for store in (False, True):
                want = []
                borrow.ref_pointees(t, want, set(), True, store)
                self.assertEqual(chk.raw_pointees_of(t, store), want)
        for t in tys[:40]:
            for u in tys[:40]:
                self.assertEqual(chk.point_into(t, u, True, True), borrow.can_point_into(t, u, True, True))
                self.assertEqual(chk.has_part(t, u), borrow.has_component(t, u, set()))
        self.assertGreater(len(memos.writable), 0)


class RangeCheckReplayTests(unittest.TestCase):
    """D-288: the range check results recorded by each block's last transfer
    are what a separate check pass from the final entry states gives."""

    def run_ranges(self, path: str, force: bool) -> tuple[list, list]:
        res = driver.compile_file(path, driver.Options(check_only=True), Diagnostics())
        prog = res.program
        insts: list = []
        for fn in prog.functions:
            for b in fn.blocks:
                for inst in b.insts:
                    if isinstance(inst, cir.Assign):
                        inst.proven = False
                        insts.append(inst)
        diags = Diagnostics()
        diags.limit_suspended = 1
        saved = ranges.FunctionRanges.flow

        def flow_forgetting(self, b, st, loop):  # type: ignore[no-untyped-def]
            saved(self, b, st, loop)
            self.checked_from.clear()  # every block is transferred again at the check

        if force:
            ranges.FunctionRanges.flow = flow_forgetting  # type: ignore[method-assign]
        try:
            ranges.check_program(prog, diags)
        finally:
            ranges.FunctionRanges.flow = saved  # type: ignore[method-assign]
        ds = [(d.code, d.message, d.span.start if d.span else -1, list(d.notes)) for d in diags.items]
        return ds, [inst.proven for inst in insts]

    def test_replay_equals_a_check_pass(self) -> None:
        names = ["tests/run/ranges_proven.charmi", "tests/run/collections_linear.charmi",
                 "tests/reject/perf_cfg_shapes.charmi", "tests/reject/p005_slicing.charmi",
                 "tests/reject/p001_ranges.charmi", "tests/reject/p002_p003_ranges.charmi",
                 "tests/reject/p004_ranges.charmi", "tests/reject/p001_p004_join_payloads.charmi"]
        for name in names:
            with self.subTest(path=name):
                path = os.path.join(ROOT, name)
                got = self.run_ranges(path, False)
                want = self.run_ranges(path, True)
                self.assertEqual(got, want)
                if name.startswith("tests/reject/p"):
                    self.assertGreater(len(got[0]), 0)


# ---------------------------------------------------------------------------
# Item 8: shapes (small N only, extrapolated)

TICKET = """const Ticket = linear struct {
    id: u32,
    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self
        id
    }
}
"""


def shape_nested(n: int) -> str:
    out = ["fn f(buf: []mut u32, w: &u32) u32 {\n    var s: u32 = *w\n"]
    for k in range(n):
        out.append("    " * (k + 1) + f"for i{k} in 0usize..2 {{\n")
        out.append("    " * (k + 2) + "defer { s = s +% 0 }\n")
        out.append("    " * (k + 2) + f"if i{k} == 1 {{ continue }}\n")
    ind = "    " * (n + 1)
    out.append(ind + "let t = Ticket { id: 1 }\n")
    out.append(ind + "if i0 < buf.len { buf[i0] = buf[i0] +% 1 }\n")
    out.append(ind + "if s > 100 {\n" + ind + "    s = s +% t.redeem()\n" + ind + "    break\n" + ind + "}\n")
    out.append(ind + "s = s +% t.redeem()\n")
    for k in range(n - 1, -1, -1):
        out.append("    " * (k + 1) + "}\n")
    out.append("    s\n}\n")
    return "".join(out)


def shape_arms(n: int) -> str:
    out = ["fn f(x: u32, t: Ticket) u32 {\n    match x {\n"]
    for k in range(n):
        out.append(f"        {k} => t.redeem() +% {k},\n")
    out.append("        _ => t.redeem(),\n    }\n}\n")
    return "".join(out)


def shape_straight(n: int) -> str:
    out = ["fn f(buf: []mut u32) u32 {\n    var s: u32 = 0\n"]
    for k in range(n // 2):
        out.append(f"    let t{k} = Ticket {{ id: {k} }}\n    s = s +% t{k}.redeem()\n")
    out.append("    if buf.len > 0 { buf[0] = s }\n    s\n}\n")
    return "".join(out)


def shape_unrolled(n: int) -> str:
    return (f"fn f() u32 {{\n    var s: u32 = 0\n    comptime for i in 0u32..{n} {{\n"
            "        let t = Ticket { id: i }\n"
            "        if i > 3 { s = s +% t.redeem() } else { s = s +% 1 +% t.redeem() }\n    }\n    s\n}\n")


def shape_loops(n: int) -> str:
    out = ["fn f(t: Ticket) u32 {\n    var s: u32 = 0\n"]
    for _k in range(n):
        out.append("    for i in 0u32..3 {\n        defer { s = s +% 0 }\n        if i == 1 { continue }\n"
                   "        if s > 1000 { break }\n        s = s +% i\n    }\n")
    out.append("    s +% t.redeem()\n}\n")
    return "".join(out)


def shape_untaken(with_branch: bool) -> str:
    branch = ""
    if with_branch:
        branch = ("    comptime if SLOW {\n        var i: u32 = 0\n        loop {\n            let t = Ticket { id: i }\n"
                  "            i = i +% t.redeem()\n            if i > 9 { break }\n        }\n    }\n")
    return "const SLOW = false\nfn f(t: Ticket) u32 {\n" + branch + "    t.redeem()\n}\n"


CHECKERS = ("linearity", "borrow", "borrow_live", "ranges_live")


class ShapeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-5i-")

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def counters(self, src: str) -> dict[str, int]:
        path = os.path.join(self.tmp, "shape.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(TICKET + src + "pub fn main() void {}\n")
        diags = Diagnostics()
        phases.ENABLED = True
        phases.COUNTERS.clear()
        phases.TIMES.clear()
        phases.STACK.clear()
        try:
            driver.compile_file(path, driver.Options(check_only=True), diags)
        finally:
            phases.ENABLED = False
        self.assertEqual([d.code for d in diags.items if d.severity == "error"], [])
        self.assertEqual(phases.COUNTERS.get("ranges_rechecks", 0), 0)  # D-288
        return dict(phases.COUNTERS)

    def per_block(self, c: dict[str, int], checker: str) -> float:
        return c[checker + "_visits"] / c[checker + "_blocks"]

    def test_loop_free_shapes_visit_each_block_once(self) -> None:
        # A 100-arm match, a 200-statement line, a `comptime for` unrolled
        # 64 times: no back edge, so every block is visited once.
        for name, src in (("arms", shape_arms(100)), ("straight", shape_straight(200)),
                          ("unrolled", shape_unrolled(64))):
            c = self.counters(src)
            for checker in CHECKERS:
                with self.subTest(shape=name, checker=checker):
                    self.assertLessEqual(self.per_block(c, checker), 1.5)

    def test_untaken_comptime_if_costs_no_visits(self) -> None:
        a = self.counters(shape_untaken(False))
        b = self.counters(shape_untaken(True))
        for checker in CHECKERS:
            self.assertEqual(a[checker + "_visits"], b[checker + "_visits"], checker)
            self.assertEqual(a[checker + "_blocks"], b[checker + "_blocks"], checker)

    def test_loop_shapes_stay_bounded(self) -> None:
        # Loops cost a second visit of the blocks a back edge changes (an
        # iterative dataflow cannot know a loop's effect before its body):
        # a sequence of loops stays near 1.5 per block, eight nested loops
        # near one extra visit per enclosing loop whose state changes
        # (decisions D-283 records the measured values, D-289 these bounds).
        c = self.counters(shape_loops(20))
        bounds = {"linearity": 1.5, "borrow": 1.5, "borrow_live": 1.6, "ranges_live": 1.6}
        for checker in CHECKERS:
            with self.subTest(shape="loops", checker=checker):
                self.assertLessEqual(self.per_block(c, checker), bounds[checker])
        c = self.counters(shape_nested(8))
        bounds = {"linearity": 3.5, "borrow": 1.5, "borrow_live": 5.0, "ranges_live": 5.0}
        for checker in CHECKERS:
            with self.subTest(shape="nested 8", checker=checker):
                self.assertLessEqual(self.per_block(c, checker), bounds[checker])

    def test_visits_grow_linearly(self) -> None:
        for name, gen, n in (("arms", shape_arms, 50), ("straight", shape_straight, 100),
                             ("unrolled", shape_unrolled, 32), ("loops", shape_loops, 10)):
            small = self.counters(gen(n))
            big = self.counters(gen(2 * n))
            for checker in CHECKERS:
                with self.subTest(shape=name, checker=checker):
                    # Twice the size: at most a little over twice the visits
                    # (a quadratic regression would give four times).
                    self.assertLessEqual(big[checker + "_visits"], 2.5 * small[checker + "_visits"])
        # Nesting: a block inside d loops may be visited once more per
        # enclosing loop (D-283), never more.
        for depth in (2, 4, 8):
            c = self.counters(shape_nested(depth))
            for checker in CHECKERS:
                with self.subTest(shape="nested", depth=depth, checker=checker):
                    self.assertLessEqual(c[checker + "_visits"], (depth + 2) * c[checker + "_blocks"])


# ---------------------------------------------------------------------------
# Item 5: the kind caches


class KindCacheTests(unittest.TestCase):
    def test_struct_queried_mid_definition_and_after(self) -> None:
        st = T.StructType(name="Node")
        # Mid-definition (as in sema's `defining`): a pointer back to itself.
        st.fields.append(T.StructField("next", T.make_option(T.RawPtrType(st, mut=False)), None, True, False))
        self.assertFalse(T.is_linear(st))
        self.assertFalse(T.contains_ref(st))
        self.assertEqual(st.kind_cache, {})  # not complete: never cached
        tk = T.StructType(name="Tk", declared_linear=True)
        tk.kind_complete = True
        st.fields.append(T.StructField("t", tk, None, True, False))
        st.fields.append(T.StructField("r", T.RefType(T.U8, mut=True), None, True, False))
        st.kind_complete = True
        self.assertTrue(T.is_linear(st))
        self.assertTrue(T.contains_ref(st))
        self.assertTrue(T.contains_mut_ref(st))
        self.assertEqual(st.kind_cache, {"linear": True, "ref": True, "mut_ref": True})
        # Reached inside another query, the cached answer is used.
        tup = T.TupleType([T.U8, st])
        self.assertTrue(T.is_linear(tup))

    def test_incomplete_nominal_inside_taints(self) -> None:
        inner = T.StructType(name="Inner")
        outer = T.StructType(name="Outer")
        outer.fields.append(T.StructField("i", inner, None, True, False))
        outer.kind_complete = True
        self.assertFalse(T.is_linear(outer))
        self.assertNotIn("linear", outer.kind_cache)  # `Inner` may still grow
        inner.fields.append(T.StructField("t", T.StructType(name="Tk", declared_linear=True), None, True, False))
        inner.kind_complete = True
        self.assertTrue(T.is_linear(outer))
        self.assertTrue(outer.kind_cache["linear"])

    def test_param_type_is_never_cached(self) -> None:
        p = T.ParamType("T")
        opt = T.make_option(p)
        self.assertTrue(opt.kind_complete)
        for linear in (True, False, True):
            p.linear = linear
            self.assertEqual(T.is_linear(opt), linear)
            self.assertEqual(T.is_linear(T.TupleType([T.U8, p])), linear)
        self.assertEqual(opt.kind_cache, {})
        st = T.StructType(name="Pair(T)", precheck_only=True)
        st.fields.append(T.StructField("x", p, None, True, False))
        p.linear = False
        self.assertFalse(T.is_linear(st))
        p.linear = True
        self.assertTrue(T.is_linear(st))
        self.assertEqual(st.kind_cache, {})

    def test_err_type(self) -> None:
        err = sema.ERR
        self.assertFalse(T.is_linear(err))
        self.assertFalse(T.contains_ref(err))
        st = T.StructType(name="Bad")
        st.fields.append(T.StructField("x", err, None, True, False))
        st.kind_complete = True
        self.assertFalse(T.is_linear(st))
        self.assertFalse(T.is_linear(st))
        self.assertEqual(st.kind_cache, {"linear": False})

    def test_generic_instances_through_sema(self) -> None:
        tmp = tempfile.mkdtemp(prefix="charmi-5i-")
        path = os.path.join(tmp, "g.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(TICKET + """
fn Wrap(comptime T: type) type {
    struct { x: T, r: ?&u8 }
}
fn keep(comptime T: type, w: Wrap(T)) void {
    let _ = w.r
}
pub fn main() void {
    keep(u32, Wrap(u32) { x: 1, r: None })
    keep(Ticket, Wrap(Ticket) { x: Ticket { id: 1 }, r: None })
}
""")
        diags = Diagnostics()
        driver.compile_file(path, driver.Options(check_only=True), diags)
        codes = [d.code for d in diags.items if d.severity == "error"]
        self.assertEqual(codes, ["L001"])  # only the Ticket instance leaks its `w.x`


# ---------------------------------------------------------------------------
# Item 7: the std AST cache


def tree_shape(root: object) -> list:
    """A flat, identity-free listing of an AST (iterative): class names,
    scalar fields, span offsets, file paths."""
    out: list = []
    stack: list = [root]
    while len(stack) > 0:
        x = stack.pop()
        if isinstance(x, (str, int, float, bool, bytes)) or x is None:
            out.append(x)
        elif isinstance(x, SourceFile):
            out.append(("file", x.path, x.value_path, len(x.text)))
        elif isinstance(x, (list, tuple)):
            out.append(("seq", len(x)))
            for y in reversed(x):
                stack.append(y)
        elif isinstance(x, dict):
            out.append(("dict", len(x)))
            for k in sorted(x, key=str):
                stack.append(x[k])
                stack.append(k)
        elif hasattr(x, "__dataclass_fields__"):
            out.append(type(x).__name__)
            names = sorted(x.__dataclass_fields__)
            for n in reversed(names):
                stack.append(x.__dict__[n] if hasattr(x, "__dict__") and n in x.__dict__ else lexer_field(x, n))
        else:
            out.append(type(x).__name__)
            for n in sorted(vars(x)):
                stack.append(vars(x)[n])
    return out


def lexer_field(x: object, name: str) -> object:
    # Slotted dataclasses (Token) have no __dict__.
    for slot in type(x).__slots__:  # type: ignore[attr-defined]
        if slot == name:
            return object.__getattribute__(x, slot)
    return None


class AstCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-5i-cache-")
        self.saved = dict(buildcache.STATE)
        buildcache.STATE.clear()
        buildcache.STATE["enabled"] = True
        buildcache.STATE["root"] = os.path.join(self.tmp, "charmi0")

    def tearDown(self) -> None:
        import shutil
        buildcache.STATE.clear()
        buildcache.STATE.update(self.saved)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def store(self, src: SourceFile, mod: object) -> None:
        buildcache.store("ast", buildcache.ast_key(src), (src, mod))

    def load(self, src: SourceFile) -> tuple[SourceFile, object] | None:
        got = buildcache.load_quiet("ast", buildcache.ast_key(src))
        if got is None or not buildcache.valid_ast(got, src):
            return None
        return got  # type: ignore[return-value]

    def parse(self, path: str, text: str | None = None) -> tuple[SourceFile, object]:
        if text is None:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        src = SourceFile(path, text)
        return src, parser.parse(src, Diagnostics())

    def test_round_trip_is_a_fresh_identical_copy(self) -> None:
        path = os.path.join(ROOT, "std", "collections.charmi")
        src, mod = self.parse(path)
        self.store(src, mod)
        a = self.load(SourceFile(path, src.text))
        b = self.load(SourceFile(path, src.text))
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        fa, ma = a
        fb, mb = b
        self.assertIsNot(ma, mb)
        self.assertIsNot(fa, fb)
        self.assertEqual(fa.path, path)
        self.assertEqual(fa.line_starts, src.line_starts)
        # Same tree as a fresh parse, and every span points at the loaded
        # file object.
        self.assertEqual(tree_shape(ma), tree_shape(self.parse(path)[1]))
        self.assertIs(ma.items[0].span.file, fa)

    def test_edited_std_copy_is_not_served_stale(self) -> None:
        path = os.path.join(ROOT, "std", "math.charmi")
        src, mod = self.parse(path)
        self.store(src, mod)
        edited = src.text + "\npub const EXTRA = 1\n"
        self.assertIsNone(self.load(SourceFile(path, edited)))
        self.assertIsNone(self.load(SourceFile(path + "x", src.text)))  # another path
        self.assertIsNotNone(self.load(SourceFile(path, src.text)))

    def test_changed_compiler_hash_misses(self) -> None:
        path = os.path.join(ROOT, "std", "math.charmi")
        src, mod = self.parse(path)
        self.store(src, mod)
        buildcache.STATE["compiler"] = "0" * 64
        self.assertIsNone(self.load(SourceFile(path, src.text)))

    def test_truncated_entry_is_reparsed_and_rewritten(self) -> None:
        path = os.path.join(ROOT, "std", "math.charmi")
        src, mod = self.parse(path)
        self.store(src, mod)
        entry = buildcache.entry_path("ast", buildcache.ast_key(src))
        with open(entry, "rb") as f:
            data = f.read()
        for bad in (data[: len(data) // 2], b"", b"not a pickle", pickle.dumps(("x", "y"))):
            with open(entry, "wb") as f:
                f.write(bad)
            self.assertIsNone(self.load(SourceFile(path, src.text)))
        # The compiler parses again and writes a whole entry.
        out = os.path.join(self.tmp, "m.charmi")
        with open(out, "w", encoding="utf-8") as f:
            f.write("import std.math\npub fn main() void {}\n")
        env = dict(os.environ)
        env["XDG_CACHE_HOME"] = self.tmp
        os.makedirs(os.path.join(self.tmp, "charmi0"), exist_ok=True)
        r = charmi0(["check", out], env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_two_concurrent_writers(self) -> None:
        path = os.path.join(ROOT, "std", "collections.charmi")
        src, mod = self.parse(path)
        errors: list[BaseException] = []

        def write() -> None:
            try:
                for _ in range(5):
                    self.store(src, mod)
            except BaseException as e:  # noqa: BLE001
                errors.append(e)

        ts = [threading.Thread(target=write) for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        self.assertIsNotNone(self.load(SourceFile(path, src.text)))
        left = []
        for dirpath, _dirs, names in os.walk(buildcache.ns_dir("ast")):
            left += [n for n in names if n.startswith(".tmp-")]
        self.assertEqual(left, [])

    def test_cold_and_warm_compiles_report_the_same(self) -> None:
        env = dict(os.environ)
        env["XDG_CACHE_HOME"] = self.tmp
        outs = []
        for case in ("tests/reject/p005_drained_list_index.charmi", "tests/run/collections_linear.charmi"):
            for _ in range(2):
                r = charmi0(["check", case], env)
                outs.append((case, r.returncode, r.stdout, r.stderr))
            env2 = dict(env)
            env2["CHARMI0_NO_CACHE"] = "1"
            r = charmi0(["check", case], env2)
            outs.append((case, r.returncode, r.stdout, r.stderr))
        self.assertEqual(outs[0][1:], outs[1][1:])
        self.assertEqual(outs[0][1:], outs[2][1:])
        self.assertEqual(outs[3][1:], outs[4][1:])
        self.assertEqual(outs[3][1:], outs[5][1:])
        self.assertTrue(len(os.listdir(os.path.join(self.tmp, "charmi0", "ast"))) > 0)

    def test_no_cache_writes_nothing(self) -> None:
        env = dict(os.environ)
        env["XDG_CACHE_HOME"] = self.tmp
        env["CHARMI0_NO_CACHE"] = "1"
        r = charmi0(["check", "tests/run/std_box.charmi"], env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "charmi0")))

    def test_std_values_keep_their_std_path(self) -> None:
        # D-179: a loaded std module's file shows as `<std>/...` like a
        # freshly parsed one (resolve sets `value_path` on the loaded file).
        env = dict(os.environ)
        env["XDG_CACHE_HOME"] = self.tmp
        for _ in range(2):
            r = charmi0(["check", "tests/run/std_hash_comptime.charmi"], env)
            self.assertEqual(r.returncode, 0, r.stderr)
        r = charmi0(["build", "tests/run/std_hash_comptime.charmi", "--emit-llvm=" + os.path.join(self.tmp, "a.ll"),
                     "-o", os.path.join(self.tmp, "a")], env)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(self.tmp, "a.ll"), encoding="utf-8") as f:
            self.assertNotIn(os.path.join(ROOT, "std"), f.read())


# ---------------------------------------------------------------------------
# Items 1, 9: phase times and the checker budget


def stage_cpu(path: str) -> tuple[float, dict]:
    tmp = tempfile.mkdtemp(prefix="charmi-5i-pt-")
    times = os.path.join(tmp, "t.jsonl")
    env = dict(os.environ)
    env["CHARMI0_PHASE_TIMES"] = times
    r = charmi0(["check", path], env)
    assert r.returncode == 0, r.stderr
    with open(times, encoding="utf-8") as f:
        rec = json.loads(f.readline())
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    st = rec["stages"]
    return st.get("stage_linearity", 0.0) + st.get("stage_borrow", 0.0) + st.get("stage_ranges", 0.0), rec


# stage_linearity + stage_borrow + stage_ranges of `check
# tests/run/collections_linear.charmi`, best of 5, measured after phase 5i
# on the development host (decisions D-287: 0.92 s; 1.45 s before); the
# budget is 25% above.
CHECKERS_AFTER = 0.92


class PhaseTimeTests(unittest.TestCase):
    def test_phase_times_line(self) -> None:
        _cpu, rec = stage_cpu("tests/run/collections_linear.charmi")
        self.assertEqual(rec["argv"], ["check", "tests/run/collections_linear.charmi"])
        for name in ("imports", "parse_user", "parse_std", "stage_sema", "stage_lower", "stage_linearity",
                     "stage_borrow", "stage_ranges", "stage_callgraph"):
            self.assertIn(name, rec["stages"])
        c = rec["counters"]
        for checker in CHECKERS:
            self.assertGreater(c[checker + "_blocks"], 0)
            self.assertLessEqual(c[checker + "_visits"], 1.5 * c[checker + "_blocks"], checker)
        self.assertGreater(c.get("std_parses", 0) + c.get("std_cache_hits", 0), 5)

    def test_off_by_default(self) -> None:
        env = dict(os.environ)
        env.pop("CHARMI0_PHASE_TIMES", None)
        r = charmi0(["check", "tests/run/hello.charmi"], env)
        self.assertEqual(r.returncode, 0)
        self.assertFalse(phases.ENABLED)

    @performance
    def test_checker_budget(self) -> None:
        # Best of 5 (CPU time; under ci.sh's own parallel load, with SMT siblings busy, it runs
        # about 1.5x slower), scaled up when an empty program is slow (a
        # loaded host slows both alike), as in phases 5c / 5d.
        best = float("inf")
        for _ in range(5):
            cpu, _rec = stage_cpu("tests/run/collections_linear.charmi")
            best = min(best, cpu)
        plain = float("inf")
        for _ in range(3):
            before = os.times()
            charmi0(["check", "tests/run/hello.charmi"])
            after = os.times()
            plain = min(plain, (after.children_user + after.children_system)
                        - (before.children_user + before.children_system))
        budget = 1.6 * CHECKERS_AFTER * max(1.0, plain / 0.35)
        self.assertLess(best, budget, f"checkers {best:.2f} s, empty program {plain:.2f} s")


if __name__ == "__main__":
    unittest.main()

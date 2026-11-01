"""Unit tests for phase 3b: indexing, slicing and ``Range`` types (spec 3,
3.4, 5.3, 8.3; decisions D-119..D-123).

* ``RelationalKeyTests``: the relational-fact keys of ``ranges.py``;
* ``ProofTests``: each proof source of P005 and the kill rules of the
  relational facts, through the whole front end and the CIR checkers;
* ``SoundnessTests``: random functions with conditions, assignments,
  indexes and slicings (constant or runtime bounds, of the parameter, of a
  copy of it, up to a copy of its length); every index and slicing the
  analysis accepts is checked by evaluating the function in Python on every
  small input (and at the wrap-around);
* ``RangeTypeTests``: sema of ``Range(T, lo, hi)``, its coercions and
  ``xs.Index``;
* ``CodegenTests``: ``inbounds`` only for proven indexes, ``!range`` on
  loads of ``Range`` values, never a bounds trap;
* ``PerformanceTests``: a 5,000-line function full of indexes checks in
  under 5 s.
"""

from __future__ import annotations

import random
import textwrap
import time
import unittest

from charmi0 import borrow, cir, codegen, linearity, lower, parser, ranges, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile
from tests.procs import performance  # noqa: E402


def analyze(tc: unittest.TestCase, text: str) -> tuple[cir.Program, Diagnostics]:
    """Front end (which must report nothing but P-codes), lowering and the
    three CIR checkers."""
    src = SourceFile("indexing.charmi", textwrap.dedent(text))
    diags = Diagnostics()
    module = parser.parse(src, diags)
    scope = resolve.resolve(module, diags)
    prog = sema.check(module, scope, diags)
    for d in diags.items:
        tc.assertTrue(d.code.startswith("P"), diags.render("short"))
    cprog = lower.lower_program(prog, diags)
    linearity.check_program(cprog, diags)
    borrow.check_program(cprog, diags)
    ranges.check_program(cprog, diags)
    return cprog, diags


def codes(diags: Diagnostics) -> list[tuple[str, int]]:
    out = []
    for d in diags.items:
        out.append((d.code, d.span.line))
    out.sort()
    return out


def sema_diags(text: str) -> Diagnostics:
    src = SourceFile("indexing.charmi", textwrap.dedent(text))
    diags = Diagnostics()
    module = parser.parse(src, diags)
    scope = resolve.resolve(module, diags)
    sema.check(module, scope, diags)
    return diags


def sema_errors(text: str) -> list[tuple[str, int]]:
    return codes(sema_diags(text))


class RelationalKeyTests(unittest.TestCase):
    def test_keys_round_trip(self):
        k = ranges.rel_key((4,), (7, (0, 4)))
        self.assertEqual(ranges.rel_split(k), 1)
        self.assertEqual(ranges.rel_target(k), (7, (0, 4)))
        self.assertIsNone(ranges.rel_target((4, 1)))
        self.assertTrue(ranges.rel_into(k, 7, (0,)))
        self.assertFalse(ranges.rel_into(k, 7, (1,)))
        self.assertFalse(ranges.rel_into(k, 6, ()))

    def test_target_codes_are_not_payloads(self):
        # Local 6 is `6 % 4 == 2`: only the owner's codes decide.
        self.assertFalse(ranges.in_payload(ranges.rel_key((), (6, (2,)))))
        self.assertTrue(ranges.in_payload(ranges.rel_key((2,), (1, ()))))

    def test_kill_and_prune_drop_both_sides(self):
        k = (1, ranges.rel_key((), (2, (4,))))
        facts = {k: (1, 10), (3, ()): (0, 5)}
        self.assertEqual(ranges.kill_facts(facts, 2, ()), {(3, ()): (0, 5)})
        self.assertEqual(ranges.kill_facts(facts, 1, ()), {(3, ()): (0, 5)})
        self.assertIs(ranges.kill_facts(facts, 5, ()), facts)
        live = (1 << 1) | (1 << 3)
        self.assertEqual(ranges.prune_facts(facts, live), {(3, ()): (0, 5)})


class ProofTests(unittest.TestCase):
    def accepted(self, body: str) -> None:
        _, diags = analyze(self, body)
        self.assertEqual(codes(diags), [], diags.render("short"))

    def rejected(self, body: str, want: list[tuple[str, int]]) -> None:
        _, diags = analyze(self, body)
        self.assertEqual(codes(diags), want, diags.render("short"))

    def test_conditions(self):
        self.accepted("""
            fn a(s: []u8, i: usize) u8 { if i < s.len { s[i] } else { 0 } }
            fn b(s: []u8, i: usize) u8 { if s.len > i { s[i] } else { 0 } }
            fn c(s: []u8, i: usize) u8 { if i >= s.len { 0 } else { s[i] } }
            fn d(s: []u8, t: []u8, i: usize) u8 { if i < s.len and i < t.len { s[i] ^ t[i] } else { 0 } }
            fn e(s: []u8, i: usize) u8 { if not (s.len <= i) { s[i] } else { 0 } }
            fn f(s: []u8, i: usize) u8 { let ok = i < s.len
                if ok { s[i] } else { 0 } }
            fn g(s: []u8, i: usize) u8 { if i == 0 or i >= s.len { 0 } else { s[i - 1] } }
            fn h(xs: [4]u8, i: usize) u8 { if i < 4 { xs[i] } else { 0 } }
            fn k(xs: [4]u8, i: usize) u8 { xs[i % 4] ^ xs[i.min(3)] ^ xs[i & 3] }
            """)

    def test_loop_heads(self):
        self.accepted("""
            fn a(s: []u8) u8 { var x: u8 = 0
                for i in 0..s.len { x = x ^ s[i] }
                x }
            fn b(s: []u8) u8 { var x: u8 = 0
                var i: usize = 0
                while i < s.len { x = x ^ s[i]
                    i += 1 }
                x }
            fn c(s: []u8) u8 { var x: u8 = 0
                var i = s.len
                while i > 0 { i -= 1
                    x = x ^ s[i] }
                x }
            fn d(s: []u8) u8 { var x: u8 = 0
                for (i, y) in s.enumerate() { x = x ^ s[i] ^ y }
                x }
            """)

    def test_copies_of_the_length(self):
        self.accepted("""
            fn a(s: []u8, i: usize) u8 { let n = s.len
                if i < n { s[i] } else { 0 } }
            fn b(s: []u8, i: usize) u8 { let t = s
                if i < t.len { s[i] } else { 0 } }
            fn c(s: []u8, i: usize) u8 { let j = i
                if j < s.len { s[i] } else { 0 } }
            """)

    def test_kills(self):
        self.rejected("""
            fn a(s: []u8, i: usize) u8 { var j = i
                if j < s.len { j = j +% 1
                    return s[j] }
                0 }
            fn b(s: []u8, t: []u8, i: usize) u8 { var u = s
                if i < u.len { u = t
                    return u[i] }
                0 }
            fn c(s: []u8, i: usize) u8 { var j = i
                if j < s.len { let r = &mut j
                    *r = 7
                    return s[j] }
                0 }
            fn d(s: []u8, i: usize) u8 { if i <= s.len { s[i] } else { 0 } }
            fn e(s: []u8, i: usize) u8 { if i < s.len or i < 3 { s[i] } else { 0 } }
            """, [("P005", 4), ("P005", 8), ("P005", 13), ("P005", 15), ("P005", 16)])

    def test_slicing(self):
        self.accepted("""
            fn a(s: []u8, x: usize, y: usize) []u8 { if x <= y and y <= s.len { s[x..y] } else { s } }
            fn b(s: []u8, x: usize) []u8 { if x <= s.len { s[x..] } else { s } }
            fn c(s: []u8, x: usize) []u8 { if x < s.len { s[..x] } else { s } }
            fn d(xs: &[4]u8, x: usize) []u8 { xs[x.min(4)..] }
            """)
        self.rejected("""
            fn a(s: []u8, x: usize, y: usize) []u8 { if y <= s.len { s[x..y] } else { s } }
            fn b(s: []u8, x: usize, y: usize) []u8 { if x <= y { s[x..y] } else { s } }
            """, [("P005", 2), ("P005", 3)])  # see test_kills: the text starts with a newline

    def test_proven_indexes_are_marked(self):
        cprog, diags = analyze(self, """
            fn a(s: []u8, i: usize) u8 { if i < s.len { s[i] } else { 0 } }
            fn b(s: []u8, i: usize) ?&u8 { s.get(i) }
            """)
        self.assertFalse(diags.has_errors)
        for fn in cprog.functions:
            found = 0
            for blk in fn.reachable_blocks:
                for inst in blk.insts:
                    if isinstance(inst, cir.Assign) and isinstance(inst.value, cir.IndexRef):
                        found += 1
                        self.assertTrue(inst.proven, fn.name)
            self.assertEqual(found, 1, fn.name)


# ---------------------------------------------------------------------------
# Differential soundness: the analysis must never accept an index that some
# input takes out of range.

MAXU = (1 << 64) - 1

ATOMS = ["i", "j", "s.len", "t.len", "m", "0", "1", "2", "3"]
CMPS = ["<", "<=", ">", ">=", "==", "!="]
STMTS = ["i = j", "j = i", "i = i +% 1", "i = i -% 1", "j = j +% 1", "j = j -% 1", "i = s.len", "j = 2",
         "i = i.min(j)", "j = i % 4", "j = m"]
INDEXES = ["i", "j", "i -% 1", "j +% 1"]
# Slicings `base[lo..hi]` ("" = omitted).  A constant start with a copy of the
# slice (`t`) or of its length (`m`) in scope is the case whose length
# computation once proved its own obligation (D-119).
SLICES = [("1", ""), ("2", ""), ("i", ""), ("", "j"), ("i", "j"), ("1", "j"), ("j", "i"), ("1", "m"),
          ("i", "s.len"), ("2", "t.len"), ("i", "m"), ("", "m"), ("1", "i"), ("j +% 1", ""), ("1", "t.len")]
BASES = ["s", "t"]


def gen_cond(rng: random.Random, depth: int) -> tuple:
    if depth > 0 and rng.random() < 0.35:
        op = rng.choice(["and", "or", "not"])
        if op == "not":
            return ("not", gen_cond(rng, depth - 1))
        return (op, gen_cond(rng, depth - 1), gen_cond(rng, depth - 1))
    return ("cmp", rng.choice(ATOMS), rng.choice(CMPS), rng.choice(ATOMS))


def cond_text(c: tuple) -> str:
    if c[0] == "cmp":
        return f"{c[1]} {c[2]} {c[3]}"
    if c[0] == "not":
        return f"not ({cond_text(c[1])})"
    return f"({cond_text(c[1])}) {c[0]} ({cond_text(c[2])})"


def atom_val(a: str, env: dict) -> int:
    if a == "s.len" or a == "t.len" or a == "m":
        return env["n"]
    if a == "i" or a == "j":
        return env[a]
    return int(a)


def eval_cond(c: tuple, env: dict) -> bool:
    if c[0] == "cmp":
        x = atom_val(c[1], env)
        y = atom_val(c[3], env)
        op = c[2]
        if op == "<":
            return x < y
        if op == "<=":
            return x <= y
        if op == ">":
            return x > y
        if op == ">=":
            return x >= y
        if op == "==":
            return x == y
        return x != y
    if c[0] == "not":
        return not eval_cond(c[1], env)
    if c[0] == "and":
        return eval_cond(c[1], env) and eval_cond(c[2], env)
    return eval_cond(c[1], env) or eval_cond(c[2], env)


def exec_stmt(st: str, env: dict) -> None:
    if st == "i = j":
        env["i"] = env["j"]
    elif st == "j = i":
        env["j"] = env["i"]
    elif st == "i = i +% 1":
        env["i"] = (env["i"] + 1) & MAXU
    elif st == "i = i -% 1":
        env["i"] = (env["i"] - 1) & MAXU
    elif st == "j = j +% 1":
        env["j"] = (env["j"] + 1) & MAXU
    elif st == "j = j -% 1":
        env["j"] = (env["j"] - 1) & MAXU
    elif st == "i = s.len":
        env["i"] = env["n"]
    elif st == "j = 2":
        env["j"] = 2
    elif st == "i = i.min(j)":
        env["i"] = min(env["i"], env["j"])
    elif st == "j = i % 4":
        env["j"] = env["i"] % 4
    elif st == "j = m":
        env["j"] = env["n"]
    else:
        raise ValueError(st)


def index_val(e: str, env: dict) -> int:
    if e == "i" or e == "j":
        return env[e]
    if e == "i -% 1":
        return (env["i"] - 1) & MAXU
    return (env["j"] + 1) & MAXU


def bound_val(e: str, env: dict, omitted: int) -> int:
    if e == "":
        return omitted
    if e == "s.len" or e == "t.len" or e == "m":
        return env["n"]
    if e == "1" or e == "2":
        return int(e)
    return index_val(e, env)


def gen_case(rng: random.Random) -> dict:
    case: dict = {"pre": rng.choice(STMTS), "cond": gen_cond(rng, 2), "mid": rng.choice(STMTS),
                  "cond2": None, "idx": rng.choice(INDEXES), "loop": rng.random() < 0.3,
                  "base": rng.choice(BASES), "slice": None}
    if rng.random() < 0.4:
        case["cond2"] = gen_cond(rng, 1)
    if rng.random() < 0.5:
        case["slice"] = rng.choice(SLICES)
    return case


def access_text(case: dict) -> str:
    """The checked access: ``s[i]`` (a ``u8``) or ``t[a..b].len``."""
    if case["slice"] is None:
        return f"{case['base']}[{case['idx']}]"
    lo, hi = case["slice"]
    return f"{case['base']}[{lo}..{hi}].len"


def access_ok(case: dict, env: dict) -> bool:
    """The checked access is in range for ``env`` (``t`` is ``s``)."""
    n = env["n"]
    if case["slice"] is None:
        return index_val(case["idx"], env) < n
    lo, hi = case["slice"]
    a = bound_val(lo, env, 0)
    b = bound_val(hi, env, n)
    return a <= b <= n


def access_zero(case: dict, env: dict) -> bool:
    """The (in-range) access gives 0: an element never does (``s`` holds no
    zero), a slicing does when it is empty."""
    if case["slice"] is None:
        return False
    lo, hi = case["slice"]
    return bound_val(lo, env, 0) == bound_val(hi, env, env["n"])


def case_text(name: str, case: dict) -> list[str]:
    lines = [f"fn {name}(s: []u8, i0: usize, j0: usize) u8 {{",
             "    var i = i0",
             "    var j = j0",
             "    let t = s",
             "    let m = s.len",
             f"    {case['pre']}"]
    ret = access_text(case)
    if case["slice"] is not None:
        ret = ret + ".truncate(u8)"
    if case["loop"]:
        lines.append(f"    while {cond_text(case['cond'])} {{")
        lines.append(f"        let x = {access_text(case)}   // CHECK")
        lines.append(f"        {case['mid']}")
        lines.append("        if x == 0 { return 0 }")
        lines.append("    }")
        lines.append("    0")
        lines.append("}")
        return lines
    lines.append(f"    if {cond_text(case['cond'])} {{")
    lines.append(f"        {case['mid']}")
    if case["cond2"] is not None:
        lines.append(f"        if {cond_text(case['cond2'])} {{")
        lines.append(f"            return {ret}   // CHECK")
        lines.append("        }")
    else:
        lines.append(f"        return {ret}   // CHECK")
    lines.append("    }")
    lines.append("    0")
    lines.append("}")
    return lines


SMALL = [0, 1, 2, 3, 4, 5, MAXU, MAXU - 1]


def unsafe_input(case: dict) -> tuple | None:
    """An input (len, i0, j0) for which the CHECK index or slicing runs out
    of range (with every element of `s` nonzero), or None."""
    for n in range(0, 5):
        for i0 in SMALL:
            for j0 in SMALL:
                env = {"n": n, "i": i0, "j": j0}
                exec_stmt(case["pre"], env)
                if case["loop"]:
                    steps = 0
                    while eval_cond(case["cond"], env) and steps < 12:
                        if not access_ok(case, env):
                            return (n, i0, j0)
                        if access_zero(case, env):
                            break  # `if x == 0 { return 0 }`
                        exec_stmt(case["mid"], env)
                        steps += 1
                    continue
                if not eval_cond(case["cond"], env):
                    continue
                exec_stmt(case["mid"], env)
                if case["cond2"] is not None and not eval_cond(case["cond2"], env):
                    continue
                if not access_ok(case, env):
                    return (n, i0, j0)
    return None


class SoundnessTests(unittest.TestCase):
    def test_random_programs(self):
        rng = random.Random(3103)
        accepted = 0
        accepted_slices = 0
        rounds = 20
        per_round = 30  # stays below the 50-error cap (TooManyErrors)
        r = 0
        while r < rounds:
            cases: list[dict] = []
            lines: list[str] = []
            checks: dict[int, int] = {}  # CHECK line -> case
            k = 0
            while k < per_round:
                case = gen_case(rng)
                cases.append(case)
                for l in case_text(f"case{k}", case):
                    lines.append(l)
                    if "// CHECK" in l:
                        checks[len(lines)] = k
                k += 1
            _, diags = analyze(self, "\n".join(lines) + "\n")
            rejected: set[int] = set()
            for d in diags.items:
                if d.code == "P005":
                    self.assertIn(d.span.line, checks, diags.render("short"))
                    rejected.add(checks[d.span.line])
            k = 0
            while k < per_round:
                if k not in rejected:
                    accepted += 1
                    if cases[k]["slice"] is not None:
                        accepted_slices += 1
                    bad = unsafe_input(cases[k])
                    if bad is not None:
                        self.fail(f"unsound: accepted case{k} but (len, i0, j0) = {bad} accesses out of range:\n"
                                  + "\n".join(case_text(f"case{k}", cases[k])))
                k += 1
            r += 1
        self.assertGreater(accepted, 20)  # the test exercises proofs, not only rejections
        self.assertGreater(accepted_slices, 10)


class RangeTypeTests(unittest.TestCase):
    def test_constructor_and_aliases(self):
        self.assertEqual(sema_errors("""
            const D = Range(u8, 0, 10)
            const W = Range(i64, -3, 3)
            fn f(d: D, w: W) i64 { (d as i64) + w as i64 }
            """), [])
        self.assertEqual(T.RangeType(T.U8, 0, 10).contains(9), True)
        self.assertEqual(T.RangeType(T.U8, 0, 10).contains(10), False)
        self.assertTrue(T.RangeType(T.U8, 0, 256).is_full())
        self.assertEqual(T.size_of(T.RangeType(T.U16, 0, 3)), 2)
        self.assertEqual(str(T.RangeType(T.I32, -1, 4)), "Range(i32, -1, 4)")

    def test_coercions_need_proofs_on_cir(self):
        _, diags = analyze(self, """
            const D = Range(u8, 0, 10)
            fn up(d: D) Range(u8, 0, 20) { d }
            fn down(w: Range(u8, 0, 20)) D { w }
            fn plain(d: D) u8 { d }
            fn tested(x: u8) D { if x < 10 { x } else { 9 } }
            fn untested(x: u8) D { x }
            """)
        self.assertEqual(codes(diags), [("P008", 4), ("P008", 7)], diags.render("short"))

    def test_for_counters_and_index_types(self):
        src = SourceFile("indexing.charmi", textwrap.dedent("""
            fn f(xs: [4]u8, i: xs.Index) u8 {
                var acc: u8 = 0
                for k in 0usize..4 { acc = acc ^ xs[k] }
                for k in 0usize..xs.len { acc = acc ^ xs[k] }
                acc ^ xs[i]
            }
            """))
        diags = Diagnostics()
        module = parser.parse(src, diags)
        scope = resolve.resolve(module, diags)
        prog = sema.check(module, scope, diags)
        self.assertFalse(diags.has_errors, diags.render("short"))
        f = prog.functions[0]
        self.assertEqual(f.params[1].ty, T.RangeType(T.USIZE, 0, 4))
        fors = []
        stack: list = [f.body]
        while stack:
            x = stack.pop()
            if isinstance(x, sema.hir.HFor):
                fors.append(x)
            for c in sema.hir.expr_children(x):
                stack.append(c)
        tys = sorted(str(h.var_ty) for h in fors)
        self.assertEqual(tys, ["Range(usize, 0, 4)", "Range(usize, 0, 4)"])

    def test_arity_messages(self):
        msgs = [d.message for d in sema_diags("""
            const G = Range(u8)
            const H = Range(u8, 0)
            fn f(x: u8) u8 { x.min() }
            fn g(s: []u8) bool { s.slice(1).is_some() }
            """).items]
        self.assertEqual(msgs, [
            "`Range` takes 3 arguments (a type and two bounds) but 1 was given",
            "`Range` takes 3 arguments (a type and two bounds) but 2 were given",
            "`min` takes 1 argument but 0 were given",
            "`slice` takes 2 arguments but 1 was given",
        ])

    def test_constant_oob_move_is_p005_only(self):
        # The element does not exist: no T015 "chosen at run time" next to
        # the P005, and the HIR is marked not lowerable (D-119).
        def check(text: str) -> tuple[sema.hir.HProgram, Diagnostics]:
            diags = Diagnostics()
            module = parser.parse(SourceFile("indexing.charmi", textwrap.dedent(text)), diags)
            scope = resolve.resolve(module, diags)
            return sema.check(module, scope, diags), diags

        prog, diags = check("""
            const Fd = linear struct { n: i32 }
            fn a(xs: [3]Fd) Fd { xs[5] }
            fn b(xs: [3]Fd, i: usize) Fd { xs[i] }
            """)
        self.assertEqual(codes(diags), [("P005", 3), ("T015", 4)], diags.render("short"))
        self.assertFalse(prog.lowerable)
        prog, diags = check("fn c(xs: [3]u8) u8 { xs[5] }\n")
        self.assertEqual(codes(diags), [("P005", 1)])
        self.assertTrue(prog.lowerable)  # a copy out of it is lowered: the CIR checkers still run

    def test_decay(self):
        # Operators, methods and casts see the integer; a `var` holds it.
        self.assertEqual(sema_errors("""
            fn f(d: Range(u8, 0, 10)) u8 {
                var v = d
                v = 200
                let w = d.min(3) + d.saturating_add(1) + (d as u8)
                if d == 3 { w } else { v ^ d }
            }
            """), [])


def ir_of(tc: unittest.TestCase, text: str) -> str:
    cprog, diags = analyze(tc, text)
    tc.assertFalse(diags.has_errors, diags.render("short"))
    return codegen.generate(cprog, codegen.Options())


class CodegenTests(unittest.TestCase):
    def test_inbounds_only_for_proven_indexes(self):
        ir = ir_of(self, """
            fn a(s: []u8, i: usize) u8 { if i < s.len { s[i] } else { 0 } }
            fn b(p: *u8) *u8 { unsafe { p.add(1) } }
            """)
        geps = [l for l in ir.splitlines() if "getelementptr" in l]
        self.assertTrue(any("getelementptr inbounds i8" in l for l in geps), ir)
        self.assertTrue(any("getelementptr i8" in l for l in geps), ir)  # the raw `add`

    def test_range_metadata_on_loads(self):
        ir = ir_of(self, """
            fn f(d: Range(u8, 0, 10), e: Range(u8, 0, 256)) u8 { d +% e }
            """)
        self.assertIn("!range", ir)
        self.assertIn("!{ i8 0, i8 10 }", ir)
        loads = [l for l in ir.splitlines() if "load i8" in l]
        self.assertEqual(len([l for l in loads if "!range" in l]), 1, ir)  # the full range has none

    def test_no_bounds_trap(self):
        ir = ir_of(self, """
            fn f(s: []u8, xs: [4]u8, i: usize, j: usize) u8 {
                var acc: u8 = 0
                for k in 0..s.len { acc = acc ^ s[k] }
                if i < 4 and j <= s.len { acc = acc ^ xs[i] ^ s[..j].len.truncate(u8) }
                acc
            }
            """)
        self.assertNotIn("llvm.trap", ir)
        self.assertNotIn("unreachable", ir)


def indexing_function(lines: int) -> str:
    out = ["fn big(s: []u32, t: []u32, xs: [16]u32, n: usize) u32 {", "    var acc: u32 = 0",
           "    var i: usize = 0"]
    k = 0
    while len(out) < lines:
        m = k % 4
        if m == 0:
            out.append(f"    if i < s.len and i < t.len {{ acc = acc ^ s[i] ^ t[i] }}")
        elif m == 1:
            out.append(f"    i = (i +% {k % 7}) % 64")
        elif m == 2:
            out.append(f"    if n < xs.len {{ acc = acc ^ xs[n] }}")
        else:
            out.append(f"    for j in 0..s.len {{ acc = acc ^ s[j] }}")
        k += 1
    out.append("    acc")
    out.append("}")
    return "\n".join(out) + "\n"


@performance
class PerformanceTests(unittest.TestCase):
    def test_a_5000_line_indexing_function(self):
        # CPU time of this process (robust against a loaded machine), per
        # checker.  Every array index borrows the array (D-119): the borrow
        # checker keeps only the live holders of loans in its block states,
        # so its cost no longer grows with every borrow the function made
        # (it took over 200 s before); the range analysis keeps its phase-3a
        # cost per block (D-118) with the relational facts added (D-121).
        # About 0.5 s and 2.3 s alone; 10 s, since CPU time too grows when
        # ./ci.sh's parallel stages share the cores (5.2 s measured).
        text = indexing_function(5000)
        cprog, diags = analyze(self, text)
        self.assertFalse(diags.has_errors, diags.render("short"))
        t0 = time.process_time()
        borrow.check_program(cprog, Diagnostics())
        t1 = time.process_time()
        ranges.check_program(cprog, Diagnostics())
        t2 = time.process_time()
        self.assertLess(t1 - t0, 10.0)
        self.assertLess(t2 - t1, 10.0)


if __name__ == "__main__":
    unittest.main()

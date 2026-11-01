"""Phase 4g: interfaces with static dispatch (spec 3.5, 6.2; decisions
D-191..D-199): the member table's flattening and order, the memoized
satisfaction check, `T.satisfies(I)` in the interpreter, deterministic
default-method instances, the definition check's member bindings and
opaque proofs, and the satisfaction cost bound."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest

from charmi0 import hir, parser, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile
from tests.procs import performance  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def front(text: str) -> tuple[sema.Checker, hir.HProgram, Diagnostics]:
    diags = Diagnostics()
    module = parser.parse(SourceFile("test.charmi", text), diags)
    scope = resolve.resolve(module, diags)
    c = sema.Checker(module, scope, diags)
    prog = c.run()
    return c, prog, diags


def interface(c: sema.Checker, name: str) -> T.InterfaceType:
    sym = c.entry.lookup(name)
    assert sym is not None and isinstance(sym, resolve.ConstSymbol) and sym.value is not None
    t = sym.value.type_value
    assert isinstance(t, T.InterfaceType)
    return t


def named_type(c: sema.Checker, name: str) -> T.Type:
    sym = c.entry.lookup(name)
    assert sym is not None and isinstance(sym, resolve.ConstSymbol) and sym.value is not None
    t = sym.value.type_value
    assert t is not None
    return t


class MemberTableTests(unittest.TestCase):
    """Embedded tables first, in listing order and depth-first; a diamond
    member once, at its first position; then the own members (D-192)."""

    def test_flattening_order_and_diamonds(self):
        c, _, diags = front("""
            const Base = interface { fn id(self: &Self) u32, const K: u8 }
            const Left = interface { Base, fn left(self: &Self) u32 }
            const Right = interface { Base, fn right(self: &Self) u32 }
            const Extra = interface { fn extra(self: &Self) void }
            const Both = interface { Left, Extra, Right, fn own(self: &Self) void }
            pub fn main() i32 { 0 }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        both = interface(c, "Both")
        self.assertEqual([m.name for m in both.members], ["id", "K", "left", "extra", "right", "own"])
        base = interface(c, "Base")
        # The diamond member is the one object of `Base`'s table.
        self.assertIs(both.member("id"), base.member("id"))
        self.assertEqual([e.name for e in both.embeds], ["Left", "Extra", "Right"])
        self.assertEqual(both.member("left").iface.name, "Left")

    def test_own_default_completes_an_embedded_member(self):
        c, _, diags = front("""
            const A = interface { fn f(self: &Self) u32, fn g(self: &Self) u32 }
            const B = interface { A, fn f(self: &Self) u32 { 1 } }
            pub fn main() i32 { 0 }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        b = interface(c, "B")
        self.assertEqual([m.name for m in b.members], ["f", "g"])  # `f` keeps its first position
        f = b.member("f")
        assert f is not None
        self.assertTrue(f.has_default())
        self.assertEqual(f.default_iface.name, "B")
        self.assertFalse(interface(c, "A").member("f").has_default())

    def test_member_texts_and_kinds(self):
        c, _, diags = front("""
            const W = interface {
                const MAX: usize
                const ON: bool = true
                fn write(self: &mut Self,
                         buf: []u8) usize
            }
            pub fn main() i32 { 0 }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        w = interface(c, "W")
        self.assertEqual([(m.kind, m.text) for m in w.members],
                         [("const", "const MAX: usize"), ("const", "const ON: bool"),
                          ("fn", "fn write(self: &mut Self, buf: []u8) usize")])
        on = w.member("ON")
        assert on is not None and on.default_value is not None
        self.assertTrue(on.default_value.bool_value)


class SatisfiesTests(unittest.TestCase):
    TEXT = """
        const W = interface {
            fn write(self: &mut Self, b: u8) u32
            fn twice(self: &mut Self, b: u8) u32 { self.write(b) +% self.write(b) }
        }
        const Empty = interface {}
        const Shown = interface { fn show(self: &Self) u8 { 1 } }
        const File = struct { pub fn write(self: &mut File, b: u8) u32 { 1 } }
        const Other = struct { pub fn write(self: Other, b: u8) u32 { 1 } }
        // A `&Self` method satisfies a `&mut Self` member (D-257).
        const Shared = struct { pub fn write(self: &Shared, b: u8) u32 { 1 } }
        pub fn main() i32 { 0 }
        """

    def test_answers_and_memo_hits(self):
        c, _, diags = front(self.TEXT)
        self.assertFalse(diags.has_errors, diags.render("short"))
        w = interface(c, "W")
        f = named_type(c, "File")
        o = named_type(c, "Other")
        hits = c.satisfy_hits
        self.assertEqual(c.satisfies(f, w), [])
        self.assertEqual(c.satisfy_hits, hits)
        self.assertEqual(c.satisfies(f, w), [])
        self.assertEqual(c.satisfy_hits, hits + 1)  # the second question is a memo hit
        mism = c.satisfies(o, w)
        self.assertEqual([m.member.name for m in mism], ["write"])
        self.assertEqual(c.satisfies(o, w), mism)
        self.assertEqual(c.satisfy_hits, hits + 2)
        self.assertEqual(c.satisfies(named_type(c, "Shared"), w), [])

    def test_non_nominal_types(self):
        c, _, diags = front(self.TEXT)
        self.assertFalse(diags.has_errors, diags.render("short"))
        # Primitives and structural types declare no members: only an
        # interface whose members all have defaults is satisfied.
        for t in (T.I32, T.SliceType(T.U8), T.TupleType((T.U8, T.BOOL)), T.RefType(T.U8, False)):
            self.assertEqual(c.satisfies(t, interface(c, "Empty")), [])
            self.assertEqual(c.satisfies(t, interface(c, "Shown")), [])
            self.assertEqual(len(c.satisfies(t, interface(c, "W"))), 1)

    def test_reflection_in_the_interpreter(self):
        c, prog, diags = front(self.TEXT + """
        const A = File.satisfies(W)
        const B = Other.satisfies(W)
        fn has(comptime T: type) bool { T.satisfies(W) }
        const C = has(File)
        const D = comptime {
            var t: type = Other
            t = File
            t.satisfies(W)
        }
        const E = i32.satisfies(Shown)
        const K = W.kind_of
        """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        want = {"A": True, "B": False, "C": True, "D": True, "E": True}
        for name, value in want.items():
            sym = c.entry.lookup(name)
            assert isinstance(sym, resolve.ConstSymbol) and sym.value is not None
            self.assertEqual(sym.value.bool_value or sym.value.value is True, value, name)
        k = c.entry.lookup("K")
        assert isinstance(k, resolve.ConstSymbol) and k.value is not None


class InstanceTests(unittest.TestCase):
    TEXT = """
        const Writer = interface {
            fn write(self: &mut Self, b: u8) u32
            fn twice(self: &mut Self, b: u8) u32 { self.write(b) +% self.write(b) }
        }
        const File = struct { pub fn write(self: &mut File, b: u8) u32 { 1 } }
        const Pipe = struct { pub fn write(self: &mut Pipe, b: u8) u32 { 2 } }
        fn go(comptime W: Writer, w: &mut W) u32 { w.twice(1) +% W.twice(w, 2) +% Writer.twice(w, 3) }
        pub fn main() i32 {
            var f = File {}
            var p = Pipe {}
            let a = go(File, &mut f) +% go(Pipe, &mut p) +% Writer.twice(&mut f, 4)
            0
        }
        """

    def test_one_default_instance_per_type_with_a_deterministic_name(self):
        c, prog, diags = front(self.TEXT)
        self.assertFalse(diags.has_errors, diags.render("short"))
        names = [f.symbol for f in prog.functions]
        self.assertEqual(names.count("charmi.Writer.twice(File)"), 1)
        self.assertEqual(names.count("charmi.Writer.twice(Pipe)"), 1)
        self.assertLess(names.index("charmi.Writer.twice(File)"), names.index("charmi.Writer.twice(Pipe)"))
        f = [fn for fn in prog.functions if fn.symbol == "charmi.Writer.twice(File)"][0]
        self.assertEqual(f.instance_short, "Writer.twice(File)")  # the DWARF name
        # The definition checks are pre-check functions, never compiled.
        self.assertEqual(len([fn for fn in prog.functions if "(precheck)" in fn.symbol]), 0)
        _, prog2, _ = front(self.TEXT)
        self.assertEqual(names, [fn.symbol for fn in prog2.functions])

    def test_hash_seed_does_not_change_the_symbols(self):
        d = tempfile.mkdtemp(prefix="charmi0-4g-")
        path = os.path.join(d, "t.charmi")
        with open(path, "w") as fh:
            fh.write(self.TEXT)
        outs: list[str] = []
        for seed in ("0", "12345"):
            env = dict(os.environ)
            env["PYTHONHASHSEED"] = seed
            ll = os.path.join(d, "t" + seed + ".ll")
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-o", os.path.join(d, "t" + seed),
                                "--emit-llvm=" + ll], cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll) as fh:
                outs.append(fh.read())
        self.assertEqual(outs[0], outs[1])
        self.assertIn("Writer.twice(File)", outs[0])


def big_program(n_ifaces: int, n_types: int, depth: int) -> str:
    """``n_ifaces`` interfaces in chains ``depth`` deep (each embeds the
    previous one of its chain and declares two methods), and ``n_types``
    structs that declare every method."""
    out: list[str] = []
    for k in range(n_ifaces):
        embed = ""
        if k % depth != 0:
            embed = f"I{k - 1}, "
        out.append(f"const I{k} = interface {{ {embed}fn a{k}(self: &Self, x: u32) u32, "
                   f"fn b{k}(self: &mut Self, y: []u8) ?u8 }}")
    for j in range(n_types):
        out.append(f"const S{j} = struct {{")
        for k in range(n_ifaces):
            out.append(f"    pub fn a{k}(self: &S{j}, x: u32) u32 {{ x }}")
            out.append(f"    pub fn b{k}(self: &mut S{j}, y: []u8) ?u8 {{ None }}")
        out.append("}")
    out.append("pub fn main() i32 { 0 }")
    return "\n".join(out) + "\n"


class DefinitionCheckTests(unittest.TestCase):
    """The definition check binds each constrained use to one member, and
    every instance uses that binding (decisions D-199)."""

    TEXT = """
        const I = interface { fn d(self: &Self) u32 { 1 } }
        const J = interface { fn d(self: &Self) u32 { 2 } }
        fn f(comptime A: I, comptime B: J, a: &A, b: &B) u32 { a.d() +% b.d() }
        const X = struct { pad: u8 }
        pub fn main() i32 {
            let x = X { pad: 0 }
            _ = f(X, X, &x, &x)
            0
        }
        """

    def test_one_binding_per_use_and_parameter(self):
        c, _, diags = front(self.TEXT)
        self.assertFalse(diags.has_errors, diags.render("short"))
        found = []
        for b in c.member_bindings.values():
            found.append((b.param, b.member.iface.name, b.member.name, b.derefs))
        self.assertEqual(sorted(found), [("A", "I", "d", 1), ("B", "J", "d", 1)])
        names = [inst.qual_name for inst in c.default_instances.values()]
        self.assertEqual(sorted(names), ["I.d(Self = X)", "J.d(Self = X)"])

    def test_opaque_proof_needs_required_members(self):
        # `T: Has` (a default `m`) does not prove `T.satisfies(Need)` (a
        # required `m`): a type relying on the default lacks it.
        c, _, diags = front("""
            const Has = interface { fn m(self: &Self) u32 { 5 } }
            const Need = interface { fn m(self: &Self) u32 }
            pub fn main() i32 { 0 }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        has = interface(c, "Has")
        need = interface(c, "Need")
        assert has.self_param is not None and need.self_param is not None
        self.assertFalse(c.opaque_proves(has.self_param, has, need))
        self.assertTrue(c.opaque_proves(need.self_param, need, has))


@performance
class PerformanceTests(unittest.TestCase):
    def test_50_interfaces_50_types_20_members(self):
        # 50 interfaces x 50 types, tables of up to 20 members through
        # embedding 10 deep: every pair checked in under 2 s of CPU time
        # (decisions D-193; the fastest of up to three runs).
        c, _, diags = front(big_program(50, 50, 10))
        self.assertFalse(diags.has_errors, diags.render("short"))
        ifaces = [interface(c, f"I{k}") for k in range(50)]
        self.assertEqual(max(len(it.members) for it in ifaces), 20)
        types = [named_type(c, f"S{j}") for j in range(50)]
        best = float("inf")
        for _ in range(3):
            c.satisfy_memo = {}
            c.sig_memo = {}
            t0 = time.process_time()
            for t in types:
                for it in ifaces:
                    self.assertEqual(c.satisfies(t, it), [])
            best = min(best, time.process_time() - t0)
            if best < 2.0:
                break
        self.assertLess(best, 2.0)


if __name__ == "__main__":
    unittest.main()

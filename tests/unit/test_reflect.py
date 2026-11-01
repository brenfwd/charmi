"""Phase 4c: reflection, `comptime if`, `comptime for`, `@compile_error`
and `@This` (spec 3.2, 6.1-6.3, 9.4; decisions D-154..D-160): the
`TypeKind` mapping of every `types.Type` class, reflected layouts against
LLVM's ABI, memoized reflection lists, the HIR and CIR shape of the comptime
constructs, determinism and the performance bounds."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import llvmlite.binding as llvm

from charmi0 import cir, codegen, hir, lower, parser, reflect, resolve, sema
from charmi0 import comptime as CT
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


def all_subclasses(cls: type) -> list[type]:
    out: list[type] = []
    stack = [cls]
    while len(stack) > 0:
        cur = stack.pop()
        for sub in cur.__subclasses__():
            out.append(sub)
            stack.append(sub)
    return out


def fn_named(prog: hir.HProgram, name: str) -> hir.HFunction:
    for f in prog.functions:
        if f.name == name:
            return f
    raise AssertionError(f"no function {name}")


def walk(h: hir.HExpr) -> list[hir.HExpr]:
    out: list[hir.HExpr] = []
    stack: list[hir.HExpr] = [h]
    while len(stack) > 0:
        cur = stack.pop()
        out.append(cur)
        for c in hir.expr_children(cur):
            stack.append(c)
    return out


# One example value of every `types.Type` class and its `TypeKind`.
def sample_types() -> dict[type, tuple[T.Type, str]]:
    st = T.StructType(name="S")
    st.fields = [T.StructField("a", T.U8)]
    closure = T.StructType(name="{closure@x}")
    closure.closure = T.ClosureInfo((), T.VOID, "none")
    et = T.EnumType(name="E")
    et.variants = [T.EnumVariant("A", None)]
    return {
        T.IntType: (T.I32, "Int"),
        T.RangeType: (T.RangeType(T.U8, 0, 10), "Range"),
        T.FloatType: (T.F64, "Float"),
        T.BoolType: (T.BOOL, "Bool"),
        T.VoidType: (T.VOID, "Void"),
        T.NeverType: (T.NEVER, "Never"),
        T.ComptimeIntType: (T.COMPTIME_INT, "ComptimeInt"),
        T.ComptimeFloatType: (T.COMPTIME_FLOAT, "ComptimeFloat"),
        T.TypeType: (T.TYPE, "Type"),
        T.AnyFreeType: (T.ANY_FREE, ""),
        T.AnyValueType: (T.ANY_VALUE, ""),
        T.RefType: (T.RefType(T.U8, False), "Ref"),
        T.RawPtrType: (T.RawPtrType(T.U8, True, True), "Pointer"),
        T.TupleType: (T.TupleType((T.U8, T.U16)), "Tuple"),
        T.ArrayType: (T.ArrayType(T.U8, 3), "Array"),
        T.SliceType: (T.SliceType(T.U8), "Slice"),
        T.FnType: (T.FnType((T.I32,), T.I32), "Fn"),
        T.ParamType: (T.ParamType("T"), ""),
        T.StructType: (st, "Struct"),
        T.EnumType: (et, "Enum"),
        T.MetaType: (T.TOKENS, "Code"),
        T.AstType: (T.ast_type("Expr"), "Code"),
        T.InterfaceType: (T.InterfaceType(name="Writer"), "Interface"),
        T.DynType: (T.DynType(T.InterfaceType(name="Writer"), True), "Dyn"),
        T.LinearDynType: (T.LinearDynType(T.InterfaceType(name="Task")), "LinearDyn"),
        T.VectorType: (T.VectorType(4, T.F32), "Vector"),
        T.ErasedType: (T.ErasedType(T.InterfaceType(name="Writer")), ""),
    }


class TypeKindTests(unittest.TestCase):
    """`TypeKind` has one variant per `types.py` class (decisions D-154)."""

    def test_every_type_class_has_a_kind(self):
        samples = sample_types()
        for cls in all_subclasses(T.Type):
            if cls.__module__ != T.__name__ or cls.__name__.startswith("_"):
                continue  # sema's error / null placeholders, the singleton base
            self.assertIn(cls, samples, f"no TypeKind test for types.{cls.__name__}")
        for cls, (ty, want) in samples.items():
            self.assertEqual(reflect.kind_name(ty), want, cls.__name__)
            if want != "":
                self.assertGreaterEqual(reflect.kind_index(want), 0)

    def test_special_cases(self):
        # `?*T` is a raw pointer, `?T` / `E!T` are enums, a closure is a struct.
        self.assertEqual(reflect.kind_name(T.make_option(T.U32)), "Enum")
        self.assertEqual(reflect.kind_name(T.make_result(T.U32, T.EnumType(name="E"))), "Enum")
        closure = T.StructType(name="{closure@x}")
        closure.closure = T.ClosureInfo((), T.VOID, "none")
        self.assertEqual(reflect.kind_name(closure), "Struct")
        self.assertEqual(list(reflect.TYPE_KIND_NAMES),
                         ["Bool", "Int", "Float", "Void", "Never", "Type", "ComptimeInt", "ComptimeFloat", "Range",
                          "Pointer", "Ref", "Slice", "Array", "Tuple", "Struct", "Enum", "Union", "Fn", "Code",
                          "Interface", "Dyn", "LinearDyn", "Vector"])

    def test_is_numeric(self):
        numeric = []
        for k in range(len(reflect.TYPE_KIND_NAMES)):
            if reflect.is_numeric_kind(k):
                numeric.append(reflect.TYPE_KIND_NAMES[k])
        self.assertEqual(numeric, ["Int", "Float", "ComptimeInt", "ComptimeFloat", "Range"])


class LayoutTests(unittest.TestCase):
    """`T.size` / `T.align` / `Field.offset` equal the LLVM ABI layout
    codegen emits (decisions D-154)."""

    SRC = """
        const Point = struct { x: i32, tag: u8, id: u64 }
        const Shape = enum { Circle(u32), Rect(u32, u32), Empty }
        fn Wrap(comptime T: type) type { return struct { inner: T, n: u16 } }
        const W = Wrap(i128)
        fn f(p: Point, s: Shape, w: W, q: ?&u64, o: ?u32, t: (u8, u64, u16)) void {}
        pub fn main() i32 {
            let n: u8 = 1
            let c = fn |n| () u8 { n }
            0
        }
    """

    def test_sizes_match_llvm(self):
        c, prog, diags = front(self.SRC)
        self.assertEqual(diags.items, [], diags.render("short"))
        cprog = lower.lower_program(prog, diags)
        tm = codegen.create_target_machine(codegen.Options())
        td = tm.target_data
        gen = codegen.ModuleGen(cprog, codegen.Options(), tm.triple, str(td))
        fty = fn_named(prog, "f")
        closure = None
        for st in prog.structs:
            if st.closure is not None:
                closure = st
        self.assertIsNotNone(closure)
        cases: list[T.Type] = [p.ty for p in fty.params]
        cases.extend([T.I128, T.U8, T.USIZE, T.F32, T.BOOL, T.SliceType(T.U8), T.ArrayType(T.U16, 3),
                      T.RawPtrType(T.I32, True), T.FnType((T.I32,), T.I32), T.RangeType(T.U8, 0, 10), closure])
        from llvmlite import ir
        i = 0
        for ty in cases:
            gv = ir.GlobalVariable(gen.module, gen.mem_type(ty), name=f"g{i}")
            gv.initializer = ir.Constant(gen.mem_type(ty), None)
            i += 1
        parsed = llvm.parse_assembly(str(gen.module))
        span = fty.span
        i = 0
        for ty in cases:
            gty = parsed.get_global_variable(f"g{i}").global_value_type
            size = c.reflect("size", ty, None, span, span, True, False)
            align = c.reflect("align", ty, None, span, span, True, False)
            self.assertEqual(size.value, td.get_abi_size(gty), str(ty))
            self.assertEqual(align.value, td.get_abi_alignment(gty), str(ty))
            self.assertEqual(reflect.kind_name(ty), reflect.kind_name(ty))
            if isinstance(ty, T.StructType) and ty.closure is None:
                # Field offsets: declaration order mapped through the memory order.
                out = c.reflect("fields", ty, None, span, span, True, False)
                assert isinstance(out.value, CT.VSlice)
                rows = CT.peek_quiet(out.value.obj, ()).elems
                order = T.struct_field_order(ty)
                k = 0
                while k < len(rows):
                    pos = order.index(k)
                    self.assertEqual(rows[k].elems[2], td.get_element_offset(gty, pos), f"{ty}.{k}")
                    k += 1
            i += 1
        self.assertEqual(c.reflect("size", T.I128, None, span, span, True, False).value, 16)
        self.assertEqual(c.reflect("align", T.I128, None, span, span, True, False).value, 16)
        self.assertEqual(c.reflect("size", T.make_option(T.RefType(T.U64, False)), None, span, span, True,
                                   False).value, 8)

    def test_closure_kind_and_layout(self):
        c, prog, diags = front(self.SRC)
        self.assertEqual(diags.items, [])
        closure = None
        for st in prog.structs:
            if st.closure is not None:
                closure = st
        assert closure is not None
        span = fn_named(prog, "f").span
        self.assertEqual(reflect.kind_name(closure), "Struct")
        self.assertEqual(c.reflect("size", closure, None, span, span, True, False).value, 1)
        # Its captures are private to its body: no fields are listed.
        out = c.reflect("fields", closure, None, span, span, True, False)
        assert isinstance(out.value, CT.VSlice)
        self.assertEqual(out.value.length, 0)


class MemoTests(unittest.TestCase):
    def test_fields_built_once_for_fifty_instances(self):
        lines = ["const P = struct { a: u8, b: u32 }",
                 "fn count(comptime n: u32) usize {", "    var k: usize = 0",
                 "    comptime for f in P.fields { k = k +% f.offset }", "    k", "}",
                 "pub fn main() i32 {", "    var s: usize = 0"]
        for i in range(50):
            lines.append(f"    s = s +% count({i})")
        lines.extend(["    0", "}"])
        calls = [0]
        real = reflect.field_rows

        def counting(b, t, view):
            calls[0] += 1
            return real(b, t, view)

        reflect.field_rows = counting
        try:
            c, prog, diags = front("\n".join(lines) + "\n")
        finally:
            reflect.field_rows = real
        self.assertEqual(diags.items, [], diags.render("short"))
        self.assertEqual(calls[0], 1)
        p = c.entry.lookup("P")
        assert isinstance(p, resolve.ConstSymbol) and p.struct is not None
        self.assertEqual(list(p.struct.reflect_cache.keys()), ["fields:all"])

    def test_one_list_per_visibility_class(self):
        b = reflect.Builtins()
        st = T.StructType(name="S")
        st.fields = [T.StructField("a", T.U8, None, True), T.StructField("b", T.U8, None, False, True),
                     T.StructField("c", T.U8)]
        all_v = reflect.cached_list(b, "fields", st, "all")
        pkg = reflect.cached_list(b, "fields", st, "package")
        pub = reflect.cached_list(b, "fields", st, "public")
        self.assertEqual((all_v.length, pkg.length, pub.length), (3, 2, 1))
        self.assertIs(reflect.cached_list(b, "fields", st, "all"), all_v)
        tt = T.TupleType((T.U8, T.U32))
        self.assertIs(reflect.cached_list(b, "fields", tt, "all"), reflect.cached_list(b, "fields", tt, "all"))


class ShapeTests(unittest.TestCase):
    """The HIR and CIR the comptime constructs produce (D-155, D-156)."""

    def test_comptime_if_has_no_branch(self):
        path = os.path.join(ROOT, "tests", "run", "comptime_if.charmi")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        c, prog, diags = front(text)
        self.assertEqual(diags.items, [], diags.render("short"))
        main = fn_named(prog, "main")
        assert main.body is not None
        self.assertEqual([e for e in walk(main.body) if isinstance(e, hir.HIf)], [])
        cprog = lower.lower_program(prog, diags)
        for f in cprog.functions:
            if f.name != "main" and f.name != "pick(n = 0)":
                continue
            for blk in f.reachable_blocks:
                self.assertNotIsInstance(blk.term, cir.Branch, f.name)
        dump = cir.format_program(cprog)
        main_text = dump[dump.index("fn @main()"):]
        self.assertNotIn(" br ", main_text)

    def test_comptime_for_unrolls(self):
        c, prog, diags = front("""
            fn f() u32 {
                var n: u32 = 0
                comptime for i in 0u32..3 { n = n +% i }
                n
            }
            """)
        self.assertEqual(diags.items, [], diags.render("short"))
        f = fn_named(prog, "f")
        assert f.body is not None
        unrolled = [e for e in walk(f.body) if isinstance(e, hir.HUnrolled)]
        self.assertEqual(len(unrolled), 1)
        self.assertEqual(len(unrolled[0].blocks), 3)
        self.assertEqual(unrolled[0].labels, ["i = 0", "i = 1", "i = 2"])
        cprog = lower.lower_program(prog, diags)
        cf = [g for g in cprog.functions if g.name == "f"][0]
        for blk in cf.reachable_blocks:
            self.assertIsNone(blk.loop_span)  # no loop header: no back edge

    def test_error_reported_once_with_the_first_iteration(self):
        c, prog, diags = front("""
            const P = struct { a: u8, b: u16, c: u32 }
            fn f() void {
                comptime for f in P.fields {
                    let x: bool = f.offset
                }
            }
            """)
        self.assertEqual([d.code for d in diags.items], ["T001"])
        self.assertIn("in the `comptime for` iteration `f = a`", diags.items[0].notes)

    def test_validator_on_phase4c_corpus(self):
        """Every phase-4c run test passes sema with valid run-time HIR (no
        comptime-only type, ``HUnrolled`` well formed)."""
        from tests.unit.test_sema import HirValidator
        for name in ("reflect_types", "reflect_members", "comptime_if", "comptime_for", "this_type", "spec_9_4",
                     "spec_6_3_list"):
            with open(os.path.join(ROOT, "tests", "run", name + ".charmi"), encoding="utf-8") as fh:
                text = fh.read()
            c, prog, diags = front(text)
            self.assertFalse(diags.has_errors, name + ": " + diags.render("short"))
            self.assertEqual(HirValidator().program(prog), [], name)

    def test_untaken_branch_is_resolved(self):
        # Phase 4i (decisions D-208): an untaken branch is name-resolved but
        # not type-checked: N001 at `nope` and at `also_nope`, nothing for
        # the member `.x` (it depends on a type) or for the type error.
        c, prog, diags = front("""
            fn f() u32 {
                comptime if false { nope + also_nope.x + "a" } else { 3 }
            }
            """)
        got = [(d.code, d.span.line, d.span.col) for d in diags.items]
        self.assertEqual(got, [("N001", 3, 37), ("N001", 3, 44)], diags.render("short"))


def check_short(test: unittest.TestCase, text: str) -> tuple[int, str]:
    """``charmi0 check`` of ``text`` (the whole pipeline up to the CIR
    checkers): its exit status and human-format diagnostics."""
    tmp = tempfile.mkdtemp(prefix="charmi0-rf-")
    test.addCleanup(shutil.rmtree, tmp, True)
    src = os.path.join(tmp, "t.charmi")
    with open(src, "w", encoding="utf-8") as f:
        f.write(text)
    r = subprocess.run([sys.executable, "-m", "charmi0", "check", src], cwd=ROOT, capture_output=True, text=True)
    return r.returncode, r.stderr


class ReviewFixTests(unittest.TestCase):
    """Phase 4c review fixes (decisions D-161): the type T018 names, the
    built-in member table of ``has``, CIR errors of unrolled iterations
    reported once with their iteration, and the notes of a lazily checked
    member used from another instance."""

    def test_t018_names_the_type_being_defined(self):
        c, prog, diags = front("""
            fn Wrap(comptime T: type) type { return struct { t: T } }
            const S = struct {
                a: [(?S).size]u8,
                b: [(u8, S).align]u8,
                c: [Wrap(S).size]u8,
                d: [if S.linear { 1 } else { 2 }]u8,
            }
            """)
        msgs = [d.message for d in diags.items if d.code == "T018"]
        self.assertEqual(len(msgs), 4, diags.render("short"))
        for m in msgs:
            self.assertIn("`S` is still being defined", m)

    def test_has_builtin_members_match_sema(self):
        self.assertEqual(set(reflect.INT_VALUE_MEMBERS),
                         set(sema.CHECKED_METHODS) | set(sema.INT_OP_METHODS) | {"truncate"})
        b = reflect.Builtins()
        u8_names = reflect.member_names(b, T.U8, "all")
        for name in ("try_from", "truncate", "checked_add", "clamp"):
            self.assertIn(name, u8_names)
        ptr_names = reflect.member_names(b, T.RawPtrType(T.U8, False, True), "all")
        for name in ("add", "read", "write", "is_some", "is_none"):
            self.assertIn(name, ptr_names)
        arr_names = reflect.member_names(b, T.ArrayType(T.U8, 4), "all")
        for name in ("len", "ptr", "get", "slice", "Index"):
            self.assertIn(name, arr_names)
        self.assertIn("is_numeric", reflect.member_names(b, b.type_kind, "all"))
        self.assertNotIn("size", u8_names)  # never a reflection member (D-154)

    def test_cir_errors_of_unrolled_iterations_once_with_notes(self):
        code, err = check_short(self, """
const Ticket = linear struct { id: u32, pub fn redeem(self: Ticket) u32 { let Ticket { id } = self  id } }
const P = struct { a: u8, b: u8, c: u8 }
pub fn main() i32 {
    let t = Ticket { id: 1 }
    var n: u32 = 0
    comptime for a in 0..2 {
        comptime for b in 0..2 {
            comptime if a == 1 and b == 1 { n = t.redeem() }
            comptime if a == 0 and b == 1 { n = t.redeem() }
        }
    }
    comptime for f in P.fields {
        let u = Ticket { id: 2 }
    }
    var x: u8 = 250
    comptime for i in 0..10 {
        x = x + 1
    }
    0
}
""")
        self.assertEqual(code, 1, err)
        self.assertEqual(err.count("error[L002]"), 1, err)
        self.assertIn("note: in the `comptime for` iteration `b = 1`\n"
                      "  = note: in the `comptime for` iteration `a = 1`", err.replace("   =", "  ="))
        self.assertEqual(err.count("error[L001]: linear value `u`"), 1, err)
        self.assertIn("in the `comptime for` iteration `f = a`", err)
        self.assertEqual(err.count("error[P001]"), 1, err)
        self.assertIn("in the `comptime for` iteration `i = 5`", err)

    def test_member_note_names_the_instance_that_used_it(self):
        code, err = check_short(self, """
const Ticket = linear struct { id: u32 }
pub fn Cell(comptime T: type) type {
    return struct {
        v: ?T,
        pub fn reset(self: &mut Self) void {
            comptime if T.linear { @compile_error("reset() would drop a linear value") }
            self.v = .None
        }
    }
}
fn wipe(comptime T: type, c: &mut Cell(T)) void {
    c.reset()
}
pub fn main() i32 {
    var d = Cell(Ticket) { v: .None }
    wipe(Ticket, &mut d)
    0
}
""")
        self.assertEqual(code, 1, err)
        self.assertEqual(err.count("error[C011]"), 1, err)
        self.assertIn("in `Cell(Ticket).reset`, a member of `Cell(Ticket)`", err)
        self.assertIn("in the instance `wipe(T = Ticket)`, first instantiated at", err)


def build(test: unittest.TestCase, text: str, extra_env: dict | None = None) -> str:
    tmp = tempfile.mkdtemp(prefix="charmi0-rf-")
    test.addCleanup(shutil.rmtree, tmp, True)
    src = os.path.join(tmp, "t.charmi")
    with open(src, "w", encoding="utf-8") as f:
        f.write(text)
    ll = os.path.join(tmp, "t.ll")
    exe = os.path.join(tmp, "t.out")
    env = dict(os.environ)
    if extra_env is not None:
        env.update(extra_env)
    cmd = [sys.executable, "-m", "charmi0", "build", src, "-o", exe, "--emit-llvm=" + ll]
    r = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    test.assertEqual(r.returncode, 0, r.stderr)
    with open(ll, encoding="utf-8") as f:
        return f.read()


class DeterminismTests(unittest.TestCase):
    def test_hash_seed_does_not_change_the_ir(self):
        for name in ("reflect_types.charmi", "reflect_members.charmi", "comptime_for.charmi"):
            with open(os.path.join(ROOT, "tests", "run", name), encoding="utf-8") as fh:
                text = fh.read()
            ir0 = build(self, text, {"PYTHONHASHSEED": "0"})
            ir1 = build(self, text, {"PYTHONHASHSEED": "1"})
            self.assertEqual(ir0, ir1, name)
            self.assertNotIn("#", "".join(line for line in ir0.splitlines() if "Field" in line))


@performance
class PerformanceTests(unittest.TestCase):
    """A `comptime for` over a 1,000-field struct with a 3-statement body,
    instantiated 10 times, checks in under 5 s (decisions D-156; CPU time
    of sema, the fastest of up to three runs)."""

    def test_thousand_fields_ten_instances(self):
        fields = ",\n".join(f"    f{i}: u32" for i in range(1000))
        text = "const Big = struct {\n" + fields + ",\n}\n"
        text += """
fn total(comptime T: type, comptime k: u32) usize {
    var n: usize = 0
    comptime for f in T.fields {
        n = n +% f.offset
        n = n +% f.name.len
        n = n +% f.ty.size
    }
    n
}
pub fn main() i32 {
    var s: usize = 0
"""
        for k in range(10):
            text += f"    s = s +% total(Big, {k})\n"
        text += "    0\n}\n"
        best = float("inf")
        for _ in range(3):
            t0 = time.process_time()
            c, prog, diags = front(text)
            best = min(best, time.process_time() - t0)
            self.assertEqual(diags.items, [], diags.render("short"))
            if best < 5.0:
                break
        self.assertLess(best, 5.0)
        big = c.entry.lookup("Big")
        assert isinstance(big, resolve.ConstSymbol) and big.struct is not None
        self.assertEqual(len(big.struct.reflect_cache), 1)  # one list for 10 instances


if __name__ == "__main__":
    unittest.main()

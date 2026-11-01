"""Phase 4h: `dyn I` view types (spec 3.5 "`dyn I`", 4.4; decisions
D-200..D-204): the `dyn` syntax, `types.DynType` (kinds, view-ness, layout,
display), sema's conversions, calls, constants, upcasts and table layout, the
CIR dump, codegen (one table per (type, interface), no allocation,
deterministic IR, DWARF, devirtualization at -O2), the borrow rules of views
and the cost of many conversions."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from charmi0 import ast, borrow, callgraph, cir, codegen, driver, hir, lower, parser, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile
from charmi0.lexer import KEYWORDS, lex
from tests.procs import performance  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SPEC = os.path.join(ROOT, "docs", "spec.md")
RUN_TESTS = ["dyn_views.charmi", "dyn_upcasts.charmi", "dyn_tables.charmi", "dyn_constants.charmi"]


def parse_text(text: str) -> tuple[ast.Module, Diagnostics]:
    diags = Diagnostics()
    mod = parser.parse(SourceFile("t.charmi", text), diags)
    return mod, diags


def first_value(tc: unittest.TestCase, text: str) -> ast.Expr:
    """The value of the first `let` in `fn f`."""
    mod, diags = parse_text("fn f() void {\n    let v = " + text + "\n}\n")
    tc.assertFalse(diags.has_errors, diags.render("short"))
    fn = mod.items[0]
    assert isinstance(fn, ast.FnDecl) and fn.body is not None
    s = fn.body.stmts[0]
    assert isinstance(s, ast.Let)
    return s.value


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


def codes_of(diags: Diagnostics) -> list[str]:
    out: list[str] = []
    for d in diags.items:
        if d.severity == "error":
            out.append(d.code)
    return out


def checked(text: str) -> tuple[cir.Program, Diagnostics]:
    """Sema, lowering and the borrow checker over ``text``."""
    _, prog, diags = front(text)
    assert not diags.has_errors, diags.render("short")
    cprog = lower.lower_program(prog, diags)
    borrow.check_program(cprog, diags)
    return cprog, diags


SHAPES = """
const Shape = interface {
    const SIDES: u8 = 0
    fn area(self: &Self) u32
    fn grow(self: &mut Self) void
    fn take(self: Self) u32
    fn same(self: &Self, o: &Self) bool
    fn twice(self: &Self) u32 { self.area() *% 2 }
}
const Sq = struct {
    side: u32,
    pub const SIDES: u8 = 4
    pub fn area(self: &Sq) u32 { self.side *% self.side }
    pub fn grow(self: &mut Sq) void { self.side = self.side +% 1 }
    pub fn take(self: Sq) u32 { self.side }
    pub fn same(self: &Sq, o: &Sq) bool { self.side == o.side }
}
const Ci = struct {
    r: u32,
    pub fn area(self: &Ci) u32 { self.r *% 3 }
    pub fn grow(self: &mut Ci) void {}
    pub fn take(self: Ci) u32 { self.r }
    pub fn same(self: &Ci, o: &Ci) bool { true }
    pub fn twice(self: &Ci) u32 { 99 }
}
"""


class ParserTests(unittest.TestCase):
    def test_every_form(self):
        e = first_value(self, "dyn Writer(&mut f)")
        assert isinstance(e, ast.DynConvert)
        self.assertIsInstance(e.iface, ast.Name)
        self.assertIsInstance(e.arg, ast.Unary)
        self.assertFalse(e.linear)
        e2 = first_value(self, "dyn io.Writer(&f)")
        assert isinstance(e2, ast.DynConvert) and isinstance(e2.iface, ast.Field)
        self.assertEqual(e2.iface.name, "Writer")
        e3 = first_value(self, "dyn (Iter(u8))(&it)")
        assert isinstance(e3, ast.DynConvert) and isinstance(e3.iface, ast.Paren)
        self.assertIsInstance(e3.iface.inner, ast.Call)
        e4 = first_value(self, "linear dyn I(b)")
        assert isinstance(e4, ast.DynConvert)
        self.assertTrue(e4.linear)
        mod, diags = parse_text("fn f(a: dyn Writer, b: dyn &Writer, c: ?dyn I, d: [3]dyn &I, e: []dyn &I, "
                                "g: &dyn I, h: dyn (Iter(u8)), k: linear dyn I) dyn &I { a }\n")
        self.assertFalse(diags.has_errors, diags.render("short"))
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl)
        tys = [p.ty for p in fn.params]
        assert isinstance(tys[0], ast.DynType) and isinstance(tys[1], ast.DynType)
        self.assertFalse(tys[0].shared)
        self.assertTrue(tys[1].shared)
        self.assertIsInstance(tys[2], ast.OptionalType)
        self.assertIsInstance(tys[3], ast.ArrayType)
        self.assertIsInstance(tys[4], ast.SliceType)
        self.assertIsInstance(tys[5], ast.Unary)
        assert isinstance(tys[6], ast.DynType)
        self.assertIsInstance(tys[6].iface, ast.Paren)
        assert isinstance(tys[7], ast.DynType)
        self.assertTrue(tys[7].linear)
        self.assertIsInstance(fn.ret, ast.DynType)

    def test_postfix_binds_to_the_view(self):
        e = first_value(self, "dyn Writer(&mut f).flush()")
        assert isinstance(e, ast.Call) and isinstance(e.callee, ast.Field)
        self.assertEqual(e.callee.name, "flush")
        self.assertIsInstance(e.callee.base, ast.DynConvert)
        e2 = first_value(self, "dyn W(&x).N")
        assert isinstance(e2, ast.Field)
        self.assertIsInstance(e2.base, ast.DynConvert)
        e3 = first_value(self, "log_all(dyn Writer(&mut f), &lines)?")
        assert isinstance(e3, ast.Try) and isinstance(e3.operand, ast.Call)
        self.assertIsInstance(e3.operand.args[0], ast.DynConvert)

    def test_argument_on_the_next_line_is_a_new_statement(self):
        mod, diags = parse_text("fn f() void {\n    let t = dyn W\n    (a)\n}\n")
        self.assertFalse(diags.has_errors, diags.render("short"))
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        s = fn.body.stmts[0]
        assert isinstance(s, ast.Let)
        self.assertIsInstance(s.value, ast.DynType)

    def test_the_spec_3_5_example_parses(self):
        with open(SPEC, "r", encoding="utf-8") as fh:
            text = fh.read()
        start = text.index("### 3.5 Interfaces")
        block = text[text.index("```", start) + 4:]
        block = block[:block.index("```")]
        lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("var f = ") or line.startswith("greet(File") or line.startswith("log_all("):
                line = "    " + line.replace("File.open(...)", "File.open(path)")
            lines.append(line)
        k = 0
        while not lines[k].startswith("    var f = "):
            k += 1
        lines.insert(k, "fn demo(path: []u8) IoError!void {")
        lines.append("    Ok({})\n}")
        mod, diags = parse_text("\n".join(lines))
        self.assertFalse(diags.has_errors, diags.render("short"))
        dump = parser.dump(mod)
        self.assertIn("(w (dyn Writer))", dump)
        self.assertIn("(dyn-convert Writer (&mut f))", dump)

    def test_dyn_is_a_keyword(self):
        self.assertIn("dyn", KEYWORDS)
        for text in ("fn dyn() void {}\n", "fn f() void { let dyn = 1 }\n", "fn f(dyn: u8) void {}\n"):
            _, diags = parse_text(text)
            self.assertEqual([d.code for d in diags.items], ["S001"], text)

    def test_malformed_forms(self):
        for text, what in (("dyn &I(x)", "not `dyn &I(x)`"), ("dyn I()", "found no argument"),
                           ("dyn I(a, b)", "found 2 arguments"), ("dyn &mut I", "keyword `mut`"),
                           ("dyn 3", "number")):
            _, diags = parse_text("fn f() void {\n    let v = " + text + "\n}\n")
            errs = [d for d in diags.items if d.code == "S001"]
            self.assertEqual(len(errs), 1, text + ": " + diags.render("short"))
            self.assertIn(what, errs[0].message + " ".join(n for n in errs[0].notes), text)
            self.assertIsNotNone(errs[0].help, text)
        _, diags = parse_text("fn f() void {\n    let v = dyn\n}\n")
        self.assertEqual([(d.code, d.span.line) for d in diags.items], [("S001", 2)])


class TypeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.w = T.InterfaceType(name="Writer")
        self.mut = T.DynType(self.w, True)
        self.shared = T.DynType(self.w, False)

    def test_kinds_and_copyability(self):
        self.assertFalse(T.is_linear(self.mut))
        self.assertFalse(T.is_copyable(self.mut))
        self.assertTrue(T.is_affine(self.mut))
        self.assertTrue(T.is_copyable(self.shared))
        self.assertFalse(T.is_affine(self.shared))
        st = T.StructType(name="H")
        st.fields = [T.StructField("w", self.mut)]
        self.assertTrue(T.is_affine(st))

    def test_views(self):
        for t in (self.mut, self.shared):
            self.assertTrue(T.contains_ref(t))
            self.assertTrue(T.is_view(t))
            self.assertTrue(T.contains_view(t))
            self.assertTrue(T.contains_dyn(t))
        st = T.StructType(name="Holder")
        st.fields = [T.StructField("s", self.shared)]
        self.assertTrue(T.is_view(st))
        self.assertTrue(T.contains_view(T.make_option(self.mut)))
        self.assertTrue(T.contains_view(T.ArrayType(self.shared, 3)))
        self.assertFalse(T.contains_mut_ref(self.shared))
        self.assertTrue(T.contains_mut_ref(self.mut))

    def test_display_equality_and_layout(self):
        self.assertEqual(str(self.mut), "dyn Writer")
        self.assertEqual(str(self.shared), "dyn &Writer")
        self.assertEqual(str(T.DynType(T.InterfaceType(name="Iter(u8)"), True)), "dyn (Iter(u8))")
        self.assertEqual(self.mut, T.DynType(self.w, True))
        self.assertNotEqual(self.mut, self.shared)
        self.assertNotEqual(self.mut, T.DynType(T.InterfaceType(name="Writer"), True))  # interface identity
        self.assertEqual(T.size_of(self.mut), 16)
        self.assertEqual(T.align_of(self.shared), 8)
        self.assertFalse(T.is_plain_data(self.mut))
        self.assertFalse(T.is_zero_sized(self.mut))
        self.assertEqual(cir.projected_type(self.mut, cir.ProjDeref()), T.ErasedType(self.w))


class SemaTests(unittest.TestCase):
    def test_layout_slots_and_reasons(self):
        c, _, diags = front(SHAPES + """
            pub fn main() i32 {
                let q = Sq { side: 2 }
                let v = dyn Shape(&q)
                _ = v.area()
                0
            }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        it = interface(c, "Shape")
        info = c.view_layout(it)
        self.assertEqual([vm.member.name for vm in info.methods], ["area", "grow", "twice"])
        self.assertEqual([vm.member.name for vm in info.consts], ["SIDES"])
        self.assertEqual(info.by_name["take"].reason, "consuming")
        self.assertEqual(info.by_name["same"].reason, "self")
        lay = it.view_layout
        assert lay is not None
        self.assertEqual(lay.methods, ["area", "grow", "twice"])
        self.assertEqual(lay.consts, [("SIDES", T.U8)])
        self.assertEqual(lay.const_field(0), 3)
        self.assertEqual(lay.embed_field(0), 4)

    def test_one_table_per_pair_and_slot_contents(self):
        c, prog, diags = front(SHAPES + """
            fn area(s: dyn &Shape) u32 { s.area() +% s.twice() }
            pub fn main() i32 {
                let q = Sq { side: 2 }
                let r = Ci { r: 1 }
                var n: u32 = 0
                for k in 0..10 { n = n +% area(dyn Shape(&q)) +% area(dyn Shape(&r)) }
                n = n +% area(dyn Shape(&q))
                0
            }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        self.assertEqual([t.name for t in prog.vtables], ["vtable.Sq.Shape", "vtable.Ci.Shape"])
        sq = prog.vtables[0]
        self.assertEqual(sq.method_names, ["area", "grow", "twice"])
        self.assertEqual([f.name for f in sq.methods], ["Sq.area", "Sq.grow", "Shape.twice(Self = Sq)"])
        self.assertEqual(sq.methods[2].instance_short, "Shape.twice(Sq)")  # the default's instance
        self.assertEqual([f.name for f in prog.vtables[1].methods], ["Ci.area", "Ci.grow", "Ci.twice"])
        c0 = sq.consts[0]
        assert isinstance(c0, hir.HIntLit)
        self.assertEqual((c0.value, c0.ty), (4, T.U8))
        c1 = prog.vtables[1].consts[0]
        assert isinstance(c1, hir.HIntLit)
        self.assertEqual(c1.value, 0)  # the default
        it = interface(c, "Shape")
        self.assertEqual([str(t) for t in it.view_types], ["Sq", "Ci"])

    def test_hir_nodes(self):
        _, prog, diags = front(SHAPES + """
            const Stack = interface { Shape }
            fn use_it(m: dyn Stack) u32 {
                let s: dyn &Shape = dyn Shape(m)
                m.grow()
                s.SIDES as u32
            }
            pub fn main() i32 {
                var q = Sq { side: 2 }
                _ = use_it(dyn Stack(&mut q))
                0
            }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        found: list[str] = []
        for f in prog.functions:
            if f.body is None:
                continue
            stack: list[hir.HExpr] = [f.body]
            while len(stack) > 0:
                e = stack.pop()
                if isinstance(e, (hir.HMakeView, hir.HCallView, hir.HViewConst, hir.HUpcast)):
                    found.append(type(e).__name__)
                if isinstance(e, hir.HCoerce) and e.kind == "view_shared":
                    found.append("view_shared")
                for ch in hir.expr_children(e):
                    stack.append(ch)
        for want in ("HMakeView", "HCallView", "HViewConst", "HUpcast", "view_shared"):
            self.assertIn(want, found)

    def test_dyn_does_not_satisfy_its_interface(self):
        _, _, diags = front(SHAPES + """
            fn g(comptime S: Shape, s: &S) u32 { s.area() }
            fn f(v: dyn &Shape) u32 { g(dyn &Shape, &v) }
            pub fn main() i32 { 0 }
            """)
        self.assertEqual(codes_of(diags), ["C005"])

    def test_constrained_body_converts_at_the_definition(self):
        _, prog, diags = front(SHAPES + """
            const Stack = interface { Shape, fn depth(self: &Self) u32 }
            const Other = interface { fn other(self: &Self) u32 }
            fn ok(comptime S: Stack, s: &S) u32 { dyn Shape(s).area() +% dyn Stack(s).depth() }
            fn bad(comptime S: Stack, s: &S) u32 { dyn Other(s).other() }
            pub fn main() i32 { 0 }
            """)
        errs = [(d.code, d.span.line) for d in diags.items if d.severity == "error"]
        self.assertEqual(len(errs), 1, diags.render("short"))
        self.assertEqual(errs[0][0], "C005")

    def test_generic_instances_make_their_own_tables(self):
        _, prog, diags = front(SHAPES + """
            fn area_of(comptime T: type, x: &T) u32 { dyn Shape(x).area() }
            pub fn main() i32 {
                _ = area_of(Sq, &Sq { side: 1 }) +% area_of(Ci, &Ci { r: 1 }) +% area_of(Sq, &Sq { side: 2 })
                0
            }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        self.assertEqual([t.name for t in prog.vtables], ["vtable.Sq.Shape", "vtable.Ci.Shape"])

    def test_c007_and_c008_messages(self):
        _, _, diags = front(SHAPES + """
            fn f(s: dyn &Shape, m: dyn Shape) void {
                s.grow()
                _ = m.take()
            }
            fn k(s: dyn &Shape) type {
                if s.area() > 0 { u8 } else { u16 }
            }
            pub fn main() i32 { 0 }
            """)
        errs = [d for d in diags.items if d.severity == "error"]
        self.assertEqual([d.code for d in errs], ["C007", "C007", "C008"], diags.render("short"))
        self.assertIn("cannot be called through `dyn &Shape`, a view made from `&x`", errs[0].message)
        self.assertEqual([lb.message for lb in errs[0].secondary], ["the receiver is declared here"])
        self.assertIn("dyn Shape(&mut x)", errs[0].help or "")
        self.assertIn("takes `self: Self`", errs[1].message)


class CirTests(unittest.TestCase):
    def test_dump(self):
        _, prog, diags = front(SHAPES + """
            const Stack = interface { Shape }
            fn use_it(m: dyn Stack) u32 {
                let s = dyn Shape(m)
                m.grow()
                s.SIDES as u32
            }
            pub fn main() i32 {
                var q = Sq { side: 2 }
                _ = use_it(dyn Stack(&mut q))
                0
            }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        cprog = lower.lower_program(prog, diags)
        text = cir.format_program(cprog)
        self.assertIn("vtable @vtable.Sq.Shape = Sq as Shape {\n    fn #0 area = @charmi.Sq.area\n", text)
        self.assertIn("    embed #0 Shape = @vtable.Sq.Shape\n", text)
        self.assertIn("    const #0 SIDES = const 4: u8\n", text)
        self.assertRegex(text, r"make_view move %_\d+, @vtable\.Sq\.Stack : dyn Stack")
        self.assertRegex(text, r"upcast move %_\d+ via \[0\] : dyn Shape")
        self.assertRegex(text, r"borrow_mut \(\*%m\.0\) \(two-phase\)    : dyn Stack")
        self.assertRegex(text, r"call view <Stack\.grow #1>\(move %_\d+\)")
        self.assertRegex(text, r"view_const %s\.\d+\.<SIDES #0> : u8")
        self.assertLess(text.index("vtable @vtable.Sq.Shape"), text.index("vtable @vtable.Sq.Stack"))


def compile_ir(path: str, opt_level: object = 0, debug: bool = False) -> driver.Result:
    diags = Diagnostics()
    res = driver.compile_file(path, driver.Options(opt_level=opt_level, debug=debug), diags)
    assert diags.items == [], diags.render("short")
    assert res.ir_text is not None
    return res


class CodegenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-4h-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, text: str) -> str:
        path = os.path.join(self.tmp, "t.charmi")
        with open(path, "w") as fh:
            fh.write(text)
        return path

    def test_one_table_per_pair(self):
        path = self.write(SHAPES + """
            fn area(s: dyn &Shape) u32 { s.area() }
            pub fn main() i32 {
                let q = Sq { side: 2 }
                let r = Ci { r: 1 }
                var n: u32 = 0
                n = n +% area(dyn Shape(&q)) +% area(dyn Shape(&q)) +% area(dyn Shape(&r))
                for k in 0..4 { n = n +% area(dyn Shape(&q)) }
                0
            }
            """)
        ir_text = compile_ir(path).ir_text
        assert ir_text is not None
        defs = re.findall(r'^@"(vtable\.[^"]*)" = private unnamed_addr constant', ir_text, re.M)
        self.assertEqual(defs, ["vtable.Sq.Shape", "vtable.Ci.Shape"])

    def test_dyn_run_tests_do_not_allocate(self):
        for name in RUN_TESTS:
            for level in (0, 2):
                ir_text = compile_ir(os.path.join(ROOT, "tests", "run", name), level).ir_text
                assert ir_text is not None
                for fn in ("malloc", "calloc", "realloc", "aligned_alloc", "posix_memalign"):
                    self.assertNotIn("@" + fn + "(", ir_text, f"{name} -O{level} calls {fn}")
                self.assertIn("vtable.", ir_text)

    def test_ir_is_the_same_across_compiles(self):
        path = os.path.join(ROOT, "tests", "run", "dyn_upcasts.charmi")
        outs: list[str] = []
        for seed in ("0", "4242"):
            env = dict(os.environ)
            env["PYTHONHASHSEED"] = seed
            ll = os.path.join(self.tmp, "t" + seed + ".ll")
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-o", os.path.join(self.tmp, "t" + seed),
                                "--emit-llvm=" + ll], cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll) as fh:
                outs.append(fh.read())
        self.assertEqual(outs[0], outs[1])

    @unittest.skipIf(shutil.which("llvm-dwarfdump") is None, "llvm-dwarfdump not installed")
    def test_dwarf_verifies(self):
        for name in RUN_TESTS:
            for level in (0, 2, "s"):
                res = compile_ir(os.path.join(ROOT, "tests", "run", name), level, True)
                obj = os.path.join(self.tmp, "o.o")
                assert res.object_code is not None
                with open(obj, "wb") as fh:
                    fh.write(res.object_code)
                ver = subprocess.run(["llvm-dwarfdump", "--verify", obj], capture_output=True, text=True)
                self.assertEqual(ver.returncode, 0, name + ": " + ver.stdout[-2000:] + ver.stderr)
                if level == 0:
                    # A view is a struct with `data` and `vtable` members.
                    info = subprocess.run(["llvm-dwarfdump", "--debug-info", obj], capture_output=True,
                                          text=True).stdout
                    self.assertIn('("data")', info)
                    self.assertIn('("vtable")', info)
                    if name == "dyn_views.charmi":
                        self.assertIn('("dyn Writer")', info)

    def test_O2_devirtualizes_a_local_view(self):
        # Recorded in decisions D-202: the table is a constant, so the slot
        # load folds to the function, which is then inlined; -O0 keeps the
        # call through the slot.
        path = self.write(SHAPES + """
            extern "c" { fn printf(fmt: *u8, ...) i32 }
            pub fn main() i32 {
                let q = Sq { side: 5 }
                let v = dyn Shape(&q)
                unsafe { printf("%u\\n".ptr, v.area()) }
                0
            }
            """)
        res0 = compile_ir(path, 0)
        assert res0.ir_text is not None
        self.assertRegex(res0.ir_text, r'call i32 %"\.\d+"\(ptr')
        res2 = compile_ir(path, 2)
        assert res2.ir_text is not None
        mod = codegen.parse_and_verify(res2.ir_text)
        tm = codegen.create_target_machine(codegen.Options(opt_level=2))
        codegen.optimize(mod, tm, 2)
        opt = str(mod)
        body = opt[opt.index('@"charmi:main"'):]
        body = body[:body.index("\n}\n")]
        self.assertIn("i32 25)", body)
        self.assertNotRegex(body, r'call i32 %"')


class BorrowTests(unittest.TestCase):
    def test_calls_through_a_view_of_a_ref_free_type_store_nothing(self):
        _, diags = checked(SHAPES + """
            fn twice(s: dyn Shape) void {
                s.grow()
                s.grow()
            }
            pub fn main() i32 {
                var q = Sq { side: 1 }
                let v = dyn Shape(&mut q)
                twice(v)
                twice(v)
                v.grow()
                q.side = 3
                0
            }
            """)
        self.assertEqual(codes_of(diags), [])

    def test_a_view_type_holding_references_keeps_what_it_stores(self):
        # `Keep` stores the slice it is given: through the view, `buf` is
        # borrowed while `k` lives (the view's pointee types are the tables'
        # types, decisions D-203).
        _, diags = checked("""
            const Sink = interface { fn put(self: &mut Self, s: []u8) void }
            const Keep = struct {
                s: []u8,
                pub fn put(self: &mut Keep, s: []u8) void { self.s = s }
            }
            pub fn main() i32 {
                var k = Keep { s: "" }
                var buf: [2]u8 = [1, 2]
                let v = dyn Sink(&mut k)
                v.put(&buf)
                buf[0] = 9
                k.s.len.truncate(i32)
            }
            """)
        self.assertEqual(codes_of(diags), ["B002"])

    def test_calls_through_a_view_parameter_of_a_type_holding_references(self):
        # As for a `&mut Keep` parameter: the view's reborrow is not stored
        # into memory outside the function (decisions D-203).
        _, diags = checked("""
            const Sink = interface {
                fn put(self: &mut Self, s: []u8) void
                fn n(self: &Self) usize
            }
            const Keep = struct {
                s: []u8,
                pub fn put(self: &mut Keep, s: []u8) void { self.s = s }
                pub fn n(self: &Keep) usize { self.s.len }
            }
            fn twice(k: dyn Sink) usize {
                k.put("ab")
                k.put("abc")
                k.n()
            }
            pub fn main() i32 {
                var k = Keep { s: "" }
                twice(dyn Sink(&mut k)).truncate(i32)
            }
            """)
        self.assertEqual(codes_of(diags), [])

    def test_a_result_through_a_view_holds_the_views_loans(self):
        _, diags = checked("""
            const Get = interface { fn get(self: &mut Self) &mut u32 }
            const Box = struct {
                v: u32,
                pub fn get(self: &mut Box) &mut u32 { &mut self.v }
            }
            pub fn main() i32 {
                var b = Box { v: 1 }
                let view = dyn Get(&mut b)
                let r = view.get()
                b.v = 2
                *r = 3
                0
            }
            """)
        self.assertEqual(codes_of(diags), ["B001"])

    def test_a_type_with_a_table_may_hold_a_view_of_its_interface(self):
        # The pointee walks visit each interface once (no endless walk
        # through `(dyn &Tag, u8)` having a `Tag` table itself).
        _, diags = checked("""
            const Tag = interface { fn tag(self: &Self) u32 { 7 } }
            pub fn main() i32 {
                let a: u8 = 1
                let inner = dyn Tag(&a)
                let pair = (inner, 3)
                let outer = dyn Tag(&pair)
                let both = (outer, 4)
                (dyn Tag(&both).tag() +% outer.tag() +% inner.tag()).truncate(i32)
            }
            """)
        self.assertEqual(codes_of(diags), [])

    def test_pointee_types(self):
        c, _, diags = front(SHAPES + """
            pub fn main() i32 {
                let q = Sq { side: 1 }
                _ = dyn Shape(&q).area()
                0
            }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        it = interface(c, "Shape")
        dt = T.DynType(it, True)
        out: list[T.Type] = []
        borrow.ref_pointees(dt, out, set())
        self.assertEqual(out, [T.ErasedType(it)])
        self.assertTrue(borrow.reaches_mut_ref(dt))
        self.assertFalse(borrow.reaches_raw_ptr(dt))
        sq = it.view_types[0]
        self.assertTrue(borrow.has_component(T.ErasedType(it), sq, set()))
        self.assertTrue(borrow.has_component(T.ErasedType(it), T.U32, set()))  # `Sq.side`
        self.assertFalse(borrow.has_component(T.ErasedType(it), T.U8, set()))


class CallGraphTests(unittest.TestCase):
    def test_a_view_call_reaches_every_tables_slot(self):
        # D-203: an edge to the function in the slot of every table of the
        # interface -- also a table made as an embedded one -- and nothing
        # else (`Sq.grow` is in the tables, but not in `area`'s slot).
        cprog, diags = checked(SHAPES + """
            const Stack = interface { Shape }
            fn area(s: dyn &Shape) u32 { s.area() }
            pub fn main() i32 {
                let q = Sq { side: 1 }
                var c = Ci { r: 2 }
                _ = area(dyn Shape(&q)) +% dyn Stack(&mut c).twice()
                0
            }
            """)
        self.assertEqual(codes_of(diags), [])
        g = callgraph.build(cprog)
        names = [f.name for f in g.functions]
        i = names.index("area")
        callees = sorted(g.functions[k].name for k in g.callees(i))
        self.assertEqual(callees, ["Ci.area", "Sq.area"])
        self.assertEqual([t.name for t in cprog.vtables], ["vtable.Sq.Shape", "vtable.Ci.Shape", "vtable.Ci.Stack"])
        e = g.edges[i][0]
        self.assertEqual(e.first.view, "Shape.area")


def many_conversions(n_types: int, n_methods: int, per_type: int, convert: bool) -> str:
    out: list[str] = []
    ms = ", ".join(f"fn m{k}(self: &Self, x: u32) u32" for k in range(n_methods))
    out.append("const I = interface { " + ms + " }")
    for j in range(n_types):
        out.append(f"const S{j} = struct {{")
        out.append("    v: u32,")
        for k in range(n_methods):
            out.append(f"    pub fn m{k}(self: &S{j}, x: u32) u32 {{ x +% self.v }}")
        out.append("}")
        out.append(f"fn use{j}(s: &S{j}) u32 {{")
        out.append("    var n: u32 = 0")
        for k in range(per_type):
            if convert:
                out.append(f"    n = n +% dyn I(s).m{k % n_methods}({k})")
            else:
                out.append(f"    n = n +% s.m{k % n_methods}({k})")
        out.append("    n")
        out.append("}")
    out.append("pub fn main() i32 {")
    out.append("    var t: u32 = 0")
    for j in range(n_types):
        out.append(f"    t = t +% use{j}(&S{j} {{ v: {j} }})")
    out.append("    0")
    out.append("}")
    return "\n".join(out) + "\n"


@performance
class PerformanceTests(unittest.TestCase):
    def check_and_codegen(self, path: str) -> float:
        best = float("inf")
        for _ in range(2):
            diags = Diagnostics()
            t0 = time.process_time()
            res = driver.compile_file(path, driver.Options(opt_level=0, check_only=False), diags)
            spent = time.process_time() - t0
            self.assertEqual(diags.items, [], diags.render("short"))
            self.assertIsNotNone(res.ir_text)
            best = min(best, spent)
        return best

    def test_1000_conversions_of_100_types(self):
        # 1,000 conversions of 100 types to one 10-method interface add
        # under 2 s to check + codegen (the fastest of two runs, compared
        # with the same calls made directly on the concrete values).
        tmp = tempfile.mkdtemp(prefix="charmi-4h-perf-")
        try:
            with_views = os.path.join(tmp, "views.charmi")
            plain = os.path.join(tmp, "plain.charmi")
            with open(with_views, "w") as fh:
                fh.write(many_conversions(100, 10, 10, True))
            with open(plain, "w") as fh:
                fh.write(many_conversions(100, 10, 10, False))
            base = self.check_and_codegen(plain)
            views = self.check_and_codegen(with_views)
            self.assertLess(views - base, 2.0, f"plain {base:.2f} s, views {views:.2f} s")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def diamond_chain(n: int, target: str) -> str:
    """``n`` diamonds (``I_k`` embeds ``L_k`` and ``R_k``, both embedding
    ``I_{k-1}``) and an upcast of a ``dyn &I_n`` to ``target``."""
    out = ["const Other = interface { fn o(self: &Self) u32 }",
           "const I0 = interface { fn base(self: &Self) u32 }"]
    for k in range(1, n + 1):
        out.append(f"const L{k} = interface {{ I{k - 1} }}")
        out.append(f"const R{k} = interface {{ I{k - 1} }}")
        out.append(f"const I{k} = interface {{ L{k}, R{k} }}")
    out.append(f"fn up(v: dyn &I{n}) u32 {{ dyn {target}(v).o() }}")
    out.append("pub fn main() i32 { 0 }")
    return "\n".join(out) + "\n"


class ReviewTests(unittest.TestCase):
    """Phase 4h review (decisions D-205)."""

    def test_an_interface_may_name_its_own_view(self):
        c, _, diags = front("""
            const Node = interface {
                fn val(self: &Self) u32
                fn next(self: &Self) ?dyn &Node
                fn add(self: &Self, other: dyn &Node) u32
            }
            const Visitor = interface { fn visit(self: &mut Self, e: dyn &Elem) void }
            const Elem = interface { fn accept(self: &Self, v: dyn Visitor) void }
            pub fn main() i32 { 0 }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        node = interface(c, "Node")
        self.assertTrue(node.built)
        info = c.view_layout(node)
        self.assertEqual([vm.member.name for vm in info.methods], ["val", "next", "add"])
        nxt = info.by_name["next"].sig
        assert nxt is not None
        self.assertEqual(str(nxt.ret), "?dyn &Node")
        assert isinstance(nxt.ret, T.EnumType)
        payload = [v.payload for v in nxt.ret.variants if v.name == "Some"][0]
        assert isinstance(payload, T.DynType)
        self.assertIs(payload.iface, node)
        self.assertIs(interface(c, "Visitor").members[0].iface, interface(c, "Visitor"))

    def test_a_failed_default_makes_no_listed_table(self):
        _, prog, diags = front("""
            const Get = interface {
                fn id(self: &Self) u32
                fn bad(self: &Self) u32 { self.id() / 0 }
            }
            const Tk = struct { n: u32, pub fn id(self: &Tk) u32 { self.n } }
            pub fn main() i32 {
                let t = Tk { n: 3 }
                dyn Get(&t).id().truncate(i32)
            }
            """)
        self.assertEqual(codes_of(diags), ["P002"])
        self.assertEqual(prog.vtables, [])
        cprog = lower.lower_program(prog, diags)  # no LowerError: errors were reported
        self.assertEqual(cprog.vtables, [])

    def test_reference_to_view_helps(self):
        _, _, diags = front("""
            const Base = interface { fn b(self: &Self) u32 }
            const Shape = interface { Base, fn area(self: &Self) u32 }
            const Other = interface { fn o(self: &Self) u32 }
            fn c(v: dyn &Shape) u32 { dyn Other(&v).o() }
            fn d(v: dyn &Shape) u32 { dyn Base(&v).b() }
            fn e(x: &dyn &Shape) u32 { dyn Base(x).b() }
            fn f(v: dyn &Shape) u32 { dyn Other(v).o() }
            pub fn main() i32 { 0 }
            """)
        helps = [d.help for d in diags.items if d.severity == "error"]
        self.assertEqual(codes_of(diags), ["T001", "T001", "T001", "C005"])
        self.assertIn("`Shape` does not embed `Other`, so the view cannot be upcast to it", helps[0])
        self.assertIn("pass the view itself: `dyn Base(v)` (an upcast)", helps[1])
        self.assertIn("pass the view itself: `dyn Base(*x)` (an upcast)", helps[2])
        self.assertIn("make a new view of the value the view was made from instead: `dyn Other(&value)`", helps[3])

    def test_view_constant_write_messages(self):
        _, _, diags = front("""
            const I = interface { const DIMS: [2]u8 = [1, 2] }
            fn poke(v: dyn I) void { v.DIMS[0] = 9 }
            pub fn main() i32 { 0 }
            """)
        errs = [d for d in diags.items if d.severity == "error"]
        self.assertEqual(len(errs), 1, diags.render("short"))
        self.assertEqual(errs[0].message, "cannot assign to `v.DIMS[0]`")
        self.assertNotIn("<value>", diags.render("human"))
        self.assertIn("`v.DIMS` is a constant (read-only static data)", diags.render("human"))

    def test_bad_upcast_through_diamonds_is_linear(self):
        diags = Diagnostics()
        t0 = time.process_time()
        _, _, diags = front(diamond_chain(40, "Other"))
        spent = time.process_time() - t0
        self.assertEqual(codes_of(diags), ["C005"])
        self.assertLess(spent, 5.0, f"{spent:.2f} s for 40 diamonds")
        _, _, ok = front(diamond_chain(40, "I0").replace("dyn I0(v).o()", "dyn I0(v).base()"))
        self.assertFalse(ok.has_errors, ok.render("short"))


if __name__ == "__main__":
    unittest.main()

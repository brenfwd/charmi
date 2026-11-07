"""Unit tests for charmi0.codegen, charmi0.driver and the CLI (__main__).

CIR is built by hand with ``cir.FunctionBuilder``; programs are compiled,
linked with the system C compiler and executed end to end.

Run: ``uv run python -m unittest tests.unit.test_codegen -v``
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import llvmlite.binding as llvm

from charmi0 import cir, codegen, driver
from charmi0 import types as T
from charmi0 import __main__ as cli
from charmi0.diagnostics import Diagnostics, Span, SourceFile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PTR_U8 = T.RawPtrType(T.U8, False)


# ---------------------------------------------------------------------------
# Small CIR construction helpers


def P(local_id: int, *proj: cir.Projection) -> cir.Place:
    return cir.Place(local_id, tuple(proj))


def F(index: int) -> cir.ProjField:
    return cir.ProjField(index)


def D() -> cir.ProjDeref:
    return cir.ProjDeref()


def cp(place_or_id) -> cir.Copy:
    if isinstance(place_or_id, int):
        return cir.Copy(P(place_or_id))
    return cir.Copy(place_or_id)


def mv(place_or_id) -> cir.Move:
    if isinstance(place_or_id, int):
        return cir.Move(P(place_or_id))
    return cir.Move(place_or_id)


def k(value, ty=T.I32) -> cir.Const:
    return cir.Const(value, ty)


def s(text: str) -> cir.Const:
    return cir.Const(text.encode("utf-8"), PTR_U8)


class FB:
    """Thin convenience wrapper over ``cir.FunctionBuilder``."""

    def __init__(self, name: str, ret: T.Type, symbol: str | None = None, export: bool = False):
        self.b = cir.FunctionBuilder(name, symbol if symbol is not None else "charmi." + name, ret)
        self.b.fn.is_export = export
        self.fn = self.b.fn

    def param(self, ty: T.Type, name: str) -> int:
        return self.b.new_local(ty, "param", name).id

    def user(self, ty: T.Type, name: str, mutable: bool = True) -> int:
        lid = self.b.new_local(ty, "user", name, mutable=mutable).id
        self.b.emit(cir.StorageLive(lid))
        return lid

    def temp(self, ty: T.Type) -> int:
        return self.b.new_local(ty, "temp").id

    def assign(self, dest, rv: cir.Rvalue) -> None:
        if isinstance(dest, int):
            dest = P(dest)
        self.b.emit(cir.Assign(dest, rv))

    def let(self, ty: T.Type, rv: cir.Rvalue) -> int:
        t = self.temp(ty)
        self.assign(t, rv)
        return t

    def binop(self, op: str, lhs, rhs, ty: T.Type, res_ty: T.Type | None = None) -> int:
        out_ty = res_ty if res_ty is not None else ty
        if op in ("eq", "ne", "lt", "le", "gt", "ge"):
            out_ty = T.BOOL
        return self.let(out_ty, cir.BinOp(op, lhs, rhs, ty))

    def call(self, func, args, dest_ty: T.Type | None = None) -> int | None:
        if dest_ty is None:
            self.b.emit(cir.Call(None, func, args))
            return None
        t = self.temp(dest_ty)
        self.b.emit(cir.Call(P(t), func, args))
        return t

    def block(self) -> cir.BasicBlock:
        return self.b.new_block()

    def at(self, block: cir.BasicBlock) -> None:
        self.b.switch_to(block)

    def goto(self, target: cir.BasicBlock) -> None:
        self.b.terminate(cir.Goto(target))

    def branch(self, cond, then: cir.BasicBlock, else_: cir.BasicBlock) -> None:
        self.b.terminate(cir.Branch(cond, then, else_))

    def ret(self, value=None) -> None:
        self.b.terminate(cir.Return(value))

    def unreachable(self) -> None:
        self.b.terminate(cir.Unreachable())


def puts_fn() -> cir.ExternFn:
    return cir.ExternFn("puts", [PTR_U8], T.I32)


def printf_fn() -> cir.ExternFn:
    return cir.ExternFn("printf", [PTR_U8], T.I32, variadic=True)


def hello_program() -> cir.Program:
    puts = puts_fn()
    m = FB("main", T.I32, symbol="main")
    m.call(puts, [s("Hello, Charmi!")], T.I32)
    m.ret(k(0))
    return cir.Program([m.fn], [puts], [])


def fib_program() -> tuple[cir.Program, str]:
    """Iterative fib with wrapping ops; main prints fib(0..=20) and fib(93) via printf."""
    printf = printf_fn()
    f = FB("fib", T.U64)
    n = f.param(T.U32, "n")
    a = f.user(T.U64, "a")
    f.assign(a, cir.Use(k(0, T.U64)))
    b = f.user(T.U64, "b")
    f.assign(b, cir.Use(k(1, T.U64)))
    i = f.user(T.U32, "i")
    f.assign(i, cir.Use(k(0, T.U32)))
    header = f.block()
    body = f.block()
    exit_ = f.block()
    f.goto(header)
    f.at(header)
    header.loop_span = None
    c = f.binop("lt", cp(i), cp(n), T.U32)
    f.branch(cp(c), body, exit_)
    f.at(body)
    t = f.user(T.U64, "t", mutable=False)
    f.assign(t, cir.BinOp("add_wrap", cp(a), cp(b), T.U64))
    f.assign(a, cir.Use(cp(b)))
    f.assign(b, cir.Use(cp(t)))
    f.assign(i, cir.BinOp("add_wrap", cp(i), k(1, T.U32), T.U32))
    f.b.emit(cir.StorageDead(t))
    f.goto(header)
    f.at(exit_)
    r = f.let(T.U64, cir.Use(cp(a)))
    f.b.emit(cir.StorageDead(i))
    f.b.emit(cir.StorageDead(b))
    f.b.emit(cir.StorageDead(a))
    f.b.emit(cir.StorageDead(n))
    f.ret(cp(r))

    m = FB("main", T.I32, symbol="main")
    j = m.user(T.U32, "j")
    m.assign(j, cir.Use(k(0, T.U32)))
    h = m.block()
    bd = m.block()
    ex = m.block()
    m.goto(h)
    m.at(h)
    c2 = m.binop("le", cp(j), k(20, T.U32), T.U32)
    m.branch(cp(c2), bd, ex)
    m.at(bd)
    fv = m.call(f.fn, [cp(j)], T.U64)
    m.call(printf, [s("fib(%u) = %llu\n"), cp(j), cp(fv)], T.I32)
    m.assign(j, cir.BinOp("add_wrap", cp(j), k(1, T.U32), T.U32))
    m.goto(h)
    m.at(ex)
    big = m.call(f.fn, [k(93, T.U32)], T.U64)
    m.call(printf, [s("fib(%u) = %llu\n"), k(93, T.U32), cp(big)], T.I32)
    m.ret(k(0))

    expected = []
    x, y = 0, 1
    fibs = []
    for _ in range(94):
        fibs.append(x)
        x, y = y, (x + y) % (1 << 64)
    for q in range(21):
        expected.append(f"fib({q}) = {fibs[q]}")
    expected.append(f"fib(93) = {fibs[93]}")
    return cir.Program([f.fn, m.fn], [printf], []), "\n".join(expected) + "\n"


def point_type() -> T.StructType:
    st = T.StructType("Point")
    st.fields = [
        T.StructField("tag", T.U8),
        T.StructField("x", T.I64),
        T.StructField("y", T.I32),
        T.StructField("flag", T.BOOL),
    ]
    return st


def struct_program() -> tuple[cir.Program, str]:
    """Structs by value (param/return), field reads/writes, nested structs,
    `&mut` params with writes through ProjDeref, and a reference to a nested field."""
    printf = printf_fn()
    point = point_type()
    line = T.StructType("Line")
    line.fields = [T.StructField("id", T.U16), T.StructField("a", point), T.StructField("b", point)]

    mk = FB("Point.new", point)
    x = mk.param(T.I64, "x")
    y = mk.param(T.I32, "y")
    r = mk.let(point, cir.MakeStruct(point, (k(7, T.U8), cp(x), cp(y), k(True, T.BOOL))))
    mk.ret(cp(r))

    sm = FB("Point.sum", T.I64)
    p = sm.param(point, "p")
    wide_y = sm.let(T.I64, cir.Cast(cp(P(p, F(2))), T.I32, T.I64))
    wide_tag = sm.let(T.I64, cir.Cast(cp(P(p, F(0))), T.U8, T.I64))
    s1 = sm.binop("add_wrap", cp(P(p, F(1))), cp(wide_y), T.I64)
    s2 = sm.binop("add_wrap", cp(s1), cp(wide_tag), T.I64)
    sm.ret(cp(s2))

    bump = FB("Point.bump", T.VOID)
    pr = bump.param(T.RefType(point, True), "self")
    yplace = P(pr, D(), F(2))
    bump.assign(yplace, cir.BinOp("add_wrap", cp(yplace), k(10), T.I32))
    xplace = P(pr, D(), F(1))
    bump.assign(xplace, cir.BinOp("mul_wrap", cp(xplace), k(3, T.I64), T.I64))
    bump.assign(P(pr, D(), F(3)), cir.UnOp("not", cp(P(pr, D(), F(3))), T.BOOL))
    bump.ret(None)

    m = FB("main", T.I32, symbol="main")
    pt = m.user(point, "pt")
    m.b.emit(cir.Call(P(pt), mk.fn, [k(100, T.I64), k(-20)]))
    ref = m.let(T.RefType(point, True), cir.Ref(P(pt), True))
    m.call(bump.fn, [mv(ref)])
    total = m.call(sm.fn, [cp(pt)], T.I64)
    m.call(printf, [s("sum=%lld y=%d x=%lld tag=%u flag=%d\n"), cp(total), cp(P(pt, F(2))),
                    cp(P(pt, F(1))), cp(P(pt, F(0))), cp(P(pt, F(3)))], T.I32)
    ln = m.user(line, "ln")
    m.assign(ln, cir.MakeStruct(line, (k(65535, T.U16), cp(pt), cp(pt))))
    m.assign(P(ln, F(2), F(2)), cir.Use(k(-1)))
    m.assign(P(ln, F(1), F(1)), cir.Use(k(5, T.I64)))
    rb = m.let(T.RefType(point, True), cir.Ref(P(ln, F(2)), True))
    m.call(bump.fn, [mv(rb)])
    rs = m.let(T.RefType(line, False), cir.Ref(P(ln), False))
    m.call(printf, [s("id=%u a.x=%lld a.y=%d b.x=%lld b.y=%d b.flag=%d\n"),
                    cp(P(ln, F(0))), cp(P(rs, D(), F(1), F(1))), cp(P(rs, D(), F(1), F(2))),
                    cp(P(ln, F(2), F(1))), cp(P(ln, F(2), F(2))), cp(P(ln, F(2), F(3)))], T.I32)
    m.b.emit(cir.StorageDead(ln))
    m.b.emit(cir.StorageDead(pt))
    m.ret(k(0))
    expected = (
        "sum=297 y=-10 x=300 tag=7 flag=0\n"
        "id=65535 a.x=5 a.y=-10 b.x=900 b.y=9 b.flag=1\n"
    )
    return cir.Program([mk.fn, sm.fn, bump.fn, m.fn], [printf], [point, line]), expected


def ops_program() -> tuple[cir.Program, str]:
    """Every BinOp/UnOp/Cast flavour, printed with printf."""
    printf = printf_fn()
    m = FB("main", T.I32, symbol="main")
    lines: list[tuple[str, list[cir.Operand]]] = []
    expect: list[str] = []

    def show(label: str, fmt: str, value_id: int, expected: str) -> None:
        m.call(printf, [s(label + "=" + fmt + "\n"), cp(value_id)], T.I32)
        expect.append(f"{label}={expected}")

    neg7 = m.let(T.I32, cir.Use(k(-7)))
    two = m.let(T.I32, cir.Use(k(2)))
    show("sdiv", "%d", m.binop("div", cp(neg7), cp(two), T.I32), "-3")
    show("srem", "%d", m.binop("rem", cp(neg7), cp(two), T.I32), "-1")
    u = m.let(T.U32, cir.Use(k(4294967289, T.U32)))
    show("udiv", "%u", m.binop("div", cp(u), k(2, T.U32), T.U32), "2147483644")
    show("urem", "%u", m.binop("rem", cp(u), k(2, T.U32), T.U32), "1")
    one = m.let(T.I32, cir.Use(k(1)))
    show("shl", "%d", m.binop("shl", cp(one), k(4), T.I32), "16")
    m16 = m.let(T.I32, cir.Use(k(-16)))
    show("ashr", "%d", m.binop("shr", cp(m16), k(2), T.I32), "-4")
    uf0 = m.let(T.U32, cir.Use(k(0xFFFFFFF0, T.U32)))
    show("lshr", "%u", m.binop("shr", cp(uf0), k(4, T.U32), T.U32), "268435455")
    c12 = m.let(T.U8, cir.Use(k(12, T.U8)))
    c10 = m.let(T.U8, cir.Use(k(10, T.U8)))
    show("and", "%u", m.binop("and", cp(c12), cp(c10), T.U8), "8")
    show("or", "%u", m.binop("or", cp(c12), cp(c10), T.U8), "14")
    show("xor", "%u", m.binop("xor", cp(c12), cp(c10), T.U8), "6")
    neg1 = m.let(T.I32, cir.Use(k(-1)))
    show("slt", "%d", m.binop("lt", cp(neg1), cp(one), T.I32), "1")
    umax = m.let(T.U32, cir.Use(k(0xFFFFFFFF, T.U32)))
    show("ult", "%d", m.binop("lt", cp(umax), k(1, T.U32), T.U32), "0")
    show("sle", "%d", m.binop("le", cp(neg1), cp(neg1), T.I32), "1")
    show("sgt", "%d", m.binop("gt", cp(neg1), cp(one), T.I32), "0")
    show("ugt", "%d", m.binop("gt", cp(umax), k(1, T.U32), T.U32), "1")
    show("uge", "%d", m.binop("ge", k(1, T.U32), cp(umax), T.U32), "0")
    show("eq", "%d", m.binop("eq", cp(neg1), k(-1), T.I32), "1")
    show("ne", "%d", m.binop("ne", cp(neg1), k(-1), T.I32), "0")
    tru = m.let(T.BOOL, cir.Use(k(True, T.BOOL)))
    show("not", "%d", m.let(T.BOOL, cir.UnOp("not", cp(tru), T.BOOL)), "0")
    zero8 = m.let(T.U8, cir.Use(k(0, T.U8)))
    show("bitnot8", "%u", m.let(T.U8, cir.UnOp("bitnot", cp(zero8), T.U8)), "255")
    show("bitnot32", "%d", m.let(T.I32, cir.UnOp("bitnot", k(5), T.I32)), "-6")
    show("neg", "%d", m.let(T.I32, cir.UnOp("neg", k(5), T.I32)), "-5")
    i8m1 = m.let(T.I8, cir.Use(k(-1, T.I8)))
    show("sext", "%d", m.let(T.I32, cir.Cast(cp(i8m1), T.I8, T.I32)), "-1")
    u8ff = m.let(T.U8, cir.Use(k(255, T.U8)))
    show("zext", "%d", m.let(T.I32, cir.Cast(cp(u8ff), T.U8, T.I32)), "255")
    show("booltoint", "%u", m.let(T.U32, cir.Cast(cp(tru), T.BOOL, T.U32)), "1")
    show("zext64", "%llu", m.let(T.U64, cir.Cast(cp(umax), T.U32, T.U64)), "4294967295")
    show("sext64", "%lld", m.let(T.I64, cir.Cast(k(-2), T.I32, T.I64)), "-2")
    show("u8wrap", "%u", m.binop("add_wrap", k(250, T.U8), k(10, T.U8), T.U8), "4")
    imax = m.let(T.I32, cir.Use(k(2147483647)))
    show("i32wrap", "%d", m.binop("add_wrap", cp(imax), cp(one), T.I32), "-2147483648")
    show("u64wrap", "%llu", m.binop("sub_wrap", k(0, T.U64), k(1, T.U64), T.U64), "18446744073709551615")
    big = m.let(T.I32, cir.Use(k(65536)))
    show("mulwrap", "%d", m.binop("mul_wrap", cp(big), cp(big), T.I32), "0")
    show("i64min", "%lld", m.let(T.I64, cir.Use(k(-(1 << 63), T.I64))), str(-(1 << 63)))
    # Variadic default promotions: i8/i16 sign-extend, u8/u16/bool zero-extend.
    m.call(printf, [s("promo=%d %d %d %u %u\n"), k(-5, T.I8), k(-300, T.I16), k(True, T.BOOL),
                    k(200, T.U8), k(65535, T.U16)], T.I32)
    expect.append("promo=-5 -300 1 200 65535")
    m.ret(k(0))
    return cir.Program([m.fn], [printf], []), "\n".join(expect) + "\n"


# ---------------------------------------------------------------------------
# Build and run helpers


class Built:
    def __init__(self, res: driver.Result, diags: Diagnostics, exe: str | None):
        self.res = res
        self.diags = diags
        self.exe = exe


class CodegenTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi0-test-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def build(self, prog: cir.Program, opt_level: object = 0, name: str = "prog",
              emit_llvm: bool = False) -> Built:
        exe = os.path.join(self.tmp, name)
        ll = os.path.join(self.tmp, name + ".ll") if emit_llvm else None
        opts = driver.Options(opt_level=opt_level, emit_llvm_path=ll, output=exe)
        diags = Diagnostics()
        res = driver.compile_program(prog, opts, diags)
        self.assertTrue(res.ok, diags.render("human"))
        self.assertEqual(diags.items, [])
        return Built(res, diags, exe)

    def run_exe(self, exe: str) -> subprocess.CompletedProcess:
        return subprocess.run([exe], capture_output=True, text=True, timeout=30)

    def build_and_run(self, prog: cir.Program, opt_level: object = 0) -> subprocess.CompletedProcess:
        built = self.build(prog, opt_level)
        return self.run_exe(built.exe)


def define_and_declare_lines(ir_text: str) -> list[str]:
    out = []
    for line in ir_text.splitlines():
        if line.startswith("define ") or line.startswith("declare "):
            out.append(line)
    return out


def llvm_printed_attrs_ok(ir_text: str) -> bool:
    """For LLVM-printed IR: every define/declare references an attribute group
    containing `nounwind`."""
    groups: dict[str, str] = {}
    for line in ir_text.splitlines():
        mt = re.match(r"attributes (#\d+) = \{(.*)\}", line)
        if mt:
            groups[mt.group(1)] = mt.group(2)
    lines = define_and_declare_lines(ir_text)
    if not lines:
        return False
    for line in lines:
        refs = re.findall(r"#\d+", line)
        if not any("nounwind" in groups.get(r, "").split() for r in refs) and " nounwind" not in line:
            return False
    return True


# ---------------------------------------------------------------------------
# Tests: end-to-end programs


class EndToEndTests(CodegenTestCase):
    def test_hello_puts(self):
        for level in (0, 2, "s"):
            proc = self.build_and_run(hello_program(), level)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, "Hello, Charmi!\n")

    def test_fib_iter_printf(self):
        prog, expected = fib_program()
        for level in (0, 2):
            proc = self.build_and_run(prog, level)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, expected)

    def test_struct_passing(self):
        prog, expected = struct_program()
        for level in (0, 2):
            proc = self.build_and_run(prog, level)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, expected)

    def test_operators(self):
        prog, expected = ops_program()
        for level in (0, 2):
            proc = self.build_and_run(prog, level)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, expected)

    def test_loop_exit_code(self):
        # main: var i = 0; var acc = 0; while i < 10 { acc = acc +% i; i = i +% 1 }; return acc
        m = FB("main", T.I32, symbol="main")
        i = m.user(T.I32, "i")
        m.assign(i, cir.Use(k(0)))
        acc = m.user(T.I32, "acc")
        m.assign(acc, cir.Use(k(0)))
        h, body, ex = m.block(), m.block(), m.block()
        m.goto(h)
        m.at(h)
        c = m.binop("lt", cp(i), k(10), T.I32)
        m.branch(cp(c), body, ex)
        m.at(body)
        m.assign(acc, cir.BinOp("add_wrap", cp(acc), cp(i), T.I32))
        m.assign(i, cir.BinOp("add_wrap", cp(i), k(1), T.I32))
        m.goto(h)
        m.at(ex)
        out = m.let(T.I32, cir.Use(cp(acc)))
        m.b.emit(cir.StorageDead(acc))
        m.b.emit(cir.StorageDead(i))
        m.ret(cp(out))
        prog = cir.Program([m.fn], [], [])
        for level in (0, 2):
            self.assertEqual(self.build_and_run(prog, level).returncode, 45)

    def test_if_else_expression_and_early_return(self):
        # fn pick(flag: bool, a: i32) i32 { if flag { return a } ; let r = if a > 3 { 1 } else { 2 }; r }
        f = FB("pick", T.I32)
        flag = f.param(T.BOOL, "flag")
        a = f.param(T.I32, "a")
        then, cont = f.block(), f.block()
        f.branch(cp(flag), then, cont)
        f.at(then)
        rv = f.let(T.I32, cir.Use(cp(a)))
        f.b.emit(cir.StorageDead(a))
        f.b.emit(cir.StorageDead(flag))
        f.ret(cp(rv))
        f.at(cont)
        res = f.temp(T.I32)
        c = f.binop("gt", cp(a), k(3), T.I32)
        t2, e2, join = f.block(), f.block(), f.block()
        f.branch(cp(c), t2, e2)
        f.at(t2)
        f.assign(res, cir.Use(k(1)))
        f.goto(join)
        f.at(e2)
        f.assign(res, cir.Use(k(2)))
        f.goto(join)
        f.at(join)
        f.ret(cp(res))
        m = FB("main", T.I32, symbol="main")
        x1 = m.call(f.fn, [k(True, T.BOOL), k(40)], T.I32)
        x2 = m.call(f.fn, [k(False, T.BOOL), k(5)], T.I32)
        x3 = m.call(f.fn, [k(False, T.BOOL), k(0)], T.I32)
        t = m.binop("add_wrap", cp(x1), cp(x2), T.I32)
        t = m.binop("add_wrap", cp(t), cp(x3), T.I32)
        m.ret(cp(t))
        prog = cir.Program([f.fn, m.fn], [], [])
        self.assertEqual(self.build_and_run(prog).returncode, 43)

    def test_void_main_exits_zero_and_void_params(self):
        noop = FB("noop", T.VOID)
        v = noop.param(T.VOID, "v")
        n = noop.param(T.I32, "n")
        noop.ret(None)
        m = FB("main", T.VOID, symbol="main")
        m.call(noop.fn, [k(None, T.VOID), k(3)])
        unit = m.let(T.VOID, cir.Use(k(None, T.VOID)))
        m.b.emit(cir.Discard(cp(unit)))
        m.ret(None)
        prog = cir.Program([noop.fn, m.fn], [], [])
        text = codegen.generate(prog, codegen.Options())
        self.assertIn('define i32 @"main"(i32 %".1", ptr %".2", ptr %".3")', text)  # argc, argv, envp (D-255)
        self.assertIn('define internal void @"charmi.noop"(i32 %"arg.n.1")', text)
        self.assertEqual(self.build_and_run(prog).returncode, 0)
        del v, n

    def test_never_call_and_unreachable(self):
        exit_fn = cir.ExternFn("exit", [T.I32], T.NEVER)
        die = FB("die", T.NEVER)
        code = die.param(T.I32, "code")
        die.call(exit_fn, [cp(code)])
        die.unreachable()
        m = FB("main", T.I32, symbol="main")
        m.call(die.fn, [k(3)])
        m.unreachable()
        prog = cir.Program([die.fn, m.fn], [exit_fn], [])
        text = codegen.generate(prog, codegen.Options())
        self.assertRegex(text, r'declare void @"exit"\(i32 %"\.1"\) noreturn nounwind')
        self.assertRegex(text, r'define internal void @"charmi.die"\(i32 %"arg.code.0"\) noreturn nounwind')
        self.assertIn("unreachable", text)
        for level in (0, 2):
            self.assertEqual(self.build_and_run(prog, level).returncode, 3)

    def test_string_dedupe_and_escapes(self):
        puts = puts_fn()
        m = FB("main", T.I32, symbol="main")
        m.call(puts, [s('a "quoted"\tline\\')], T.I32)
        m.call(puts, [s('a "quoted"\tline\\')], T.I32)
        m.call(puts, [cir.Const(b"bytes \xc3\xa9", PTR_U8)], T.I32)
        m.ret(k(0))
        prog = cir.Program([m.fn], [puts], [])
        text = codegen.generate(prog, codegen.Options())
        # (`charmi:start_failed` is the start-up's message, D-132.)
        globals_ = [ln for ln in text.splitlines() if ln.startswith("@") and "charmi:" not in ln]
        self.assertEqual(len(globals_), 2, globals_)
        for g in globals_:
            self.assertIn("private unnamed_addr constant", g)
            self.assertTrue(g.rstrip().endswith('\\00", align 1'), g)
        proc = self.build_and_run(prog)
        self.assertEqual(proc.stdout, 'a "quoted"\tline\\\na "quoted"\tline\\\nbytes é\n')

    def test_exported_function_and_link_libs(self):
        # @export fn charmi_add(a: i8, b: i8) i8 called from main; link with -lm.
        ex = FB("add", T.I8, symbol="charmi_add", export=True)
        a = ex.param(T.I8, "a")
        b = ex.param(T.I8, "b")
        r = ex.binop("add_wrap", cp(a), cp(b), T.I8)
        ex.ret(cp(r))
        m = FB("main", T.I32, symbol="main")
        v = m.call(ex.fn, [k(100, T.I8), k(100, T.I8)], T.I8)
        w = m.let(T.I32, cir.Cast(cp(v), T.I8, T.I32))
        n = m.let(T.I32, cir.UnOp("neg", cp(w), T.I32))
        m.ret(cp(n))
        prog = cir.Program([ex.fn, m.fn], [], [], link_libs=["m"])
        text = codegen.generate(prog, codegen.Options())
        self.assertIn('define signext i8 @"charmi_add"(i8 signext %"arg.a.0", i8 signext %"arg.b.1") nounwind', text)
        self.assertEqual(self.build_and_run(prog).returncode, 56)  # -(-56)

    def test_run_executable_forwards_status_and_signals(self):
        prog = cir.Program([], [], [])
        m = FB("main", T.I32, symbol="main")
        m.ret(k(42))
        prog.functions.append(m.fn)
        built = self.build(prog, name="answer")
        self.assertEqual(driver.run_executable(built.exe, ["ignored", "args"]), 42)
        abort_fn = cir.ExternFn("abort", [], T.NEVER)
        m2 = FB("main", T.I32, symbol="main")
        m2.call(abort_fn, [])
        m2.unreachable()
        built2 = self.build(cir.Program([m2.fn], [abort_fn], []), name="aborts")
        self.assertEqual(driver.run_executable(built2.exe, []), 128 + 6)  # SIGABRT


# ---------------------------------------------------------------------------
# Tests: IR shape


class IRShapeTests(CodegenTestCase):
    def all_programs(self) -> list[cir.Program]:
        return [hello_program(), fib_program()[0], struct_program()[0], ops_program()[0]]

    def test_nounwind_everywhere_no_mustprogress_no_flags(self):
        for prog in self.all_programs():
            text = codegen.generate(prog, codegen.Options())
            lines = define_and_declare_lines(text)
            self.assertTrue(lines)
            for line in lines:
                self.assertIn(" nounwind", line)
            self.assertNotIn("mustprogress", text)
            self.assertNotIn("landingpad", text)
            self.assertNotIn("personality", text)
            self.assertNotIn("invoke ", text)
            self.assertIsNone(re.search(r"\b(nsw|nuw|exact)\b", text), text)

    def test_emit_llvm_file(self):
        for level in (0, 2, "s"):
            built = self.build(fib_program()[0], level, name=f"fib{level}", emit_llvm=True)
            ll = os.path.join(self.tmp, f"fib{level}.ll")
            with open(ll, encoding="utf-8") as f:
                text = f.read()
            self.assertIn("define i32 @main(i32 %.1, ptr %.2, ptr %.3)", text)
            self.assertIn("target triple", text)
            self.assertTrue(llvm_printed_attrs_ok(text), text)
            self.assertNotIn("mustprogress", text)
            self.assertIsNone(re.search(r"\b(nsw|nuw|exact)\b", text))
            self.assertNotIn("landingpad", text)
            if level == "s":
                self.assertIn("optsize", text)
            # The .ll file is valid input for LLVM again.
            codegen.parse_and_verify(text)
            del built

    def test_emit_llvm_raw_and_stop_after(self):
        # Hidden flags (phase 8v, D-982): `generate()`'s text, no object.
        src = os.path.join(self.tmp, "raw.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write("pub fn main() void {\n}\n")
        raw = os.path.join(self.tmp, "raw.ll")
        out = os.path.join(self.tmp, "raw_exe")
        rc = cli.main(["build", src, "--emit-llvm-raw=" + raw, "--stop-after=irbuild", "-o", out])
        self.assertEqual(rc, 0)
        with open(raw, encoding="utf-8") as f:
            text = f.read()
        self.assertTrue(text.startswith('; ModuleID = "charmi"'))
        self.assertIn('@"charmi:main"', text)
        self.assertFalse(os.path.exists(out))
        with self.assertRaises(cli.UsageError):
            cli.parse_args(["build", src, "--stop-after=link"])

    def test_linkage_and_symbols(self):
        prog = struct_program()[0]
        text = codegen.generate(prog, codegen.Options())
        self.assertRegex(text, r'define i32 @"main"\(i32 %"\.1", ptr %"\.2", ptr %"\.3"\)')
        self.assertIn('define internal %"struct.Point.', text)
        self.assertIn('@"charmi.Point.new"(i64 %"arg.x.0", i32 %"arg.y.1")', text)
        self.assertIn('define internal void @"charmi.Point.bump"(ptr %"arg.self.0")', text)
        self.assertIn('declare i32 @"printf"(ptr %".1", ...) nounwind', text)
        for line in define_and_declare_lines(text):
            if line.startswith("define") and '@"main"' not in line:
                self.assertIn("define internal", line)

    def test_struct_layout_reordering(self):
        st = T.StructType("Mixed")
        st.fields = [
            T.StructField("a", T.U8),
            T.StructField("b", T.I64),
            T.StructField("c", T.I32),
            T.StructField("d", T.U8),
            T.StructField("e", T.BOOL),
            T.StructField("f", T.RefType(T.I32, False)),
            T.StructField("g", T.U16),
            T.StructField("h", T.VOID),
        ]
        self.assertEqual(codegen.field_order(st), [1, 5, 2, 6, 0, 3, 4, 7])
        gen = codegen.ModuleGen(cir.Program([], [], [st]), codegen.Options(), "x86_64-unknown-linux-gnu", "")
        layout = gen.struct_layout(st)
        self.assertEqual(layout.llvm_index, [4, 0, 2, 5, 6, 1, 3, 7])
        elems = []
        for e in layout.llvm_type.elements:
            elems.append(str(e))
        self.assertEqual(elems, ["i64", "ptr", "i32", "i16", "i8", "i8", "i1", "{}"])
        self.assertIn("{i64, ptr, i32, i16, i8, i8, i1, {}}", str(gen.module))
        # Layouts are cached on the type once it is complete, so the repr(c)
        # variant is a separate struct with the same fields.
        rc = T.StructType("MixedC", repr_c=True)
        rc.fields = list(st.fields)
        self.assertEqual(codegen.field_order(rc), [0, 1, 2, 3, 4, 5, 6, 7])

    def test_field_projection_uses_reordered_index(self):
        point = point_type()  # tag u8, x i64, y i32, flag bool -> {i64, i32, i8, i1}
        f = FB("gety", T.I32)
        p = f.param(T.RefType(point, False), "p")
        r = f.let(T.I32, cir.Use(cp(P(p, D(), F(2)))))
        f.ret(cp(r))
        text = codegen.generate(cir.Program([f.fn], [], [point]), codegen.Options())
        self.assertRegex(text, r"getelementptr %\"struct\.Point\.\d+\", .*i32 0, i32 1")
        self.assertIn("{i64, i32, i8, i1}", text)

    def test_markers_emit_nothing(self):
        def build(with_markers: bool) -> str:
            st = point_type()
            m = FB("main", T.I32, symbol="main")
            x = m.b.new_local(T.I32, "user", "x").id
            pt = m.b.new_local(st, "user", "pt").id
            if with_markers:
                m.b.emit(cir.StorageLive(x))
            m.assign(x, cir.Use(k(5)))
            if with_markers:
                m.b.emit(cir.Discard(cp(x)))
                m.b.emit(cir.StorageLive(pt))
            m.assign(pt, cir.MakeStruct(st, (k(1, T.U8), k(2, T.I64), k(3), k(False, T.BOOL))))
            if with_markers:
                m.b.emit(cir.Destructure(P(pt)))
                m.b.emit(cir.StorageDead(pt))
                m.b.emit(cir.StorageDead(x))
            m.ret(cp(x))
            text = codegen.generate(cir.Program([m.fn], [], [st]), codegen.Options())
            return re.sub(r"struct\.Point\.\d+", "struct.Point", text)

        self.assertEqual(build(True), build(False))

    def test_only_reachable_blocks_emitted(self):
        puts = puts_fn()
        m = FB("main", T.I32, symbol="main")
        m.ret(k(0))
        dead = m.block()  # no predecessors
        m.at(dead)
        m.call(puts, [s("DEAD CODE")], T.I32)
        m.ret(k(1))
        text = codegen.generate(cir.Program([m.fn], [puts], []), codegen.Options())
        self.assertNotIn("DEAD CODE", text)
        self.assertNotIn(f"bb{dead.id}:", text)
        self.assertIn("bb0:", text)

    def test_unreachable_requires_never_call(self):
        m = FB("main", T.I32, symbol="main")
        m.unreachable()
        with self.assertRaises(codegen.CodegenInternalError):
            codegen.generate(cir.Program([m.fn], [], []), codegen.Options())

    def test_missing_terminator_is_internal_error(self):
        m = FB("main", T.I32, symbol="main")
        with self.assertRaises(codegen.CodegenInternalError):
            codegen.generate(cir.Program([m.fn], [], []), codegen.Options())

    def test_shift_amount_masked_and_plain_arith(self):
        f = FB("sh", T.U32)
        a = f.param(T.U32, "a")
        b = f.param(T.U32, "b")
        r = f.binop("shl", cp(a), cp(b), T.U32)
        r2 = f.binop("add", cp(r), cp(a), T.U32)
        f.ret(cp(r2))
        text = codegen.generate(cir.Program([f.fn], [], []), codegen.Options())
        self.assertRegex(text, r"and i32 %\"\.\d+\", 31")
        self.assertRegex(text, r"= add i32 ")

    def test_constants_normalized(self):
        m = FB("main", T.I32, symbol="main")
        u = m.let(T.U64, cir.Use(k((1 << 64) - 1, T.U64)))
        b = m.let(T.U8, cir.Use(k(200, T.U8)))
        m.b.emit(cir.Discard(cp(u)))
        m.b.emit(cir.Discard(cp(b)))
        m.ret(k(0))
        text = codegen.generate(cir.Program([m.fn], [], []), codegen.Options())
        self.assertIn("store i64 -1", text)
        self.assertIn("store i8 -56", text)
        codegen.parse_and_verify(text)

    def test_o2_keeps_infinite_loops(self):
        # No mustprogress: an empty infinite loop must survive -O2.
        spin = FB("spin", T.VOID)
        h = spin.block()
        spin.goto(h)
        spin.at(h)
        spin.goto(h)
        m = FB("main", T.I32, symbol="main")
        m.call(spin.fn, [])
        m.ret(k(0))
        opts = codegen.Options(opt_level=2)
        text = codegen.generate(cir.Program([spin.fn, m.fn], [], []), opts)
        mod = codegen.parse_and_verify(text)
        tm = codegen.create_target_machine(opts)
        codegen.optimize(mod, tm, 2)
        main = mod.get_function(codegen.MAIN_SYMBOL)  # the C `main` is the start-up (D-132)
        opcodes = []
        for block in main.blocks:
            for ins in block.instructions:
                opcodes.append(ins.opcode)
        self.assertNotIn("ret", opcodes, str(mod))
        self.assertIn("br", opcodes)

    def test_sroa_promotes_locals_at_o0(self):
        prog = fib_program()[0]
        opts = codegen.Options(opt_level=0)
        mod = codegen.parse_and_verify(codegen.generate(prog, opts))
        codegen.optimize(mod, codegen.create_target_machine(opts), 0)
        fib = mod.get_function("charmi.fib")
        allocas = 0
        phis = 0
        for block in fib.blocks:
            for ins in block.instructions:
                if ins.opcode == "alloca":
                    allocas += 1
                if ins.opcode == "phi":
                    phis += 1
        self.assertEqual(allocas, 0, str(fib))
        self.assertGreater(phis, 0)


# ---------------------------------------------------------------------------
# Tests: object emission and targets


class TargetTests(CodegenTestCase):
    def test_host_object_is_elf_for_host(self):
        opts = codegen.Options()
        obj = codegen.emit_object(codegen.generate(hello_program(), opts), opts)
        self.assertEqual(obj[:4], b"\x7fELF")

    def test_explicit_target_triple(self):
        opts = codegen.Options(target_triple="aarch64-unknown-linux-gnu")
        text = codegen.generate(hello_program(), opts)
        self.assertIn('target triple = "aarch64-unknown-linux-gnu"', text)
        obj = codegen.emit_object(text, opts)
        self.assertEqual(obj[:4], b"\x7fELF")
        e_machine = obj[18] | (obj[19] << 8)
        self.assertEqual(e_machine, 183)  # EM_AARCH64

    def test_unknown_target_is_codegen_error(self):
        with self.assertRaises(codegen.CodegenError):
            codegen.generate(hello_program(), codegen.Options(target_triple="bogus-none-nothing"))

    def test_pointer_bits_from_data_layout(self):
        self.assertEqual(codegen.pointer_bits("e-m:e-p270:32:32-p271:32:32-p272:64:64-i64:64-n8:16:32:64-S128"), 64)
        self.assertEqual(codegen.pointer_bits("e-m:e-p:32:32-p270:32:32-f64:32:64-n8:16:32-S128"), 32)
        self.assertEqual(codegen.pointer_bits("e-m:e-p:64:64-i64:64-i128:128-n32:64-S128"), 64)
        self.assertEqual(codegen.pointer_bits("e-p0:32:32-n32"), 32)

    def test_targets_without_64_bit_pointers_are_rejected(self):
        # `usize` is 64 bits (types.POINTER_BITS, decisions D-052): a 32-bit
        # target would silently get a wrong `usize` and C ABI.
        for triple in ("i686-unknown-linux-gnu", "x86_64-unknown-linux-gnux32"):
            with self.assertRaises(codegen.CodegenError, msg=triple) as cm:
                codegen.generate(hello_program(), codegen.Options(target_triple=triple))
            self.assertIn("32-bit pointers", str(cm.exception))

    def test_invalid_ir_is_codegen_error(self):
        with self.assertRaises(codegen.CodegenError):
            codegen.emit_object("define i32 @f() { ret i64 0 }", codegen.Options())
        with self.assertRaises(codegen.CodegenError):
            codegen.parse_and_verify("this is not llvm")

    def test_options_levels(self):
        self.assertEqual(codegen.speed_level(0), 0)
        self.assertEqual(codegen.speed_level(2), 2)
        self.assertEqual(codegen.speed_level("s"), 2)
        self.assertTrue(codegen.is_size_opt("s"))
        with self.assertRaises(codegen.CodegenError):
            codegen.speed_level(7)


# ---------------------------------------------------------------------------
# Tests: driver


class DriverTests(CodegenTestCase):
    def test_missing_file_is_d001(self):
        diags = Diagnostics()
        res = driver.compile_file(os.path.join(self.tmp, "nope.charmi"), driver.Options(), diags)
        self.assertFalse(res.ok)
        self.assertEqual([d.code for d in diags.items], ["D001"])

    def test_internal_error_becomes_i001(self):
        m = FB("main", T.I32, symbol="main")
        m.ret(cir.Const(5, T.COMPTIME_INT))  # codegen cannot lower comptime-only types
        diags = Diagnostics()
        res = driver.compile_program(cir.Program([m.fn], [], []), driver.Options(output=None), diags)
        self.assertFalse(res.ok)
        self.assertEqual([d.code for d in diags.items], ["I001"])
        self.assertIn("stage `codegen`", diags.items[0].message)
        self.assertIn("traceback", diags.items[0].notes[0])
        self.assertEqual(cli.exit_status(diags), 2)
        diags.render("human")
        diags.render("short")

    def test_unknown_target_is_d002(self):
        diags = Diagnostics()
        res = driver.compile_program(hello_program(), driver.Options(target_triple="bogus-x-y"), diags)
        self.assertFalse(res.ok)
        self.assertEqual([d.code for d in diags.items], ["D002"])
        self.assertEqual(cli.exit_status(diags), 1)

    def test_link_failure_is_d002_with_output(self):
        prog = hello_program()
        prog.link_libs.append("charmi_no_such_library_xyz")
        diags = Diagnostics()
        res = driver.compile_program(prog, driver.Options(output=os.path.join(self.tmp, "x")), diags)
        self.assertFalse(res.ok)
        self.assertEqual([d.code for d in diags.items], ["D002"])
        joined = "\n".join(diags.items[0].notes)
        self.assertIn("charmi_no_such_library_xyz", joined)
        self.assertIn("-lcharmi_no_such_library_xyz", joined)

    def test_cc_env_is_respected(self):
        old = os.environ.get("CC")
        try:
            os.environ["CC"] = os.path.join(self.tmp, "no-such-cc")
            self.assertEqual(driver.linker_command(), [os.path.join(self.tmp, "no-such-cc")])
            diags = Diagnostics()
            res = driver.compile_program(hello_program(), driver.Options(output=os.path.join(self.tmp, "x")), diags)
            self.assertFalse(res.ok)
            self.assertEqual([d.code for d in diags.items], ["D002"])
            os.environ["CC"] = "cc -O0"
            self.assertEqual(driver.linker_command(), ["cc", "-O0"])
            built = self.build(hello_program(), name="with_cc")
            self.assertEqual(self.run_exe(built.exe).stdout, "Hello, Charmi!\n")
        finally:
            if old is None:
                del os.environ["CC"]
            else:
                os.environ["CC"] = old

    def test_too_many_errors_is_caught(self):
        src = SourceFile("x.charmi", "x\n")
        diags = Diagnostics()
        for _ in range(49):
            diags.items.append(
                driver_diag(src)
            )
        old = os.environ.get("CC")
        try:
            os.environ["CC"] = os.path.join(self.tmp, "no-such-cc")
            res = driver.compile_program(hello_program(), driver.Options(output=os.path.join(self.tmp, "x")), diags)
        finally:
            if old is None:
                del os.environ["CC"]
            else:
                os.environ["CC"] = old
        self.assertFalse(res.ok)
        self.assertTrue(res.aborted)
        self.assertEqual(diags.items[-1].code, "D002")
        self.assertEqual(diags.error_count(), 50)

    def test_both_checkers_run_and_block_codegen(self):
        # One linearity error (L001: linear `t` never consumed) and one borrow
        # error (B001: `x` read while `&mut x` is live): both checkers report,
        # and no code is generated.
        text = "fn main() i32 {\n  let t = Ticket { id: 7 }\n  var x = 1\n  let r = &mut x\n  let y = x\n  *r = 2\n  0\n}\n"
        src = SourceFile("stop.charmi", text)

        def sp(line: int) -> Span:
            start = src.line_starts[line - 1]
            return Span(src, start, start + 1)

        ticket = T.StructType("Ticket", declared_linear=True)
        ticket.fields = [T.StructField("id", T.U32)]
        m = FB("main", T.I32, symbol="main")
        t = m.b.new_local(ticket, "user", "t", span=sp(2)).id
        m.b.emit(cir.StorageLive(t, sp(2)))
        m.b.emit(cir.Assign(P(t), cir.MakeStruct(ticket, (k(7, T.U32),)), sp(2)))
        x = m.b.new_local(T.I32, "user", "x", span=sp(3), mutable=True).id
        m.b.emit(cir.StorageLive(x, sp(3)))
        m.b.emit(cir.Assign(P(x), cir.Use(k(1)), sp(3)))
        r = m.b.new_local(T.RefType(T.I32, True), "user", "r", span=sp(4)).id
        m.b.emit(cir.StorageLive(r, sp(4)))
        m.b.emit(cir.Assign(P(r), cir.Ref(P(x), True), sp(4)))
        y = m.b.new_local(T.I32, "user", "y", span=sp(5)).id
        m.b.emit(cir.StorageLive(y, sp(5)))
        m.b.emit(cir.Assign(P(y), cir.Use(cp(x)), sp(5)))
        m.b.emit(cir.Assign(P(r, D()), cir.Use(k(2)), sp(6)))
        for lid in (y, r, x, t):
            m.b.emit(cir.StorageDead(lid, sp(8)))
        m.ret(k(0))
        diags = Diagnostics()
        res = driver.compile_program(cir.Program([m.fn], [], [ticket]),
                                     driver.Options(output=os.path.join(self.tmp, "stop")), diags)
        self.assertFalse(res.ok)
        self.assertEqual(set(diags.codes()), {("L001", 8), ("B001", 5)}, diags.render("short"))
        self.assertIsNone(res.ir_text)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "stop")))

    def test_check_only_skips_backend(self):
        diags = Diagnostics()
        res = driver.compile_program(hello_program(), driver.Options(check_only=True), diags)
        self.assertTrue(res.ok)
        self.assertIsNone(res.ir_text)


def driver_diag(src: SourceFile):
    from charmi0.diagnostics import Diagnostic
    return Diagnostic(code="T001", message="filler", span=Span(src, 0, 1))


# ---------------------------------------------------------------------------
# Tests: CLI


def run_cli(args: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run([sys.executable, "-m", "charmi0"] + args, cwd=cwd or ROOT,
                          capture_output=True, text=True, timeout=120, env=env)


class CliTests(CodegenTestCase):
    def test_parse_build_flags(self):
        a = cli.parse_args(["build", "x.charmi", "-o", "out/x", "-O2", "--emit-llvm",
                            "--target", "aarch64-unknown-linux-gnu", "--error-format=short"])
        self.assertEqual(a.command, "build")
        self.assertEqual(a.file, "x.charmi")
        self.assertEqual(a.output, "out/x")
        self.assertEqual(a.opt_level, 2)
        self.assertTrue(a.emit_llvm)
        self.assertIsNone(a.emit_llvm_path)
        self.assertEqual(a.target, "aarch64-unknown-linux-gnu")
        self.assertEqual(a.error_format, "short")
        b = cli.parse_args(["build", "-Os", "--emit-llvm=foo.ll", "--target=x86_64-linux-gnu", "y.charmi",
                            "--error-format", "human", "--dump-cir"])
        self.assertEqual(b.opt_level, "s")
        self.assertEqual(b.emit_llvm_path, "foo.ll")
        self.assertEqual(b.target, "x86_64-linux-gnu")
        self.assertTrue(b.dump_cir)
        self.assertEqual(cli.parse_args(["build", "z.charmi", "-O0"]).opt_level, 0)

    def test_parse_run_and_check(self):
        a = cli.parse_args(["run", "x.charmi", "-O2", "--", "a", "-b", "--c"])
        self.assertEqual(a.program_args, ["a", "-b", "--c"])
        self.assertEqual(a.opt_level, 2)
        c = cli.parse_args(["check", "x.charmi", "--dump-cir", "--error-format=short"])
        self.assertTrue(c.dump_cir)
        self.assertEqual(c.command, "check")
        # `test` (phase 5a, decisions D-216) takes FILEs or a DIR, the build
        # flags but `-o`, and `--filter TEXT` / `--exact`.
        t = cli.parse_args(["test", "whatever.charmi", "-O2", "-g", "--filter", "adds", "--filter=sub",
                            "--exact"])
        self.assertEqual(t.files, ["whatever.charmi"])
        self.assertEqual(t.filters, ["adds", "sub"])
        self.assertTrue(t.exact)
        self.assertTrue(t.debug)
        self.assertEqual(t.opt_level, 2)
        for bad in (["test", "x.charmi", "-o", "y"], ["test", "x.charmi", "--bogus"],
                    ["test", "x.charmi", "--dump-cir"], ["test", "x.charmi", "--exact"],
                    ["test", "x.charmi", "--", "a"], ["test", "x.charmi", "--emit-deps", "d"]):
            with self.assertRaises(cli.UsageError, msg=str(bad)):
                cli.parse_args(bad)

    def test_usage_errors(self):
        bad = [
            [], ["frob", "x"], ["build", "x", "y"], ["build", "x", "--bogus"], ["build", "-I"],
            ["build", "-I", ""], ["check", "--path="],
            ["build", "x", "--error-format=json"], ["build", "x", "-o"], ["build", "x", "-O2", "-O0"],
            ["check", "x", "-o", "y"], ["check", "x", "--emit-llvm"], ["build", "x", "--", "a"],
            ["run", "x", "extra"], ["build", "x", "--emit-llvm="],
            ["run", "a.charmi", "extra"], ["build", "a.charmi", "b.charmi", "-o", "z"],
            ["build", "a.charmi", "b.charmi", "--emit-llvm=z.ll"],
        ]
        for argv in bad:
            with self.assertRaises(cli.UsageError, msg=str(argv)):
                cli.parse_args(argv)
        # Without FILE, `build` / `run` / `check` build the package around the
        # working directory (spec 7.6; decisions D-107): no usage error here.
        for cmd in ("build", "run", "check"):
            self.assertIsNone(cli.parse_args([cmd]).file)

    def test_parse_several_files(self):
        # D-046: `charmi0 run tests/run/*.charmi` (spec 10) takes several files.
        a = cli.parse_args(["run", "a.charmi", "b.charmi", "-O2", "--", "x"])
        self.assertEqual(a.files, ["a.charmi", "b.charmi"])
        self.assertEqual(a.file, "a.charmi")
        self.assertEqual(a.program_args, ["x"])
        self.assertEqual(cli.parse_args(["check", "a.charmi", "b.charmi"]).files, ["a.charmi", "b.charmi"])

    def test_run_several_files(self):
        ok = os.path.join(self.tmp, "ok.charmi")
        bad = os.path.join(self.tmp, "bad.charmi")
        with open(ok, "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 {\n    3\n}\n")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 {\n    nope\n}\n")
        proc = run_cli(["run", "tests/run/hello.charmi", ok, "tests/run/main_void.charmi"])
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertEqual(proc.stdout.count("==> "), 3)
        self.assertIn("==> tests/run/hello.charmi <==\nHello, Charmi!\n", proc.stdout)
        proc = run_cli(["check", bad, "tests/run/hello.charmi", "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[N001]", proc.stderr)
        self.assertIn("==> tests/run/hello.charmi <==", proc.stdout)

    def test_cli_exit_codes(self):
        proc = run_cli(["frob"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage:", proc.stderr)
        proc = run_cli(["--help"])
        self.assertEqual(proc.returncode, 0)
        self.assertIn("usage:", proc.stdout)
        # `test` with no FILE outside a package, or a DIR that is neither a
        # package nor the standard library: usage errors (phase 5a, D-216).
        proc = run_cli(["test"], cwd=self.tmp)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("usage:", proc.stderr)
        proc = run_cli(["test", self.tmp])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("neither a package", proc.stderr)
        missing = os.path.join(self.tmp, "missing.charmi")
        proc = run_cli(["check", missing, "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("error[D001]", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        proc = run_cli(["build", missing])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[D001]: cannot read input file", proc.stderr)
        self.assertIn("aborting due to 1 previous error", proc.stderr)

    def test_closed_stdout_is_not_an_internal_error(self):
        # `charmi0 check a b c | head -1` (decisions D-052): stop quietly with
        # the SIGPIPE status instead of an I001 traceback.
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        files = ["tests/run/hello.charmi", "tests/run/main_void.charmi", "tests/run/hello.charmi"]
        proc = subprocess.Popen([sys.executable, "-m", "charmi0", "check"] + files, cwd=ROOT, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdout is not None and proc.stderr is not None
        proc.stdout.close()  # before the first `==> FILE <==` header is written
        err = proc.stderr.read().decode("utf-8", errors="replace")
        proc.stderr.close()
        status = proc.wait(timeout=120)
        self.assertEqual(status, cli.BROKEN_PIPE_STATUS, err)
        self.assertNotIn("I001", err)
        self.assertNotIn("Traceback", err)
        self.assertNotIn("Exception ignored", err)

    def test_file_stem_and_defaults(self):
        self.assertEqual(cli.file_stem("tests/run/hello.charmi"), "hello")
        self.assertEqual(cli.file_stem("noext"), "noext")


FRONTEND_MODULES = ("lexer", "parser", "resolve", "sema", "lower", "linearity", "borrow")


def frontend_available() -> bool:
    for name in FRONTEND_MODULES:
        if importlib.util.find_spec("charmi0." + name) is None:
            return False
    return True


@unittest.skipUnless(frontend_available() and os.path.exists(os.path.join(ROOT, "tests", "run", "hello.charmi")),
                     "front end / tests/run/hello.charmi not available yet")
class SmokeTests(CodegenTestCase):
    def test_run_hello(self):
        proc = run_cli(["run", "tests/run/hello.charmi"])
        self.assertEqual(proc.stdout, "Hello, Charmi!\n", proc.stderr)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_build_emit_llvm_and_check_dump(self):
        out = os.path.join(self.tmp, "hello")
        proc = run_cli(["build", "tests/run/hello.charmi", "-o", out, "--emit-llvm"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(subprocess.run([out], capture_output=True, text=True).stdout, "Hello, Charmi!\n")
        with open(out + ".ll", encoding="utf-8") as f:
            text = f.read()
        self.assertTrue(llvm_printed_attrs_ok(text))
        self.assertNotIn("mustprogress", text)
        proc = run_cli(["check", "tests/run/hello.charmi", "--dump-cir"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("fn @main", proc.stdout)

    def write_src(self, name: str, text: str) -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_run_forwards_stdout_stderr_status(self):
        path = self.write_src("io.charmi", (
            'extern "c" {\n'
            "    fn write(fd: i32, buf: *u8, n: usize) isize\n"
            "}\n\n"
            "pub fn main() i32 {\n"
            "    unsafe {\n"
            '        let _ = write(1, "out\\n".ptr, 4)\n'
            '        let _ = write(2, "err\\n".ptr, 4)\n'
            "    }\n"
            "    3\n"
            "}\n"
        ))
        proc = run_cli(["run", path, "-O2", "--", "x", "-y"])
        self.assertEqual(proc.stdout, "out\n")
        self.assertEqual(proc.stderr, "err\n")
        self.assertEqual(proc.returncode, 3)

    def test_stop_after_parse_errors(self):
        # A syntax error and a type error: only the parser's error is reported.
        path = self.write_src("stop.charmi", "pub fn main() i32 {\n    let x: bool = 5\n    let y = )\n    0\n}\n")
        diags = Diagnostics()
        res = driver.compile_file(path, driver.Options(check_only=True), diags)
        self.assertFalse(res.ok)
        codes = set()
        for d in diags.items:
            codes.add(d.code[0])
        self.assertEqual(codes, {"S"}, diags.render("short"))
        self.assertIsNone(res.hprog)

    def test_both_checkers_run_on_real_source(self):
        path = self.write_src("both.charmi", (
            "const Ticket = linear struct {\n"
            "    id: u32,\n"
            "    pub fn new(id: u32) Ticket { Ticket { id: id } }\n"
            "}\n\n"
            "pub fn main() i32 {\n"
            "    let t = Ticket.new(7)\n"
            "    var x: i32 = 1\n"
            "    let r = &mut x\n"
            "    let y = x\n"
            "    *r = 2\n"
            "    y\n"
            "}\n"
        ))
        diags = Diagnostics()
        res = driver.compile_file(path, driver.Options(output=os.path.join(self.tmp, "both")), diags)
        self.assertFalse(res.ok)
        self.assertEqual(set(diags.codes()), {("L001", 13), ("B001", 10)}, diags.render("short"))
        self.assertIsNotNone(res.program)
        self.assertIsNone(res.ir_text)

    def test_obligation_errors_do_not_hide_checker_errors(self):
        # D-044: P001-P004 from sema (here a constant division by zero) do
        # not stop lowering and the CIR checkers, but no code is generated.
        path = self.write_src("oblig.charmi", (
            "const Ticket = linear struct {\n"
            "    id: u32,\n"
            "    pub fn new(id: u32) Ticket { Ticket { id: id } }\n"
            "}\n\n"
            "pub fn main() i32 {\n"
            "    let t = Ticket.new(7)\n"
            "    let a: i32 = 1\n"
            "    a / 0\n"
            "}\n"
        ))
        out = os.path.join(self.tmp, "oblig")
        diags = Diagnostics()
        res = driver.compile_file(path, driver.Options(output=out), diags)
        self.assertFalse(res.ok)
        self.assertEqual(set(diags.codes()), {("P002", 9), ("L001", 10)}, diags.render("short"))
        self.assertIsNotNone(res.program)
        self.assertIsNone(res.ir_text)
        self.assertFalse(os.path.exists(out))
        diags = Diagnostics()
        res = driver.compile_file(path, driver.Options(check_only=True), diags)
        self.assertFalse(res.ok)
        self.assertEqual(set(diags.codes()), {("P002", 9), ("L001", 10)}, diags.render("short"))

    def test_range_errors_next_to_checker_errors(self):
        # The range analysis is the third CIR checker: its P001 is reported
        # next to the linearity error, and no code is generated (D-113).
        path = self.write_src("oblig2.charmi", (
            "const Ticket = linear struct {\n"
            "    id: u32,\n"
            "    pub fn new(id: u32) Ticket { Ticket { id: id } }\n"
            "}\n\n"
            "pub fn main() i32 {\n"
            "    let t = Ticket.new(7)\n"
            "    let a: i32 = 1\n"
            "    a + 2147483647\n"
            "}\n"
        ))
        out = os.path.join(self.tmp, "oblig2")
        diags = Diagnostics()
        res = driver.compile_file(path, driver.Options(output=out), diags)
        self.assertFalse(res.ok)
        self.assertEqual(set(diags.codes()), {("P001", 9), ("L001", 10)}, diags.render("short"))
        self.assertIsNone(res.ir_text)
        self.assertFalse(os.path.exists(out))

    def test_other_sema_errors_stop_before_lowering(self):
        # Any non-P sema error still stops the pipeline after sema.
        path = self.write_src("tstop.charmi", (
            "const Ticket = linear struct {\n"
            "    id: u32,\n"
            "    pub fn new(id: u32) Ticket { Ticket { id: id } }\n"
            "}\n\n"
            "pub fn main() i32 {\n"
            "    let t = Ticket.new(7)\n"
            "    let a: bool = 1\n"
            "    let b: i32 = 2\n"
            "    b / 0\n"
            "}\n"
        ))
        diags = Diagnostics()
        res = driver.compile_file(path, driver.Options(check_only=True), diags)
        self.assertFalse(res.ok)
        self.assertEqual(set(diags.codes()), {("T001", 8), ("P002", 10)}, diags.render("short"))
        self.assertIsNone(res.program)

    def test_ir_is_deterministic_within_a_process(self):
        # Struct type names are numbered per program, not by the process-wide
        # StructType.uid, so recompiling a file gives identical IR text.
        def ir_of(path: str) -> str:
            diags = Diagnostics()
            res = driver.compile_file(path, driver.Options(output=None), diags)
            self.assertTrue(res.ok, diags.render("short"))
            return res.ir_text
        first = ir_of("tests/run/structs.charmi")
        ir_of("tests/run/linear_ok.charmi")
        ir_of("tests/run/methods.charmi")
        self.assertEqual(ir_of("tests/run/structs.charmi"), first)
        self.assertIn("%\"struct.Point.1\" = type", first)

    def test_deep_nesting_compiles(self):
        # D-045: the driver raises the recursion limit, so deep (but finite)
        # nesting is not an error; at Python's default limit this was I001.
        n = 2000
        path = self.write_src("deep.charmi", (
            "pub fn main() i32 {\n    let x: i32 = 1\n    "
            + "if true { " * n + "x" + " } else { 0 }" * n
            + " +% " + " +% ".join(["x"] * n) + "\n}\n"
        ))
        diags = Diagnostics()
        res = driver.compile_file(path, driver.Options(output=None), diags)
        self.assertTrue(res.ok, diags.render("short"))
        self.assertEqual(sys.getrecursionlimit() < driver.RECURSION_LIMIT, True)

    def test_nesting_beyond_the_limit_is_d003(self):
        n = 3000
        path = self.write_src("too_deep.charmi", "pub fn main() i32 {\n    " + "(" * n + "1" + ")" * n + "\n}\n")
        old = driver.RECURSION_LIMIT
        old_sys = sys.getrecursionlimit()
        try:
            driver.RECURSION_LIMIT = 2000
            sys.setrecursionlimit(1000)
            diags = Diagnostics()
            res = driver.compile_file(path, driver.Options(check_only=True), diags)
        finally:
            driver.RECURSION_LIMIT = old
            sys.setrecursionlimit(old_sys)
        self.assertFalse(res.ok)
        self.assertEqual([d.code for d in diags.items], ["D003"])
        self.assertIn("nests too deeply", diags.items[0].message)
        self.assertEqual(cli.exit_status(diags), 1)
        self.assertLess(len(diags.items[0].notes[0].splitlines()), 120)  # traceback tail only

    def test_too_many_errors_real_source(self):
        lines = ["pub fn main() i32 {"]
        for i in range(60):
            lines.append(f"    let a{i} = nope{i}")
        lines.append("    0")
        lines.append("}")
        path = self.write_src("many.charmi", "\n".join(lines) + "\n")
        diags = Diagnostics()
        res = driver.compile_file(path, driver.Options(check_only=True), diags)
        self.assertFalse(res.ok)
        self.assertTrue(res.aborted)
        self.assertEqual(diags.error_count(), 50)
        proc = run_cli(["check", path, "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)

    def test_cross_target_emits_foreign_ir(self):
        ll = os.path.join(self.tmp, "cross.ll")
        out = os.path.join(self.tmp, "cross")
        proc = run_cli(["build", "tests/run/hello.charmi", "--target=aarch64-unknown-linux-gnu",
                        "-o", out, "--emit-llvm=" + ll, "--error-format=short"])
        # Linking needs an aarch64 sysroot, which the host may lack: either it
        # links, or it fails cleanly with D002.
        if proc.returncode != 0:
            self.assertEqual(proc.returncode, 1)
            self.assertIn("error[D002]", proc.stderr)
        with open(ll, encoding="utf-8") as f:
            self.assertIn('target triple = "aarch64-unknown-linux-gnu"', f.read())


class RunExecutableTests(CodegenTestCase):
    def test_forwards_args_stdio_and_status(self):
        script = os.path.join(self.tmp, "echo.sh")
        with open(script, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\necho "out:$1:$2"\necho "err:$#" >&2\nexit 7\n')
        os.chmod(script, 0o755)
        code = ("import sys\nfrom charmi0 import driver\n"
                f"sys.exit(driver.run_executable({script!r}, ['a b', '-c']))\n")
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.stdout, "out:a b:-c\n")
        self.assertEqual(proc.stderr, "err:2\n")
        self.assertEqual(proc.returncode, 7)


if __name__ == "__main__":
    unittest.main()

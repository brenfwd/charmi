"""Unit tests for charmi0.parser (spec 2, docs/internals.md "Parser", decisions D-002, D-021, D-037..D-042)."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

from charmi0 import ast
from charmi0.diagnostics import Diagnostics, SourceFile, TooManyErrors
from charmi0.lexer import lex
from charmi0.parser import Parser, dump, parse, sexp

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SPEC = os.path.join(ROOT, "docs", "spec.md")


def parse_text(text: str) -> tuple[ast.Module, Diagnostics]:
    diags = Diagnostics()
    mod = parse(SourceFile("t.charmi", text), diags)
    return mod, diags


def codes(diags: Diagnostics) -> list[tuple[str, int]]:
    return diags.codes()


def parse_ok(tc: unittest.TestCase, text: str) -> ast.Module:
    mod, diags = parse_text(text)
    tc.assertEqual(codes(diags), [], diags.render("short"))
    return mod


def parse_err(tc: unittest.TestCase, text: str) -> list[tuple[str, int]]:
    """Parse ``text``, which must report at least one syntax error."""
    _, diags = parse_text(text)
    tc.assertTrue(diags.has_errors, f"expected a syntax error in {text!r}")
    return codes(diags)


def expr(text: str) -> ast.Expr:
    """Parse ``text`` as one expression (must consume everything, no errors)."""
    diags = Diagnostics()
    src = SourceFile("t.charmi", text)
    p = Parser(src, lex(src, diags), diags)
    e = p.parse_expr(0, False)
    if not p.at_eof():
        raise AssertionError(f"expression {text!r} stopped at {p.cur()!r}")
    if diags.items:
        raise AssertionError(diags.render("short"))
    return e


def E(text: str) -> str:
    return sexp(expr(text))


def body(tc: unittest.TestCase, text: str) -> str:
    """S-expression of the block ``{ text }`` parsed as a function body."""
    mod = parse_ok(tc, "fn f() {\n" + text + "\n}")
    fn = mod.items[0]
    assert isinstance(fn, ast.FnDecl) and fn.body is not None
    return sexp(fn.body)


def item(tc: unittest.TestCase, text: str) -> str:
    mod = parse_ok(tc, text)
    tc.assertEqual(len(mod.items), 1)
    return sexp(mod.items[0])


# ---------------------------------------------------------------------------
# Items


class Items(unittest.TestCase):
    def test_parse_returns_module(self):
        mod = parse_ok(self, "fn a() {}\nfn b() {}")
        self.assertIsInstance(mod, ast.Module)
        self.assertEqual(mod.path, "t.charmi")
        self.assertEqual(len(mod.items), 2)
        self.assertEqual((mod.span.start, mod.span.end), (0, 19))

    def test_fn_forms(self):
        self.assertEqual(item(self, "fn f() {}"), "(fn f (params) _ (block))")
        self.assertEqual(
            item(self, "pub fn add(a: i32, b: i32,) i32 { a +% b }"),
            "(fn add pub (params (a i32) (b i32)) i32 (block (tail (+% a b))))",
        )
        self.assertEqual(
            item(self, "pub unsafe fn raw(p: *mut u8) void {}"),
            "(fn raw pub unsafe (params (p (*mut u8))) void (block))",
        )
        self.assertEqual(
            item(self, "fn max(comptime T: type, a: T) T { a }"),
            "(fn max (params (comptime T type) (a T)) T (block (tail a)))",
        )
        fn = parse_ok(self, "pub fn main() i32 { 0 }").items[0]
        assert isinstance(fn, ast.FnDecl)
        self.assertTrue(fn.is_pub)
        self.assertFalse(fn.is_unsafe or fn.is_extern or fn.is_variadic)
        self.assertIsNone(fn.abi)
        self.assertEqual(fn.name_span.start, 7)
        self.assertEqual(fn.params, [])

    def test_return_type_has_no_struct_literal(self):
        # `Self { ... }` after the return type is the body, not a struct literal.
        self.assertEqual(
            item(self, "fn init() Self { Self { len: 0 } }"),
            "(fn init (params) Self (block (tail (structlit Self (len 0)))))",
        )
        self.assertEqual(
            item(self, "fn f() Pair(u8, u8) { x }"),
            "(fn f (params) (call Pair u8 u8) (block (tail x)))",
        )
        self.assertEqual(
            item(self, "fn f() (IoError, Socket)!Socket { s }"),
            "(fn f (params) (errunion (tuple IoError Socket) Socket) (block (tail s)))",
        )
        self.assertEqual(item(self, "fn f() !void {}"), "(fn f (params) (errunion _ void) (block))")
        self.assertEqual(item(self, "fn f() ?u32 {}"), "(fn f (params) (optional u32) (block))")
        self.assertEqual(item(self, "fn f() [4]u8 {}"), "(fn f (params) (arraytype 4 u8) (block))")
        self.assertEqual(item(self, "fn f() type {}"), "(fn f (params) type (block))")

    def test_const(self):
        self.assertEqual(item(self, "const N = 10"), "(const N _ 10)")
        self.assertEqual(item(self, "pub const N: u32 = 1 +% 2"), "(const N pub u32 (+% 1 2))")
        self.assertEqual(
            item(self, "const P = struct { x: i32, y: i32 }"),
            "(const P _ (struct (field x i32) (field y i32)))",
        )

    def test_import(self):
        def imp(text: str) -> ast.ImportDecl:
            it = parse_ok(self, text).items[0]
            assert isinstance(it, ast.ImportDecl)
            return it

        i = imp("import std.net")
        self.assertEqual((i.path, i.relative, i.alias), (["std", "net"], False, None))
        i = imp("import std")
        self.assertEqual((i.path, i.relative), (["std"], False))
        i = imp("import ./util")
        self.assertEqual((i.path, i.relative), (["util"], True))
        i = imp("import ./a/b as c")
        self.assertEqual((i.path, i.relative, i.alias), (["a", "b"], True, "c"))
        i = imp("import ../../lib/x")
        self.assertEqual((i.path, i.relative), (["..", "..", "lib", "x"], True))
        i = imp("pub import std.meta as m")
        self.assertEqual((i.path, i.alias, i.is_pub), (["std", "meta"], "m", True))
        self.assertEqual(i.span.end, len("pub import std.meta as m"))
        # Phase 2.1 (spec 7.6; decisions D-103): `.*` and segment spans.
        i = imp("import net.http.*")
        self.assertEqual((i.path, i.star, i.alias, len(i.seg_spans)), (["net", "http"], True, None, 2))
        self.assertEqual(i.span.end, len("import net.http.*"))
        i = imp("import net.http.client.Request as R")
        self.assertEqual((i.path, i.star, i.alias), (["net", "http", "client", "Request"], False, "R"))
        self.assertEqual((i.alias_span.start, i.seg_spans[3].start), (34, 23))
        i = imp("pub(package) import a.b")
        self.assertEqual((i.is_pub, i.pub_package), (False, True))
        self.assertEqual(item(self, "import a.b.*"), "(import a.b.*)")

    def test_package_decl_and_pub_package(self):
        # Decisions D-102, D-104: `package a.b` first; `pub(package)` on items,
        # members, extern fns; `pub(package) destructure` on type expressions.
        m = parse_ok(self, "/// doc\npackage net.http\nfn f() void {}\n")
        self.assertEqual(m.package, ["net", "http"])
        self.assertEqual((m.package_span.start, m.package_span.end), (8, 24))
        self.assertEqual([sp.start for sp in m.package_seg_spans], [16, 20])
        self.assertEqual(len(m.items), 1)
        self.assertIsNone(parse_ok(self, "fn f() void {}\n").package)
        self.assertEqual(item(self, "pub(package) fn f() void {}"), "(fn f pub-package (params) void (block))")
        self.assertEqual(
            item(self, "const T = pub(package) destructure linear struct { pub(package) x: i32, pub(package) fn m() void {} }"),
            "(const T _ (linear-struct package-destructure (field x pub-package i32) (fn m pub-package (params) void (block))))")
        self.assertEqual(item(self, 'pub(package) extern "c" { pub(package) fn abs(x: i32) i32 }'),
                         '(extern "c" pub-package (fn abs pub-package extern (params (x i32)) i32))')
        t = parse_ok(self, "const E = pub(package) destructure enum { A }").items[0].value
        assert isinstance(t, ast.EnumType)
        self.assertEqual((t.package_destructure, t.pub_destructure), (True, False))
        self.assertEqual(sexp(parse_ok(self, "package a\n")), "(module (package a))")
        for bad in ["fn f() void {}\npackage a\n", "pub package a\n", "pub(crate) fn f() void {}\n",
                    "import a.* as b\n", "fn f() void { package }\n", "const E = pub(package) destructure union {}\n",
                    "package\n"]:
            parse_err(self, bad)

    def test_pub_destructure(self):
        # Decisions D-087: a prefix of struct / enum type expressions, after
        # any attributes and before `linear`; `destructure` is contextual.
        def ty(text: str) -> ast.Expr:
            it = parse_ok(self, text).items[0]
            assert isinstance(it, ast.ConstDecl)
            return it.value

        t = ty("const P = pub destructure linear struct { pub a: u32 }")
        assert isinstance(t, ast.StructType)
        self.assertEqual((t.pub_destructure, t.is_linear, t.fields[0].is_pub), (True, True, True))
        t = ty("const P = @repr(c) pub destructure struct { a: u32 }")
        assert isinstance(t, ast.StructType)
        self.assertEqual((t.pub_destructure, t.is_linear, [a.name for a in t.attrs]), (True, False, ["repr"]))
        t = ty("const E = pub destructure linear enum(u8) { A(u32), B }")
        assert isinstance(t, ast.EnumType)
        self.assertEqual((t.pub_destructure, t.is_linear), (True, True))
        t = ty("const P = linear struct { a: u32 }")
        assert isinstance(t, ast.StructType)
        self.assertFalse(t.pub_destructure)
        self.assertEqual(item(self, "const D = pub destructure struct { x: i32 }"),
                         "(const D _ (struct pub-destructure (field x i32)))")
        self.assertEqual(item(self, "const destructure = 5"), "(const destructure _ 5)")
        for bad in ("const U = pub destructure union { a: u32 }\n", "const N = pub destructure 5\n",
                    "const L = linear pub destructure struct { a: u32 }\n"):
            _, diags = parse_text(bad)
            self.assertEqual(codes(diags), [("S001", 1)], bad)

    def test_extern_block(self):
        mod = parse_ok(
            self,
            'extern "c" {\n    fn write(fd: i32, buf: *u8, n: usize) isize\n    fn malloc(n: usize) ?*mut u8\n'
            "    fn exit(code: i32)\n    fn printf(fmt: *u8, ...) i32\n    pub fn abort()\n}",
        )
        blk = mod.items[0]
        assert isinstance(blk, ast.ExternBlock)
        self.assertEqual(blk.abi, "c")
        self.assertEqual([f.name for f in blk.fns], ["write", "malloc", "exit", "printf", "abort"])
        for f in blk.fns:
            self.assertTrue(f.is_extern)
            self.assertEqual(f.abi, "c")
            self.assertIsNone(f.body)
        self.assertEqual(sexp(blk.fns[1].ret), "(optional (*mut u8))")
        self.assertIsNone(blk.fns[2].ret)
        self.assertTrue(blk.fns[3].is_variadic)
        self.assertEqual(len(blk.fns[3].params), 1)
        self.assertFalse(blk.fns[0].is_variadic)
        self.assertTrue(blk.fns[4].is_pub)
        self.assertIsNone(blk.fns[4].ret)
        # one-line form
        mod = parse_ok(self, 'extern "c" { fn puts(s: *u8) i32 }')
        self.assertEqual(sexp(mod.items[0]), '(extern "c" (fn puts extern (params (s (* u8))) i32))')

    def test_variadic_only_in_extern(self):
        mod, diags = parse_text("fn f(a: i32, ...) {}")
        self.assertEqual(codes(diags), [("S001", 1)])

    def test_test_and_comptime_items(self):
        self.assertEqual(item(self, 'test "adds" { x }'), '(test "adds" (block (tail x)))')
        self.assertEqual(
            item(self, "comptime { std.meta.assert(P.linear) }"),
            "(comptime-item (comptime-block (tail (call (. (. std meta) assert) (. P linear)))))",
        )
        # `test` stays an ordinary identifier elsewhere
        self.assertEqual(item(self, "fn test(test: i32) i32 { test }"), "(fn test (params (test i32)) i32 (block (tail test)))")

    def test_test_items_phase_5a(self):
        """`test "name" { ... }` (phase 5a, decisions D-210): docs attach;
        visibility, attributes, an empty or raw or control-character name and
        a test inside a body are S008, and the test is still parsed."""
        mod = parse_ok(self, '/// Adds two numbers.\n/// Twice.\ntest "a \\"b\\"" {}\n')
        t = mod.items[0]
        self.assertIsInstance(t, ast.TestDecl)
        self.assertEqual(t.name, 'a "b"')
        self.assertEqual(t.doc, "Adds two numbers.\nTwice.")
        self.assertIsNotNone(t.name_span)
        self.assertEqual(t.name_span.col, 6)
        cases = [
            ('pub test "x" {}', [("S008", 1)]),
            ('pub(package) test "x" {}', [("S008", 1)]),
            ('@inline test "x" {}', [("S008", 1)]),
            ('@link("z") @inline test "x" {}', [("S008", 1), ("S008", 1)]),
            ('test "" {}', [("S008", 1)]),
            ('test "a\\tb" {}', [("S008", 1)]),
            ('test "a\\x7fb" {}', [("S008", 1)]),
            ('test \\\\raw\n{}', [("S008", 1)]),
            ('fn f() void {\n    test "inner" {}\n}', [("S008", 2)]),
        ]
        for text, want in cases:
            mod, diags = parse_text(text)
            self.assertEqual(codes(diags), want, text)
        # Recovery after a bad name: the test and the items after it parse.
        mod, diags = parse_text('test "" { let x = 1 }\nfn g() u32 { 2 }\npub test "p" {}\nconst K = 3\n')
        self.assertEqual(codes(diags), [("S008", 1), ("S008", 3)])
        self.assertEqual([type(i).__name__ for i in mod.items], ["TestDecl", "FnDecl", "TestDecl", "ConstDecl"])
        self.assertFalse(mod.items[2].is_pub)
        self.assertEqual(mod.items[2].attrs, [])
        # A test inside a type body or a block is S008 too.
        for text in ('const S = struct {\n    x: u32,\n    test "in a type" {}\n}',
                     'const E = enum {\n    A,\n    test "in an enum" {}\n}',
                     'const I = interface {\n    test "in an interface" {}\n}',
                     'fn f() void {\n    {\n        test "in a block" {}\n    }\n}'):
            _, diags = parse_text(text)
            self.assertIn("S008", [c for c, _ in codes(diags)], text)

    def test_attributes(self):
        mod = parse_ok(
            self,
            '@link("z")\n@repr(c)\nconst S = struct { a: i32 }\n'
            "@recursive(max_depth = 64) fn walk() !void {}\n"
            '@export("charmi_entry") pub fn entry() i32 { 0 }\n'
            "@not_send\nconst T = struct {}",
        )
        c = mod.items[0]
        assert isinstance(c, ast.ConstDecl)
        self.assertEqual([a.name for a in c.attrs], ["link"])
        self.assertEqual(sexp(c.attrs[0]), '(@link "z")')
        # `@repr` belongs to the type expression (D-041, phase 6a D-330).
        assert isinstance(c.value, ast.StructType)
        self.assertEqual(sexp(c.value.attrs[0]), "(@repr c)")
        self.assertEqual(c.span.start, 0)  # item span includes its attributes
        w = mod.items[1]
        assert isinstance(w, ast.FnDecl)
        self.assertEqual(w.attrs[0].name, "recursive")
        self.assertEqual(w.attrs[0].args, [])
        self.assertEqual(w.attrs[0].kwargs[0][0], "max_depth")
        self.assertEqual(sexp(w.attrs[0].kwargs[0][1]), "64")
        e = mod.items[2]
        assert isinstance(e, ast.FnDecl)
        self.assertTrue(e.is_pub)
        self.assertEqual(sexp(e.attrs[0]), '(@export "charmi_entry")')
        t = mod.items[3]
        assert isinstance(t, ast.ConstDecl) and isinstance(t.value, ast.StructType)
        self.assertEqual(sexp(t.value.attrs[0]), "(@not_send)")

    def test_trailing_attributes_become_module_attrs(self):
        mod = parse_ok(self, 'extern "c" { fn f() }\n\n@link("z")            // -lz\n@link("LLVM-18")\n')
        self.assertEqual(len(mod.items), 1)
        self.assertEqual([sexp(a) for a in mod.attrs], ['(@link "z")', '(@link "LLVM-18")'])

    def test_attributes_on_type_expressions(self):
        c = parse_ok(self, "const S = @repr(c) struct { a: u8 }").items[0]
        assert isinstance(c, ast.ConstDecl)
        st = c.value
        assert isinstance(st, ast.StructType)
        self.assertEqual([a.name for a in st.attrs], ["repr"])
        self.assertEqual(c.attrs, [])
        u = parse_ok(self, "const U = @repr(c) @not_send union { a: u32, b: f32 }").items[0]
        assert isinstance(u, ast.ConstDecl) and isinstance(u.value, ast.UnionType)
        self.assertEqual([a.name for a in u.value.attrs], ["repr", "not_send"])

    def test_doc_comments_on_items(self):
        mod = parse_ok(self, "/// Adds.\n/// Two lines.\npub fn add() {}\n/// On attr\n@link(\"m\")\nconst X = 1")
        self.assertEqual(mod.items[0].doc, "Adds.\nTwo lines.")
        self.assertEqual(mod.items[1].doc, "On attr")

    def test_macro_item(self):
        it = parse_ok(self, "ensure({ len <= 4096 }, { error.TooLong })").items[0]
        assert isinstance(it, ast.MacroItem)
        # Phase 4f (decisions D-181): a whole `{ ... }` argument is a raw
        # group, with its block parse kept for sema's block reading.
        self.assertEqual(sexp(it.expr), "(call ensure (rawgroup 3) (rawgroup 3))")
        assert isinstance(it.expr, ast.Call) and isinstance(it.expr.args[0], ast.RawGroup)
        self.assertEqual(sexp(it.expr.args[0].block), "(block (tail (<= len 4096)))")
        self.assertEqual(sexp(it.expr.args[1].block), "(block (tail (. error TooLong)))")
        mod, diags = parse_text("foo\nfn ok() {}")
        self.assertEqual(codes(diags), [("S008", 1)])
        self.assertEqual(len(mod.items), 1)


class TypeDecls(unittest.TestCase):
    def test_struct(self):
        self.assertEqual(
            E("struct { x: i32, pub y: *mut T, }"),
            "(struct (field x i32) (field y pub (*mut T)))",
        )
        self.assertEqual(E("struct {}"), "(struct)")
        self.assertEqual(
            E("linear struct { fd: i32,\n const Self = @This()\n pub fn close(self: Self) void {}\n pub const K = 1 }"),
            "(linear-struct (field fd i32) (const Self _ (@This)) "
            "(fn close pub (params (self Self)) void (block)) (const K pub _ 1))",
        )
        st = expr("struct { a: u8, b: struct { c: u8 } }")
        assert isinstance(st, ast.StructType)
        self.assertFalse(st.is_linear)
        self.assertEqual([f.name for f in st.fields], ["a", "b"])
        self.assertEqual(st.fields[1].name_span.start, 16)

    def test_enum(self):
        self.assertEqual(
            E("enum { Ok(T), Err(E), None }"),
            "(enum (variant Ok T) (variant Err E) (variant None))",
        )
        self.assertEqual(
            E("enum(u8) { Red, Green, Blue, }"),
            "(enum (tag u8) (variant Red) (variant Green) (variant Blue))",
        )
        self.assertEqual(
            E("linear enum { A(Ticket), B }"),
            "(linear-enum (variant A Ticket) (variant B))",
        )
        self.assertEqual(
            E("enum { Pair(u8, u16), One((u8, u8)),\n pub fn f() {} }"),
            "(enum (variant Pair (tuple u8 u16)) (variant One (tuple u8 u8)) (fn f pub (params) _ (block)))",
        )

    def test_union(self):
        self.assertEqual(E("union { a: u32, b: f32 }"), "(union (field a u32) (field b f32))")
        mod, diags = parse_text("const U = linear union { a: u32 }")
        self.assertEqual([c for c, _ in codes(diags)], ["S001"])

    def test_member_errors_recover(self):
        mod, diags = parse_text("const S = struct {\n  a i32,\n  b: u8,\n  c: u8\n  d: u8,\n}\nfn ok() {}")
        self.assertEqual(codes(diags), [("S001", 2), ("S001", 5)])
        self.assertEqual(len(mod.items), 2)


# ---------------------------------------------------------------------------
# Statements


class Statements(unittest.TestCase):
    def test_let_var(self):
        self.assertEqual(body(self, "let x = 1"), "(block (let x _ 1))")
        self.assertEqual(body(self, "let x: u8 = 1"), "(block (let x u8 1))")
        self.assertEqual(body(self, "let _ = f()"), "(block (let _ _ (call f)))")
        self.assertEqual(
            body(self, "let Ticket { id } = self"),
            "(block (let (structpat Ticket (id id)) _ self))",
        )
        self.assertEqual(body(self, "let (a, b) = t"), "(block (let (tuplepat a b) _ t))")
        self.assertEqual(body(self, "var sum: u64 = 0"), "(block (var sum u64 0))")
        self.assertEqual(body(self, "var s = stream"), "(block (var s _ stream))")

    def test_assignments(self):
        for op in ["=", "+=", "-=", "*=", "&=", "|=", "^="]:
            with self.subTest(op=op):
                self.assertEqual(body(self, f"x.f {op} 1"), f"(block ({op} (. x f) 1))")
        self.assertEqual(body(self, "*p = 5"), "(block (= (* p) 5))")
        self.assertEqual(body(self, "_ = f(&mut s)"), "(block (= _ (call f (&mut s))))")
        self.assertEqual(body(self, "a[i] = b[j]"), "(block (= (index a i) (index b j)))")

    def test_defer_and_const_stmt(self):
        self.assertEqual(body(self, "defer { log(1) }"), "(block (defer (block (tail (call log 1)))))")
        self.assertEqual(body(self, "const K = 3\nK"), "(block (const K _ 3) (tail K))")
        blk = parse_ok(self, "fn f() { const K = 3 }").items[0].body
        assert blk is not None
        self.assertIsInstance(blk.stmts[0], ast.ConstStmt)

    def test_tail_expression(self):
        self.assertEqual(body(self, "a()\nb()"), "(block (call a) (tail (call b)))")
        self.assertEqual(body(self, "a()\nlet x = 1"), "(block (call a) (let x _ 1))")
        self.assertEqual(body(self, "x = 1"), "(block (= x 1))")
        self.assertEqual(body(self, ""), "(block)")
        blk = parse_ok(self, "fn f() i32 {\n  let a = 1\n  a\n}").items[0].body
        assert blk is not None
        self.assertEqual(len(blk.stmts), 1)
        self.assertIsInstance(blk.tail, ast.Name)

    def test_block_spans(self):
        src = "fn f() {\n  let x = {\n    1\n  }\n}"
        fn = parse_ok(self, src).items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        b = fn.body
        self.assertEqual((b.span.start, b.span.end), (7, len(src)))
        self.assertEqual((b.end_span.line, b.end_span.col, b.end_span.end - b.end_span.start), (5, 1, 1))
        inner = b.stmts[0]
        assert isinstance(inner, ast.Let) and isinstance(inner.value, ast.Block)
        self.assertEqual((inner.value.end_span.line, inner.value.end_span.col), (4, 3))
        self.assertEqual((inner.span.line, inner.span.col), (2, 3))
        self.assertEqual(inner.span.end, inner.value.end_span.end)

    def test_semicolon_is_error(self):
        mod, diags = parse_text("fn f() { let x = 1; }")
        self.assertEqual(codes(diags), [("S001", 1)])

    def test_nested_fn_rejected(self):
        mod, diags = parse_text("fn f() {\n  fn g() {}\n  let ok = 1\n}")
        self.assertEqual(codes(diags), [("S008", 2)])
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        self.assertEqual(sexp(fn.body), "(block (let ok _ 1))")


# ---------------------------------------------------------------------------
# Expressions


class Precedence(unittest.TestCase):
    def test_spec_table(self):
        cases = [
            ("a + b * c", "(+ a (* b c))"),
            ("a * b + c", "(+ (* a b) c)"),
            ("a - b - c", "(- (- a b) c)"),
            ("a / b % c", "(% (/ a b) c)"),
            ("a +% b *% c -% d", "(-% (+% a (*% b c)) d)"),
            ("a << 1 + 2", "(<< a (+ 1 2))"),
            ("a & b << c", "(& a (<< b c))"),
            ("a ^ b & c", "(^ a (& b c))"),
            ("a | b ^ c", "(| a (^ b c))"),
            ("a == b | c", "(== a (| b c))"),
            ("byte & 0x80 == 0", "(== (& byte 128) 0)"),
            ("a and b == c", "(and a (== b c))"),
            ("a or b and c", "(or a (and b c))"),
            ("a and b or c and d", "(or (and a b) (and c d))"),
            ("not a and b", "(and (not a) b)"),
            ("-a * b", "(* (- a) b)"),
            ("a != b", "(!= a b)"),
            ("a <= b or a >= c", "(or (<= a b) (>= a c))"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(E(text), want)

    def test_cast_d021(self):
        self.assertEqual(E("x as u64"), "(as x u64)")
        self.assertEqual(E("a * b as u64"), "(* a (as b u64))")
        self.assertEqual(E("-x as i64"), "(as (- x) i64)")
        self.assertEqual(E("x as u32 << 2"), "(<< (as x u32) 2)")
        self.assertEqual(E("x as u32 as u64"), "(as (as x u32) u64)")
        self.assertEqual(E("((b & 0x7f) as u32) << (i * 7)"), "(<< (paren (as (paren (& b 127)) u32)) (paren (* i 7)))")
        self.assertEqual(E("x as ?u8"), "(as x (optional u8))")

    def test_range_lowest(self):
        self.assertEqual(E("0..n"), "(.. 0 n)")
        self.assertEqual(E("a + 1..b or c"), "(.. (+ a 1) (or b c))")
        mod, diags = parse_text("fn f() { a..b..c }")
        self.assertEqual(codes(diags), [("S001", 1)])

    def test_array_repetition(self):
        self.assertEqual(E("[0] ** 4096"), "(** (array 0) 4096)")
        self.assertEqual(E("[1, 2] ** n + 1"), "(+ (** (array 1 2) n) 1)")

    def test_error_union(self):
        self.assertEqual(E("E!T"), "(errunion E T)")
        self.assertEqual(E("!T"), "(errunion _ T)")
        self.assertEqual(E("ProtoError!i32"), "(errunion ProtoError i32)")
        self.assertEqual(E("(AllocError, T)!void"), "(errunion (tuple AllocError T) void)")
        self.assertEqual(E("std.io.Error!?u8"), "(errunion (. (. std io) Error) (optional u8))")
        self.assertEqual(E("a != b"), "(!= a b)")

    def test_comparison_chaining_s007(self):
        for text in ["0 < x < 10", "a == b == c", "a < b >= c"]:
            with self.subTest(text=text):
                mod, diags = parse_text("fn f() bool {\n  " + text + "\n}")
                self.assertEqual(codes(diags), [("S007", 2)])
                d = diags.items[0]
                # reported at the second comparison operator
                self.assertEqual(d.span.col, 3 + text.rindex(" ", 0, text.rindex(" ")) + 1)
        # parenthesized is fine
        self.assertEqual(E("(a < b) == c"), "(== (paren (< a b)) c)")


class Prefix(unittest.TestCase):
    def test_prefix_ops(self):
        cases = [
            ("-x", "(- x)"), ("not x", "(not x)"), ("~x", "(~ x)"), ("&x", "(& x)"),
            ("&mut x", "(&mut x)"), ("*p", "(* p)"), ("try f()", "(try (call f))"),
            ("- - x", "(- (- x))"), ("&mut *r", "(&mut (* r))"), ("**p", "(* (* p))"),
            ("not not a", "(not (not a))"), ("-x.y", "(- (. x y))"), ("&a[0]", "(& (index a 0))"),
            ("try a + b", "(+ (try a) b)"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(E(text), want)

    def test_type_prefixes(self):
        cases = [
            ("*mut T", "(*mut T)"), ("*u8", "(* u8)"), ("?T", "(optional T)"), ("?*mut u8", "(optional (*mut u8))"),
            ("[4096]u8", "(arraytype 4096 u8)"), ("[N][M]T", "(arraytype N (arraytype M T))"),
            ("[]T", "(slicetype T)"), ("[]mut u8", "(slicetype mut u8)"), ("[]*u8", "(slicetype (* u8))"),
            ("&[]u8", "(& (slicetype u8))"), ("&mut Self", "(&mut Self)"), ("**mut T", "(* (*mut T))"),
            ("fn(i32, i32) i32", "(fntype (params i32 i32) i32)"), ("fn() void", "(fntype (params) void)"),
            ("fn(*u8, ...) i32", "(fntype (params (* u8) ...) i32)"), ("fn(i32)", "(fntype (params i32) _)"),
            ('extern "c" fn(i32) void', "(fntype extern-c (params i32) void)"),
            ("fn() !void", "(fntype (params) (errunion _ void))"),
            ("[2](i32, i32)", "(arraytype 2 (tuple i32 i32))"), ("?[]u8", "(optional (slicetype u8))"),
            ("thread.JoinHandle(void)", "(call (. thread JoinHandle) void)"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(E(text), want)
        pt = expr("*mut T")
        assert isinstance(pt, ast.PtrType)
        self.assertTrue(pt.mut)

    def test_tuples_and_parens(self):
        self.assertEqual(E("(a, b)"), "(tuple a b)")
        self.assertEqual(E("(a,)"), "(tuple a)")
        self.assertEqual(E("(a, b, c,)"), "(tuple a b c)")
        self.assertEqual(E("(a)"), "(paren a)")
        self.assertEqual(E("((a))"), "(paren (paren a))")
        mod, diags = parse_text("fn f() { () }")
        self.assertEqual(codes(diags), [("S001", 1)])

    def test_literals(self):
        self.assertEqual(E("5u8"), "5u8")
        self.assertEqual(E("1.5"), "1.5")
        self.assertEqual(E('"hi\\n"'), '"hi\\n"')
        self.assertEqual(E("'a'"), "(char 97)")
        self.assertEqual(E("b'a'"), "(byte 97)")
        self.assertEqual(E("true"), "true")
        self.assertEqual(E("false"), "false")
        self.assertEqual(E("null"), "null")
        self.assertEqual(E("{}"), "(block)")
        self.assertEqual(E("[]"), "(array)")
        self.assertEqual(E("[1, 2, 3,]"), "(array 1 2 3)")
        self.assertEqual(E("[x,]"), "(array x)")
        lit = expr("0xffu8")
        assert isinstance(lit, ast.IntLit)
        self.assertEqual((lit.value, lit.suffix), (255, "u8"))
        s = expr("\\\\a\n\\\\b")
        assert isinstance(s, ast.StrLit)
        self.assertTrue(s.is_raw)
        self.assertEqual(s.value, b"a\nb")


class Postfix(unittest.TestCase):
    def test_postfix(self):
        cases = [
            ("f()", "(call f)"), ("f(a, b,)", "(call f a b)"), ("a.b.c", "(. (. a b) c)"),
            ("t.0", "(. t 0)"), ("t.0.1", "(. (. t 0) 1)"), ("xs[i]", "(index xs i)"),
            ("buf[0..n]", "(slice buf 0 n)"), ("xs[..n]", "(slice xs _ n)"), ("xs[a..]", "(slice xs a _)"),
            ("xs[..]", "(slice xs _ _)"), ("f()?", "(? (call f))"), ("r.read_u8()?", "(? (call (. r read_u8)))"),
            ("a.b(c)[d].e?", "(? (. (index (call (. a b) c) d) e))"), ("T.linear", "(. T linear)"),
            ("x.type", "(. x type)"), ("f()()", "(call (call f))"), ("xs[i + 1..j]", "(slice xs (+ i 1) j)"),
            ("Ok({})", "(call Ok (rawgroup 0))"),  # a raw group, read as a block by sema (D-181)
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(E(text), want)

    def test_field_spans(self):
        e = expr("abc.def")
        assert isinstance(e, ast.Field)
        self.assertEqual((e.name_span.start, e.name_span.end), (4, 7))
        self.assertEqual((e.span.start, e.span.end), (0, 7))
        c = expr("f(x)")
        self.assertEqual((c.span.start, c.span.end), (0, 4))

    def test_struct_literals(self):
        cases = [
            ("T { a: x, b }", "(structlit T (a x) (b b))"),
            ("Self { items: null_ptr(T), len: 0, cap: 0 }", "(structlit Self (items (call null_ptr T)) (len 0) (cap 0))"),
            ("Ticket { id: id }", "(structlit Ticket (id id))"),
            ("Empty {}", "(structlit Empty)"),
            ("net.Addr { port: 1, }", "(structlit (. net Addr) (port 1))"),
            ("Pair(u8, u8) { first: 1, second: 2 }", "(structlit (call Pair u8 u8) (first 1) (second 2))"),
            ("@This() { a: 1 }", "(structlit (@This) (a 1))"),
            ("T { a: U { b: 1 } }", "(structlit T (a (structlit U (b 1))))"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(E(text), want)
        sl = expr("T { a: x, b }")
        assert isinstance(sl, ast.StructLit)
        self.assertEqual(sl.fields[1].name_span.start, 10)
        self.assertEqual(sl.fields[1].value.span.start, 10)

    def test_no_struct_literal_in_heads(self):
        self.assertEqual(E("if x { a }"), "(if x (block (tail a)))")
        self.assertEqual(E("while x { a }"), "(while x (block (tail a)))")
        self.assertEqual(E("for x in xs { a }"), "(for x xs (block (tail a)))")
        self.assertEqual(E("match x { _ => 1 }"), "(match x (arm _ 1))")
        self.assertEqual(E("if a == S { s }"), "(if (== a S) (block (tail s)))")
        # parenthesized struct literal in a head is fine
        self.assertEqual(
            E("if (S { a: 1 }).a == 1 { b }"),
            "(if (== (. (paren (structlit S (a 1))) a) 1) (block (tail b)))",
        )
        self.assertEqual(E("if f(S { a: 1 }) {}"), "(if (call f (structlit S (a 1))) (block))")
        # a struct literal written directly in an if head is a syntax error
        mod, diags = parse_text("fn f() {\n  if x == S { a: 1 } {}\n}")
        self.assertEqual([c for c, _ in codes(diags)], ["S001"])

    def test_struct_literal_lookahead(self):
        # `{` not followed by a field list is not a struct literal (D-039):
        # it starts a block of its own, on the same line too (a paren-less
        # macro call needs the struct-literal shape, decisions D-190)
        self.assertEqual(body(self, "x { 1 }"), "(block x (tail (block (tail 1))))")
        self.assertEqual(body(self, "x\n{ 1 }"), "(block x (tail (block (tail 1))))")


class ControlFlow(unittest.TestCase):
    def test_if(self):
        self.assertEqual(E("if a { 1 } else { 2 }"), "(if a (block (tail 1)) (block (tail 2)))")
        self.assertEqual(
            E("if a { 1 } else if b { 2 } else { 3 }"),
            "(if a (block (tail 1)) (if b (block (tail 2)) (block (tail 3))))",
        )
        self.assertEqual(E("if a {\n 1\n}\nelse {\n 2\n}"), "(if a (block (tail 1)) (block (tail 2)))")
        e = expr("comptime if T.linear { @compile_error(\"x\") } else if B {}")
        assert isinstance(e, ast.If)
        self.assertTrue(e.is_comptime)
        assert isinstance(e.else_, ast.If)
        self.assertTrue(e.else_.is_comptime)
        self.assertEqual(sexp(e), "(comptime-if (. T linear) (block (tail (@compile_error \"x\"))) (comptime-if B (block)))")
        self.assertEqual(E("comptime if not T.kind_of.is_numeric() {}"), "(comptime-if (not (call (. (. T kind_of) is_numeric))) (block))")

    def test_loops(self):
        self.assertEqual(E("while i < n { i = i +% 1 }"), "(while (< i n) (block (= i (+% i 1))))")
        self.assertEqual(E("for (i, x) in xs.enumerate() {}"), "(for (tuplepat i x) (call (. xs enumerate)) (block))")
        self.assertEqual(E("for i in 0..5 {}"), "(for i (.. 0 5) (block))")
        self.assertEqual(E("comptime for f in T.fields {}"), "(comptime-for f (. T fields) (block))")
        self.assertEqual(E("inline for f in T.fields {}"), "(comptime-for f (. T fields) (block))")
        self.assertEqual(E("loop { break }"), "(loop (block (tail (break))))")
        self.assertEqual(E("loop { break 5 }"), "(loop (block (tail (break 5))))")
        self.assertEqual(E("loop { continue }"), "(loop (block (tail (continue))))")
        self.assertEqual(body(self, "inline for x in xs {}"), "(block (tail (comptime-for x xs (block))))")

    def test_return(self):
        self.assertEqual(E("return"), "(return)")
        self.assertEqual(E("return 1 + 2"), "(return (+ 1 2))")
        self.assertEqual(E("return Err((e, x))"), "(return (call Err (tuple e x)))")
        self.assertEqual(body(self, "if flag { return 0 }\nt.redeem()"),
                         "(block (if flag (block (tail (return 0)))) (tail (call (. t redeem))))")
        # D-038: the operand of return/break must start on the same line
        self.assertEqual(body(self, "return\nfoo()"), "(block (return) (tail (call foo)))")
        self.assertEqual(body(self, "loop { break\n}"), "(block (tail (loop (block (tail (break))))))")
        self.assertEqual(body(self, "return {}"), "(block (tail (return (block))))")

    def test_match(self):
        src = (
            "match x {\n"
            "  _ => 0,\n"
            "  n => n,\n"
            "  0 => 1,\n"
            "  -1 => 2,\n"
            "  'a' => 3,\n"
            "  \"s\" => 4,\n"
            "  true => 5,\n"
            "  Some(v) => v,\n"
            "  Err((e, s)) => e,\n"
            "  Color.Red => 6,\n"
            "  .Green => 7,\n"
            "  .Wrap(y) => y,\n"
            "  Point { x: 0, y } => y,\n"
            "  P { a, .. } => a,\n"
            "  (p, q) => p,\n"
            "  Ok(0) | Err(_) => 8,\n"
            "  V(a, b) => a,\n"
            "  Ok(n) => { n }\n"
            "  Err(e) => return Err(e),\n"
            "}"
        )
        m = expr(src)
        assert isinstance(m, ast.Match)
        pats = [sexp(a.pattern) for a in m.arms]
        self.assertEqual(
            pats,
            [
                "_", "n", "0", "-1", "(char 97)", '"s"', "true", "(enumpat Some v)",
                "(enumpat Err (tuplepat e s))", "(enumpat (. Color Red))", "(enumpat .Green)",
                "(enumpat .Wrap y)", "(structpat Point (x 0) (y y))", "(structpat P (a a) ..)",
                "(tuplepat p q)", "(| (enumpat Ok 0) (enumpat Err _))", "(enumpat V (tuplepat a b))",
                "(enumpat Ok n)", "(enumpat Err e)",
            ],
        )
        self.assertIsInstance(m.arms[0].pattern, ast.WildPat)
        self.assertIsInstance(m.arms[1].pattern, ast.BindPat)
        neg = m.arms[3].pattern
        assert isinstance(neg, ast.LitPat) and isinstance(neg.value, ast.IntLit)
        self.assertEqual(neg.value.value, -1)
        sp = m.arms[12].pattern
        assert isinstance(sp, ast.StructPat)
        self.assertEqual([f.name for f in sp.fields], ["x", "y"])
        self.assertIsInstance(sp.fields[1].pattern, ast.BindPat)
        self.assertEqual(sexp(m.arms[18].body), "(return (call Err e))")
        # arm spans run from pattern to body
        a = m.arms[7]
        self.assertEqual(src[a.span.start : a.span.end], "Some(v) => v")

    def test_match_arm_comma_required_for_non_block(self):
        mod, diags = parse_text("fn f() {\n  match x {\n    A => 1\n    B => 2,\n  }\n}")
        self.assertEqual(codes(diags), [("S001", 4)])

    def test_unsafe_comptime_blocks(self):
        self.assertEqual(E("unsafe { puts(s) }"), "(unsafe-block (tail (call puts s)))")
        self.assertEqual(E("comptime { 1 }"), "(comptime-block (tail 1))")
        b = expr("unsafe { x }")
        assert isinstance(b, ast.Block)
        self.assertTrue(b.is_unsafe)
        self.assertEqual(b.span.start, 0)
        # D-040: `comptime expr` == `comptime { expr }`
        c = expr("comptime assert_free(T)")
        assert isinstance(c, ast.Block)
        self.assertTrue(c.is_comptime)
        self.assertEqual(sexp(c), "(comptime-block (tail (call assert_free T)))")

    def test_closures(self):
        self.assertEqual(
            E("fn |stream| () void { echo(stream) }"),
            "(closure (captures stream) (params) void (block (tail (call echo stream))))",
        )
        self.assertEqual(
            E("fn |x, &y, &mut z| (a: T, b: u8) R { a }"),
            "(closure (captures x &y &mut z) (params (a T) (b u8)) R (block (tail a)))",
        )
        self.assertEqual(E("fn || () {}"), "(closure (captures) (params) _ (block))")
        c = expr("fn |x, &y, &mut z| () {}")
        assert isinstance(c, ast.Closure)
        self.assertEqual([(k.name, k.mode) for k in c.captures], [("x", "move"), ("y", "ref"), ("z", "mut")])
        self.assertEqual(c.captures[2].span.end - c.captures[2].span.start, len("&mut z"))

    def test_quote(self):
        # A template (phase 4e, decisions D-172): tokens, groups, splices.
        q = expr("quote { if not ($cond) { return Err($err) } }")
        assert isinstance(q, ast.Quote)
        self.assertEqual(E("quote { if not ($cond) { return Err($err) } }"),
                         "(quote if not (Paren ($ cond)) (Brace return Err (Paren ($ err))))")
        g = q.parts[2]
        assert isinstance(g, ast.QuoteGroup)
        self.assertEqual((g.delim, g.open_tok.text, g.close_tok.text), ("Paren", "(", ")"))
        sp = g.parts[0]
        assert isinstance(sp, ast.QuoteSplice) and isinstance(sp.expr, ast.Name)
        self.assertEqual(sp.expr.ident, "cond")
        self.assertEqual(sp.span.end - sp.span.start, len("$cond"))
        # `\}` is a plain (escaped) brace token, never a group delimiter.
        q2 = expr("quote { a \\} b }")
        assert isinstance(q2, ast.Quote)
        self.assertEqual([p.tok.text for p in q2.parts], ["a", "\\}", "b"])
        self.assertTrue(q2.parts[1].tok.escaped)

    def test_quote_template(self):
        # `$$` is one literal `$`; paths are greedy over `.IDENT` / `.INT`;
        # `$ x` is `$x`; strings are opaque (no splicing inside).
        self.assertEqual(E("quote { $$x }"), "(quote $ x)")
        self.assertEqual(E("quote { $ x }"), "(quote ($ x))")
        self.assertEqual(E("quote { $a.b.0 c }"), "(quote ($ (. (. a b) 0)) c)")
        self.assertEqual(E("quote { $a.$b }"), "(quote ($ a) . ($ b))")
        self.assertEqual(E("quote { ($e).name }"), "(quote (Paren ($ e)) . name)")
        self.assertEqual(E('quote { "$x" }'), '(quote "\\"$x\\"")')
        self.assertEqual(E("quote { $( $f.name : $f.ty, )* }"),
                         "(quote ($* ($ (. f name)) : ($ (. f ty)) ,))")
        self.assertEqual(E("quote { $( a $( $xs )* )* }"), "(quote ($* a ($* ($ xs))))")
        self.assertEqual(E("quote { [x] {} }"), "(quote (Bracket x) (Brace))")
        # a nested `quote` is not special: `$$x` makes the inner splice
        self.assertEqual(E("quote { quote { $$x } }"), "(quote quote (Brace $ x))")
        r = expr("quote { $( x )* }")
        assert isinstance(r, ast.Quote)
        rep = r.parts[0]
        assert isinstance(rep, ast.QuoteRepeat)
        self.assertEqual(rep.open_span.end - rep.open_span.start, 2)
        self.assertEqual(rep.close_span.end - rep.close_span.start, 2)

    def test_quote_errors(self):
        # `$` before a keyword, a literal or the end of the quote, and
        # `$( ... )` without `*`: S001 at the `$` (D-172).
        for src, col in (("fn f() { quote { $true } }", 18), ("fn f() { quote { $5 } }", 18),
                         ("fn f() { quote { a $ } }", 20), ("fn f() { quote { $(a) b } }", 18),
                         ('fn f() { quote { $"s" } }', 18)):
            mod, diags = parse_text(src)
            self.assertEqual(codes(diags), [("S001", 1)], src)
            self.assertEqual(diags.items[0].span.col, col, src)
            self.assertIn("$$", diags.items[0].help or "", src)
        # an unbalanced `(` / `[`: S005 at it; a stray closer: S001 at it
        mod, diags = parse_text("fn f() { quote { a ( b } }")
        self.assertEqual(codes(diags), [("S005", 1)])
        self.assertEqual(diags.items[0].span.col, 20)
        mod, diags = parse_text("fn f() { quote { [ } }")
        self.assertEqual(codes(diags), [("S005", 1)])
        mod, diags = parse_text("fn f() { quote { a ) } }")
        self.assertEqual(codes(diags), [("S001", 1)])
        self.assertEqual(diags.items[0].span.col, 20)
        # a stray closer that closes something outside the quote is still stray
        mod, diags = parse_text("fn f() { g(quote { ] }) }")
        self.assertEqual(codes(diags), [("S001", 1)])
        # an invalid character is S006 as anywhere
        mod, diags = parse_text("fn f() { quote { a # b } }")
        self.assertEqual(codes(diags), [("S006", 1)])

    def test_parse_fragment(self):
        from charmi0.parser import parse_fragment
        from charmi0.diagnostics import Span
        from charmi0.lexer import Token

        def frag(text: str, kind: str) -> tuple[object, Diagnostics]:
            src = SourceFile("<f>", text)
            d = Diagnostics()
            toks = lex(src, d)
            return parse_fragment(src, toks, kind, d), d

        n, d = frag("a + b * 2", "Expr")
        self.assertEqual(sexp(n), "(+ a (* b 2))")
        n, d = frag("P { x: 1 }", "Expr")  # struct literals allowed
        self.assertEqual(sexp(n), "(structlit P (x 1))")
        n, d = frag("let x = 1", "Stmt")
        self.assertEqual(sexp(n), "(let x _ 1)")
        n, d = frag("{ a }", "Block")
        self.assertEqual(sexp(n), "(block (tail a))")
        n, d = frag("fn f() {}", "Item")
        self.assertEqual(sexp(n), "(fn f (params) _ (block))")
        n, d = frag("?[]u8", "Type")
        self.assertEqual(sexp(n), "(optional (slicetype u8))")
        n, d = frag("Some(x)", "Pattern")
        self.assertEqual(sexp(n), "(enumpat Some x)")
        # every token must be consumed: the first extra one is S001
        n, d = frag("a b", "Expr")
        self.assertIsNone(n)
        self.assertEqual(codes(d), [("S001", 1)])
        self.assertEqual(d.items[0].span.col, 3)
        n, d = frag("a", "Block")
        self.assertIsNone(n)
        n, d = frag("", "Stmt")
        self.assertIsNone(n)
        self.assertEqual(len(d.items), 1)

    def test_builtins_and_dot_names(self):
        self.assertEqual(E("@This()"), "(@This)")
        self.assertEqual(E("@compile_error(\"no\")"), '(@compile_error "no")')
        self.assertEqual(E("@set_eval_quota(10, a = 1)"), "(@set_eval_quota 10 (= a 1))")
        self.assertEqual(E(".Expr"), ".Expr")
        self.assertEqual(E("Ast(.Expr)"), "(call Ast .Expr)")
        self.assertEqual(E("fmt(\"{} {}\", a, b,)"), '(call fmt "{} {}" a b)')
        self.assertEqual(E(".Some(1)"), "(call .Some 1)")
        bc = expr("@bit_cast(x)")
        assert isinstance(bc, ast.BuiltinCall)
        self.assertEqual(bc.name, "bit_cast")
        mod, diags = parse_text("fn f() { @This }")
        self.assertEqual([c for c, _ in codes(diags)], ["S001"])


# ---------------------------------------------------------------------------
# Newline rules (D-002, D-038)


class NewlineRules(unittest.TestCase):
    def test_paren_bracket_on_new_line_start_statement(self):
        self.assertEqual(body(self, "let a = b\n(x)"), "(block (let a _ b) (tail (paren x)))")
        self.assertEqual(body(self, "let a = b\n(x, y) = t"), "(block (let a _ b) (= (tuple x y) t))")
        self.assertEqual(body(self, "let a = b\n[1, 2]"), "(block (let a _ b) (tail (array 1 2)))")
        self.assertEqual(body(self, "let a = b(1)\n[2]"), "(block (let a _ (call b 1)) (tail (array 2)))")

    def test_brace_on_new_line_is_not_struct_literal(self):
        mod, diags = parse_text("fn f() {\n  let a = b\n  { c }\n}")
        self.assertEqual(codes(diags), [])
        blk = mod.items[0].body
        assert blk is not None
        self.assertEqual(sexp(blk), "(block (let a _ b) (tail (block (tail c))))")

    def test_minus_star_amp_on_new_line_start_statement(self):
        self.assertEqual(body(self, "let a = b\n-c"), "(block (let a _ b) (tail (- c)))")
        self.assertEqual(body(self, "let a = b\n*p = 5"), "(block (let a _ b) (= (* p) 5))")
        self.assertEqual(body(self, "let a = b\n&x"), "(block (let a _ b) (tail (& x)))")
        self.assertEqual(body(self, "let a = b\n**p = 1"), "(block (let a _ b) (= (* (* p)) 1))")
        # operator at the end of the line continues
        self.assertEqual(body(self, "let a = b -\n c"), "(block (let a _ (- b c)))")
        self.assertEqual(body(self, "let a = b *\n c"), "(block (let a _ (* b c)))")

    def test_other_operators_continue(self):
        self.assertEqual(body(self, "let a = b\n + c"), "(block (let a _ (+ b c)))")
        self.assertEqual(body(self, "let a = b\n  or c"), "(block (let a _ (or b c)))")
        self.assertEqual(body(self, "let a = x\n  .foo()\n  .bar"),
                         "(block (let a _ (. line-start (call (. line-start x foo)) bar)))")
        self.assertEqual(body(self, "let a = f()\n  ?"), "(block (let a _ (? (call f))))")
        self.assertEqual(body(self, "let a = x\n as u8"), "(block (let a _ (as x u8)))")

    def test_newlines_insignificant_inside_parens_d024(self):
        self.assertEqual(body(self, "let a = (b\n - c)"), "(block (let a _ (paren (- b c))))")
        self.assertEqual(body(self, "f(a,\n  -b,\n  c\n  * d)"), "(block (tail (call f a (- b) (* c d))))")
        self.assertEqual(body(self, "let a = xs[i\n  - 1]"), "(block (let a _ (index xs (- i 1))))")
        # but inside a block inside parens they matter again
        self.assertEqual(
            body(self, "f(fn || () {\n  a\n  -b\n})"),
            "(block (tail (call f (closure (captures) (params) _ (block a (tail (- b)))))))",
        )

    def test_array_type_requires_same_line(self):
        self.assertEqual(body(self, "let a = [1]\nfoo()"), "(block (let a _ (array 1)) (tail (call foo)))")


# ---------------------------------------------------------------------------
# Errors and recovery


class ErrorRecovery(unittest.TestCase):
    def test_no_duplicate_error_at_one_span(self):
        # An operator at the end of the file: the recovery resumed at the
        # token it failed on and reported the same S001 twice (5.2 review).
        for tail in ("+", "+  // c"):
            _, diags = parse_text("fn f(x: i32, b: i32) i32 {\n    x + // c\n        " + tail)
            self.assertEqual(sorted(codes(diags)), [("S001", 3), ("S005", 1)], diags.render("short"))

    def test_s001_span_is_offending_token(self):
        mod, diags = parse_text("fn add(a: i32 b: i32) i32 {\n  a +% b\n}\nfn ok() {}")
        self.assertEqual(codes(diags), [("S001", 1)])
        d = diags.items[0]
        self.assertEqual((d.span.col, d.span.end - d.span.start), (15, 1))
        self.assertIn("found identifier `b`", d.message)
        self.assertEqual([it.name for it in mod.items if isinstance(it, ast.FnDecl)], ["ok"])

    def test_s005_points_at_unclosed_delimiter_d028(self):
        mod, diags = parse_text("fn main() i32 {\n  let x = 1\n  if x == 1 {\n    0\n  }\n")
        self.assertEqual(codes(diags), [("S005", 1)])
        d = diags.items[0]
        self.assertEqual(d.span.col, 15)
        self.assertEqual(len(d.secondary), 1)
        self.assertEqual(d.secondary[0].span.start, len("fn main() i32 {\n  let x = 1\n  if x == 1 {\n    0\n  }\n"))
        # unclosed paren in the middle of an expression
        mod, diags = parse_text("fn f() {\n  foo(1,\n")
        self.assertEqual(codes(diags), [("S005", 2)])
        # nothing open at all
        mod, diags = parse_text("const X =")
        self.assertEqual(codes(diags), [("S005", 1)])
        mod, diags = parse_text("fn f() { quote { a b ")
        self.assertEqual(codes(diags), [("S005", 1)])
        self.assertEqual(diags.items[0].span.col, 16)

    def test_statement_recovery(self):
        src = "fn f() {\n  let x = )\n  let y = 2\n  let z = = 3\n  y\n}\nfn g() {}"
        mod, diags = parse_text(src)
        self.assertEqual(codes(diags), [("S001", 2), ("S001", 4)])
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        self.assertEqual(sexp(fn.body), "(block (let y _ 2) (tail y))")
        self.assertEqual(len(mod.items), 2)

    def test_multiline_statement_recovery_skips_balanced_groups(self):
        src = "fn f() {\n  foo(a b,\n      c)\n  let ok = 1\n}"
        mod, diags = parse_text(src)
        self.assertEqual(codes(diags), [("S001", 2)])
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        self.assertEqual(sexp(fn.body), "(block (let ok _ 1))")

    def test_item_recovery(self):
        src = "let x = 1\nfn a() {}\n}\nfn b( {}\nfn c() {}"
        mod, diags = parse_text(src)
        self.assertEqual(codes(diags), [("S008", 1), ("S001", 3), ("S001", 4)])
        self.assertEqual([it.name for it in mod.items if isinstance(it, ast.FnDecl)], ["a", "c"])

    def test_match_arm_recovery(self):
        src = "fn f() {\n  match x {\n    A => foo(1 2),\n    B => 2,\n    C => ,\n    D => 4,\n  }\n}"
        mod, diags = parse_text(src)
        self.assertEqual(codes(diags), [("S001", 3), ("S001", 5)])
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None and isinstance(fn.body.tail, ast.Match)
        self.assertEqual([sexp(a.pattern) for a in fn.body.tail.arms], ["B", "D"])

    def test_error_limit(self):
        src = "fn f() {\n" + ")\n" * 60 + "}"
        with self.assertRaises(TooManyErrors):
            parse_text(src)
        diags = Diagnostics()
        try:
            parse(SourceFile("t.charmi", src), diags)
        except TooManyErrors:
            pass
        self.assertEqual(len(diags.items), 50)

    def test_lexer_errors_flow_through(self):
        mod, diags = parse_text('fn f() {\n  let s = "abc\n  let t = 1 # 2\n  let u = )\n}')
        self.assertEqual(codes(diags), [("S002", 2), ("S006", 3), ("S001", 4)])
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        # the unterminated string still yields a StrLit; `1 # 2` lexes as `1 2`
        self.assertEqual(sexp(fn.body), '(block (let s _ "abc") (let t _ 1) (tail 2))')


# ---------------------------------------------------------------------------
# Spans


class Spans(unittest.TestCase):
    def test_node_spans_are_exact(self):
        src = "fn f(a: i32) i32 {\n    let v = a +% foo(b, c)\n    v\n}"
        fn = parse_ok(self, src).items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        self.assertEqual(src[fn.span.start : fn.span.end], src)
        self.assertEqual(src[fn.name_span.start : fn.name_span.end], "f")
        p = fn.params[0]
        self.assertEqual(src[p.span.start : p.span.end], "a: i32")
        self.assertEqual(src[p.name_span.start : p.name_span.end], "a")
        let = fn.body.stmts[0]
        assert isinstance(let, ast.Let)
        self.assertEqual(src[let.span.start : let.span.end], "let v = a +% foo(b, c)")
        b = let.value
        assert isinstance(b, ast.Binary) and b.op_span is not None
        self.assertEqual(src[b.span.start : b.span.end], "a +% foo(b, c)")
        self.assertEqual(src[b.op_span.start : b.op_span.end], "+%")
        self.assertEqual((b.op_span.line, b.op_span.col), (2, 15))
        call = b.rhs
        self.assertEqual(src[call.span.start : call.span.end], "foo(b, c)")
        self.assertEqual(src[let.pattern.span.start : let.pattern.span.end], "v")

    def test_many_spans(self):
        cases = [
            "-x", "&mut x", "*mut T", "x as u8", "f()?", "xs[1..2]", "T { a: 1 }", "(a, b)", "(a)",
            "[1, 2]", "[4]u8", "[]u8", "?T", "E!T", "!T", "fn(i32) i32", "if a { b } else { c }",
            "while a {}", "for x in y {}", "loop {}", "return 1", "break", "match a { _ => 1 }",
            "fn |x| () {}", "quote { a }", "@This()", "(a,)", ".A", "struct { a: u8 }", "enum { A }",
            "union { a: u8 }", "unsafe { a }", "comptime { a }", "a.b", "f(x)", "a + b * c",
        ]
        for text in cases:
            with self.subTest(text=text):
                e = expr(text)
                self.assertEqual((e.span.start, e.span.end), (0, len(text)))

    def test_var_and_name_spans(self):
        src = "fn f() {\n  var count: u8 = 0\n}"
        fn = parse_ok(self, src).items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        v = fn.body.stmts[0]
        assert isinstance(v, ast.Var)
        self.assertEqual(src[v.name_span.start : v.name_span.end], "count")
        c = parse_ok(self, "pub const LIMIT = 5").items[0]
        assert isinstance(c, ast.ConstDecl)
        self.assertEqual((c.name_span.start, c.name_span.end), (10, 15))
        self.assertEqual((c.span.start, c.span.end), (0, 19))

    def test_pattern_spans(self):
        src = "fn f() {\n  let Ticket { id, x: _ } = t\n}"
        fn = parse_ok(self, src).items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        let = fn.body.stmts[0]
        assert isinstance(let, ast.Let) and isinstance(let.pattern, ast.StructPat)
        sp = let.pattern
        self.assertEqual(src[sp.span.start : sp.span.end], "Ticket { id, x: _ }")
        self.assertEqual(src[sp.fields[0].name_span.start : sp.fields[0].name_span.end], "id")
        self.assertEqual(src[sp.fields[1].span.start : sp.fields[1].span.end], "x: _")
        self.assertEqual(src[sp.fields[1].pattern.span.start : sp.fields[1].pattern.span.end], "_")


# ---------------------------------------------------------------------------
# docs/spec.md code blocks


SPEC_SECTIONS = ["4.7", "6.3", "6.4", "7.2", "9.1", "9.2", "9.3", "9.4", "9.5", "9.6"]


def spec_code_blocks() -> list[tuple[str, int, str]]:
    """(section, first line number, code) for every fenced block in SPEC_SECTIONS."""
    with open(SPEC, "r", encoding="utf-8") as f:
        lines = f.read().split("\n")
    section = ""
    in_code = False
    buf: list[str] = []
    first = 0
    out: list[tuple[str, int, str]] = []
    for idx, line in enumerate(lines):
        if line.startswith("```"):
            if in_code:
                if section in SPEC_SECTIONS:
                    out.append((section, first, "\n".join(buf)))
                in_code = False
            else:
                in_code = True
                buf = []
                first = idx + 2
            continue
        if in_code:
            buf.append(line)
            continue
        if line.startswith("### "):
            section = line[4:].split(" ")[0]
        elif line.startswith("## "):
            section = ""
    return out


def adjust_spec_block(section: str, code: str) -> tuple[str, list[str]]:
    """Apply the documented skips/substitutions; returns (code, notes)."""
    notes: list[str] = []
    if section == "6.4":
        # Skip the raw brace-group DSL argument (`packet { ... \} ... }`): it
        # needs phase-4 raw-group lexing (spec 6.4 implementation notes).
        lines = code.split("\n")
        start = -1
        for i, line in enumerate(lines):
            if line.startswith("const Handshake = packet {"):
                start = i
        assert start >= 0, "6.4 DSL body not found"
        end = start
        while lines[end] != "}":
            end += 1
        code = "\n".join(lines[:start] + lines[end + 1 :])
        notes.append("skipped `const Handshake = packet { ... }` (raw brace-group DSL body, phase 4)")
    return code, notes


class SpecExamples(unittest.TestCase):
    def test_all_sections_present(self):
        found = []
        for section, _, _ in spec_code_blocks():
            if section not in found:
                found.append(section)
        self.assertEqual(found, SPEC_SECTIONS)

    def test_spec_code_blocks_parse(self):
        blocks = spec_code_blocks()
        self.assertGreaterEqual(len(blocks), len(SPEC_SECTIONS))
        for section, line, code in blocks:
            with self.subTest(section=section, line=line):
                code2, _ = adjust_spec_block(section, code)
                diags = Diagnostics()
                mod = parse(SourceFile(f"spec.md:{section}", code2), diags)
                self.assertEqual(diags.render("short"), "")
                self.assertGreater(len(mod.items) + len(mod.attrs), 0)

    def test_spec_block_shapes(self):
        by_section: dict[str, ast.Module] = {}
        for section, _, code in spec_code_blocks():
            code2, _ = adjust_spec_block(section, code)
            by_section[section] = parse(SourceFile(section, code2), Diagnostics())
        # 9.2: Ticket + ok/leaks/twice
        m = by_section["9.2"]
        self.assertEqual(
            [it.name for it in m.items if isinstance(it, (ast.FnDecl, ast.ConstDecl))],
            ["Ticket", "ok", "leaks", "twice"],
        )
        ticket = m.items[0]
        assert isinstance(ticket, ast.ConstDecl) and isinstance(ticket.value, ast.StructType)
        self.assertTrue(ticket.value.is_linear)
        self.assertEqual([d.name for d in ticket.value.decls if isinstance(d, ast.FnDecl)], ["new", "redeem"])
        # 7.2: extern block + two module-level @link directives
        m = by_section["7.2"]
        self.assertIsInstance(m.items[0], ast.ExternBlock)
        self.assertEqual([a.name for a in m.attrs], ["link", "link"])
        # 6.3: List returns a linear struct with Self const and 4 methods
        m = by_section["6.3"]
        fn = m.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        self.assertEqual(fn.body.stmts, [])
        ret = fn.body.tail
        assert isinstance(ret, ast.Return) and isinstance(ret.value, ast.StructType)
        st = ret.value
        self.assertTrue(st.is_linear)
        self.assertEqual([f.name for f in st.fields], ["items", "len", "cap", "alloc"])
        self.assertEqual(sexp(st.fields[0].ty), "(*mut T)")
        self.assertEqual(
            [d.name for d in st.decls if isinstance(d, (ast.FnDecl, ast.ConstDecl))],
            ["Self", "DISPOSABLE", "init", "try_push", "push", "clear", "deinit"],
        )
        push = st.decls[3]
        assert isinstance(push, ast.FnDecl)
        self.assertEqual(sexp(push.ret), "(errunion (tuple AllocError T) void)")
        # 9.4: comptime item at module level
        self.assertIsInstance(by_section["9.4"].items[3], ast.ComptimeItem)
        # 6.4: import, ensure fn, macro item, packet fn
        kinds = [type(it).__name__ for it in by_section["6.4"].items]
        self.assertEqual(kinds, ["ImportDecl", "FnDecl", "MacroItem", "FnDecl"])


class Robustness(unittest.TestCase):
    def test_no_crash_on_truncated_or_damaged_input(self):
        """Every token-boundary prefix and every single-token deletion of the
        spec examples parses without a Python exception (only diagnostics)."""
        count = 0
        for section, _, code in spec_code_blocks():
            src = SourceFile("x", code)
            toks = lex(src, Diagnostics())
            variants = []
            for t in toks:
                variants.append(code[: t.span.start])
            for t in toks[: len(toks) - 1]:
                variants.append(code[: t.span.start] + code[t.span.end :])
            for v in variants:
                diags = Diagnostics()
                try:
                    mod = parse(SourceFile("x", v), diags)
                    self.assertIsInstance(mod, ast.Module)
                except TooManyErrors:
                    pass
                count += 1
        self.assertGreater(count, 1000)


class DebugEntryPoint(unittest.TestCase):
    def test_cli_dumps_ast(self):
        path = os.path.join(ROOT, "tests", "run", "hello.charmi")
        if not os.path.exists(path):
            self.skipTest("tests/run/hello.charmi not present")
        r = subprocess.run(
            [sys.executable, "-m", "charmi0.parser", path], cwd=ROOT, capture_output=True, text=True, timeout=60
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("(module"))
        r = subprocess.run(
            [sys.executable, "-m", "charmi0.parser", path, "--spans"], cwd=ROOT, capture_output=True, text=True,
            timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("module@1:1", r.stdout)

    def test_dump_pretty_prints(self):
        mod = parse_ok(self, "fn f() { let aaaaaaaaaa = bbbbbbbbbbbbbbbbbbbbbbb +% cccccccccccccccccccccccccccccccccccc }")
        text = dump(mod, width=40)
        self.assertGreater(len(text.split("\n")), 3)
        # pretty output has the same atoms as the flat form
        self.assertEqual(" ".join(text.split()), sexp(mod))


# ---------------------------------------------------------------------------
# Raw brace groups (spec 6.4; phase 4f, decisions D-180, D-181)


class RawGroupParseTests(unittest.TestCase):
    def test_each_position(self):
        # a whole call argument, after `(` and after `,`
        e = expr("f({ a b }, x, { c })")
        assert isinstance(e, ast.Call)
        self.assertIsInstance(e.args[0], ast.RawGroup)
        self.assertIsInstance(e.args[2], ast.RawGroup)
        self.assertFalse(e.trailing_group)
        # a trailing group after a call's `)`
        self.assertEqual(E("html() { <div> }"), "(call trailing html (rawgroup 3))")
        self.assertEqual(E("f(x) { y + 1 }"), "(call trailing f x (rawgroup 3))")
        # a paren-less call after a name or a path needs the struct-literal
        # shape (ordinary tokens, D-190); without it `{` starts a block
        self.assertEqual(E("make { a: 1 2 }"), "(call paren-less make (rawgroup 4))")
        self.assertEqual(E("m.make { a, b c }"), "(call paren-less (. m make) (rawgroup 4))")
        _, diags = parse_text("fn f() { m { a: # } }")
        self.assertEqual(codes(diags), [("S006", 1)])  # ordinary tokens: rule 6 is for argument groups
        self.assertEqual(body(self, "make { 1 }"), "(block make (tail (block (tail 1))))")

    def test_dot_tuple_is_removed(self):
        # phase 5.1c (D-293): `.{..}` is S001 with the help naming `(a, b)`
        # and the variadic call; `..{` (a range bound) is unaffected
        for text in ("fn f() { let t = .{a, b} }", "fn f() { g(.{a}) }", "fn f() { g(x, .{}) }"):
            _, diags = parse_text(text)
            self.assertEqual([c for c, _ in codes(diags)], ["S001"], text)
            d = diags.items[0]
            self.assertIn("anonymous tuples `.{..}` were removed", d.message)
            self.assertIn("`(a, b)`", d.help or "")
            self.assertIn("`fmt`", d.help or "")
        _, diags = parse_text("fn f() { for i in 0..{ 3 } { g(i) } }")
        self.assertEqual(codes(diags), [])

    def test_variadic_param(self):
        # phase 5.1c (D-292): `comptime args: ..Ast(.Expr)` / `..Tokens`
        mod = parse_ok(self, "fn m(comptime f: []u8, comptime args: ..Ast(.Expr)) Tokens { quote { } }\n"
                             "fn n(comptime t: ..Tokens) Tokens { quote { } }")
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl)
        self.assertEqual([p.rest for p in fn.params], [False, True])
        self.assertEqual(sexp(fn.params[1]), "(comptime args (.. (call Ast .Expr)))")
        fn2 = mod.items[1]
        assert isinstance(fn2, ast.FnDecl)
        self.assertEqual(sexp(fn2.params[0]), "(comptime t (.. Tokens))")
        # trailing commas after the last fixed argument and after the rest
        self.assertEqual(sexp(expr('fmt("x",)')), '(call fmt "x")')
        self.assertEqual(sexp(expr('fmt("{}", a,)')), '(call fmt "{}" a)')

    def test_block_parse_is_kept_for_the_block_reading(self):
        e = expr("f({ let y = 1\n y })")
        assert isinstance(e, ast.Call) and isinstance(e.args[0], ast.RawGroup)
        self.assertEqual(sexp(e.args[0].block), "(block (let y _ 1) (tail y))")
        self.assertEqual(e.args[0].errors, [])
        # a DSL that is no block: no block, its errors kept silently
        mod, diags = parse_text("fn m() { html() { <div>@#</div> } }")
        self.assertEqual(codes(diags), [])
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None and fn.body.tail is not None
        call = fn.body.tail
        assert isinstance(call, ast.Call)
        raw = call.args[0]
        assert isinstance(raw, ast.RawGroup)
        self.assertIsNone(raw.block)
        self.assertTrue(len(raw.errors) > 0)

    def test_a_group_that_is_no_whole_argument_is_a_block(self):
        self.assertEqual(E("f({ a } + 1)"), "(call f (+ (block (tail a)) 1))")

    def test_heads_are_unchanged(self):
        self.assertEqual(E("if f() { a }"), "(if (call f) (block (tail a)))")
        self.assertEqual(E("while g(x) { a }"), "(while (call g x) (block (tail a)))")
        self.assertEqual(E("match f() { _ => 1 }"), "(match (call f) (arm _ 1))")
        self.assertEqual(E("for x in f() { a }"), "(for x (call f) (block (tail a)))")

    def test_next_line_brace_is_two_statements(self):
        self.assertEqual(body(self, "f()\n{ a }"), "(block (call f) (tail (block (tail a))))")
        self.assertEqual(body(self, "x\n{ a }"), "(block x (tail (block (tail a))))")

    def test_struct_literals_keep_their_raw_group(self):
        e = expr("List(u8) { len: 0 }")
        assert isinstance(e, ast.StructLit)
        self.assertEqual(sexp(e), "(structlit (call List u8) (len 0))")
        self.assertIsNotNone(e.raw)
        e2 = expr("P { x: 1 }")
        assert isinstance(e2, ast.StructLit)
        self.assertEqual(sexp(e2), "(structlit P (x 1))")
        self.assertIsNotNone(e2.raw)
        # the struct-literal shape that is no struct-literal body: a call,
        # with the struct literal's errors kept for a non-macro callee
        e3 = expr("P { x: 1 2 }")
        assert isinstance(e3, ast.Call) and e3.paren_less
        raw = e3.args[0]
        assert isinstance(raw, ast.RawGroup)
        self.assertTrue(len(raw.struct_errors) > 0)

    def test_spec_packet_example_parses_verbatim(self):
        text = (
            "const Handshake = packet {\n"
            "    protocol: VarInt,\n"
            "    address: String { max: 255 },     // nested pair: no escaping needed\n"
            "    port: u16,\n"
            "    note: Doc { \\} is a lone brace },   // escaped, does not end the group\n"
            "}\n")
        mod = parse_ok(self, text)
        c = mod.items[0]
        assert isinstance(c, ast.ConstDecl)
        # `Doc { \} .. }` is no struct literal, so neither is the whole: the
        # paren-less call `packet({ .. })` of ordinary tokens (D-190)
        assert isinstance(c.value, ast.Call) and c.value.paren_less
        raw = c.value.args[0]
        assert isinstance(raw, ast.RawGroup)
        self.assertEqual([t.text for t in raw.tokens][0:3], ["protocol", ":", "VarInt"])
        self.assertEqual(raw.tokens[len(raw.tokens) - 2].text, "}")
        self.assertTrue(len(raw.struct_errors) > 0)

    def test_module_level_macro_items(self):
        mod = parse_ok(self, "make { a }\nmake2() { b }\nmake3({ c })\nmake4 { a: 1 2 }")
        self.assertEqual([type(it).__name__ for it in mod.items], ["MacroItem"] * 4)
        _, diags = parse_text("pub make()")
        self.assertEqual(codes(diags), [("S008", 1)])

    def test_type_positions_take_no_group(self):
        mod = parse_ok(self, "fn f() List(u8) { 1 }")
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        self.assertEqual(sexp(fn.ret), "(call List u8)")

    def test_tokens_dump_prints_groups(self):
        import io
        import os
        import tempfile
        from contextlib import redirect_stdout
        from charmi0 import parser as P
        d = tempfile.mkdtemp()
        path = os.path.join(d, "g.charmi")
        with open(path, "w") as f:
            f.write("f({ a f({ b }) })\n")
        buf = io.StringIO()
        with redirect_stdout(buf):
            P.main([path, "--tokens"])
        out = buf.getvalue()
        self.assertIn("group 5 tokens", out)  # `a f ( { b } )`: the nested group is one token
        self.assertIn("end-group", out)



# ---------------------------------------------------------------------------
# Interfaces (phase 4g, spec 3.5, decisions D-191)


def spec_3_5_static() -> str:
    """Spec 3.5's example without its `dyn` parts (phase 4h) and with the
    elided `File.open(...)` argument filled in."""
    with open(SPEC, "r", encoding="utf-8") as f:
        text = f.read()
    start = text.index("### 3.5 Interfaces")
    block = text[text.index("```", start) + 4:]
    block = block[:block.index("```")]
    out: list[str] = []
    skip = False
    for line in block.split("\n"):
        if line.startswith("fn log_all("):
            skip = True
        if skip:
            if line == "}":
                skip = False
            continue
        if "dyn " in line:
            continue
        if line.startswith("var f = ") or line.startswith("greet(File"):
            line = "    " + line  # the example's statements, inside a function below
        out.append(line.replace("File.open(...)", "File.open(path)"))
    k = 0
    while not out[k].startswith("    var f = "):
        k += 1
    out.insert(k, "fn demo(path: []u8) IoError!void {")
    out.append("}")
    return "\n".join(out)


class InterfaceParserTests(unittest.TestCase):
    def interface(self, text: str) -> ast.InterfaceType:
        mod = parse_ok(self, "const I = " + text + "\n")
        c = mod.items[0]
        assert isinstance(c, ast.ConstDecl) and isinstance(c.value, ast.InterfaceType)
        return c.value

    def test_spec_example_parses(self):
        mod = parse_ok(self, spec_3_5_static())
        names = [it.name for it in mod.items if isinstance(it, (ast.ConstDecl, ast.FnDecl))]
        self.assertEqual(names, ["Reader", "Writer", "Stream", "greet", "demo"])
        writer = mod.items[1]
        assert isinstance(writer, ast.ConstDecl) and isinstance(writer.value, ast.InterfaceType)
        decls = writer.value.decls
        self.assertEqual([d.name for d in decls if isinstance(d, (ast.FnDecl, ast.ConstDecl))],
                         ["BUFFERED", "write", "flush", "write_all"])
        assert isinstance(decls[0], ast.ConstDecl) and decls[0].value is not None
        assert isinstance(decls[1], ast.FnDecl) and decls[1].body is None and decls[1].ret is not None
        assert isinstance(decls[2], ast.FnDecl) and decls[2].body is None
        assert isinstance(decls[3], ast.FnDecl) and decls[3].body is not None
        stream = mod.items[2]
        assert isinstance(stream, ast.ConstDecl) and isinstance(stream.value, ast.InterfaceType)
        self.assertEqual([sexp(e) for e in stream.value.embeds], ["Reader", "Writer"])
        greet = mod.items[3]
        assert isinstance(greet, ast.FnDecl)
        self.assertTrue(greet.params[0].is_comptime)

    def test_members_in_any_order_and_separators(self):
        it = self.interface("""interface {
    fn flush(self: &mut Self)
    fn write(self: &mut Self, b: u8) usize, const MAX: usize
    Reader, io.Writer
    Sink(u8)
    const DEFAULT: bool = true
    fn twice(self: &Self) u32 { 2 }
}""")
        self.assertEqual([sexp(e) for e in it.embeds], ["Reader", "(. io Writer)", "(call Sink u8)"])
        kinds = [type(d).__name__ + ":" + d.name for d in it.decls if isinstance(d, (ast.FnDecl, ast.ConstDecl))]
        self.assertEqual(kinds, ["FnDecl:flush", "FnDecl:write", "ConstDecl:MAX", "ConstDecl:DEFAULT",
                                 "FnDecl:twice"])
        flush = it.decls[0]
        assert isinstance(flush, ast.FnDecl)
        self.assertIsNone(flush.ret)  # the next line's `fn` is another member, not a return type
        self.assertIsNone(flush.body)
        mx = it.decls[2]
        assert isinstance(mx, ast.ConstDecl)
        self.assertIsNone(mx.value)
        self.assertEqual(sexp(mx.ty), "usize")

    def test_empty_interface_and_dump(self):
        it = self.interface("interface {}")
        self.assertEqual(it.embeds, [])
        self.assertEqual(it.decls, [])
        mod = parse_ok(self, "const S = interface { Reader, fn r(self: &Self) u8, const N: u8 }\n")
        self.assertEqual(sexp(mod.items[0]),
                         "(const S _ (interface (embed Reader) (fn r (params (self (& Self))) u8) (const N u8 _)))")

    def test_member_errors_recover_at_the_next_member(self):
        cases = [
            ("const I = interface {\n    x: i32,\n    fn ok(self: &Self) u8\n}\n", [("S001", 2)]),
            ("const I = interface {\n    pub fn f(self: &Self) u8\n    fn ok(self: &Self) u8\n}\n", [("S001", 2)]),
            ("const I = interface {\n    @inline fn f(self: &Self) u8\n    fn ok(self: &Self) u8\n}\n",
             [("S001", 2)]),
            ("const I = interface {\n    Reader Writer\n    fn ok(self: &Self) u8\n}\n", [("S001", 2)]),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                mod, diags = parse_text(text)
                self.assertEqual(codes(diags), want)
                c = mod.items[0]
                assert isinstance(c, ast.ConstDecl) and isinstance(c.value, ast.InterfaceType)
                names = [d.name for d in c.value.decls if isinstance(d, ast.FnDecl)]
                self.assertIn("ok", names)

    def test_bodiless_fn_outside_an_interface(self):
        self.assertEqual(parse_err(self, "const S = struct {\n    fn f(self: &S) u8\n}\n"), [("S001", 2)])
        self.assertEqual(parse_err(self, "fn f() u8\nfn g() u8 { 1 }\n"), [("S001", 1)])

    def test_interface_is_a_keyword(self):
        self.assertEqual(parse_err(self, "fn interface() void {}\n"), [("S001", 1)])
        self.assertEqual(parse_err(self, "fn f() void { let interface = 1 }\n"), [("S001", 1)])
        # Phase 4h (decisions D-200): `dyn` is a keyword too.
        self.assertEqual(parse_err(self, "fn f(dyn: u8) u8 { 1 }\n"), [("S001", 1)])


if __name__ == "__main__":
    unittest.main()

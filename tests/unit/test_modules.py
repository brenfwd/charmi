"""Unit tests for phase 2d: multiple files, ``import``, ``pub`` visibility and
L007 across modules (spec 7.3; decisions D-084..D-087).

Programs are written to a temporary directory and compiled from their entry
file with ``parser.parse`` + ``resolve.resolve`` + ``sema.check`` (the
resolve stage reads and parses the imported files itself).  Expected
diagnostics are ``// <- CODE`` markers in any file; ``expect`` compares the
(file, code, line) set with them.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

from charmi0 import __main__ as cli
from charmi0 import ast, cir, codegen, hir, lower, parser, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def write_tree(root: str, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = os.path.join(root, rel)
        d = os.path.dirname(path)
        if d != "":
            os.makedirs(d, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(text))


def front(entry: str, stdlib: str | None = None):
    """Parse + resolve + sema from the file ``entry``: (scope, prog, diags)."""
    with open(entry, encoding="utf-8") as f:
        src = SourceFile(entry, f.read())
    diags = Diagnostics()
    module = parser.parse(src, diags)
    scope = resolve.resolve(module, diags, stdlib)
    prog = sema.check(module, scope, diags)
    return scope, prog, diags


def markers(root: str, files: dict[str, str]) -> set[tuple[str, str, int]]:
    out: set[tuple[str, str, int]] = set()
    for rel in files:
        lines = textwrap.dedent(files[rel]).split("\n")
        for i, line in enumerate(lines):
            pos = line.find("// <-")
            if pos < 0:
                continue
            for code in line[pos + 5:].split():
                out.add((rel, code, i + 1))
    return out


def reported(root: str, diags: Diagnostics) -> set[tuple[str, str, int]]:
    out: set[tuple[str, str, int]] = set()
    for d in diags.items:
        if d.span is None:
            out.add(("<none>", d.code, 0))
        else:
            out.add((os.path.relpath(d.span.file.path, root), d.code, d.span.line))
    return out


class ModuleTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def program(self, files: dict[str, str], stdlib: str | None = None):
        write_tree(self.root, files)
        return front(os.path.join(self.root, "main.charmi"), stdlib)

    def ok(self, files: dict[str, str], stdlib: str | None = None) -> hir.HProgram:
        _, prog, diags = self.program(files, stdlib)
        self.assertEqual(diags.items, [], "unexpected diagnostics:\n" + diags.render("short"))
        return prog

    def expect(self, files: dict[str, str], stdlib: str | None = None) -> Diagnostics:
        _, _, diags = self.program(files, stdlib)
        want = markers(self.root, files)
        self.assertTrue(len(want) > 0, "expect() needs markers")
        self.assertEqual(reported(self.root, diags), want, "diagnostics:\n" + diags.render("short"))
        return diags

    def fn(self, prog: hir.HProgram, name: str) -> hir.HFunction:
        for f in prog.functions:
            if f.name == name:
                return f
        raise AssertionError(f"no function {name}: {[f.name for f in prog.functions]}")


# ---------------------------------------------------------------------------
# Import paths (D-084)


def import_decl(text: str) -> ast.ImportDecl:
    diags = Diagnostics()
    mod = parser.parse(SourceFile("x.charmi", text), diags)
    assert not diags.has_errors, diags.render("short")
    it = mod.items[0]
    assert isinstance(it, ast.ImportDecl)
    return it


class FindImportTests(ModuleTestCase):
    def find(self, text: str, importer: str, stdlib: str = "") -> resolve.ImportTarget:
        if stdlib == "":
            stdlib = os.path.join(self.root, "std")
        return resolve.find_import(import_decl(text), os.path.join(self.root, importer), stdlib)

    def test_relative_paths(self):
        write_tree(self.root, {"util.charmi": "", "a/b.charmi": "", "x/y/mod.charmi": "", "sub/z.charmi": ""})
        self.assertEqual(self.find("import ./util", "main.charmi").path, os.path.join(self.root, "util.charmi"))
        self.assertEqual(self.find("import ./a/b as c", "main.charmi").path,
                         os.path.join(self.root, "a", "b.charmi"))
        # `<path>/mod.charmi` when there is no `<path>.charmi`.
        self.assertEqual(self.find("import ./x/y", "main.charmi").path,
                         os.path.join(self.root, "x", "y", "mod.charmi"))
        # Relative to the importing file, `..` going up.
        self.assertEqual(self.find("import ../util", "sub/z.charmi").path, os.path.join(self.root, "util.charmi"))
        self.assertEqual(self.find("import ../../util", "a/q/r.charmi").path,
                         os.path.join(self.root, "util.charmi"))
        self.assertEqual(self.find("import ./z", "sub/z.charmi").path, os.path.join(self.root, "sub", "z.charmi"))

    def test_std_paths(self):
        write_tree(self.root, {"std/fmt.charmi": "", "std/net/mod.charmi": "", "std/net/addr.charmi": ""})
        self.assertEqual(self.find("import std.fmt", "main.charmi").path,
                         os.path.join(self.root, "std", "fmt.charmi"))
        self.assertEqual(self.find("import std.net", "deep/er/main.charmi").path,
                         os.path.join(self.root, "std", "net", "mod.charmi"))
        self.assertEqual(self.find("import std.net.addr as a", "main.charmi").path,
                         os.path.join(self.root, "std", "net", "addr.charmi"))

    def test_errors(self):
        write_tree(self.root, {"amb.charmi": "", "amb/mod.charmi": ""})
        r = self.find("import ./amb", "main.charmi")
        self.assertEqual(r.path, "")
        self.assertIn("ambiguous", r.error)
        r = self.find("import ./nope", "main.charmi")
        self.assertIn("cannot find module `./nope`", r.error)
        self.assertIn("nope.charmi", r.error)
        self.assertIn(os.path.join("nope", "mod.charmi"), r.error)
        r = self.find("import pkg.thing", "main.charmi")
        self.assertIn("must start with `std.`", r.error)
        self.assertIn("./pkg/thing", r.help or "")
        r = self.find("import std", "main.charmi")
        self.assertIn("names no module", r.error)
        r = self.find("import std.nothing", "main.charmi")
        self.assertIn("standard library", r.error)

    def test_import_names_and_text(self):
        self.assertEqual(resolve.import_name(import_decl("import ./a/b")), "b")
        self.assertEqual(resolve.import_name(import_decl("import std.net as n")), "n")
        self.assertEqual(resolve.import_text(import_decl("import ../x/y")), "../x/y")
        self.assertEqual(resolve.import_text(import_decl("import ./x")), "./x")
        self.assertEqual(resolve.import_text(import_decl("import std.a.b")), "std.a.b")

    def test_default_stdlib_is_repo_std(self):
        self.assertEqual(resolve.default_stdlib(), os.path.join(ROOT, "std"))


# ---------------------------------------------------------------------------
# The module graph (D-085)


class GraphTests(ModuleTestCase):
    def test_each_file_is_loaded_once_and_cycles_end(self):
        scope, _, diags = self.program({
            "main.charmi": "import ./a\nimport ./sub/b\nimport ./main as me\npub fn main() i32 { 0 }\n",
            "a.charmi": "import ./sub/b\nimport ./main\n",
            "sub/b.charmi": "import ../a\nimport ../a as again\n",
        })
        self.assertEqual(diags.items, [], diags.render("short"))
        graph = scope.graph
        assert graph is not None
        self.assertEqual([os.path.relpath(m.path, self.root) for m in graph.modules],
                         ["main.charmi", "a.charmi", os.path.join("sub", "b.charmi")])
        main_ms, a_ms, b_ms = graph.modules
        self.assertIs(scope, main_ms)
        self.assertEqual([(m.index, m.display_name, m.link_prefix) for m in graph.modules],
                         [(0, "", ""), (1, "a", "a:"), (2, "b", "b:")])
        targets = [i.target for i in main_ms.imports]
        self.assertEqual(targets, [a_ms, b_ms, main_ms])
        self.assertEqual([i.target for i in a_ms.imports], [b_ms, main_ms])
        self.assertEqual([i.target for i in b_ms.imports], [a_ms, a_ms])

    def test_display_names_are_unique(self):
        scope, prog, diags = self.program({
            "main.charmi": "import ./x/util\nimport ./y/util as u2\nimport ./z/util as u3\n"
                           "pub fn main() i32 { util.f() +% u2.f() +% u3.f() }\n",
            "x/util.charmi": "pub const P = struct { a: i32 }\npub fn f() i32 { 1 }\n",
            "y/util.charmi": "pub const P = struct { a: i32 }\npub fn f() i32 { 2 }\n",
            "z/util/mod.charmi": "pub fn f() i32 { 3 }\n",
        })
        self.assertEqual(diags.items, [], diags.render("short"))
        names = [m.display_name for m in scope.graph.modules]
        self.assertEqual(names, ["", "util", "y/util", "z/util"])
        structs = sorted(str(s) for s in prog.structs)
        self.assertEqual(structs, ["util.P", "y/util.P"])
        symbols = sorted(f.symbol for f in prog.functions)
        self.assertEqual(symbols, ["charmi.util:util.f", "charmi.y/util:y/util.f", "charmi.z/util:z/util.f",
                                   "main"])

    def test_imported_parse_errors_carry_their_path(self):
        diags = self.expect({
            "main.charmi": "import ./bad\npub fn main() i32 { 0 }\n",
            # (The driver stops after the S001; sema, run here anyway, adds a T001.)
            "bad.charmi": "pub fn f() i32 {\n    let x =\n}  // <- S001 T001\n",
        })
        self.assertTrue(diags.items[0].span.file.path.endswith("bad.charmi"))

    def test_unreadable_module_is_d001_at_the_import(self):
        write_tree(self.root, {"main.charmi": "import ./bin\npub fn main() i32 { 0 }\n"})
        with open(os.path.join(self.root, "bin.charmi"), "wb") as f:
            f.write(b"\xff\xfe\x00")
        _, _, diags = front(os.path.join(self.root, "main.charmi"))
        self.assertEqual(reported(self.root, diags), {("main.charmi", "D001", 1)})

    def test_import_name_clashes(self):
        self.expect({
            "main.charmi": "import ./a\nimport ./b as a  // <- N002\nimport ./a as bool  // <- N002\n"
                           "fn b() void {}\nimport ./b  // <- N002\npub fn main() i32 { 0 }\n",
            "a.charmi": "",
            "b.charmi": "",
        })

    def test_failed_import_does_not_cascade_in_sema(self):
        # The driver stops after resolve errors; sema (as the language server
        # runs it) treats everything under a failed import as already reported.
        self.expect({
            "main.charmi": """\
                import ./missing  // <- N009
                fn f(p: missing.Point) i32 {
                    let q = missing.Point { x: 1 }
                    let r = missing.make(p, missing.K)
                    match r {
                        missing.A => 1,
                        _ => missing.sub.g(),
                    }
                }
                pub fn main() i32 { 0 }
                """,
        })

    def test_api_without_graph(self):
        # sema.check on a scope built by hand (no graph) checks that module alone.
        diags = Diagnostics()
        module = parser.parse(SourceFile("solo.charmi", "pub fn main() i32 { 0 }\n"), diags)
        scope = resolve.ModuleScope(module)
        resolve.define_module_names(scope, diags)
        prog = sema.check(module, scope, diags)
        self.assertEqual(diags.items, [])
        self.assertEqual([f.symbol for f in prog.functions], ["main"])


# ---------------------------------------------------------------------------
# Qualified access and visibility (D-085, D-086)


class QualifiedAccessTests(ModuleTestCase):
    def test_qualified_items_and_link_names(self):
        prog = self.ok({
            "main.charmi": """\
                import ./util
                import ./util as u
                const Point = struct { a: u8 }
                fn f() i32 { 7 }
                pub fn main() i32 {
                    let p: util.Point = util.Point.new(1, 2)
                    let q = u.Point { x: 3, y: util.K }
                    let c = util.Color.Red
                    let d = match c {
                        util.Color.Red => util.K,
                        u.Color.Blue => 0,
                    }
                    let e = match d { util.K => 1, _ => 0 }
                    let mine = Point { a: 1 }
                    f() +% util.f() +% p.x +% q.y +% d +% e +% p.sum()
                }
                """,
            "util.charmi": """\
                pub const K = 4
                pub const Color = enum { Red, Blue }
                pub const Point = struct {
                    pub x: i32,
                    pub y: i32,
                    pub fn new(x: i32, y: i32) Point { Point { x: x, y: y } }
                    pub fn sum(self: &Self) i32 { self.x +% self.y }
                }
                pub fn f() i32 { 1 }
                """,
        })
        names = [(f.name, f.symbol) for f in prog.functions]
        self.assertEqual(names, [("f", "charmi.f"), ("main", "main"),
                                 ("util.Point.new", "charmi.util:util.Point.new"),
                                 ("util.Point.sum", "charmi.util:util.Point.sum"),
                                 ("util.f", "charmi.util:util.f")])
        self.assertEqual(sorted(str(s) for s in prog.structs), ["Point", "util.Point"])
        main = self.fn(prog, "main")
        self.assertIs(prog.main, main)

    def test_only_the_entry_main_is_the_program_main(self):
        prog = self.ok({
            "main.charmi": "import ./other\npub fn main() void { let x = other.main(3) }\n",
            "other.charmi": "pub fn main(x: i32) i32 { x }\n",
        })
        self.assertEqual(prog.main.symbol, "main")
        self.assertEqual(self.fn(prog, "other.main").symbol, "charmi.other:other.main")

    def test_private_items(self):
        diags = self.expect({
            "main.charmi": """\
                import ./util
                fn f(p: util.Point) i32 {
                    let a: util.Hidden = util.Hidden { v: 1 }   // <- N007 N008
                    let b = util.g()                            // <- N007
                    let c = p.y                                 // <- N008
                    let d = util.Point.zero()                   // <- N007
                    let e = util.nope                           // <- N001
                    let w = util                                // <- N010
                    0
                }
                pub fn main() i32 { 0 }
                """,
            "util.charmi": """\
                const Hidden = struct { v: i32 }
                fn g() i32 { 0 }
                pub const Point = struct {
                    pub x: i32,
                    y: i32,
                    fn zero() Point { Point { x: 0, y: 0 } }
                }
                """,
        })
        # `util.Hidden` is looked up several times (annotation, literal, the
        # type evaluator's probes): reported once per place it is written.
        n007 = [d for d in diags.items if d.code == "N007" and d.span.line == 3]
        self.assertEqual(len(n007), 2)
        self.assertEqual(n007[0].secondary[0].span.file.path, os.path.join(self.root, "util.charmi"))

    def test_same_module_sees_private_items_through_a_self_import(self):
        self.ok({
            "main.charmi": """\
                import ./main as me
                const SECRET = 3
                const S = struct { hidden: i32 }
                pub fn main() i32 {
                    let s = me.S { hidden: me.SECRET }
                    s.hidden
                }
                """,
        })

    def test_pub_import_reexports(self):
        self.expect({
            "main.charmi": """\
                import ./a
                pub fn main() i32 {
                    a.b.f() +% a.c.f()   // <- N007
                }
                """,
            "a.charmi": "pub import ./b\nimport ./b as c\n",
            "b.charmi": "pub fn f() i32 { 1 }\n",
        })

    def test_pub_extern_block(self):
        self.expect({
            "main.charmi": """\
                import ./c
                pub fn main() i32 {
                    let a = unsafe { c.abs(-1) }
                    let b = unsafe { c.labs(-1) }    // <- N007
                    a
                }
                """,
            "c.charmi": """\
                pub extern "c" {
                    fn abs(x: i32) i32
                }
                extern "c" {
                    fn labs(x: i64) i64
                }
                """,
        })

    def test_struct_literals_need_every_field(self):
        self.expect({
            "main.charmi": """\
                import ./u
                pub fn main() i32 {
                    let a = u.Open { x: 1, y: 2 }
                    let b = u.Half { x: 1, y: 2 }       // <- N008
                    let c = u.Closed { x: 1 }           // <- N008
                    let u.Half { x, .. } = u.half()
                    let u.Half { y, .. } = u.half()     // <- N008
                    a.x +% x
                }
                """,
            "u.charmi": """\
                pub const Open = struct { pub x: i32, pub y: i32 }
                pub const Half = struct { pub x: i32, y: i32 }
                pub const Closed = struct { x: i32 }
                pub fn half() Half { Half { x: 1, y: 2 } }
                """,
        })


# ---------------------------------------------------------------------------
# Linear types across modules (D-086, D-087)


TOKENS = """\
    pub const Token = linear struct {
        pub n: u32,
        pub fn new(n: u32) Token { Token { n: n } }
        pub fn redeem(self: Token) u32 {
            let Token { n } = self
            n
        }
        pub fn bump(self: &mut Self) void { self.n = self.n +% 1 }
    }
    pub const Pair = linear struct { pub a: Token, pub b: Token }
    pub const OpenPair = pub destructure linear struct { pub a: Token, pub b: Token }
    pub const Lease = linear enum { Held(u32), Free }
    pub const OpenLease = pub destructure linear enum { Held(u32), Free }
    // Any fn of the defining module may take these apart (D-087).
    fn split(p: Pair) u32 {
        let Pair { a, b } = p
        a.redeem() +% b.redeem()
    }
    fn free(l: Lease) u32 {
        match l {
            .Held(n) => n,
            .Free => 0,
        }
    }
    """


class LinearAcrossModulesTests(ModuleTestCase):
    def test_l007_outside_the_defining_module(self):
        self.expect({
            "main.charmi": """\
                import ./tok
                fn f(t: tok.Token, p: tok.Pair, l: tok.Lease) u32 {
                    let tok.Token { n } = t                   // <- L007
                    let a = p.a                               // <- L007
                    let x = match l {
                        .Held(k) => k,                        // <- L007
                        .Free => 0,                           // <- L007
                    }
                    n
                }
                fn g(o: tok.OpenPair, ol: tok.OpenLease, r: &tok.Lease) u32 {
                    let first = o.a
                    let tok.OpenPair { a: _, b } = o
                    let y = match ol {
                        .Held(k) => k,
                        .Free => 0,
                    }
                    let z = match r {
                        .Held(k) => *k,
                        .Free => 0,
                    }
                    first.redeem() +% b.redeem() +% y +% z
                }
                pub fn main() i32 { 0 }
                """,
            "tok.charmi": TOKENS,
        })

    def test_pub_destructure_on_the_types(self):
        _, prog, diags = self.program({"main.charmi": "import ./tok\npub fn main() i32 { 0 }\n",
                                       "tok.charmi": TOKENS})
        self.assertEqual(diags.items, [], diags.render("short"))
        flags = {}
        for st in prog.structs:
            flags[str(st)] = st.pub_destructure
        for et in prog.enums:
            if et.builtin == "":
                flags[str(et)] = et.pub_destructure
        self.assertEqual(flags, {"tok.Token": False, "tok.Pair": False, "tok.OpenPair": True,
                                 "tok.Lease": False, "tok.OpenLease": True})

    def test_linear_fields_are_read_only_outside(self):
        self.expect({
            "main.charmi": """\
                import ./tok
                fn f(t: tok.Token, r: &mut tok.Token) tok.Token {
                    var u = t
                    let n = u.n
                    let s = &u.n
                    u.n = 3                                   // <- T005
                    r.n = 4                                   // <- T005
                    let m = &mut u.n                          // <- T006
                    u.bump()
                    r.bump()
                    u
                }
                pub fn main() i32 { 0 }
                """,
            "tok.charmi": TOKENS,
        })


# ---------------------------------------------------------------------------
# Phase 2d review fixes (D-089)


HANDLE = """\
    pub const Meta = struct { pub flags: i32 }
    pub const Handle = linear struct {
        pub fd: i32,
        pub meta: Meta,
        pub fn new(fd: i32) Handle { Handle { fd: fd, meta: Meta { flags: 0 } } }
        pub fn close(self: Self) i32 {
            let Handle { fd, meta } = self
            fd +% meta.flags
        }
    }
    pub fn reset(h: &mut Handle) void {
        match h { Handle { fd, meta: _ } => { *fd = 0 } }
    }
    """


class ReviewFixTests(ModuleTestCase):
    def test_mut_patterns_cannot_borrow_foreign_linear_fields(self):
        diags = self.expect({
            "main.charmi": """\
                import ./res
                const W = linear struct { h: res.Handle }
                fn f(h: &mut res.Handle, w: &mut W, arr: &mut [1]res.Handle) i32 {
                    match h { res.Handle { fd, meta: _ } => { *fd = 7 } }                  // <- T006
                    match h { res.Handle { fd: _, meta: res.Meta { flags } } => { *flags = 1 } }   // <- T006
                    match w { W { h: res.Handle { fd, meta: _ } } => { *fd = 2 } }         // <- T006
                    for res.Handle { fd, meta: _ } in arr { *fd = 3 }                     // <- T006
                    match w { W { h } => res.reset(h) }
                    match &*h { res.Handle { fd, meta: _ } => *fd }
                }
                pub fn main() i32 { 0 }
                """,
            "res.charmi": HANDLE,
        })
        msg = diags.items[0].message
        self.assertIn("cannot bind `fd` as `&mut`", msg)
        self.assertIn("read-only outside its module", msg)

    def test_extern_signatures_must_agree_across_modules(self):
        diags = self.expect({
            "main.charmi": """\
                import ./b
                extern "c" {
                    fn abs(x: u8) u8
                    fn labs(x: i64) i64
                }
                pub fn main() i32 { 0 }
                """,
            "b.charmi": """\
                extern "c" {
                    fn abs(x: i8) i8                  // <- T026
                    fn labs(x: i64) i64
                    fn main() i32                     // <- N002
                }
                """,
        })
        by_code = {}
        for d in diags.items:
            by_code[d.code] = d
        self.assertIn("conflicting declarations of extern fn `abs`: `fn(i8) i8` here, `fn(u8) u8` in",
                      by_code["T026"].message)
        self.assertEqual(len(by_code["T026"].secondary), 1)
        self.assertIn("entry point", by_code["N002"].message)

    def test_identical_externs_share_one_declaration(self):
        prog = self.ok({
            "main.charmi": """\
                import ./b
                extern "c" { fn abs(x: i8) i8 }
                pub fn main() i32 { unsafe { (abs(-5) as i32) +% b.g() } }
                """,
            "b.charmi": """\
                extern "c" { fn abs(x: i8) i8 }
                pub fn g() i32 { unsafe { abs(-3) as i32 } }
                """,
        })
        diags = Diagnostics()
        cprog = lower.lower_program(prog, diags)
        self.assertEqual(diags.items, [])
        text = codegen.generate(cprog, codegen.Options())
        decls = [line for line in text.split("\n") if line.startswith("declare") and "@\"abs\"" in line]
        self.assertEqual(len(decls), 1, text)
        self.assertIn("signext", decls[0])

    def test_codegen_rejects_differing_extern_declarations(self):
        # Sema reports T026 first; codegen treats a mismatch as a compiler bug.
        a = lower_extern("abs", [T.I8], T.I8)
        b = lower_extern("abs", [T.U8], T.U8)
        gen = codegen.ModuleGen(empty_cir(), codegen.Options(), "x86_64-unknown-linux-gnu", "")
        gen.declare_extern(a)
        with self.assertRaises(codegen.CodegenInternalError):
            gen.declare_extern(b)

    def test_private_enum_variants_need_the_enum(self):
        diags = self.expect({
            "main.charmi": """\
                import ./u
                pub fn main() i32 {
                    let a = u.take(.A(1))                   // <- N007
                    let h = u.make()
                    let b = match &h { .A(n) => *n, _ => 0 }  // <- N007
                    let c: u.Alias = .Dark
                    let d = u.Box.of(.Small)
                    let e = u.Box.hidden(.X)                // <- N007
                    let w = u.make()
                    a +% b +% u.take(h) +% u.take(w) +% d.v +% e.v +% u.code(c)
                }
                """,
            "u.charmi": """\
                const Hidden = enum { A(i32), B }
                pub fn make() Hidden { .B }
                pub fn take(h: Hidden) i32 { match h { .A(n) => n, .B => 0 } }
                const Shade = enum { Light, Dark }
                pub const Alias = Shade
                pub fn code(s: Shade) i32 { match s { .Light => 0, .Dark => 1 } }
                pub const Box = struct {
                    pub v: i32,
                    pub const Kind = enum { Small, Large }
                    const Secret = enum { X }
                    pub fn of(k: Self.Kind) Box { Box { v: 1 } }
                    pub fn hidden(s: Self.Secret) Box { Box { v: 2 } }
                }
                """,
        })
        self.assertIn("variant `.A` of `u.Hidden` cannot be used here", diags.items[0].message)

    def test_exported_flags(self):
        _, prog, diags = self.program({
            "main.charmi": "import ./u\npub fn main() i32 { 0 }\n",
            "u.charmi": """\
                const Hidden = enum { A }
                pub const Alias = Hidden
                const Priv = struct {
                    pub const Inner = enum { B }
                }
                pub const Pub = struct {
                    pub const Inner = enum { C }
                    const Closed = enum { D }
                }
                """,
        })
        self.assertEqual(diags.items, [], diags.render("short"))
        flags = {}
        for e in prog.enums:
            if e.builtin == "":
                flags[e.name] = e.exported
        self.assertEqual(flags, {"u.Hidden": True, "u.Priv.Inner": False, "u.Pub.Inner": True,
                                 "u.Pub.Closed": False})

    def test_fieldless_structs_are_built_only_at_home(self):
        self.expect({
            "main.charmi": """\
                import ./cap
                const Mine = struct {}
                pub fn main() i32 {
                    let t = cap.Token {}                    // <- N008
                    let m = cap.Unit {}                     // <- N008
                    let own = Mine {}
                    cap.spend(cap.Token.grant())
                    cap.spend(t)
                    0
                }
                """,
            "cap.charmi": """\
                pub const Token = linear struct {
                    pub fn grant() Token { Token {} }
                }
                pub const Unit = struct {}
                pub fn spend(t: Token) void { let Token {} = t }
                """,
        })

    def test_import_of_a_directory_is_not_a_module(self):
        write_tree(self.root, {"isdir.charmi/keep.txt": ""})
        found = resolve.find_import(import_decl("import ./isdir"), os.path.join(self.root, "main.charmi"),
                                    os.path.join(self.root, "std"))
        self.assertEqual(found.path, "")
        self.assertIn("isdir.charmi` is not a regular file", found.error)
        self.assertNotIn("neither", found.error)

    def test_display_names_avoid_entry_consts(self):
        scope, prog, diags = self.program({
            "main.charmi": """\
                import ./b
                import ./util as top
                const util = struct {
                    pub const Point = struct { pub x: i32 }
                }
                pub fn main() i32 {
                    let p = util.Point { x: 1 }
                    b.take(p)
                    0
                }
                """,
            "b.charmi": "import ./sub/util\npub fn take(p: util.Point) void {}\n",
            "sub/util.charmi": "pub const Point = struct { pub x: i32 }\n",
            "util.charmi": "pub const Point = struct { pub x: i32 }\n",
        })
        names = [m.display_name for m in scope.graph.modules]
        self.assertEqual(names, ["", "b", "./util", "sub/util"])
        self.assertEqual(len(diags.items), 1, diags.render("short"))
        self.assertEqual(diags.items[0].message, "mismatched types: expected `sub/util.Point`, found `util.Point`")


def lower_extern(name: str, params: list[T.Type], ret: T.Type) -> cir.ExternFn:
    return cir.ExternFn(name=name, params=params, ret=ret)


def empty_cir() -> cir.Program:
    return cir.Program(functions=[], externs=[], structs=[])


# ---------------------------------------------------------------------------
# Command line (--stdlib) and the driver


class CliTests(ModuleTestCase):
    def test_parse_stdlib_flag(self):
        args = cli.parse_args(["check", "a.charmi", "--stdlib", "/x/std"])
        self.assertEqual(args.stdlib, "/x/std")
        args = cli.parse_args(["build", "a.charmi", "--stdlib=lib/std"])
        self.assertEqual(args.stdlib, "lib/std")
        self.assertIsNone(cli.parse_args(["run", "a.charmi"]).stdlib)
        with self.assertRaises(cli.UsageError):
            cli.parse_args(["check", "a.charmi", "--stdlib="])
        with self.assertRaises(cli.UsageError):
            cli.parse_args(["check", "a.charmi", "--stdlib"])

    def test_check_with_stdlib(self):
        write_tree(self.root, {
            "app/main.charmi": "import std.m\nimport ./util\npub fn main() i32 { m.f() +% util.g() }\n",
            "app/util.charmi": "pub fn g() i32 { 1 }\nfn bad() i32 { true }\n",
            "lib/m.charmi": "pub fn f() i32 { 1 }\n",
        })
        entry = os.path.join(self.root, "app", "main.charmi")
        argv = [sys.executable, "-m", "charmi0", "check", entry, "--error-format=short",
                "--stdlib", os.path.join(self.root, "lib")]
        proc = subprocess.run(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        # The error is reported in the imported file, with its path.
        self.assertIn(os.path.join(self.root, "app", "util.charmi") + ":2:16: error[T001]", proc.stderr)
        argv[argv.index("--stdlib") + 1] = os.path.join(self.root, "nowhere")
        proc = subprocess.run(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertIn("main.charmi:1:1: error[N009]", proc.stderr)

    def test_check_import_of_a_directory(self):
        # The corpus cannot hold a directory named `*.charmi` (the LSP corpus
        # tests open every `*.charmi` path), so the D-089 N009 case is here.
        write_tree(self.root, {
            "main.charmi": "// a module path that is a directory\nimport ./isdir\npub fn main() i32 { 0 }\n",
            "isdir.charmi/keep.txt": "",
        })
        entry = os.path.join(self.root, "main.charmi")
        argv = [sys.executable, "-m", "charmi0", "check", entry, "--error-format=short"]
        proc = subprocess.run(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        lines = [line for line in proc.stderr.split("\n") if "error[" in line]
        self.assertEqual(lines, [f"{entry}:2:1: error[N009]: cannot find module `./isdir`: "
                                 f"`{os.path.join(self.root, 'isdir.charmi')}` is not a regular file"])


if __name__ == "__main__":
    unittest.main()

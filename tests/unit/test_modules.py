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

from tests import compiler

from charmi0 import __main__ as cli
from charmi0 import ast, cir, codegen, hir, lower, parser, project, resolve, sema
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
# Source roots, the search path and charmi.toml (D-100, D-101)


def import_decl(text: str) -> ast.ImportDecl:
    diags = Diagnostics()
    mod = parser.parse(SourceFile("x.charmi", text), diags)
    assert not diags.has_errors, diags.render("short")
    it = mod.items[0]
    assert isinstance(it, ast.ImportDecl)
    return it


class SearchPathTests(ModuleTestCase):
    def manifest(self, text: str, rel: str = "charmi.toml") -> tuple[project.Manifest | None, Diagnostics]:
        write_tree(self.root, {rel: text})
        diags = Diagnostics()
        return project.read_manifest(os.path.join(self.root, rel), diags), diags

    def test_module_paths_mirror_directories(self):
        write_tree(self.root, {"charmi.toml": "", "src/main.charmi": "", "src/net/http/client.charmi": "",
                               "vendor/util.charmi": "", "std/fmt.charmi": "", "std/net/addr.charmi": ""})
        m, diags = self.manifest('[source]\npath = ["vendor"]\n')
        self.assertEqual(diags.items, [])
        sp = project.make_search_path(m, "", [os.path.join(self.root, "cli")], os.path.join(self.root, "std"))
        self.assertEqual([(r.kind, os.path.relpath(r.dir, self.root), r.prefix) for r in sp.roots],
                         [("package", "src", []), ("path", "vendor", []), ("cli", "cli", []), ("std", "std", ["std"])])
        src = os.path.join(self.root, "src")
        self.assertEqual(sp.module_files(["net", "http", "client"]),
                         [(sp.roots[0], os.path.join(src, "net", "http", "client.charmi"))])
        self.assertEqual(sp.module_files(["util"])[0][1], os.path.join(self.root, "vendor", "util.charmi"))
        self.assertEqual(sp.module_files(["std", "net", "addr"])[0][1],
                         os.path.join(self.root, "std", "net", "addr.charmi"))
        # A directory is a package, never a module; `std` alone is the std root.
        self.assertEqual(sp.module_files(["net", "http"]), [])
        self.assertEqual([d for _, d in sp.package_dirs(["net", "http"])], [os.path.join(src, "net", "http")])
        self.assertEqual([d for _, d in sp.package_dirs(["std"])], [os.path.join(self.root, "std")])
        loc = sp.locate(os.path.join(src, "net", "http", "client.charmi"))
        self.assertEqual(loc[1], ["net", "http", "client"])
        self.assertEqual(sp.locate(os.path.join(self.root, "std", "net", "addr.charmi"))[1], ["std", "net", "addr"])
        self.assertIsNone(sp.locate(os.path.join(self.root, "elsewhere.charmi")))
        path, err = project.entry_module_file(sp)
        self.assertEqual((path, err), (os.path.join(src, "main.charmi"), ""))

    def test_find_manifest_walks_up(self):
        write_tree(self.root, {"pkg/charmi.toml": "", "pkg/src/a/b/c.charmi": ""})
        self.assertEqual(project.find_manifest(os.path.join(self.root, "pkg", "src", "a", "b")),
                         os.path.join(self.root, "pkg", "charmi.toml"))
        self.assertIsNone(project.find_manifest(self.root))
        # Without charmi.toml the input file's directory is the only own root.
        sp = project.search_path_for_file(os.path.join(self.root, "x", "main.charmi"), [], None, Diagnostics())
        self.assertEqual([(r.kind, r.dir) for r in sp.roots],
                         [("file", os.path.join(self.root, "x")), ("std", resolve.default_stdlib())])

    def test_manifest_keys(self):
        m, diags = self.manifest('# comment\n[package]\nname = "app"\nversion = "1.0"\nmain = "app.cli"\n'
                                 'edition = 1\n\n[source]\nroots = ["src", "gen"]\npath = ["../v"]\n'
                                 'cache = true\n\n[extras]\nlevel = "1"\n')
        assert m is not None
        self.assertEqual((m.name, m.version, m.main, m.roots, m.path_entries),
                         ("app", "1.0", "app.cli", ["src", "gen"], ["../v"]))
        self.assertEqual(m.main_span.line, 5)
        notes = [(d.severity, d.code, d.span.line if d.span else 0) for d in diags.items]
        self.assertEqual(notes, [("note", "", 6), ("note", "", 11), ("note", "", 13)])
        self.assertIn("`extras`", diags.items[2].message)
        self.assertFalse(diags.has_errors)
        self.assertIn("charmi.toml:6:1: note: `package.edition`", diags.render("short"))

    def test_manifest_defaults(self):
        m, diags = self.manifest("")
        assert m is not None
        self.assertEqual((m.name, m.version, m.main, m.roots, m.path_entries, m.main_span),
                         (None, None, "main", ["src"], [], None))
        self.assertEqual(diags.items, [])

    def test_manifest_errors_are_d004(self):
        cases = [
            ("[package\n", 1), ('[package]\nname = 3\n', 2), ('[package]\nmain = "a-b"\n', 2),
            ('[package]\nmain = "a..b"\n', 2), ('[source]\nroots = "src"\n', 2), ('[source]\nroots = []\n', 2),
            ('[source]\npath = [1]\n', 2), ('package = 1\n', 1), ('[package]\nversion = [1]\n', 2),
        ]
        for text, line in cases:
            m, diags = self.manifest(text)
            self.assertEqual([(d.code, d.span.line if d.span else 0) for d in diags.items], [("D004", line)], text)
        m, _ = self.manifest("[source]\nroots = 1\n")
        assert m is not None
        self.assertEqual(m.roots, ["src"])  # the default is kept after D004

    def test_entry_module_file(self):
        write_tree(self.root, {"src/app/cli.charmi": "", "gen/x.charmi": ""})
        m, _ = self.manifest('[package]\nmain = "app.cli"\n[source]\nroots = ["gen", "src"]\n')
        sp = project.make_search_path(m, "", [], None)
        self.assertEqual(project.entry_module_file(sp), (os.path.join(self.root, "src", "app", "cli.charmi"), ""))
        m2, _ = self.manifest('[package]\nmain = "nope"\n')
        path, err = project.entry_module_file(project.make_search_path(m2, "", [], None))
        self.assertEqual(path, "")
        self.assertIn("cannot find the entry module `nope`", err)

    def test_import_names_and_text(self):
        self.assertEqual(resolve.import_name(import_decl("import a.b")), "b")
        self.assertEqual(resolve.import_name(import_decl("import std.net as n")), "n")
        self.assertEqual(resolve.import_text(import_decl("import ../x/y")), "../x/y")
        self.assertEqual(resolve.import_text(import_decl("import ./x")), "./x")
        self.assertEqual(resolve.import_text(import_decl("import std.a.b")), "std.a.b")
        self.assertEqual(resolve.import_text(import_decl("import a.b.*")), "a.b.*")
        d = import_decl("import net.http.client.Request as R")
        self.assertEqual((d.path, d.star, d.alias), (["net", "http", "client", "Request"], False, "R"))
        self.assertEqual([sp.start for sp in d.seg_spans], [7, 11, 16, 23])
        self.assertEqual(resolve.import_name_span(d).start, 34)

    def test_default_stdlib_is_repo_std(self):
        self.assertEqual(resolve.default_stdlib(), os.path.join(ROOT, "std"))


# ---------------------------------------------------------------------------
# The module graph (D-085)


class GraphTests(ModuleTestCase):
    def test_each_file_is_loaded_once_and_cycles_end(self):
        scope, _, diags = self.program({
            "main.charmi": "import a\nimport sub.b\nimport main as me\npub fn main() i32 { 0 }\n",
            "a.charmi": "import sub.b\nimport main\n",
            "sub/b.charmi": "import a\nimport a as again\n",
        })
        self.assertEqual(diags.items, [], diags.render("short"))
        graph = scope.graph
        assert graph is not None
        self.assertEqual([os.path.relpath(m.path, self.root) for m in graph.modules],
                         ["main.charmi", "a.charmi", os.path.join("sub", "b.charmi")])
        main_ms, a_ms, b_ms = graph.modules
        self.assertIs(scope, main_ms)
        self.assertEqual([(m.index, m.display_name, m.link_prefix) for m in graph.modules],
                         [(0, "", ""), (1, "a", "a:"), (2, "sub.b", "sub.b:")])
        self.assertEqual([(m.module_path, m.package_path) for m in graph.modules],
                         [("main", ""), ("a", ""), ("sub.b", "sub")])
        targets = [i.target for i in main_ms.imports]
        self.assertEqual(targets, [a_ms, b_ms, main_ms])
        self.assertEqual([i.target for i in a_ms.imports], [b_ms, main_ms])
        self.assertEqual([i.target for i in b_ms.imports], [a_ms, a_ms])

    def test_display_names_are_unique(self):
        scope, prog, diags = self.program({
            "main.charmi": "import x.util\nimport y.util as u2\nimport z.util as u3\n"
                           "pub fn main() i32 { util.f() +% u2.f() +% u3.f() }\n",
            "x/util.charmi": "pub const P = struct { a: i32 }\npub fn f() i32 { 1 }\n",
            "y/util.charmi": "pub const P = struct { a: i32 }\npub fn f() i32 { 2 }\n",
            "z/util.charmi": "pub fn f() i32 { 3 }\n",
        })
        self.assertEqual(diags.items, [], diags.render("short"))
        # Module paths are unique in a program: they are the display names (D-100).
        names = [m.display_name for m in scope.graph.modules]
        self.assertEqual(names, ["", "x.util", "y.util", "z.util"])
        structs = sorted(str(s) for s in prog.structs)
        self.assertEqual(structs, ["x.util.P", "y.util.P"])
        symbols = sorted(f.symbol for f in prog.functions)
        self.assertEqual(symbols, ["charmi.x.util:x.util.f", "charmi.y.util:y.util.f", "charmi.z.util:z.util.f",
                                   "main"])

    def test_imported_parse_errors_carry_their_path(self):
        diags = self.expect({
            "main.charmi": "import bad\npub fn main() i32 { 0 }\n",
            # (The driver stops after the S001; sema, run here anyway, adds a T001.)
            "bad.charmi": "pub fn f() i32 {\n    let x =\n}  // <- S001 T001\n",
        })
        self.assertTrue(diags.items[0].span.file.path.endswith("bad.charmi"))

    def test_unreadable_module_is_d001_at_the_import(self):
        write_tree(self.root, {"main.charmi": "import bin\npub fn main() i32 { 0 }\n"})
        with open(os.path.join(self.root, "bin.charmi"), "wb") as f:
            f.write(b"\xff\xfe\x00")
        _, _, diags = front(os.path.join(self.root, "main.charmi"))
        self.assertEqual(reported(self.root, diags), {("main.charmi", "D001", 1)})

    def test_import_name_clashes(self):
        self.expect({
            "main.charmi": "import a\nimport b as a  // <- N011\nimport a as bool  // <- N002\n"
                           "fn b() void {}\nimport b  // <- N011\nimport a as a\npub fn main() i32 { 0 }\n",
            "a.charmi": "",
            "b.charmi": "",
        })

    def test_failed_import_does_not_cascade_in_sema(self):
        # The driver stops after resolve errors; sema (as the language server
        # runs it) treats everything under a failed import as already reported.
        self.expect({
            "main.charmi": """\
                import missing  // <- N009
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
                import util
                import util as u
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
            "main.charmi": "import other\npub fn main() void { let x = other.main(3) }\n",
            "other.charmi": "pub fn main(x: i32) i32 { x }\n",
        })
        self.assertEqual(prog.main.symbol, "main")
        self.assertEqual(self.fn(prog, "other.main").symbol, "charmi.other:other.main")

    def test_private_items(self):
        diags = self.expect({
            "main.charmi": """\
                import util
                fn f(p: util.Point) i32 {
                    let a: util.Hidden = util.Hidden { v: 1 }   // <- N007 N008
                    let b = util.g()                            // <- N007
                    let c = p.y                                 // <- N008
                    let d = util.Point.zero()                   // <- N007
                    let e = util.nope                           // <- N001
                    let w = util                                // <- N014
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
                import main as me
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
                import a
                pub fn main() i32 {
                    a.b.f() +% a.c.f()   // <- N007
                }
                """,
            "a.charmi": "pub import b\nimport b as c\n",
            "b.charmi": "pub fn f() i32 { 1 }\n",
        })

    def test_pub_extern_block(self):
        self.expect({
            "main.charmi": """\
                import c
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
                import u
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
                import tok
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
        _, prog, diags = self.program({"main.charmi": "import tok\npub fn main() i32 { 0 }\n",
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
                import tok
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
                import res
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
                import b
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
                import b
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

    def test_raw_pointer_externs_of_any_pointee_agree(self):
        # D-375: raw pointers are one C pointer whatever they point to, so a
        # module's own opaque type may bind a function another module binds.
        prog = self.ok({
            "main.charmi": """\
                import b
                const Mine = @repr(c) struct {}
                extern "c" { fn free(p: ?*mut Mine) void }
                pub fn main() i32 { b.g() }
                """,
            "b.charmi": """\
                const Theirs = @repr(c) struct { x: i32 }
                extern "c" { fn free(p: *u8) void }
                pub fn g() i32 { 0 }
                """,
        })
        diags = Diagnostics()
        cprog = lower.lower_program(prog, diags)
        self.assertEqual(diags.items, [])
        a = lower_extern("free", [T.RawPtrType(T.U8, True, True)], T.VOID)
        b = lower_extern("free", [T.RawPtrType(T.I32, False)], T.VOID)
        gen = codegen.ModuleGen(empty_cir(), codegen.Options(), "x86_64-unknown-linux-gnu", "")
        self.assertIs(gen.declare_extern(a), gen.declare_extern(b))
        c = lower_extern("free", [T.USIZE], T.VOID)
        with self.assertRaises(codegen.CodegenInternalError):
            gen.declare_extern(c)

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
                import u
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
            "main.charmi": "import u\npub fn main() i32 { 0 }\n",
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
                import cap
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
        sp = project.make_search_path(None, self.root, [], os.path.join(self.root, "std"))
        self.assertEqual(sp.module_files(["isdir"]), [])
        self.assertEqual(sp.odd_module_paths(["isdir"]), [os.path.join(self.root, "isdir.charmi")])

    def test_display_names_avoid_entry_consts(self):
        scope, prog, diags = self.program({
            "main.charmi": """\
                import b
                import util as top
                const util = struct {
                    pub const Point = struct { pub x: i32 }
                }
                // Module `sub.util` would print like this const's `sub.util.Point`.
                const sub = struct {
                    pub const util = struct {
                        pub const Point = struct { pub x: i32 }
                    }
                }
                pub fn main() i32 {
                    let p = util.Point { x: 1 }
                    b.take(p)
                    0
                }
                """,
            "b.charmi": "import sub.util\npub fn take(p: util.Point) void {}\n",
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
            "app/main.charmi": "import std.m\nimport util\npub fn main() i32 { m.f() +% util.g() }\n",
            "app/util.charmi": "pub fn g() i32 { 1 }\nfn bad() i32 { true }\n",
            "lib/m.charmi": "pub fn f() i32 { 1 }\n",
        })
        entry = os.path.join(self.root, "app", "main.charmi")
        argv = [*compiler.command(), "check", entry, "--error-format=short",
                "--stdlib", os.path.join(self.root, "lib")]
        proc = subprocess.run(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        # The error is reported in the imported file, with its path.
        self.assertIn(os.path.join(self.root, "app", "util.charmi") + ":2:16: error[T001]", proc.stderr)
        # A `--stdlib` that is not a directory is a usage error (D-109).
        argv[argv.index("--stdlib") + 1] = os.path.join(self.root, "nowhere")
        proc = subprocess.run(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("error: `--stdlib` directory `" + os.path.join(self.root, "nowhere") + "` does not exist",
                      proc.stderr)

    def test_check_import_of_a_directory(self):
        # The corpus cannot hold a directory named `*.charmi` (the LSP corpus
        # tests open every `*.charmi` path), so the D-089 N009 case is here.
        write_tree(self.root, {
            "main.charmi": "// a module path that is a directory\nimport isdir\npub fn main() i32 { 0 }\n",
            "isdir.charmi/keep.txt": "",
        })
        entry = os.path.join(self.root, "main.charmi")
        argv = [*compiler.command(), "check", entry, "--error-format=short"]
        proc = subprocess.run(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        lines = [line for line in proc.stderr.split("\n") if "error[" in line]
        self.assertEqual(lines, [f"{entry}:2:1: error[N009]: cannot find module `isdir`: "
                                 f"`{os.path.join(self.root, 'isdir.charmi')}` is not a regular file"])




class TestNameTests(ModuleTestCase):
    """Phase 5a (decisions D-210): two tests of one module named alike are
    N002, labelled at both; tests of different modules may share a name,
    and a test defines no name (an item named like it is no clash)."""

    def test_duplicate_test_names(self):
        diags = self.expect({
            "main.charmi": """\
                import util
                fn adds() u32 { 1 }
                test "adds" {}
                test "adds" {}  // <- N002
                test "subs" {}
                pub fn main() i32 { util.f().truncate(i32) +% adds().truncate(i32) }
                """,
            "util.charmi": """\
                pub fn f() u32 { 2 }
                test "adds" {}
                test "x" {}
                test "x" {}  // <- N002
                """,
        })
        d = [x for x in diags.items if x.span is not None and x.span.line == 4 and x.code == "N002"][0]
        self.assertEqual(d.message, 'two tests are named `test "adds"`')
        self.assertEqual([lab.span.line for lab in d.secondary], [3])


if __name__ == "__main__":
    unittest.main()

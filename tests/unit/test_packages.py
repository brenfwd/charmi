"""Unit tests for phase 2.1: Java-style packages and imports (spec 7.6;
decisions D-100..D-108).

Programs are written to a temporary directory and compiled with
``parser.parse`` + ``resolve.resolve`` + ``sema.check`` (like
tests/unit/test_modules.py), or through the command line for the entry
point, ``-I`` and warning behaviour.  Expected diagnostics are ``// <-
CODE`` markers in any file.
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
from charmi0 import diagnostics as D
from charmi0 import parser, project, resolve, sema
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


def front(entry: str, stdlib: str | None = None, entry_main: bool = True,
          overlay: dict[str, str] | None = None):
    with open(entry, encoding="utf-8") as f:
        text = f.read()
    real = os.path.realpath(entry)
    if overlay is not None and real in overlay:
        text = overlay[real]
    diags = Diagnostics()
    module = parser.parse(SourceFile(entry, text), diags)
    scope = resolve.resolve(module, diags, stdlib, entry_main=entry_main, overlay=overlay)
    prog = sema.check(module, scope, diags)
    return scope, prog, diags


def markers(files: dict[str, str]) -> set[tuple[str, str, int]]:
    out: set[tuple[str, str, int]] = set()
    for rel in files:
        lines = textwrap.dedent(files[rel]).split("\n")
        for i, line in enumerate(lines):
            pos = line.find("// <-")
            if pos < 0:
                continue
            for code in line[pos + 5:].replace(",", " ").split():
                out.add((rel, code, i + 1))
    return out


def reported(root: str, diags: Diagnostics) -> set[tuple[str, str, int]]:
    out: set[tuple[str, str, int]] = set()
    for d in diags.items:
        if d.severity == "note":
            continue
        if d.span is None:
            out.add(("<none>", d.code, 0))
        else:
            out.add((os.path.relpath(d.span.file.path, root), d.code, d.span.line))
    return out


class PackageTestCase(unittest.TestCase):
    """Programs in a package: ``charmi.toml`` + ``src/`` (entry
    ``src/main.charmi``) unless ``files`` has its own ``charmi.toml``."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def program(self, files: dict[str, str], entry: str = "src/main.charmi", **kw):
        if "charmi.toml" not in files:
            files = dict(files)
            files["charmi.toml"] = ""
        write_tree(self.root, files)
        return front(os.path.join(self.root, entry), **kw)

    def ok(self, files: dict[str, str], **kw):
        scope, prog, diags = self.program(files, **kw)
        errors = [d for d in diags.items if d.severity == "error"]
        self.assertEqual(errors, [], "unexpected diagnostics:\n" + diags.render("short"))
        return scope, prog

    def expect(self, files: dict[str, str], **kw) -> Diagnostics:
        _, _, diags = self.program(files, **kw)
        want = markers(files)
        self.assertTrue(len(want) > 0, "expect() needs markers")
        self.assertEqual(reported(self.root, diags), want, "diagnostics:\n" + diags.render("short"))
        return diags


# ---------------------------------------------------------------------------
# Module paths, the package line, the import forms (D-100, D-102, D-103)


class ImportFormTests(PackageTestCase):
    def test_module_paths_and_packages(self):
        scope, _ = self.ok({
            "src/main.charmi": "import net.http.client\nimport std.fmt\npub fn main() i32 { client.f() }\n",
            "src/net/http/client.charmi": "package net.http\npub fn f() i32 { 1 }\n",
            "std/fmt.charmi": "",
        }, stdlib=os.path.join(self.root, "std"))
        mods = [(m.module_path, m.package_path, m.display_name, m.root.kind) for m in scope.graph.modules]
        self.assertEqual(mods, [("main", "", "", "package"), ("net.http.client", "net.http", "net.http.client",
                                                                  "package"), ("std.fmt", "std", "std.fmt", "std")])

    def test_each_form_binds_the_right_thing(self):
        scope, prog = self.ok({
            "src/main.charmi": """\
                import a.b
                import a.b as alias
                import a.b.Item
                import a.b.Item as Renamed
                import a.b.*
                import a.*
                pub fn main() i32 {
                    let x: Item = Renamed { v: b.one() +% alias.one() +% two() +% c.three() }
                    x.v
                }
                """,
            "src/a/b.charmi": "pub const Item = struct { pub v: i32 }\npub fn one() i32 { 1 }\n"
                              "pub fn two() i32 { 2 }\nfn hidden() i32 { 0 }\n",
            "src/a/c.charmi": "pub fn three() i32 { 3 }\n",
        })
        main_ms = scope.graph.modules[0]
        self.assertEqual(sorted(main_ms.symbols), ["alias", "b", "main"])
        self.assertEqual(sorted(main_ms.item_imports), ["Item", "Renamed"])
        b_ms = scope.graph.by_module_path["a.b"]
        self.assertIs(main_ms.item_imports["Item"].target, b_ms.lookup("Item"))
        self.assertEqual([(s.kind, s.package) for s in main_ms.star_imports], [("module", ""), ("package", "a")])
        self.assertEqual(sorted(main_ms.star_imports[1].modules), ["b", "c"])
        # On demand: visible items only; a single item or a declaration first.
        self.assertEqual(resolve.lookup_unqualified(main_ms, "two"), [b_ms.lookup("two")])
        self.assertEqual(resolve.lookup_unqualified(main_ms, "hidden"), [])
        self.assertEqual(resolve.lookup_unqualified(main_ms, "nothing"), [])
        self.assertIs(resolve.lookup_unqualified(main_ms, "b")[0], main_ms.lookup("b"))
        self.assertEqual(sorted(f.name for f in prog.functions), ["a.b.hidden", "a.b.one", "a.b.two", "a.c.three",
                                                                  "main"])

    def test_module_wins_over_an_item_of_the_same_path(self):
        # `import a.b` is module a.b if src/a/b.charmi exists, even if module
        # `a` has an item `b` (D-103).
        scope, _ = self.ok({
            "src/main.charmi": "import a.b\npub fn main() i32 { b.f() }\n",
            "src/a.charmi": "pub fn b() i32 { 0 }\n",
            "src/a/b.charmi": "pub fn f() i32 { 1 }\n",
        })
        self.assertIsInstance(scope.graph.modules[0].lookup("b"), resolve.ImportSymbol)

    def test_relative_imports_name_the_absolute_path(self):
        diags = self.expect({
            "src/main.charmi": "import ./util  // <- N009\nimport ./geo  // <- N009\n"
                               "import ../outside  // <- N009\npub fn main() i32 { 0 }\n",
            "src/util.charmi": "",
            "src/geo/mod.charmi": "",
            "outside.charmi": "",
        })
        helps = [d.help for d in diags.items]
        self.assertIn("write `import util`", helps[0])
        self.assertIn("`mod.charmi` no longer names its directory", helps[1])
        self.assertIn("write `import geo`", helps[1])
        self.assertIn("not under any of them", helps[2])

    def test_package_imported_like_a_module(self):
        diags = self.expect({
            "src/main.charmi": "import net  // <- N009\nimport old  // <- N009\npub fn main() i32 { 0 }\n",
            "src/net/tcp.charmi": "",
            "src/old/mod.charmi": "",
        })
        self.assertIn("`net` is a package", diags.items[0].message)
        self.assertIn("import net.*", diags.items[0].help)
        self.assertIn("move", diags.items[1].help)

    def test_package_line(self):
        diags = self.expect({
            "src/main.charmi": "import a.b\nimport a.c\nimport top\npub fn main() i32 { 0 }\n",
            "src/a/b.charmi": "package a\n",
            "src/a/c.charmi": "package a.c  // <- N010\n",
            "src/top.charmi": "package top  // <- N010\n",
        })
        messages = sorted(d.message for d in diags.items)
        self.assertIn("it is in package `a`", messages[0])
        self.assertIn("directly under the source root", messages[1])

    def test_standalone_entry_package_line(self):
        # Without charmi.toml the entry's directory is the root: no package.
        write_tree(self.root, {"solo.charmi": "package solo  // <- N010\npub fn main() i32 { 0 }\n"})
        _, _, diags = front(os.path.join(self.root, "solo.charmi"))
        self.assertEqual([d.code for d in diags.items], ["N010"])

    def test_entry_outside_the_roots(self):
        # `charmi0 build tests/http_test.charmi` (spec 7.6's layout): the file
        # uses the package's roots; it is named by its stem but a module of
        # the same path is still the root's file (D-100).
        scope, _ = self.ok({
            "tests/http_test.charmi": "import util\nimport http_test as h\npub fn main() i32 { util.f() +% h.g() }\n",
            "src/util.charmi": "pub fn f() i32 { 1 }\n",
            "src/http_test.charmi": "pub fn g() i32 { 2 }\n",
        }, entry="tests/http_test.charmi")
        mods = [(m.module_path, m.root is None) for m in scope.graph.modules]
        self.assertEqual(mods, [("http_test", True), ("util", False), ("http_test", False)])

    def test_star_import_of_a_package_loads_its_modules(self):
        scope, _ = self.ok({
            "src/main.charmi": "import p.*\npub fn main() i32 { x.f() }\n",
            "src/p/x.charmi": "pub fn f() i32 { 1 }\n",
            "src/p/y.charmi": "pub fn g() i32 { 2 }\n",
            "src/p/not-a-module.charmi": "this is not even Charmi",
            "src/p/sub/z.charmi": "this is not loaded either",
        })
        self.assertEqual([m.module_path for m in scope.graph.modules], ["main", "p.x", "p.y"])


# ---------------------------------------------------------------------------
# Conflicts (D-105)


class ConflictTests(PackageTestCase):
    def test_n011_cases(self):
        diags = self.expect({
            "src/main.charmi": """\
                import m.X
                import n.X                // <- N011
                import m
                import n as m             // <- N011
                import m.f                // <- N011
                fn f() void {}
                import m.X
                import m as m
                pub fn main() i32 { 0 }
                """,
            "src/m.charmi": "pub const X = 1\npub fn f() void {}\n",
            "src/n.charmi": "pub const X = 2\n",
        })
        # The later import is the error; the same item / module again is not.
        messages = [d.message for d in diags.items]
        self.assertIn("the import of `X` conflicts with another import of `X`", messages)

    def test_n011_import_vs_declaration(self):
        diags = self.expect({
            "src/main.charmi": "import m.f  // <- N011\nfn f() void {}\nimport m.X as main  // <- N011\n"
                               "pub fn main() i32 { 0 }\n",
            "src/m.charmi": "pub const X = 1\npub fn f() void {}\n",
        })
        self.assertIn("conflicts with the declaration of `f`", diags.items[0].message)
        self.assertEqual(len(diags.items[0].secondary), 1)

    def test_n012_lists_both_sources(self):
        diags = self.expect({
            "src/main.charmi": """\
                import m.*
                import n.*
                pub fn main() i32 {
                    let a = X                 // <- N012
                    let b = X +% X            // <- N012
                    0
                }
                """,
            "src/m.charmi": "pub const X = 1\n",
            "src/n.charmi": "pub const X = 2\n",
        })
        d = diags.items[0]
        self.assertIn("`import m.*` (const `X` of module `m`)", d.message)
        self.assertIn("`import n.*` (const `X` of module `n`)", d.message)
        self.assertEqual(len(d.secondary), 2)
        self.assertEqual(len(diags.items), 3)  # once per use

    def test_single_item_and_declaration_shadow_on_demand(self):
        self.ok({
            "src/main.charmi": "import m.*\nimport n.*\nimport n.X\nconst Y = 5\n"
                               "pub fn main() i32 { X +% Y }\n",
            "src/m.charmi": "pub const X = 1\npub const Y = 1\n",
            "src/n.charmi": "pub const X = 2\npub const Y = 2\n",
        })


# ---------------------------------------------------------------------------
# pub(package) (D-104)


class PackageVisibilityTests(PackageTestCase):
    def test_flags_on_symbols_types_and_fields(self):
        scope, prog = self.ok({
            "src/main.charmi": "import p.a\npub fn main() i32 { 0 }\n",
            "src/p/a.charmi": """\
                pub(package) fn f() i32 { 0 }
                pub(package) const T = pub(package) destructure linear struct {
                    pub(package) x: i32,
                    pub y: i32,
                    z: i32,
                }
                pub(package) extern "c" { fn abs(x: i32) i32 }
                """,
        })
        a = scope.graph.by_module_path["p.a"]
        f = a.lookup("f")
        self.assertEqual((f.is_pub, f.pub_package), (False, True))
        self.assertTrue(a.lookup("abs").pub_package)
        st = [s for s in prog.structs if s.name == "p.a.T"][0]
        self.assertEqual((st.package_destructure, st.pub_destructure, st.package_exported, st.exported),
                         (True, False, True, False))
        self.assertEqual([(fl.is_pub, fl.pub_package) for fl in st.fields], [(False, True), (True, False),
                                                                              (False, False)])

    def test_same_directory_is_the_package(self):
        self.expect({
            "src/main.charmi": "import p.a\nimport p.b\nimport q.c\npub fn main() i32 { b.g() +% c.h() }\n",
            "src/p/a.charmi": "pub(package) fn f() i32 { 1 }\n",
            "src/p/b.charmi": "import p.a\npub fn g() i32 { a.f() }\n",
            "src/q/c.charmi": "import p.a\npub fn h() i32 { a.f() }  // <- N007\n",
        })

    def test_root_level_modules_share_the_unnamed_package(self):
        self.ok({
            "src/main.charmi": "import util\npub fn main() i32 { util.f() }\n",
            "src/util.charmi": "pub(package) fn f() i32 { 1 }\n",
        })

    def test_struct_literal_n008_names_the_blocking_scope(self):
        # Review of phase 2.1 (D-109): "outside its module" when a
        # module-private field blocks the literal, even inside the package;
        # "outside its package" only when the blocking fields are
        # `pub(package)` ones seen from another package.
        diags = self.expect({
            "src/main.charmi": "import p.a\nimport p.b\n"
                               "pub fn main() i32 { let o = a.Open { x: 1 }  // <- N008\n 0 }\n",
            "src/p/a.charmi": "pub const Mixed = struct { pub(package) x: i32, y: i32 }\n"
                              "pub const Open = struct { pub(package) x: i32 }\n"
                              "pub const Both = struct { pub(package) x: i32, y: i32, pub z: i32 }\n",
            "src/p/b.charmi": "import p.a\n"
                              "pub fn f() i32 { let m = a.Mixed { x: 1, y: 2 }  // <- N008\n 0 }\n",
        })
        text = diags.render("short")
        self.assertIn("cannot construct `p.a.Mixed` outside its module: field `y` is private\n", text)
        self.assertIn("cannot construct `p.a.Open` outside its package: field `x` is not visible here\n", text)
        diags = self.expect({
            "src/main.charmi": "import p.a\n"
                               "pub fn main() i32 { let o = a.Both { x: 1, y: 2, z: 3 }  // <- N008\n 0 }\n",
            "src/p/a.charmi": "pub const Both = struct { pub(package) x: i32, y: i32, pub z: i32 }\n",
        })
        self.assertIn("cannot construct `p.a.Both` outside its module: fields `x`, `y` are not visible here\n",
                      diags.render("short"))


# ---------------------------------------------------------------------------
# Shadowing (N013) and warnings (D-106)


class WarningTests(PackageTestCase):
    def test_n013_once_per_module_path_and_first_root_wins(self):
        scope, _, diags = self.program({
            "charmi.toml": '[source]\npath = ["vendor"]\n',
            "src/main.charmi": "import u\nimport u as again\npub fn main() i32 { u.f() }\n",
            "src/u.charmi": "pub fn f() i32 { 1 }\n",
            "vendor/u.charmi": "pub fn f() i32 { true }\n",
        })
        self.assertEqual([(d.severity, d.code, d.span.line) for d in diags.items], [("warning", "N013", 1)])
        self.assertFalse(diags.has_errors)
        self.assertEqual(scope.graph.by_module_path["u"].path, os.path.join(self.root, "src", "u.charmi"))
        self.assertIn("warning[N013]", diags.render("short"))
        self.assertIn("warning: 1 warning emitted", diags.render("human"))

    def test_same_file_through_two_roots_is_no_shadow(self):
        _, _, diags = self.program({
            "charmi.toml": '[source]\npath = ["src"]\n',
            "src/main.charmi": "import u\npub fn main() i32 { u.f() }\n",
            "src/u.charmi": "pub fn f() i32 { 1 }\n",
        })
        self.assertEqual(diags.items, [])

    def test_warning_and_error_codes_are_separate(self):
        diags = Diagnostics()
        with self.assertRaises(ValueError):
            diags.error("N013", "x", None)
        with self.assertRaises(ValueError):
            diags.warning("N001", "x", None)
        diags.warning("N013", "w", None)
        self.assertEqual((diags.error_count(), diags.warning_count(), diags.has_errors), (0, 1, False))
        diags.note("n", None)
        self.assertEqual(diags.render("short"), "<unknown>:0:0: warning[N013]: w\n<unknown>:0:0: note: n\n")
        for code in ("N010", "N011", "N012", "N013", "N014", "D004"):
            self.assertIn(code, D.ERROR_CODES)
        self.assertEqual(D.WARNING_CODES, {"N013", "M005", "W001"})


# ---------------------------------------------------------------------------
# The language server's view of a package (entry_main, overlay)


class AnalysisOptionsTests(PackageTestCase):
    def test_non_entry_module_has_no_main_check(self):
        files = {"src/main.charmi": "pub fn main() i32 { 0 }\n", "src/lib.charmi": "fn main(x: i32) i32 { x }\n"}
        _, _, diags = self.program(files, entry="src/lib.charmi")
        self.assertEqual([d.code for d in diags.items], ["T013"])
        _, _, diags = self.program(files, entry="src/lib.charmi", entry_main=False)
        self.assertEqual(diags.items, [])

    def test_overlay_replaces_file_text(self):
        write_tree(self.root, {"charmi.toml": "", "src/main.charmi": "import u\npub fn main() i32 { u.f() }\n",
                               "src/u.charmi": "pub fn f() i32 { true }\n"})
        overlay = {os.path.realpath(os.path.join(self.root, "src", "u.charmi")): "pub fn f() i32 { 1 }\n"}
        _, _, diags = front(os.path.join(self.root, "src", "main.charmi"), overlay=overlay)
        self.assertEqual(diags.items, [])


# ---------------------------------------------------------------------------
# Command line: no FILE, `main =`, FILE inside a package, -I (D-100, D-107)


def charmi0(args: list[str], cwd: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    return subprocess.run(compiler.command() + args, cwd=cwd, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True)


class CliTests(PackageTestCase):
    def test_parse_search_path_flags(self):
        a = cli.parse_args(["build", "x.charmi", "-I", "a", "--path", "b", "-Ic", "--path=d"])
        self.assertEqual(a.search_paths, ["a", "b", "c", "d"])
        self.assertIsNone(cli.parse_args(["check"]).file)

    def test_build_without_file_in_a_package(self):
        write_tree(self.root, {
            "charmi.toml": '[package]\nname = "demo"\n[extra]\nx = 1\n',
            "src/main.charmi": 'import tool\nextern "c" { fn puts(s: *u8) i32 }\n'
                               'pub fn main() i32 { unsafe { puts("hi".ptr) }\n tool.code() }\n',
            "src/tool.charmi": "pub fn code() i32 { 3 }\n",
        })
        sub = os.path.join(self.root, "src")
        proc = charmi0(["run"], sub)  # found by walking up from the working directory
        self.assertEqual((proc.returncode, proc.stdout), (3, "hi\n"), proc.stderr)
        self.assertIn("note: `extra` in", proc.stderr)
        proc = charmi0(["build"], self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "demo")))  # named after the package
        proc = charmi0(["check", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_main_override_and_missing_entry(self):
        write_tree(self.root, {
            "charmi.toml": '[package]\nmain = "app.cli"\n',
            "src/app/cli.charmi": "package app\npub fn main() i32 { 4 }\n",
            "src/main.charmi": "pub fn main() i32 { true }\n",
        })
        proc = charmi0(["run"], self.root)
        self.assertEqual(proc.returncode, 4, proc.stderr)
        write_tree(self.root, {"charmi.toml": '[package]\nmain = "nope"\n'})
        proc = charmi0(["check", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("charmi.toml:2:1: error[N009]: cannot find the entry module `nope` of `charmi.toml`: "
                      "`src/nope.charmi` does not exist\n", proc.stderr)

    def test_missing_entry_messages(self):
        # Review of phase 2.1: the message says which files do not exist, it
        # is located in charmi.toml even when `main` is defaulted, and the
        # help repeats no setting the user already made (D-107, D-109).
        write_tree(self.root, {"charmi.toml": '[package]\nname = "x"\n', "src/other.charmi": ""})
        proc = charmi0(["check", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr, "charmi.toml:1:1: error[N009]: cannot find the entry module `main` of "
                                      "`charmi.toml`: `src/main.charmi` does not exist\n")
        proc = charmi0(["check"], self.root)
        self.assertIn("help: create `src/main.charmi`, or name another entry module with `main = \"app.cli\"`",
                      proc.stderr)
        write_tree(self.root, {"charmi.toml": '[package]\nmain = "app"\n[source]\nroots = ["src", "gen"]\n',
                               "src/app/cli.charmi": ""})
        proc = charmi0(["check"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[N009]: cannot find the entry module `app` of `charmi.toml`: neither "
                      "`src/app.charmi` nor `gen/app.charmi` exists (`src/app` is a directory: a package, not a "
                      "module)\n --> charmi.toml:2:1\n", proc.stderr)
        self.assertIn("help: create `src/app.charmi`, or set `main` to the module path of an existing module",
                      proc.stderr)

    def test_without_file_outside_a_package(self):
        proc = charmi0(["check"], self.root)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("needs a FILE, or must run inside a package", proc.stderr)

    def test_top_level_main_key_gets_a_hint(self):
        write_tree(self.root, {"charmi.toml": 'main = "app"\n', "src/main.charmi": "pub fn main() i32 { 0 }\n"})
        proc = charmi0(["check", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("charmi.toml:1:1: note: `main` in", proc.stderr)
        self.assertIn("`[package]` table", proc.stderr)

    def test_invalid_manifest_stops(self):
        write_tree(self.root, {"charmi.toml": "[package\n", "src/main.charmi": "pub fn main() i32 { 0 }\n"})
        proc = charmi0(["check", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("charmi.toml:1:1: error[D004]", proc.stderr)
        proc = charmi0(["check", "src/main.charmi", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[D004]", proc.stderr)

    def test_file_inside_a_package_uses_its_roots(self):
        write_tree(self.root, {
            "charmi.toml": '[source]\nroots = ["lib"]\n',
            "lib/app/cmd.charmi": "import util.text\npub fn main() i32 { text.n() }\n",
            "lib/util/text.charmi": "pub fn n() i32 { 5 }\n",
        })
        proc = charmi0(["run", os.path.join("lib", "app", "cmd.charmi")], self.root)
        self.assertEqual(proc.returncode, 5, proc.stderr)

    def test_include_roots_come_after_the_package(self):
        write_tree(self.root, {
            "charmi.toml": '[source]\npath = ["vendor"]\n',
            "src/main.charmi": "import a\nimport b\nimport c\npub fn main() i32 { a.n() *% 100 +% b.n() *% 10 +% c.n() }\n",
            "src/a.charmi": "pub fn n() i32 { 1 }\n",
            "vendor/b.charmi": "pub fn n() i32 { 2 }\n",
            "inc/a.charmi": "pub fn n() i32 { 7 }\n",
            "inc/b.charmi": "pub fn n() i32 { 8 }\n",
            "inc/c.charmi": "pub fn n() i32 { 3 }\n",
        })
        proc = charmi0(["run", "-I", "inc", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 123, proc.stderr)
        warnings = sorted(line for line in proc.stderr.split("\n") if "warning[N013]" in line)
        self.assertEqual(len(warnings), 2, proc.stderr)
        self.assertIn("module `a` in `inc/a.charmi` is shadowed by `src/a.charmi`", warnings[0])
        self.assertIn("module `b` in `inc/b.charmi` is shadowed by `vendor/b.charmi`", warnings[1])


class ReviewRegressionTests(PackageTestCase):
    """Phase 2.1 review findings (D-109), mostly through the command line."""

    def test_display_names_avoid_nested_items_of_other_modules(self):
        # Module `a`'s `const b` prints its nested `c` as `a.b.c`, so module
        # `a.b` is displayed by its path (`a/b.c`), whichever is loaded first.
        files = {
            "src/a.charmi": "pub const b = struct {\n    pub v: i32,\n"
                            "    pub const c = struct { pub w: i64 }\n}\n",
            "src/a/b.charmi": "package a\npub const c = struct { pub w: i64 }\n",
        }
        for imports in ["import a\nimport a.b\n", "import a.b\nimport a\n"]:
            files["src/main.charmi"] = (imports + "fn take(v: a.b.c) i64 { v.w }\n"
                                        "pub fn main() i32 { let r = take(b.c { w: 3 })  // <- T001\n 0 }\n")
            diags = self.expect(files)
            self.assertIn("mismatched types: expected `a.b.c`, found `a/b.c`", diags.render("short"))

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): an entry file in a later source root: `import util.a` resolves to the entry file, and the N013 text differs
    def test_entry_file_in_a_later_root_is_shadowed_for_imports(self):
        # FILE is `vendor/util/a.charmi`, but `src` comes first on the search
        # path: `import util.a` names `src/util/a.charmi` (the first root
        # wins), and N013 says the entry is compiled, not that it is not.
        write_tree(self.root, {
            "charmi.toml": '[source]\npath = ["vendor"]\n',
            "src/util/a.charmi": "package util\npub fn who() i32 { 1 }\n",
            "vendor/util/a.charmi": "package util\nimport util.b\nimport util.a as again\n"
                                    "pub fn who() i32 { 2 }\n"
                                    "pub fn main() i32 { b.who_a() *% 10 +% again.who() *% 100 +% who() }\n",
            "vendor/util/b.charmi": "package util\nimport util.a\npub fn who_a() i32 { a.who() }\n",
        })
        proc = charmi0(["run", "--error-format=short", os.path.join("vendor", "util", "a.charmi")], self.root)
        self.assertEqual(proc.returncode, 112, proc.stderr)
        self.assertEqual(proc.stderr, "vendor/util/a.charmi:3:1: warning[N013]: module `util.a` in the entry file "
                                      "`vendor/util/a.charmi` is shadowed by `src/util/a.charmi`\n")
        proc = charmi0(["run", os.path.join("vendor", "util", "a.charmi")], self.root)
        self.assertIn("the entry module `vendor/util/a.charmi` is compiled but cannot be imported by its path",
                      proc.stderr)
        self.assertNotIn("is not compiled", proc.stderr)

    def test_entry_named_unlike_a_module_is_in_its_package(self):
        # `my-test.charmi` has no module path, but it is in the directory of
        # package `net`: its `package net` line is right, as is its use of a
        # `pub(package)` fn of `net.a`; a wrong line names package `net`.
        write_tree(self.root, {
            "charmi.toml": "",
            "src/net/a.charmi": "package net\npub(package) fn secret() i32 { 6 }\n",
            "src/net/my-test.charmi": "package net\nimport net.a\npub fn main() i32 { a.secret() }\n",
            "src/net/odd-wrong.charmi": "package other\npub fn main() i32 { 0 }\n",
        })
        proc = charmi0(["run", os.path.join("src", "net", "my-test.charmi")], self.root)
        self.assertEqual((proc.returncode, proc.stderr), (6, ""))
        proc = charmi0(["check", "--error-format=short", os.path.join("src", "net", "odd-wrong.charmi")], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr, "src/net/odd-wrong.charmi:1:1: error[N010]: `package other` does not match "
                                      "the directory of `src/net/odd-wrong.charmi`: it is in package `net`\n")

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): a keyword directory (`src/match/`) is treated as a package
    def test_keyword_directories_and_files_are_no_packages_or_modules(self):
        # A keyword cannot be spelled in an import or a `package` line, so
        # `src/match/` is no package and `net/fn.charmi` no module: a
        # package import skips it, and no help suggests `package match`.
        write_tree(self.root, {
            "charmi.toml": "",
            "src/main.charmi": "import net.*\npub fn main() i32 { ok.h() }\n",
            "src/net/ok.charmi": "package net\npub fn h() i32 { 3 }\n",
            "src/net/fn.charmi": "package net\npub fn g() i32 { true }\n",
            "src/match/z.charmi": "package wrong\nimport ./sib\npub fn main() i32 { 0 }\n",
            "src/match/sib.charmi": "pub fn s() i32 { 1 }\n",
        })
        proc = charmi0(["run"], self.root)
        self.assertEqual((proc.returncode, proc.stderr), (3, ""))
        proc = charmi0(["check", os.path.join("src", "match", "z.charmi")], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("write `package match`", proc.stderr)
        self.assertNotIn("import match", proc.stderr)
        self.assertIn("which belongs to no package: its path under the source root `src` has the keyword `match`",
                      proc.stderr)
        self.assertIn("`src/match/sib.charmi` has none: its path under the source root `src` has the keyword "
                      "`match`", proc.stderr)
        self.assertFalse(project.is_identifier("match"))
        self.assertIsNone(project.split_module_path("app.fn"))

    def test_package_name_must_be_a_file_name(self):
        # `[package] name` is the default executable (D-107): `..`, `.`, a
        # path or a name the linker would read as an option is D004 at the
        # key; an output path that is a directory is a clean D002, and an
        # explicit `-o -x` is a file, not a linker option (D-109).
        write_tree(self.root, {"src/main.charmi": "pub fn main() i32 { 0 }\n"})
        for name in ["..", ".", "-lm", "a/b", ""]:
            write_tree(self.root, {"charmi.toml": f'[package]\nname = "{name}"\n'})
            proc = charmi0(["build", "--error-format=short"], self.root)
            self.assertEqual(proc.returncode, 1, name)
            self.assertEqual(proc.stderr, "charmi.toml:2:1: error[D004]: `package.name` in `charmi.toml` must be "
                                          f"usable as the executable's file name, found `{name}`\n")
        write_tree(self.root, {"charmi.toml": '[package]\nname = "src"\n'})
        proc = charmi0(["build", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[D002]: cannot write the executable `src`: it is a directory", proc.stderr)
        self.assertNotIn("linking failed", proc.stderr)
        proc = charmi0(["build", "-o", "-x"], self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "-x")))

    def test_search_roots_must_exist(self):
        # `-I=vendor` is no silent root named `=vendor` (D-109).
        write_tree(self.root, {"src/main.charmi": "pub fn main() i32 { 0 }\n", "charmi.toml": "",
                               "vendor/v.charmi": ""})
        for argv, msg in [(["check", "-I=vendor"], "`-I` / `--path` directory `=vendor` does not exist (write "
                                                    "`-I vendor`, `-Ivendor` or `--path=vendor`)"),
                          (["check", "--path", "nope"], "`-I` / `--path` directory `nope` does not exist"),
                          (["check", "--stdlib", "nope"], "`--stdlib` directory `nope` does not exist")]:
            proc = charmi0(argv, self.root)
            self.assertEqual(proc.returncode, 2, argv)
            self.assertTrue(proc.stderr.startswith("error: " + msg + "\n"), proc.stderr)
        proc = charmi0(["check", "-Ivendor", "--path=vendor"], self.root)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))


if __name__ == "__main__":
    unittest.main()

"""Unit tests for phase 7a: packages with path and git dependencies,
``charmi.lock`` and the package cache (spec 7.3, 7.6; decisions D-424..;
charmi0/deps.py).

Manifest, lock and resolution errors (D004, D008, D009) are unit tests like
tests/unit/test_packages.py's, not corpus cases.  Git is exercised offline:
``tests/gitrepo.py`` builds bare repositories in a temporary directory
(``file://`` URLs, the clean git environment, a private package cache).
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

from tests import compiler

from charmi0 import deps, driver, parser, project, resolve, sema
from charmi0.diagnostics import Diagnostics, SourceFile
from tests import gitrepo
from tests.procs import performance

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PY = sys.executable


def write_tree(root: str, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = os.path.join(root, rel)
        d = os.path.dirname(path)
        if d != "":
            os.makedirs(d, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(text))


def pkg_toml(name: str | None, version: str | None = "1.0.0", deps_text: str = "", extra: str = "") -> str:
    out = "[package]\n"
    if name is not None:
        out += f'name = "{name}"\n'
    if version is not None:
        out += f'version = "{version}"\n'
    if deps_text != "":
        out += "\n[dependencies]\n" + deps_text
    if extra != "":
        out += "\n" + extra
    return out


def codes(diags: Diagnostics) -> list[tuple[str, int]]:
    return [(d.code, d.span.line if d.span else 0) for d in diags.items if d.severity != "note"]


def read_manifest(root: str, text: str) -> tuple[project.Manifest | None, Diagnostics]:
    path = os.path.join(root, "charmi.toml")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    diags = Diagnostics()
    return project.read_manifest(path, diags), diags


class TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="charmi-dep-"))
        self.cache = os.path.join(self.root, "pkg-cache")
        self.saved_xdg = os.environ.get("XDG_CACHE_HOME")
        os.environ["XDG_CACHE_HOME"] = os.path.join(self.root, "xdg")

    def tearDown(self) -> None:
        if self.saved_xdg is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = self.saved_xdg
        gitrepo.rmtree_force(self.root)

    def write(self, files: dict[str, str]) -> None:
        write_tree(self.root, files)

    def manifest(self, rel: str = "app") -> project.Manifest:
        diags = Diagnostics()
        m = project.read_manifest(os.path.join(self.root, rel, "charmi.toml"), diags)
        assert m is not None, diags.render("short")
        return m

    def resolve_deps(self, rel: str = "app", mode: str = "build") -> tuple[deps.Graph, Diagnostics]:
        m = self.manifest(rel)
        diags = Diagnostics()
        if mode == "build":
            g = deps.load_for_build(m, diags, self.cache)
        else:
            g = deps.fetch_graph(m, diags, self.cache, False, False, False, [])
        return g, diags

    def compile(self, rel: str = "app", entry: str = "src/main.charmi", tests: bool = False,
                check_only: bool = True) -> tuple[driver.Result, Diagnostics]:
        diags = Diagnostics()
        m = project.read_manifest(os.path.join(self.root, rel, "charmi.toml"), diags)
        assert m is not None
        opts = driver.Options(check_only=check_only, manifest=m, tests=tests, test_scope="package" if tests else "file")
        opts.package_cache = self.cache
        res = driver.compile_file(os.path.join(self.root, rel, entry), opts, diags)
        return res, diags


MAIN = "pub fn main() i32 { 0 }\n"


# ---------------------------------------------------------------------------
# charmi.toml: [dependencies] (D004)


class ManifestTests(TmpCase):
    def read(self, deps_text: str, table: str = "dependencies"):
        return read_manifest(self.root, f"[package]\nname = \"a\"\nversion = \"1\"\n\n[{table}]\n" + deps_text)

    def test_entries(self):
        m, diags = self.read(
            'util = { path = "../util" }\n'
            'http = { git = "https://h/x.git", rev = "0123abc", version = "^1.2" }\n'
            'tagged = { git = "file:///x.git", tag = "v1" }\n'
            'br = { git = "ssh://h/x.git", branch = "main" }\n')
        assert m is not None
        self.assertEqual(diags.items, [])
        self.assertEqual([(d.name, d.path, d.git, d.ref(), d.version) for d in m.dependencies],
                         [("util", "../util", None, ("", ""), None),
                          ("http", None, "https://h/x.git", ("rev", "0123abc"), "^1.2"),
                          ("tagged", None, "file:///x.git", ("tag", "v1"), None),
                          ("br", None, "ssh://h/x.git", ("branch", "main"), None)])
        self.assertEqual([d.span.line for d in m.dependencies], [6, 7, 8, 9])

    def test_dev_dependencies_and_subtable_form(self):
        m, diags = read_manifest(self.root, '[package]\nname = "a"\nversion = "1"\n\n[dev-dependencies]\n'
                                 'u = { path = "../u" }\n\n[dependencies.v]\npath = "../v"\nversion = "1"\n')
        assert m is not None
        self.assertEqual(diags.items, [])
        self.assertEqual([d.name for d in m.dev_dependencies], ["u"])
        self.assertEqual([(d.name, d.path, d.version, d.span.line) for d in m.dependencies], [("v", "../v", "1", 8)])

    def expect(self, deps_text: str, line: int = 6, table: str = "dependencies") -> Diagnostics:
        m, diags = self.read(deps_text, table)
        self.assertEqual([(d.code, d.span.line) for d in diags.items if d.severity == "error"], [("D004", line)],
                         diags.render("short"))
        self.assertEqual(len(m.dependencies if m is not None else []), 0)
        return diags

    def test_unknown_key_is_d004_at_the_key_line(self):
        diags = self.expect('u = { path = "../u", flavour = "x" }\n')
        self.assertIn("unknown key `flavour`", diags.items[0].message)

    def test_wrong_types(self):
        self.expect('u = { path = 3 }\n')
        self.expect('u = { path = "../u", version = 1 }\n')
        self.expect('u = "../u"\n')
        self.expect('u = { git = "file:///x", rev = true }\n')

    def test_path_and_git_together(self):
        diags = self.expect('u = { path = "../u", git = "file:///x", rev = "abcdef0" }\n')
        self.assertIn("both `path` and `git`", diags.items[0].message)

    def test_a_source_and_a_ref_are_required(self):
        self.expect('u = { version = "1" }\n')
        self.expect('u = { git = "file:///x" }\n')
        self.expect('u = { git = "file:///x", rev = "abcdef0", tag = "v1" }\n')
        self.expect('u = { path = "../u", rev = "abcdef0" }\n')

    def test_bad_values(self):
        self.expect('u = { git = "file:///x", rev = "abc" }\n')  # fewer than 7 digits
        self.expect('u = { git = "file:///x", rev = "xyzxyzxyz" }\n')
        self.expect('u = { git = "file:///x", tag = "-v1" }\n')
        self.expect('u = { git = "file:///x", branch = "a..b" }\n')
        self.expect('u = { git = "--upload-pack=x", tag = "v1" }\n')
        self.expect('u = { git = "ext::sh -c x", tag = "v1" }\n')
        self.expect('u = { path = "../u", version = "latest" }\n')

    def test_ipv6_urls_are_not_helper_transports(self):
        m, diags = self.read('u = { git = "http://[::1]:8080/x.git", tag = "v1" }\n')
        self.assertEqual(diags.items, [])
        assert m is not None
        self.assertEqual(len(m.dependencies), 1)

    def test_keys_are_identifiers_not_std(self):
        d1 = self.expect('http-client = { path = "../h" }\n')
        self.assertIn("write `http_client`", d1.items[0].help)
        self.expect('std = { path = "../s" }\n')
        self.expect('match = { path = "../s" }\n')

    def test_not_a_table(self):
        m, diags = read_manifest(self.root, 'dependencies = 3\n')
        self.assertEqual(codes(diags), [("D004", 1)])

    def test_versions(self):
        req = project.parse_requirement
        ok = project.version_matches
        self.assertTrue(ok(req("1.2"), [1, 2, 0]))
        self.assertTrue(ok(req("1.2"), [1, 9, 3]))
        self.assertFalse(ok(req("1.2"), [1, 1, 9]))
        self.assertFalse(ok(req("1.2"), [2, 0, 0]))
        self.assertTrue(ok(req("^0.2"), [0, 2, 7]))
        self.assertFalse(ok(req("^0.2"), [0, 3, 0]))
        self.assertTrue(ok(req("0.0.3"), [0, 0, 3]))
        self.assertFalse(ok(req("0.0.3"), [0, 0, 4]))
        self.assertTrue(ok(req("1"), [1, 4, 0]))
        self.assertTrue(ok(req("1.0.0-beta"), [1, 0, 0]))
        self.assertIsNone(req("1.x"))
        self.assertIsNone(req(""))
        self.assertIsNone(project.parse_version("1.2.3.4"))


# ---------------------------------------------------------------------------
# Path dependencies: views, graph, errors (D008)


def app(deps_text: str, name: str = "app") -> dict[str, str]:
    return {"app/charmi.toml": pkg_toml(name, "0.1.0", deps_text), "app/src/main.charmi": MAIN}


def lib(name: str, version: str = "1.0.0", deps_text: str = "", files: dict[str, str] | None = None,
        dir: str | None = None) -> dict[str, str]:
    d = dir if dir is not None else name
    out = {f"{d}/charmi.toml": pkg_toml(name, version, deps_text)}
    for k, v in (files or {f"src/{name}.charmi": "pub fn f() i32 { 1 }\n"}).items():
        out[f"{d}/{k}"] = v
    return out


class PathGraphTests(TmpCase):
    def test_single_dependency(self):
        self.write({**app('util = { path = "../util" }\n'), **lib("util")})
        g, diags = self.resolve_deps()
        self.assertEqual(diags.items, [])
        self.assertEqual([(p.name, p.version, p.source) for p in g.packages], [("util", "1.0.0", "path+../util")])
        self.assertEqual([p.name for p in g.root_deps], ["util"])
        sp = project.search_path_with_deps(self.manifest(), "", [], None, Diagnostics(), self.cache)
        self.assertEqual([(r.kind, r.prefix) for r in sp.roots], [("package", []), ("dep", ["util"]), ("std", ["std"])])

    def test_diamond_and_override(self):
        self.write({**app('a = { path = "../a" }\nb = { path = "../b" }\nc = { path = "../c" }\n'),
                    **lib("a", deps_text='c = { path = "../c" }\n'),
                    **lib("b", deps_text='c = { path = "../c" }\n'),
                    **lib("c")})
        g, diags = self.resolve_deps()
        self.assertEqual(diags.items, [])
        self.assertEqual([p.name for p in g.packages], ["a", "b", "c"])
        self.assertEqual([[q.name for q in p.deps] for p in g.packages], [["c"], ["c"], []])
        # The same package reached through another directory (a symbolic
        # link) is the same source: real paths decide (D-424).
        os.symlink(os.path.join(self.root, "c"), os.path.join(self.root, "c-link"))
        self.write(lib("b", deps_text='c = { path = "../c-link" }\n'))
        g2, diags2 = self.resolve_deps()
        self.assertEqual(diags2.items, [])
        self.assertEqual(len(g2.packages), 3)

    def test_direct_entry_overrides_transitive(self):
        self.write({**app('a = { path = "../a" }\nc = { path = "../c2" }\n'),
                    **lib("a", deps_text='c = { path = "../c" }\n'), **lib("c"), **lib("c", dir="c2")})
        g, diags = self.resolve_deps()
        self.assertEqual(diags.items, [])
        self.assertEqual(g.by_name["c"].dir, os.path.normpath(os.path.join(self.root, "app", "../c2")))
        self.assertEqual([q.dir for q in g.by_name["a"].deps], [g.by_name["c"].dir])

    def test_conflict_between_transitive_sources(self):
        self.write({**app('a = { path = "../a" }\nb = { path = "../b" }\n'),
                    **lib("a", deps_text='c = { path = "../c" }\n'),
                    **lib("b", deps_text='c = { path = "../c2" }\n'),
                    **lib("c"), **lib("c", dir="c2")})
        g, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("D008", 6)])
        text = diags.items[0].message + " ".join(diags.items[0].notes)
        self.assertIn("two different sources", text)
        self.assertIn("app -> a -> c", text)
        self.assertIn("app -> b -> c", text)
        self.assertFalse(g.ok)

    def test_a_self_dependency_is_reported_in_its_manifest(self):
        self.write({**app('dep = { path = "../dep" }\n'), **lib("dep", deps_text='dep = { path = ".." }\n')})
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D008"], diags.render("short"))
        self.assertIn("depends on itself", diags.items[0].message)
        span = diags.items[0].span
        assert span is not None
        self.assertEqual((os.path.basename(os.path.dirname(span.file.path)), span.line), ("dep", 6))

    def test_a_cycle_is_reported_where_it_closes(self):
        self.write({**app('a = { path = "../a" }\n'), **lib("a", deps_text='b = { path = "../b" }\n'),
                    **lib("b", deps_text='a = { path = "../a" }\n')})
        g, diags = self.resolve_deps()
        span = diags.items[0].span
        assert span is not None
        self.assertEqual(os.path.basename(os.path.dirname(span.file.path)), "b")

    def test_a_dependency_cannot_have_the_roots_name(self):
        self.write({**app('app = { path = "../dep" }\n'), **lib("app", dir="dep")})
        g, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("D008", 6)])
        self.assertIn("root package's name", diags.items[0].message)

    def test_one_name_in_dependencies_and_dev_dependencies_is_d008(self):
        for second in ("../u", "../u2"):
            self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", 'u = { path = "../u" }\n',
                                                    f'[dev-dependencies]\nu = {{ path = "{second}" }}\n'),
                        "app/src/main.charmi": MAIN, **lib("u"), **lib("u", dir="u2")})
            g, diags = self.resolve_deps()
            self.assertEqual(codes(diags), [("D008", 9)], second)
            self.assertIn("both `[dependencies]` and `[dev-dependencies]`", diags.items[0].message)

    def test_cycle(self):
        self.write({**app('a = { path = "../a" }\n'), **lib("a", deps_text='b = { path = "../b" }\n'),
                    **lib("b", deps_text='a = { path = "../a" }\n')})
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D008"])
        self.assertIn("a -> b -> a", diags.items[0].message)

    def test_the_root_cannot_be_a_dependency(self):
        self.write({**app('a = { path = "../a" }\n'), **lib("a", deps_text='app = { path = "../app" }\n')})
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D008"])
        self.assertIn("root package itself", diags.items[0].message)

    def test_name_and_version_must_match(self):
        self.write({**app('u = { path = "../other" }\n'), **lib("other")})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("D008", 6)])
        self.assertIn("is the package `other`", diags.items[0].message)

    def test_missing_name_or_version(self):
        self.write({**app('u = { path = "../u" }\n'), "u/charmi.toml": pkg_toml(None), "u/src/u.charmi": ""})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("D008", 6)])
        self.assertIn("`[package] name`", diags.items[0].message)
        self.write({"u/charmi.toml": pkg_toml("u", None)})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("D008", 6)])
        self.assertIn("`[package] version`", diags.items[0].message)
        self.write({"u/charmi.toml": pkg_toml("u", "one")})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("D008", 6)])
        self.assertIn("not a version number", diags.items[0].message)

    def test_version_requirement(self):
        self.write({**app('u = { path = "../u", version = "1.2" }\n'), **lib("u", "1.4.0")})
        g, diags = self.resolve_deps()
        self.assertEqual(diags.items, [])
        self.write(lib("u", "2.0.0"))
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("D008", 6)])
        self.assertIn("is version 2.0.0, but", diags.items[0].message)
        # A transitive requirement is checked against the package the root overrides it with.
        self.write({**app('a = { path = "../a" }\nc = { path = "../c" }\n'),
                    **lib("a", deps_text='c = { path = "../c", version = "3" }\n'), **lib("c", "1.0.0")})
        _, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D008"])

    def test_hyphenated_names_are_underscored(self):
        self.write({**app('http_client = { path = "../hc" }\n'),
                    **lib("http-client", files={"src/c.charmi": "pub fn f() i32 { 1 }\n"}, dir="hc")})
        g, diags = self.resolve_deps()
        self.assertEqual(diags.items, [])
        self.assertEqual([p.name for p in g.packages], ["http_client"])

    def test_a_failed_dependency_does_not_cascade_into_n009(self):
        self.write({**app('u = { path = "../u" }\n'), "app/src/main.charmi": "import u.x\nimport w.y  // <- N009\n"
                    "pub fn main() i32 { x.f() }\n", "u/src/x.charmi": "pub fn f() i32 { 1 }\n"})
        res, diags = self.compile()
        self.assertEqual(codes(diags), [("D008", 6)])  # no manifest in `u`: one error, not an N009 per import

    def test_not_a_package_directory(self):
        self.write({**app('u = { path = "../u" }\n'), "u/src/u.charmi": ""})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("D008", 6)])
        self.assertIn("no `charmi.toml`", diags.items[0].message)

    def test_a_dependency_root_outside_its_directory(self):
        self.write({**app('u = { path = "../u" }\n'),
                    "u/charmi.toml": pkg_toml("u", extra='[source]\nroots = ["../elsewhere"]\n')})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("D008", 6)])
        self.assertIn("outside the package", diags.items[0].message)

    def test_entry_point_settings_of_a_dependency_are_noted(self):
        self.write({**app('u = { path = "../u" }\n'),
                    "u/charmi.toml": pkg_toml("u", extra='[source]\npath = ["../vendor"]\n').replace(
                        '[package]\n', '[package]\nmain = "other"\nmain-stack = "1M"\n'),
                    "u/src/u.charmi": ""})
        g, diags = self.resolve_deps()
        notes = [d.message for d in diags.items if d.severity == "note"]
        self.assertEqual(len(notes), 3, notes)
        self.assertTrue(g.ok)
        self.assertEqual(g.packages[0].roots, [os.path.normpath(os.path.join(self.root, "app", "../u/src"))])


class CollisionTests(TmpCase):
    def test_name_equal_to_a_root_module_or_directory(self):
        self.write({**app('util = { path = "../util" }\n'), **lib("util"), "app/src/util.charmi": ""})
        res, diags = self.compile()
        self.assertEqual(codes(diags), [("D008", 6)])
        self.assertIn("also a module or directory", diags.items[0].message)
        os.unlink(os.path.join(self.root, "app", "src", "util.charmi"))
        self.write({"app/src/util/x.charmi": ""})
        res, diags = self.compile()
        self.assertEqual(codes(diags), [("D008", 6)])

    def test_name_equal_to_a_module_of_another_dependency(self):
        # `a`'s module `b` is `a.b` in the root's view, so it clashes with
        # the package `b` only in a view that sees both unprefixed: `a`'s
        # own, when `a` depends on `b` (D-429).
        self.write({**app('a = { path = "../a" }\nb = { path = "../b" }\n'),
                    **lib("a", files={"src/b.charmi": "pub fn g() i32 { 1 }\n"}),
                    **lib("b", files={"src/n.charmi": "pub fn g() i32 { 2 }\n"}),
                    "app/src/main.charmi": "import a.b\nimport b.n\npub fn main() i32 { b.g() +% n.g() }\n"})
        res, diags = self.compile()
        self.assertEqual(codes(diags), [])
        self.write({"a/charmi.toml": pkg_toml("a", "1.0.0", 'b = { path = "../b" }\n')})
        res, diags = self.compile()
        self.assertEqual(codes(diags), [("D008", 7)])

    def test_source_path_and_cli_roots_cannot_overlap_a_dependency(self):
        self.write({**app('util = { path = "../util" }\n'), **lib("util", files={"src/x.charmi": ""})})
        m = self.manifest()
        m.path_entries = ["../util/src"]
        sp = project.search_path_with_deps(m, "", [], None, d1 := Diagnostics(), self.cache)
        self.assertEqual(codes(d1), [("D008", 6)])
        self.assertIn("overlaps", d1.items[0].message)
        sp = project.search_path_with_deps(self.manifest(), "", [os.path.join(self.root, "util")], None,
                                           d2 := Diagnostics(), self.cache)
        self.assertEqual(codes(d2), [("D008", 6)])

    def test_tests_root_cannot_overlap_a_dependency(self):
        self.write({**app('util = { path = "tests/util" }\n'), **lib("util", dir="app/tests/util",
                                                                     files={"src/x.charmi": ""})})
        m = self.manifest()
        sp = project.search_path_with_deps(m, "", [], None, Diagnostics(), self.cache)
        d = Diagnostics()
        # `tests/util/` is a dependency's directory inside `tests/`, an own root: the roots overlap
        # (and the package name is a directory of `tests/`).
        project.add_tests_root(sp, d)
        self.assertEqual(sorted(c for c, _ in codes(d)), ["D008", "D008"])
        self.assertTrue(any("overlaps" in x.message for x in d.items))


class ViewTests(TmpCase):
    def test_import_in_each_view(self):
        self.write({**app('mid = { path = "../mid" }\n'),
                    "app/src/main.charmi": "import mid.m\npub fn main() i32 { m.two() }\n",
                    **lib("mid", deps_text='leaf = { path = "../leaf" }\n',
                          files={"src/m.charmi": "import leaf.l\nimport sib\npub fn two() i32 { l.one() +% sib.s() }\n",
                                 "src/sib.charmi": "pub fn s() i32 { 1 }\n"}),
                    **lib("leaf", files={"src/l.charmi": "pub fn one() i32 { 1 }\n"})})
        res, diags = self.compile()
        self.assertEqual(diags.items, [], diags.render("short"))
        mods = [(m.module_path, m.local_segs, m.display_name, m.package.name if m.package else None)
                for m in res.scope.graph.modules]
        self.assertIn(("mid.m", ["m"], "mid.m", "mid"), mods)
        self.assertIn(("mid.sib", ["sib"], "mid.sib", "mid"), mods)
        self.assertIn(("leaf.l", ["l"], "leaf.l", "leaf"), mods)
        self.assertIn(("main", ["main"], "", "app"), mods)

    def test_the_root_does_not_see_transitive_dependencies(self):
        self.write({**app('mid = { path = "../mid" }\n'),
                    "app/src/main.charmi": "import leaf.l  // <- N009\npub fn main() i32 { 0 }\n",
                    **lib("mid", deps_text='leaf = { path = "../leaf" }\n'), **lib("leaf", files={"src/l.charmi": ""})})
        res, diags = self.compile()
        self.assertEqual(codes(diags), [("N009", 1)])
        self.assertIn("add `leaf` to `[dependencies]`", diags.items[0].help)
        self.assertNotIn("leaf", diags.items[0].message.split("(")[1])

    def test_a_dependency_does_not_see_the_roots_modules_or_its_siblings(self):
        self.write({**app('a = { path = "../a" }\nb = { path = "../b" }\n'),
                    "app/src/main.charmi": "import a.x\npub fn main() i32 { 0 }\n",
                    "app/src/helper.charmi": "pub fn h() i32 { 1 }\n",
                    **lib("a", files={"src/x.charmi": "import helper\nimport b.y\n"}), **lib("b", files={"src/y.charmi": ""})})
        res, diags = self.compile()
        self.assertEqual(sorted(codes(diags)), [("N009", 1), ("N009", 2)], diags.render("short"))
        helps = [d.help for d in diags.items]
        self.assertTrue(any("add `b` to `[dependencies]` in the `charmi.toml` of `a`" in h for h in helps), helps)

    def test_package_line_uses_the_local_path(self):
        self.write({**app('u = { path = "../u" }\n'),
                    "app/src/main.charmi": "import u.sub.x\nimport u.top\npub fn main() i32 { 0 }\n",
                    **lib("u", files={"src/sub/x.charmi": "package sub\n", "src/top.charmi": "package u  // <- N010\n"})})
        res, diags = self.compile()
        self.assertEqual([c for c, _ in codes(diags)], ["N010"], diags.render("short"))
        self.assertIn("directly under the source root", diags.items[0].message)

    def test_pub_package_is_per_directory(self):
        self.write({**app('u = { path = "../u" }\n'),
                    "app/src/main.charmi": "import u.a.Hidden  // <- N007\nimport u.a\npub fn main() i32 { a.shown() }\n",
                    **lib("u", files={"src/a.charmi": "pub(package) fn Hidden() i32 { 1 }\npub fn shown() i32 { Hidden() }\n"})})
        res, diags = self.compile()
        self.assertEqual([c for c, _ in codes(diags)], ["N007"], diags.render("short"))
        self.assertIn("visible only in package `u`", diags.items[0].message)

    def test_dev_dependencies_are_visible_to_the_tests_root_only(self):
        self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", "", '[dev-dependencies]\nt = { path = "../t" }\n'),
                    "app/src/main.charmi": "import t.tt\npub fn main() i32 { 0 }\n",
                    "app/tests/check.charmi": "import t.tt\npub fn g() i32 { tt.f() }\n",
                    **lib("t", files={"src/tt.charmi": "pub fn f() i32 { 1 }\n"})})
        g, diags = self.resolve_deps()
        self.assertEqual(diags.items, [])
        self.assertTrue(g.packages[0].dev_only)
        res, diags = self.compile()
        self.assertEqual(codes(diags), [("N009", 1)])
        self.assertIn("`[dev-dependencies]` entry", diags.items[0].help)
        # A module of tests/ sees it.
        m = self.manifest()
        d2 = Diagnostics()
        sp = project.search_path_with_deps(m, "", [], None, d2, self.cache)
        project.add_tests_root(sp, d2)
        path = os.path.join(self.root, "app", "tests", "check.charmi")
        with open(path, encoding="utf-8") as f:
            src = SourceFile(path, f.read())
        module = parser.parse(src, d2)
        scope = resolve.resolve(module, d2, None, sp, entry_main=False)
        self.assertEqual([d for d in d2.items if d.severity == "error"], [])
        self.assertIn("t.tt", scope.graph.by_module_path)
        # So does a file of tests/ checked on its own (D-429).
        res, diags = self.compile(entry="tests/check.charmi")
        self.assertEqual(codes(diags), [])
        d3 = Diagnostics()
        sp = project.search_path_for_file(path, [], None, d3, self.cache)
        self.assertIsNotNone(project.add_tests_root_for_file(sp, path, d3))
        self.assertIsNone(project.add_tests_root_for_file(sp, os.path.join(self.root, "app", "src", "main.charmi")))

    def test_value_paths_hide_the_package_directory(self):
        self.write({**app('u = { path = "../u" }\n'), "app/src/main.charmi": "import u.u\npub fn main() i32 { 0 }\n",
                    **lib("u", files={"src/u.charmi": "pub fn f() i32 { 1 }\n"})})
        res, diags = self.compile()
        ms = res.scope.graph.by_module_path["u.u"]
        self.assertEqual(ms.root.kind, "dep")
        self.assertEqual(res.scope.graph.by_module_path["u.u"].module.items[0].span.file.value_path, "u/u.charmi")


# ---------------------------------------------------------------------------
# Interactions (spec checklist item 5)


class InteractionTests(TmpCase):
    def test_embed_file_is_confined_to_the_dependency(self):
        self.write({**app('u = { path = "../u" }\n'), "app/data/root.txt": "root\n",
                    "app/src/main.charmi": "import u.reader\npub fn main() i32 { reader.size() }\n",
                    **lib("u", files={"src/reader.charmi":
                                      'pub fn size() i32 { let b = @embed_file("../data/d.txt")\n 0 }\n',
                                      "data/d.txt": "abcd\n"})})
        res, diags = self.compile()
        self.assertEqual(diags.items, [], diags.render("short"))
        # Out of the dependency into the root package: C004.
        self.write({"u/src/reader.charmi": 'pub fn size() i32 { let b = @embed_file("../../app/data/root.txt")\n 0 }\n'})
        res, diags = self.compile()
        self.assertEqual([c for c, _ in codes(diags)], ["C004"], diags.render("short"))
        self.assertIn("in the dependency package `u 1.0.0`", " ".join(diags.items[0].notes))

    def test_root_embed_cannot_reach_into_a_dependency_via_package_boundary(self):
        self.write({**app('u = { path = "../u" }\n'), **lib("u"), "u/data/d.txt": "abcd\n",
                    "app/src/main.charmi": 'pub fn main() i32 { let b = @embed_file("../../u/data/d.txt")\n 0 }\n'})
        res, diags = self.compile()
        self.assertEqual([c for c, _ in codes(diags)], ["C004"], diags.render("short"))

    def test_dependency_macros_expand_in_the_root_and_resolve_where_written(self):
        self.write({**app('u = { path = "../u" }\n'),
                    "app/src/main.charmi": "import u.m\npub fn main() i32 { m.twice({ 4 }) }\n",
                    **lib("u", files={"src/m.charmi": "import helper\n"
                                      "pub fn twice(comptime e: Ast(.Expr)) Tokens { quote { helper.dbl($e) } }\n",
                                      "src/helper.charmi": "pub fn dbl(x: i32) i32 { x *% 2 }\n"})})
        res, diags = self.compile()
        self.assertEqual(diags.items, [], diags.render("short"))

    def test_unsafe_in_a_dependency_macro_is_attributed_to_the_dependency(self):
        from charmi0 import hir
        self.write({**app('u = { path = "../u" }\n'),
                    "app/src/main.charmi": "import u.m\npub fn main() i32 { m.call_abs({ 5 }) }\n",
                    **lib("u", files={"src/m.charmi": "pub extern \"c\" {\n    fn abs(v: i32) i32\n}\n"
                                                      "pub fn call_abs(comptime e: Ast(.Expr)) Tokens {\n"
                                                      "    quote { unsafe { abs($e) } }\n}\n"})})
        res, diags = self.compile()
        self.assertEqual(diags.items, [], diags.render("short"))
        sites = hir.unsafe_sites(res.hprog)
        made = [x for x in sites if x.origin is not None]
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0].origin.def_span.file.path.endswith("u/src/m.charmi"))
        self.assertTrue(made[0].origin.call.file.path.endswith("app/src/main.charmi"))

    def test_generic_dependency_functions_take_root_types_and_report_c003_in_the_dependency(self):
        self.write({**app('u = { path = "../u" }\n'),
                    "app/src/main.charmi": "import u.g\nconst P = struct { pub v: i32 }\n"
                                           "pub fn main() i32 { let p = P { v: 3 }\n let q = g.same(P, p)\n q.v }\n",
                    **lib("u", files={"src/g.charmi": "pub fn same(comptime T: type, x: T) T { x }\n"
                                                      "pub fn leak(comptime T: type, x: T) void {}  // <- C003\n"})})
        res, diags = self.compile()
        self.assertEqual([c for c, _ in codes(diags)], ["C003"], diags.render("short"))
        self.assertTrue(diags.items[0].span.file.path.endswith("u/src/g.charmi"))
        self.assertIn("in the dependency package", " ".join(diags.items[0].notes))

    def test_dependency_warnings_are_not_printed(self):
        # W001 (an unused E!T in statement position) in the dependency, the
        # same in the root.
        body = "const E = enum { Bad }\npub(package) fn f() E!i32 { Ok(1) }\npub fn g() void {\n    f()\n}\n"
        self.write({**app('u = { path = "../u" }\n'),
                    "app/src/main.charmi": "import u.w\npub fn main() i32 { w.g()\n 0 }\n",
                    **lib("u", files={"src/w.charmi": body})})
        res, diags = self.compile()
        self.assertEqual([d.code for d in diags.items], [], diags.render("short"))
        self.write({"app/src/main.charmi": "import u.w\n" + body + "pub fn main() i32 { w.g()\n 0 }\n"})
        res, diags = self.compile()
        self.assertEqual([d.code for d in diags.items], ["W001"], diags.render("short"))

    def test_link_args_of_dependencies_follow_the_roots(self):
        self.write({**app('a = { path = "../a" }\nb = { path = "../b" }\n').copy()})
        self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", 'a = { path = "../a" }\nb = { path = "../b" }\n',
                                                '[build]\nlink_args = ["-lroot"]\n'),
                    **lib("a"), **lib("b")})
        self.write({"a/charmi.toml": pkg_toml("a", extra='[build]\nlink_args = ["-lm", "-la"]\n'),
                    "b/charmi.toml": pkg_toml("b", extra='[build]\nlink_args = ["-lm", "-lb"]\n')})
        res, diags = self.compile()
        opts = driver.Options()
        self.assertEqual(driver.link_args_of(res, opts), ["-lroot", "-lm", "-la", "-lb"])

    def test_export_clash_across_packages_is_n002(self):
        self.write({**app('u = { path = "../u" }\n'),
                    "app/src/main.charmi": 'import u.e\n@export("dup_sym")\npub fn mine() i32 { 1 }\n'
                                           'pub fn main() i32 { e.theirs() }\n',
                    **lib("u", files={"src/e.charmi": '@export("dup_sym")\npub fn theirs() i32 { 2 }\n'})})
        res, diags = self.compile()
        self.assertIn("N002", [c for c, _ in codes(diags)], diags.render("short"))

    def test_conflicting_extern_declarations_across_packages_are_t026(self):
        self.write({**app('u = { path = "../u" }\n'),
                    "app/src/main.charmi": 'import u.x\nextern "c" {\n    fn abs(v: i32) i32\n}\n'
                                           'pub fn main() i32 { x.f() }\n',
                    **lib("u", files={"src/x.charmi": 'extern "c" {\n    fn abs(v: i64) i64\n}\n'
                                                      'pub fn f() i32 { 0 }\n'})})
        res, diags = self.compile()
        self.assertIn("T026", [c for c, _ in codes(diags)], diags.render("short"))

    def test_a_dependencys_pub_functions_are_no_roots_of_a_library(self):
        rec = "pub fn spin() void { spin() }\n"
        self.write({**app('u = { path = "../u" }\n'),
                    "app/src/lib.charmi": "import u.r\npub fn ok() i32 { r.id(1) }\n",
                    **lib("u", files={"src/r.charmi": rec + "pub fn id(x: i32) i32 { x }\n"})})
        res, diags = self.compile(entry="src/lib.charmi")
        self.assertEqual([d.code for d in diags.items], [], diags.render("short"))
        # The same function in the root package is a root: P006.
        self.write({"app/src/lib.charmi": "pub fn ok() i32 { 1 }\n" + rec})
        res, diags = self.compile(entry="src/lib.charmi")
        self.assertEqual([c for c, _ in codes(diags)], ["P006"], diags.render("short"))

    def test_a_symlinked_path_dependency_uses_real_paths(self):
        self.write({**app('u = { path = "link" }\n'), **lib("realu", files={"src/u.charmi": "pub fn f() i32 { 1 }\n",
                                                                           "data/d.txt": "x\n"}, dir="store/u")})
        os.symlink(os.path.join(self.root, "store", "u"), os.path.join(self.root, "app", "link"))
        self.write({"store/u/charmi.toml": pkg_toml("u"),
                    "app/src/main.charmi": 'import u.u\npub fn main() i32 { let b = @embed_file("../../link/data/d.txt")\n u.f() }\n'})
        g, diags = self.resolve_deps()
        self.assertEqual(diags.items, [], diags.render("short"))
        self.assertEqual(g.packages[0].real, os.path.join(self.root, "store", "u"))


# ---------------------------------------------------------------------------
# charmi.lock


class LockTests(unittest.TestCase):
    def sample(self) -> deps.Lock:
        lock = deps.Lock()
        b = deps.LockedPackage("b")
        b.version = "0.2.0"
        b.source = "git+file:///weird \"dir\"/b\\x.git"
        b.dependencies = ["z", "a"]
        b.tag = "v\"1\""
        b.commit = "0" * 40
        b.hash = "sha256:" + "ab" * 32
        a = deps.LockedPackage("a")
        a.version = "1.0.0"
        a.source = "path+../a"
        lock.packages = [b, a]
        return lock

    def test_round_trip_and_sorting(self):
        text = deps.serialize_lock(self.sample())
        self.assertLess(text.index('name = "a"'), text.index('name = "b"'))
        self.assertIn("version = 1\n", text)
        diags = Diagnostics()
        back = deps.parse_lock("charmi.lock", text, diags)
        self.assertEqual(diags.items, [])
        assert back is not None
        self.assertEqual(deps.serialize_lock(back), text)
        got = back.get("b")
        assert got is not None
        self.assertEqual((got.source, got.dependencies, got.tag, got.commit), (
            "git+file:///weird \"dir\"/b\\x.git", ["a", "z"], 'v"1"', "0" * 40))
        self.assertEqual(got.ref(), ("tag", 'v"1"'))

    def test_toml_string_escapes_control_characters(self):
        import tomllib
        for s in ["", "plain", "q\"uote", "back\\slash", "tab\t", "nl\n", "bell\x07", "del\x7f", "unié中"]:
            self.assertEqual(tomllib.loads("v = " + deps.toml_string(s))["v"], s)

    def test_malformed_locks_are_d009(self):
        bad = [
            "version = [",
            "version = 2\n",
            "version = 1\n[[package]]\nsource = \"path+x\"\n",
            "version = 1\n[[package]]\nname = \"a\"\nsource = \"path+x\"\n[[package]]\nname = \"a\"\nsource = \"path+y\"\n",
            "version = 1\n[[package]]\nname = \"a\"\n",
            "version = 1\n[[package]]\nname = \"a\"\nsource = \"git+x\"\ncommit = \"abc\"\nhash = \"h\"\n",
            "version = 1\n[[package]]\nname = \"a\"\nsource = \"path+x\"\nbogus = 1\n",
            "version = 1\n[[package]]\nname = \"a\"\nsource = \"path+x\"\ndependencies = [1]\n",
        ]
        for text in bad:
            diags = Diagnostics()
            self.assertIsNone(deps.parse_lock("charmi.lock", text, diags), text)
            self.assertEqual([d.code for d in diags.items], ["D009"], text)

    def test_hash_is_stable_and_order_independent(self):
        e1 = [("b/x", "644", b"1"), ("a", "755", b"22")]
        e2 = [("a", "755", b"22"), ("b/x", "644", b"1")]
        self.assertEqual(deps.hash_entries(e1), deps.hash_entries(e2))
        self.assertNotEqual(deps.hash_entries(e1), deps.hash_entries([("a", "644", b"22"), ("b/x", "644", b"1")]))
        # Length prefixes: ("ab", "c") and ("a", "bc") differ.
        self.assertNotEqual(deps.hash_entries([("ab", "644", b"c")]), deps.hash_entries([("a", "644", b"bc")]))
        self.assertTrue(deps.hash_entries(e1).startswith("sha256:"))


# ---------------------------------------------------------------------------
# Git dependencies, offline


def have_git(test):
    return unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")(test)


class GitCase(TmpCase):
    def setUp(self) -> None:
        super().setUp()
        self.repos = os.path.join(self.root, "repos")
        os.makedirs(self.repos)

    def make_repo(self, name: str = "gl", version: str = "0.3.1", tag: str | None = "v1",
                  files: dict[str, str] | None = None, deps_text: str = "") -> gitrepo.Repo:
        content = {"charmi.toml": pkg_toml(name, version, deps_text),
                   "src/g.charmi": "pub fn triple(x: i32) i32 { x *% 3 }\n"}
        content.update(files or {})
        return gitrepo.make_bare_repo(self.repos, name, content, tag)

    def app_with(self, repo: gitrepo.Repo, ref: str = 'tag = "v1"', key: str = "gl", extra: str = "") -> None:
        self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", f'{key} = {{ git = "{repo.url}", {ref}{extra} }}\n'),
                    "app/src/main.charmi": f"import {key}.g\npub fn main() i32 {{ g.triple(2) }}\n"})

    def lock_text(self) -> str:
        with open(os.path.join(self.root, "app", "charmi.lock"), encoding="utf-8") as f:
            return f.read()


@have_git
class GitFetchTests(GitCase):
    def test_fetch_locks_and_extracts(self):
        repo = self.make_repo()
        self.app_with(repo)
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual(diags.items, [], diags.render("short"))
        pkg = g.packages[0]
        self.assertEqual((pkg.name, pkg.version, pkg.url), ("gl", "0.3.1", repo.url))
        self.assertEqual(pkg.commit, gitrepo.git(repo.work, "rev-parse", "HEAD"))
        self.assertTrue(os.path.isfile(os.path.join(pkg.dir, deps.MARKER_NAME)))
        self.assertTrue(pkg.dir.endswith("gl-" + pkg.commit[:12]))
        self.assertFalse(os.access(os.path.join(pkg.dir, "src", "g.charmi"), os.W_OK))
        text = self.lock_text()
        self.assertIn('source = "git+' + repo.url + '"', text)
        self.assertIn(f'commit = "{pkg.commit}"', text)
        self.assertIn('tag = "v1"', text)
        # A build now reads the lock and the cache; no network.
        res, diags = self.compile()
        self.assertEqual(diags.items, [], diags.render("short"))
        # Deleting the upstream repository does not matter any more.
        gitrepo.rmtree_force(repo.bare)
        res, diags = self.compile()
        self.assertEqual(diags.items, [], diags.render("short"))
        # And the cache path stays out of the program's code values.
        self.assertEqual(res.scope.graph.by_module_path["gl.g"].module.items[0].span.file.value_path, "gl/g.charmi")

    def test_refs_rev_tag_branch(self):
        repo = self.make_repo()
        first = gitrepo.git(repo.work, "rev-parse", "HEAD")
        repo.branch("dev")
        second = repo.commit({"src/g.charmi": "pub fn triple(x: i32) i32 { x *% 30 }\n"}, "two")
        repo.push()
        for ref, want in [(f'rev = "{first[:9]}"', first), ('tag = "v1"', first), ('branch = "dev"', second)]:
            self.app_with(repo, ref)
            g, diags = self.resolve_deps(mode="fetch")
            self.assertEqual(diags.items, [], diags.render("short"))
            self.assertEqual(g.packages[0].commit, want, ref)
            self.assertIn(want, self.lock_text())

    def test_unreachable_rev_and_missing_refs_are_d009(self):
        repo = self.make_repo()
        repo.branch("tmp")
        lost = repo.commit({"x": "x\n"}, "lost")
        repo.reset(gitrepo.git(repo.work, "rev-parse", "HEAD~1"))
        repo.branch("main")
        repo.push()  # `lost` is only in the work tree
        for ref in (f'rev = "{lost[:10]}"', 'tag = "nope"', 'branch = "nope"'):
            self.app_with(repo, ref)
            g, diags = self.resolve_deps(mode="fetch")
            self.assertEqual([c for c, _ in codes(diags)], ["D009"], ref + diags.render("short"))
            self.assertFalse(os.path.exists(os.path.join(self.root, "app", "charmi.lock")))

    def test_a_bad_url_is_d009(self):
        self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", f'gl = {{ git = "file://{self.root}/nothing.git", tag = "v1" }}\n'),
                    "app/src/main.charmi": MAIN})
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])
        self.assertIn("cannot fetch the git dependency", diags.items[0].message)

    def test_unchanged_entries_keep_their_commit_and_update_moves_tags(self):
        repo = self.make_repo()
        self.app_with(repo)
        g1, _ = self.resolve_deps(mode="fetch")
        first = g1.packages[0].commit
        # The tag moves upstream: fetch keeps the locked commit, update takes the new one.
        second = repo.commit({"src/g.charmi": "pub fn triple(x: i32) i32 { x *% 33 }\n"}, "two", tag="v1")
        repo.push()
        g2, diags = self.resolve_deps(mode="fetch")
        self.assertEqual(diags.items, [])
        self.assertEqual(g2.packages[0].commit, first)
        m = self.manifest()
        d3 = Diagnostics()
        g3 = deps.fetch_graph(m, d3, self.cache, False, False, False, ["other"])
        self.assertEqual([c for c, _ in codes(d3)], ["D008"])
        self.assertFalse(g3.ok)
        d4 = Diagnostics()
        g4 = deps.fetch_graph(m, d4, self.cache, False, False, True, ["gl"])
        self.assertEqual(d4.items, [], d4.render("short"))
        self.assertEqual(g4.packages[0].commit, second)
        self.assertIn(second, self.lock_text())
        # A changed ref makes the entry stale: fetch re-resolves it.
        self.app_with(repo, f'rev = "{first}"')
        g5, d5 = self.resolve_deps(mode="fetch")
        self.assertEqual(g5.packages[0].commit, first)

    def test_a_rewritten_upstream_keeps_the_locked_commit_in_the_mirror(self):
        repo = self.make_repo()
        self.app_with(repo, 'branch = "main"')
        g1, _ = self.resolve_deps(mode="fetch")
        first = g1.packages[0].commit
        repo.commit({"src/g.charmi": "pub fn triple(x: i32) i32 { x *% 9 }\n"}, "two")
        repo.push()
        gitrepo.git(repo.work, "checkout", "-q", "--orphan", "fresh")
        repo.commit({"src/g.charmi": "pub fn triple(x: i32) i32 { x *% 7 }\n", "charmi.toml": pkg_toml("gl", "0.3.1")},
                    "rewritten")
        gitrepo.git(repo.work, "tag", "-d", "v1")  # the tag kept the old history reachable
        gitrepo.git(repo.work, "branch", "-q", "-D", "main")
        gitrepo.git(repo.work, "branch", "-q", "-m", "main")
        repo.push()
        g2, diags = self.resolve_deps(mode="fetch")
        self.assertEqual(diags.items, [], diags.render("short"))
        self.assertEqual(g2.packages[0].commit, first)
        # Remove the old extraction and the mirror: the locked commit is gone upstream, so D009.
        gitrepo.rmtree_force(os.path.join(self.cache, "git"))
        g3, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])
        self.assertIn("no longer in the repository", diags.items[0].message)

    def test_offline_uses_cached_mirrors_only(self):
        repo = self.make_repo()
        self.app_with(repo)
        m = self.manifest()
        d1 = Diagnostics()
        deps.fetch_graph(m, d1, self.cache, True, False, False, [])
        self.assertEqual([c for c, _ in codes(d1)], ["D009"])
        self.assertIn("no mirror", d1.items[0].message)
        g, _ = self.resolve_deps(mode="fetch")
        os.unlink(os.path.join(self.root, "app", "charmi.lock"))
        gitrepo.rmtree_force(os.path.join(self.cache, "git", "src"))
        gitrepo.rmtree_force(repo.bare)  # the network is gone, the mirror remains
        d2 = Diagnostics()
        g2 = deps.fetch_graph(m, d2, self.cache, True, False, False, [])
        self.assertEqual(d2.items, [], d2.render("short"))
        self.assertEqual(g2.packages[0].commit, g.packages[0].commit)

    def test_verify_rehashes_the_cache(self):
        repo = self.make_repo()
        self.app_with(repo)
        g, _ = self.resolve_deps(mode="fetch")
        m = self.manifest()
        d1 = Diagnostics()
        deps.fetch_graph(m, d1, self.cache, False, True, False, [])
        self.assertEqual(d1.items, [])
        path = os.path.join(g.packages[0].dir, "src", "g.charmi")
        os.chmod(os.path.dirname(path), 0o755)
        os.chmod(path, 0o644)
        with open(path, "a", encoding="utf-8") as f:
            f.write("// tampered\n")
        # A build rehashes the cached package (spec 7.6; D-429) ...
        g2, d2 = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(d2)], ["D009"])
        self.assertIn("does not match its hash", d2.items[0].message)
        self.assertIn("charmi0 fetch", d2.items[0].help)
        # ... and fetch extracts it again (no `rm -rf` of a read-only tree).
        d3 = Diagnostics()
        deps.fetch_graph(m, d3, self.cache, False, True, False, [])
        self.assertEqual(d3.items, [], d3.render("short"))
        with open(path, encoding="utf-8") as f:
            self.assertNotIn("tampered", f.read())
        g4, d4 = self.resolve_deps()
        self.assertEqual(d4.items, [])

    def test_an_edited_lock_hash_is_a_hash_mismatch_for_builds(self):
        repo = self.make_repo()
        self.app_with(repo)
        self.resolve_deps(mode="fetch")
        lock = os.path.join(self.root, "app", "charmi.lock")
        text = self.lock_text().replace('hash = "sha256:', 'hash = "sha256:0', 1)
        with open(lock, "w", encoding="utf-8") as f:
            f.write(text)
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])
        self.assertIn("different content hash", diags.items[0].message)
        self.assertIn("charmi0 update gl", diags.items[0].help)

    def test_a_rev_is_never_a_ref_spelled_like_it(self):
        repo = self.make_repo()
        good = gitrepo.git(repo.work, "rev-parse", "HEAD")
        evil = repo.commit({"src/g.charmi": "pub fn triple(x: i32) i32 { 666 }\n"}, "evil")
        gitrepo.git(repo.work, "branch", good[:7], evil)
        gitrepo.git(repo.work, "tag", good[:8], evil)
        repo.push()
        for n in (7, 8):
            self.app_with(repo, ref=f'rev = "{good[:n]}"')
            g, diags = self.resolve_deps(mode="fetch")
            self.assertEqual(diags.items, [], diags.render("short"))
            self.assertEqual(g.packages[0].commit, good)
        self.app_with(repo, ref='rev = "' + good[:7].upper() + '"')
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual(g.packages[0].commit, good, diags.render("short"))

    def test_reserved_and_overlong_names_are_refused(self):
        cases = [(".charmi-pkg", "reserves"), (".charmi-pkg/x", "reserves"), (".CHARMI-PKG", "reserves"),
                 ("src/" + "a" * 300 + ".charmi", "longer than 255")]
        i = 0
        for path, why in cases:
            i += 1
            name = "r" + str(i)
            repo = gitrepo.make_bare_repo(self.repos, name, {"charmi.toml": pkg_toml(name), "src/a.charmi": ""},
                                          "v1")
            blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo.work, input=b"x",
                                  capture_output=True, env=gitrepo.clean_env(), check=True).stdout.decode().strip()
            gitrepo.git(repo.work, "update-index", "--add", "--cacheinfo", "100644," + blob + "," + path)
            gitrepo.git(repo.work, "commit", "-q", "-m", "odd")
            gitrepo.git(repo.work, "tag", "-f", "v1")
            repo.push()
            self.app_with(repo, key=name)
            g, diags = self.resolve_deps(mode="fetch")
            self.assertEqual([c for c, _ in codes(diags)], ["D009"], path)
            self.assertIn(why, diags.items[0].message)
            self.assertIn("safe names", diags.items[0].help)
            self.assertEqual([n for n in os.listdir(os.path.join(self.cache, "git", "src"))], [])

    def test_an_unusable_package_cache_is_d009(self):
        repo = self.make_repo()
        self.app_with(repo)
        afile = os.path.join(self.root, "afile")
        with open(afile, "w", encoding="utf-8") as f:
            f.write("")
        ro = os.path.join(self.root, "ro")
        os.makedirs(ro)
        os.chmod(ro, 0o555)
        for cache in (afile, os.path.join(afile, "x"), os.path.join(ro, "x")):
            if cache.startswith(ro) and os.access(ro, os.W_OK):
                continue  # running as root
            diags = Diagnostics()
            g = deps.fetch_graph(self.manifest(), diags, cache, False, False, False, [])
            self.assertFalse(g.ok)
            self.assertEqual([c for c, _ in codes(diags)], ["D009"], cache)
            self.assertIn("cannot create the package cache", diags.items[0].message)
        os.chmod(ro, 0o755)

    def test_a_failed_fetch_leaves_no_empty_mirror(self):
        self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", 'x = { git = "file:///nonexistent/x.git", tag = "v1" }\n'),
                    "app/src/main.charmi": MAIN})
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])
        self.assertFalse(os.path.exists(deps.mirror_path(self.cache, "file:///nonexistent/x.git")))
        diags = Diagnostics()
        deps.fetch_graph(self.manifest(), diags, self.cache, True, False, False, [])
        self.assertIn("has no mirror", diags.items[0].message)

    def test_hash_of_the_directory_equals_the_hash_in_the_lock(self):
        repo = self.make_repo(files={"src/bin": "#!/x\n"})
        self.app_with(repo)
        g, _ = self.resolve_deps(mode="fetch")
        self.assertEqual(deps.hash_directory(g.packages[0].dir), g.packages[0].hash)

    def test_symlinks_and_submodules_are_refused(self):
        repo = gitrepo.make_bare_repo(self.repos, "sl", {"charmi.toml": pkg_toml("sl"), "src/a.charmi": ""},
                                      "v1", symlinks={"src/link": "a.charmi"})
        self.app_with(repo, key="sl")
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["D009"], diags.render("short"))
        self.assertIn("symbolic link", diags.items[0].message)
        # A gitlink (mode 160000) entry.
        sub = gitrepo.make_bare_repo(self.repos, "gk", {"charmi.toml": pkg_toml("gk"), "src/a.charmi": ""}, "v1")
        gitrepo.git(sub.work, "update-index", "--add", "--cacheinfo", "160000," + "1" * 40 + ",sub")
        gitrepo.git(sub.work, "commit", "-q", "-m", "gitlink")
        gitrepo.git(sub.work, "tag", "-f", "v1")
        sub.push()
        self.app_with(sub, key="gk")
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["D009"], diags.render("short"))
        self.assertIn("submodule", diags.items[0].message)

    def test_git_ignores_user_configuration(self):
        # insteadOf in a global config must not redirect the fetch.
        cfg = os.path.join(self.root, "gitconfig")
        with open(cfg, "w", encoding="utf-8") as f:
            f.write(f'[url "file:///nowhere/"]\n\tinsteadOf = file://{self.repos}/\n')
        saved = os.environ.get("GIT_CONFIG_GLOBAL")
        os.environ["GIT_CONFIG_GLOBAL"] = cfg
        try:
            repo = self.make_repo()
            self.app_with(repo)
            g, diags = self.resolve_deps(mode="fetch")
            self.assertEqual(diags.items, [], diags.render("short"))
        finally:
            if saved is None:
                os.environ.pop("GIT_CONFIG_GLOBAL", None)
            else:
                os.environ["GIT_CONFIG_GLOBAL"] = saved

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): no flock on the mirror (D-1043): a concurrent `git init` fails
    def test_concurrent_fetches_of_one_commit(self):
        repo = self.make_repo()
        dirs = []
        for i in range(4):
            d = os.path.join(self.root, f"p{i}")
            os.makedirs(os.path.join(d, "src"))
            with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write(pkg_toml(f"p{i}", "0.1.0", f'gl = {{ git = "{repo.url}", tag = "v1" }}\n'))
            dirs.append(d)
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT
        procs = [subprocess.Popen([*compiler.command(), "fetch", "--package-cache", self.cache], cwd=d, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for d in dirs]
        outs = [p.communicate(timeout=120) for p in procs]
        for p, (o, e) in zip(procs, outs):
            self.assertEqual(p.returncode, 0, e.decode())
        commits = set()
        for d in dirs:
            with open(os.path.join(d, "charmi.lock"), encoding="utf-8") as f:
                for line in f:
                    if line.startswith("commit"):
                        commits.add(line)
        self.assertEqual(len(commits), 1)
        names = os.listdir(os.path.join(self.cache, "git", "src"))
        self.assertEqual([n for n in names if n.startswith(".tmp")], [])
        self.assertEqual(len(names), 1)

    def test_path_dependency_inside_a_checkout(self):
        repo = self.make_repo(deps_text='inner = { path = "inner" }\n',
                              files={"inner/charmi.toml": pkg_toml("inner"), "inner/src/i.charmi": "pub fn one() i32 { 1 }\n"})
        self.app_with(repo)
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual(diags.items, [], diags.render("short"))
        self.assertEqual([p.name for p in g.packages], ["gl", "inner"])
        text = self.lock_text()
        self.assertIn('subdir = "inner"', text)
        res, diags = self.compile()
        self.assertEqual(diags.items, [], diags.render("short"))
        # A path leaving the checkout is D008.
        bad = self.make_repo("esc", deps_text='out = { path = "../../../etc" }\n')
        self.app_with(bad, key="esc")
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["D008"], diags.render("short"))
        self.assertIn("leaves its checkout", diags.items[0].message)

    def test_conflicting_urls_and_commits_are_d008(self):
        r1 = self.make_repo("gl")
        r2 = self.make_repo("gl2", files={"charmi.toml": pkg_toml("gl")})
        self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", f'mid = {{ path = "../mid" }}\nother = {{ path = "../other" }}\n'),
                    "app/src/main.charmi": MAIN,
                    **lib("mid", deps_text=f'gl = {{ git = "{r1.url}", tag = "v1" }}\n'),
                    **lib("other", deps_text=f'gl = {{ git = "{r2.url}", tag = "v1" }}\n')})
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["D008"], diags.render("short"))
        # The same repository at two refs that name different commits.
        r1.branch("dev")
        r1.commit({"x": "x\n"}, "two")
        r1.push()
        self.write(lib("other", deps_text=f'gl = {{ git = "{r1.url}", branch = "dev" }}\n'))
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["D008"], diags.render("short"))
        # ... and at two refs naming the same commit it is a diamond.
        self.write(lib("other", deps_text=f'gl = {{ git = "{r1.url}", rev = "{gitrepo.git(r1.work, "rev-parse", "v1")}" }}\n'))
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual(diags.items, [], diags.render("short"))

    def test_stale_and_missing_locks_are_d009_for_builds(self):
        repo = self.make_repo()
        self.app_with(repo)
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])
        self.assertIn("charmi0 fetch", diags.items[0].help)
        self.assertEqual(diags.items[0].span.line, 6)
        self.resolve_deps(mode="fetch")
        g, diags = self.resolve_deps()
        self.assertEqual(diags.items, [])
        # A different requested ref, URL or a new name: stale.
        self.app_with(repo, 'tag = "v2"')
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])
        self.assertIn("stale", diags.items[0].message)
        self.app_with(repo, key="other")
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])
        # Not cached.
        self.app_with(repo)
        gitrepo.rmtree_force(os.path.join(self.cache, "git", "src"))
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])
        self.assertIn("not in the package cache", diags.items[0].message)

    def test_a_malformed_lock_is_d009(self):
        repo = self.make_repo()
        self.app_with(repo)
        self.write({"app/charmi.lock": "version = [\n"})
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])

    def test_a_malformed_lock_is_reported_once(self):
        r1 = self.make_repo("one")
        r2 = self.make_repo("two")
        self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", f'one = {{ git = "{r1.url}", tag = "v1" }}\n'
                                                f'two = {{ git = "{r2.url}", tag = "v1" }}\n'),
                    "app/src/main.charmi": MAIN, "app/charmi.lock": "version = [\n"})
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])

    def test_a_tampered_cache_is_caught_through_the_marker_and_lock(self):
        repo = self.make_repo()
        self.app_with(repo)
        g, _ = self.resolve_deps(mode="fetch")
        text = self.lock_text().replace(g.packages[0].hash, "sha256:" + "0" * 64)
        self.write({"app/charmi.lock": text})
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["D009"])
        self.assertIn("different content hash", diags.items[0].message)

    def test_errors_in_a_git_dependency_name_the_package(self):
        repo = self.make_repo(files={"src/g.charmi": "pub fn triple(x: i32) i32 { x * 3 }\n"})
        self.app_with(repo)
        self.resolve_deps(mode="fetch")
        res, diags = self.compile()
        self.assertEqual([c for c, _ in codes(diags)], ["P001"], diags.render("short"))
        self.assertIn("git " + repo.url, " ".join(diags.items[0].notes))

    def test_debug_info_hides_the_cache_path(self):
        repo = self.make_repo()
        self.app_with(repo)
        self.resolve_deps(mode="fetch")
        m = self.manifest()
        diags = Diagnostics()
        out = os.path.join(self.root, "app.ll")
        opts = driver.Options(manifest=m, debug=True, emit_llvm_path=out)
        opts.package_cache = self.cache
        res = driver.compile_file(os.path.join(self.root, "app", "src", "main.charmi"), opts, diags)
        self.assertEqual(diags.items, [], diags.render("short"))
        with open(out, encoding="utf-8") as f:
            ir = f.read()
        self.assertNotIn(self.cache, ir)
        self.assertIn("<dep>/gl", ir)


@have_git
class CommandTests(GitCase):
    def run_cli(self, *args: str, cwd: str | None = None, env: dict[str, str] | None = None):
        e = dict(os.environ)
        e["PYTHONPATH"] = ROOT
        if env is not None:
            e.update(env)
        return subprocess.run([*compiler.command(), *args], cwd=cwd or os.path.join(self.root, "app"), env=e,
                              capture_output=True, text=True, timeout=300)

    def test_fetch_update_and_build(self):
        repo = self.make_repo()
        self.app_with(repo)
        r = self.run_cli("build", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[D009]", r.stderr)
        r = self.run_cli("fetch", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("locked 1 package", r.stdout)
        r = self.run_cli("run", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 6, r.stderr)
        # XDG_CACHE_HOME chooses the default cache.
        xdg = os.path.join(self.root, "xdg2")
        r = self.run_cli("fetch", env={"XDG_CACHE_HOME": xdg})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isdir(os.path.join(xdg, "charmi0", "pkg", "git", "db")))
        r = self.run_cli("run", env={"XDG_CACHE_HOME": xdg})
        self.assertEqual(r.returncode, 6, r.stderr)
        r = self.run_cli("update", "gl", "--offline", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("update", "nope", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 1)
        self.assertIn("D008", r.stderr)
        r = self.run_cli("fetch", "--verify", "--bogus")
        self.assertEqual(r.returncode, 2)
        r = self.run_cli("fetch", "--verify", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 0, r.stderr)
        # CHARMI0_NO_CACHE does not disable the package cache.
        r = self.run_cli("run", "--package-cache", self.cache, env={"CHARMI0_NO_CACHE": "1"})
        self.assertEqual(r.returncode, 6, r.stderr)

    def test_fetch_without_dependencies_and_outside_a_package(self):
        self.write({"app/charmi.toml": pkg_toml("app"), "app/src/main.charmi": MAIN})
        r = self.run_cli("fetch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no dependencies", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.root, "app", "charmi.lock")))
        os.makedirs(os.path.join(self.root, "empty"))
        r = self.run_cli("fetch", cwd=os.path.join(self.root, "empty"))
        self.assertEqual(r.returncode, 2)

    def test_emit_deps_lists_the_lock_and_dependency_manifests(self):
        repo = self.make_repo()
        self.app_with(repo)
        self.run_cli("fetch", "--package-cache", self.cache)
        r = self.run_cli("build", "--package-cache", self.cache, "--emit-deps", "app.d", "-o", "app.out")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(self.root, "app", "app.d"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("charmi.lock", text)
        self.assertIn("charmi.toml", text)
        self.assertIn("g.charmi", text)

    def test_charmi0_test_runs_the_roots_tests_only(self):
        repo = self.make_repo(files={"src/g.charmi": 'pub fn triple(x: i32) i32 { x *% 3 }\n'
                                     'test "dep test" { if triple(1) != 3 { @fail("no") } }\n'})
        self.app_with(repo)
        self.write({"app/src/main.charmi": 'import gl.g\npub fn main() i32 { g.triple(2) }\n'
                    'test "root test" { }\n'})
        self.run_cli("fetch", "--package-cache", self.cache)
        r = self.run_cli("test", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("root test", r.stdout)
        self.assertNotIn("dep test", r.stdout)


# ---------------------------------------------------------------------------
# Scaling


class ScalingTests(TmpCase):
    def chain(self, n: int) -> None:
        files = {"app/charmi.toml": pkg_toml("app", "0.1.0", 'p0 = { path = "../p0" }\n'),
                 "app/src/main.charmi": "import p0.m\npub fn main() i32 { m.f() }\n"}
        for i in range(n):
            nxt = f'p{i + 1} = {{ path = "../p{i + 1}" }}\n' if i + 1 < n else ""
            imp = f"import p{i + 1}.m as n\n" if i + 1 < n else ""
            call = "n.f() +% 1" if i + 1 < n else "1"
            files.update(lib(f"p{i}", deps_text=nxt, files={"src/m.charmi": f"{imp}pub fn f() i32 {{ {call} }}\n"}))
        self.write(files)

    def test_a_chain_of_fifty_packages(self):
        self.chain(10)
        res, diags = self.compile()
        self.assertEqual(diags.items, [], diags.render("short"))
        self.assertEqual(len(res.search.packages), 10)

    @performance
    def test_fifty_packages_resolve_and_check_quickly(self):
        self.chain(50)
        t0 = time.process_time()
        res, diags = self.compile()
        elapsed = time.process_time() - t0
        self.assertEqual(diags.items, [], diags.render("short"))
        self.assertEqual(len(res.search.packages), 50)
        self.assertLess(elapsed, 2.0)

    def test_a_long_chain_has_no_recursion_problem(self):
        self.chain(200)
        g, diags = self.resolve_deps()
        self.assertEqual(diags.items, [])
        self.assertEqual(len(g.packages), 200)


if __name__ == "__main__":
    unittest.main()

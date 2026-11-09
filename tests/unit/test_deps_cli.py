"""Path-dependency errors (D008) through the compiler's command line: `check` in the package, the
diagnostics parsed from `--error-format=short`.  (The tests of charmi0's Python graph API are gone with it; the
manifest-content errors are tests/reject/d004_*.)"""

from __future__ import annotations

import os
import subprocess
import tempfile
import textwrap
import unittest
from dataclasses import dataclass, field

from tests import compiler, gitrepo

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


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

MAIN = "pub fn main() i32 { 0 }\n"

def app(deps_text: str, name: str = "app") -> dict[str, str]:
    return {"app/charmi.toml": pkg_toml(name, "0.1.0", deps_text), "app/src/main.charmi": MAIN}

def lib(name: str, version: str = "1.0.0", deps_text: str = "", files: dict[str, str] | None = None,
        dir: str | None = None) -> dict[str, str]:
    d = dir if dir is not None else name
    out = {f"{d}/charmi.toml": pkg_toml(name, version, deps_text)}
    for k, v in (files or {f"src/{name}.charmi": "pub fn f() i32 { 1 }\n"}).items():
        out[f"{d}/{k}"] = v
    return out


@dataclass
class _File:
    path: str


@dataclass
class _Span:
    file: _File
    line: int


@dataclass
class _Diag:
    code: str
    severity: str
    message: str
    span: _Span | None
    notes: list[str] = field(default_factory=list)


class _Diags:
    def __init__(self, items: list[_Diag], text: str) -> None:
        self.items = items
        self.text = text

    def render(self, _fmt: str = "short") -> str:
        return self.text


class _Graph:
    def __init__(self, ok: bool) -> None:
        self.ok = ok


def codes(diags: _Diags) -> list[tuple[str, int]]:
    return [(d.code, d.span.line if d.span else 0) for d in diags.items if d.severity != "note"]


class TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="charmi-dep-"))
        self.cache = os.path.join(self.root, "pkg-cache")

    def tearDown(self) -> None:
        gitrepo.rmtree_force(self.root)

    def write(self, files: dict[str, str]) -> None:
        write_tree(self.root, files)

    def resolve_deps(self, rel: str = "app", mode: str = "build") -> tuple[_Graph, _Diags]:
        """`check` in `rel` with a private package cache; the errors and warnings it prints, as objects."""
        env = dict(os.environ)
        env["XDG_CACHE_HOME"] = os.path.join(self.root, "xdg")
        p = subprocess.run([*compiler.command(), "check", "--package-cache", self.cache, "--error-format=human"],
                           cwd=os.path.join(self.root, rel), env=env, capture_output=True, text=True, timeout=300)
        items: list[_Diag] = []
        cur: _Diag | None = None
        for line in p.stderr.split("\n"):
            import re
            m = re.match(r"^(error|warning)\[(\w+)\]: (.*)$", line)
            if m:
                cur = _Diag(m.group(2), m.group(1), m.group(3), None)
                items.append(cur)
                continue
            m = re.match(r"^\s*--> (.+):(\d+):(\d+)$", line)
            if m and cur is not None and cur.span is None:
                cur.span = _Span(_File(m.group(1) if os.path.isabs(m.group(1)) else os.path.join(self.root, rel, m.group(1))),
                                 int(m.group(2)))
                continue
            m = re.match(r"^\s*= (?:note|help): (.*)$", line)
            if m and cur is not None:
                cur.notes.append(m.group(1))
        return _Graph(not any(d.severity == "error" for d in items)), _Diags(items, p.stderr)


class PathGraphTests(TmpCase):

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

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): a dependency cycle is reported in the root manifest, not in the manifest where it closes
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

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): a dependency's entry-point settings produce no note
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


if __name__ == "__main__":
    unittest.main()

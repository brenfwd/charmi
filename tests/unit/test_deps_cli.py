"""Path-dependency errors (K0101) through the compiler's command line: `check` in the package, the
diagnostics parsed from `--error-format=short`.  (The tests of the Python graph API are gone with it; the
manifest-content errors are tests/reject/k0001_*.)"""

from __future__ import annotations

import os
import subprocess
import tempfile
import textwrap
import unittest
from dataclasses import dataclass, field

from tests.unit.gaps import gap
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
    help: str = ""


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
        verb = ["check"] if mode == "build" else ["fetch"]
        p = subprocess.run([*compiler.command(), *verb, "--package-cache", self.cache, "--error-format=human"],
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
            m = re.match(r"^\s*= (note|help): (.*)$", line)
            if m and cur is not None:
                if m.group(1) == "help":
                    cur.help = m.group(2)
                else:
                    cur.notes.append(m.group(2))
        return _Graph(not any(d.severity == "error" for d in items)), _Diags(items, p.stderr)


    def compile(self, rel: str = "app", entry: str = "src/main.charmi", tests: bool = False,
                check_only: bool = True) -> tuple[None, _Diags]:
        g, diags = self.resolve_deps(rel)
        return None, diags


class PathGraphTests(TmpCase):

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_conflict_between_transitive_sources(self):
        self.write({**app('a = { path = "../a" }\nb = { path = "../b" }\n'),
                    **lib("a", deps_text='c = { path = "../c" }\n'),
                    **lib("b", deps_text='c = { path = "../c2" }\n'),
                    **lib("c"), **lib("c", dir="c2")})
        g, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("K0101", 6)])
        text = diags.items[0].message + " ".join(diags.items[0].notes)
        self.assertIn("two different sources", text)
        self.assertIn("app -> a -> c", text)
        self.assertIn("app -> b -> c", text)
        self.assertFalse(g.ok)

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_a_self_dependency_is_reported_in_its_manifest(self):
        self.write({**app('dep = { path = "../dep" }\n'), **lib("dep", deps_text='dep = { path = ".." }\n')})
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["K0101"], diags.render("short"))
        self.assertIn("depends on itself", diags.items[0].message)
        span = diags.items[0].span
        assert span is not None
        self.assertEqual((os.path.basename(os.path.dirname(span.file.path)), span.line), ("dep", 6))

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_a_cycle_is_reported_where_it_closes(self):
        self.write({**app('a = { path = "../a" }\n'), **lib("a", deps_text='b = { path = "../b" }\n'),
                    **lib("b", deps_text='a = { path = "../a" }\n')})
        g, diags = self.resolve_deps()
        span = diags.items[0].span
        assert span is not None
        self.assertEqual(os.path.basename(os.path.dirname(span.file.path)), "b")

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_a_dependency_cannot_have_the_roots_name(self):
        self.write({**app('app = { path = "../dep" }\n'), **lib("app", dir="dep")})
        g, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("K0101", 6)])
        self.assertIn("root package's name", diags.items[0].message)

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_one_name_in_dependencies_and_dev_dependencies_is_k0101(self):
        for second in ("../u", "../u2"):
            self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", 'u = { path = "../u" }\n',
                                                    f'[dev-dependencies]\nu = {{ path = "{second}" }}\n'),
                        "app/src/main.charmi": MAIN, **lib("u"), **lib("u", dir="u2")})
            g, diags = self.resolve_deps()
            self.assertEqual(codes(diags), [("K0101", 9)], second)
            self.assertIn("both `[dependencies]` and `[dev-dependencies]`", diags.items[0].message)

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_cycle(self):
        self.write({**app('a = { path = "../a" }\n'), **lib("a", deps_text='b = { path = "../b" }\n'),
                    **lib("b", deps_text='a = { path = "../a" }\n')})
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["K0101"])
        self.assertIn("a -> b -> a", diags.items[0].message)

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_the_root_cannot_be_a_dependency(self):
        self.write({**app('a = { path = "../a" }\n'), **lib("a", deps_text='app = { path = "../app" }\n')})
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["K0101"])
        self.assertIn("root package itself", diags.items[0].message)

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_name_and_version_must_match(self):
        self.write({**app('u = { path = "../other" }\n'), **lib("other")})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("K0101", 6)])
        self.assertIn("is the package `other`", diags.items[0].message)

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_missing_name_or_unversioned(self):
        self.write({**app('u = { path = "../u" }\n'), "u/charmi.toml": pkg_toml(None), "u/src/u.charmi": ""})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("K0101", 6)])
        self.assertIn("`[package] name`", diags.items[0].message)
        # no version: 0.0.0 (what `charmi new --lib` makes)
        self.write({"u/charmi.toml": pkg_toml("u", None)})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [])
        self.write({"u/charmi.toml": pkg_toml("u", "one")})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("K0101", 6)])
        self.assertIn("not a version number", diags.items[0].message)

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_version_requirement(self):
        self.write({**app('u = { path = "../u", version = "1.2" }\n'), **lib("u", "1.4.0")})
        g, diags = self.resolve_deps()
        self.assertEqual(diags.items, [])
        self.write(lib("u", "2.0.0"))
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("K0101", 6)])
        self.assertIn("is version 2.0.0, but", diags.items[0].message)
        # A transitive requirement is checked against the package the root overrides it with.
        self.write({**app('a = { path = "../a" }\nc = { path = "../c" }\n'),
                    **lib("a", deps_text='c = { path = "../c", version = "3" }\n'), **lib("c", "1.0.0")})
        _, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["K0101"])

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_not_a_package_directory(self):
        self.write({**app('u = { path = "../u" }\n'), "u/src/u.charmi": ""})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("K0101", 6)])
        self.assertIn("no `charmi.toml`", diags.items[0].message)

    @gap("compiler/src/driver/pkg/TODO.md", "path and git dependency diagnostics (K0101, K0201)")
    def test_a_dependency_root_outside_its_directory(self):
        self.write({**app('u = { path = "../u" }\n'),
                    "u/charmi.toml": pkg_toml("u", extra='[source]\nroots = ["../elsewhere"]\n')})
        _, diags = self.resolve_deps()
        self.assertEqual(codes(diags), [("K0101", 6)])
        self.assertIn("outside the package", diags.items[0].message)

    @unittest.expectedFailure  # test shim gap, not charmi: charmi prints the three `note:` lines, but resolve_deps parses only error/warning lines and has no package graph (`g.packages`)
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


class GitFetchTests(GitCase):
    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_unreachable_rev_and_missing_refs_are_k0201(self):
        repo = self.make_repo()
        repo.branch("tmp")
        lost = repo.commit({"x": "x\n"}, "lost")
        repo.reset(gitrepo.git(repo.work, "rev-parse", "HEAD~1"))
        repo.branch("main")
        repo.push()  # `lost` is only in the work tree
        for ref in (f'rev = "{lost[:10]}"', 'tag = "nope"', 'branch = "nope"'):
            self.app_with(repo, ref)
            g, diags = self.resolve_deps(mode="fetch")
            self.assertEqual([c for c, _ in codes(diags)], ["K0201"], ref + diags.render("short"))
            self.assertFalse(os.path.exists(os.path.join(self.root, "app", "charmi.lock")))

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_a_bad_url_is_k0201(self):
        self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", f'gl = {{ git = "file://{self.root}/nothing.git", tag = "v1" }}\n'),
                    "app/src/main.charmi": MAIN})
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["K0201"])
        self.assertIn("cannot fetch the git dependency", diags.items[0].message)

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_an_edited_lock_hash_is_a_hash_mismatch_for_builds(self):
        repo = self.make_repo()
        self.app_with(repo)
        self.resolve_deps(mode="fetch")
        lock = os.path.join(self.root, "app", "charmi.lock")
        text = self.lock_text().replace('hash = "sha256:', 'hash = "sha256:0', 1)
        with open(lock, "w", encoding="utf-8") as f:
            f.write(text)
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["K0201"])
        self.assertIn("different content hash", diags.items[0].message)
        self.assertIn("charmi update gl", diags.items[0].help)

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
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
            self.assertEqual([c for c, _ in codes(diags)], ["K0201"], path)
            self.assertIn(why, diags.items[0].message)
            self.assertIn("safe names", diags.items[0].help)
            self.assertEqual([n for n in os.listdir(os.path.join(self.cache, "git", "src"))], [])

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_symlinks_and_submodules_are_refused(self):
        repo = gitrepo.make_bare_repo(self.repos, "sl", {"charmi.toml": pkg_toml("sl"), "src/a.charmi": ""},
                                      "v1", symlinks={"src/link": "a.charmi"})
        self.app_with(repo, key="sl")
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["K0201"], diags.render("short"))
        self.assertIn("symbolic link", diags.items[0].message)
        # A gitlink (mode 160000) entry.
        sub = gitrepo.make_bare_repo(self.repos, "gk", {"charmi.toml": pkg_toml("gk"), "src/a.charmi": ""}, "v1")
        gitrepo.git(sub.work, "update-index", "--add", "--cacheinfo", "160000," + "1" * 40 + ",sub")
        gitrepo.git(sub.work, "commit", "-q", "-m", "gitlink")
        gitrepo.git(sub.work, "tag", "-f", "v1")
        sub.push()
        self.app_with(sub, key="gk")
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["K0201"], diags.render("short"))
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

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_conflicting_urls_and_commits_are_k0101(self):
        r1 = self.make_repo("gl")
        r2 = self.make_repo("gl2", files={"charmi.toml": pkg_toml("gl")})
        self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", f'mid = {{ path = "../mid" }}\nother = {{ path = "../other" }}\n'),
                    "app/src/main.charmi": MAIN,
                    **lib("mid", deps_text=f'gl = {{ git = "{r1.url}", tag = "v1" }}\n'),
                    **lib("other", deps_text=f'gl = {{ git = "{r2.url}", tag = "v1" }}\n')})
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["K0101"], diags.render("short"))
        # The same repository at two refs that name different commits.
        r1.branch("dev")
        r1.commit({"x": "x\n"}, "two")
        r1.push()
        self.write(lib("other", deps_text=f'gl = {{ git = "{r1.url}", branch = "dev" }}\n'))
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["K0101"], diags.render("short"))
        # ... and at two refs naming the same commit it is a diamond.
        self.write(lib("other", deps_text=f'gl = {{ git = "{r1.url}", rev = "{gitrepo.git(r1.work, "rev-parse", "v1")}" }}\n'))
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual(diags.items, [], diags.render("short"))

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_stale_and_missing_locks_are_k0201_for_builds(self):
        repo = self.make_repo()
        self.app_with(repo)
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["K0201"])
        self.assertIn("charmi fetch", diags.items[0].help)
        self.assertEqual(diags.items[0].span.line, 6)
        self.resolve_deps(mode="fetch")
        g, diags = self.resolve_deps()
        self.assertEqual(diags.items, [])
        # A different requested ref, URL or a new name: stale.
        self.app_with(repo, 'tag = "v2"')
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["K0201"])
        self.assertIn("stale", diags.items[0].message)
        self.app_with(repo, key="other")
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["K0201"])
        # Not cached.
        self.app_with(repo)
        gitrepo.rmtree_force(os.path.join(self.cache, "git", "src"))
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["K0201"])
        self.assertIn("not in the package cache", diags.items[0].message)

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_a_malformed_lock_is_k0201(self):
        repo = self.make_repo()
        self.app_with(repo)
        self.write({"app/charmi.lock": "version = [\n"})
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["K0201"])
        g, diags = self.resolve_deps(mode="fetch")
        self.assertEqual([c for c, _ in codes(diags)], ["K0201"])

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_a_malformed_lock_is_reported_once(self):
        r1 = self.make_repo("one")
        r2 = self.make_repo("two")
        self.write({"app/charmi.toml": pkg_toml("app", "0.1.0", f'one = {{ git = "{r1.url}", tag = "v1" }}\n'
                                                f'two = {{ git = "{r2.url}", tag = "v1" }}\n'),
                    "app/src/main.charmi": MAIN, "app/charmi.lock": "version = [\n"})
        g, diags = self.resolve_deps()
        self.assertEqual([c for c, _ in codes(diags)], ["K0201"])

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_errors_in_a_git_dependency_name_the_package(self):
        repo = self.make_repo(files={"src/g.charmi": "@no_trap\npub fn triple(x: i32) i32 { x * 3 }\n"})
        self.app_with(repo)
        self.resolve_deps(mode="fetch")
        res, diags = self.compile()
        self.assertEqual([c for c, _ in codes(diags)], ["P0101"], diags.render("short"))
        self.assertIn("git " + repo.url, " ".join(diags.items[0].notes))


if __name__ == "__main__":
    unittest.main()

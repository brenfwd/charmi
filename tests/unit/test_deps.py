"""Unit tests for: packages with path and git dependencies,
``charmi.lock`` and the package cache (spec 7.3, 7.6;;
the Python deps module).

Manifest, lock and resolution errors (K0001, K0101, K0201) are unit tests like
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

from tests.unit.gaps import gap
from tests import compiler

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


MAIN = "pub fn main() i32 { 0 }\n"


# ---------------------------------------------------------------------------
# charmi.toml: [dependencies] (K0001)


# ---------------------------------------------------------------------------
# Path dependencies: views, graph, errors (K0101)


def app(deps_text: str, name: str = "app") -> dict[str, str]:
    return {"app/charmi.toml": pkg_toml(name, "0.1.0", deps_text), "app/src/main.charmi": MAIN}


def lib(name: str, version: str = "1.0.0", deps_text: str = "", files: dict[str, str] | None = None,
        dir: str | None = None) -> dict[str, str]:
    d = dir if dir is not None else name
    out = {f"{d}/charmi.toml": pkg_toml(name, version, deps_text)}
    for k, v in (files or {f"src/{name}.charmi": "pub fn f() i32 { 1 }\n"}).items():
        out[f"{d}/{k}"] = v
    return out


# ---------------------------------------------------------------------------
# Interactions (spec checklist)


# ---------------------------------------------------------------------------
# charmi.lock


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

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_concurrent_fetches_of_one_commit(self):
        # 12 runs take turns at the mirror's `git init` and fetch (`<mirror>.lock`); without the lock
        # about one round in eight had a `git init` fail ("could not lock config file")
        repo = self.make_repo()
        dirs = []
        for i in range(12):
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


@have_git
class CommandTests(GitCase):
    def run_cli(self, *args: str, cwd: str | None = None, env: dict[str, str] | None = None):
        e = dict(os.environ)
        e["PYTHONPATH"] = ROOT
        if env is not None:
            e.update(env)
        return subprocess.run([*compiler.command(), *args], cwd=cwd or os.path.join(self.root, "app"), env=e,
                              capture_output=True, text=True, timeout=300)

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_fetch_update_and_build(self):
        repo = self.make_repo()
        self.app_with(repo)
        r = self.run_cli("build", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0201]", r.stderr)
        r = self.run_cli("fetch", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("locked 1 package", r.stdout)
        r = self.run_cli("run", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 6, r.stderr)
        # XDG_CACHE_HOME chooses the default cache.
        xdg = os.path.join(self.root, "xdg2")
        r = self.run_cli("fetch", env={"XDG_CACHE_HOME": xdg})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isdir(os.path.join(xdg, "charmi", "pkg", "git", "db")))
        r = self.run_cli("run", env={"XDG_CACHE_HOME": xdg})
        self.assertEqual(r.returncode, 6, r.stderr)
        r = self.run_cli("update", "gl", "--offline", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("update", "nope", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 1)
        self.assertIn("K0101", r.stderr)
        r = self.run_cli("fetch", "--verify", "--bogus")
        self.assertEqual(r.returncode, 2)
        r = self.run_cli("fetch", "--verify", "--package-cache", self.cache)
        self.assertEqual(r.returncode, 0, r.stderr)
        # CHARMI_NO_CACHE does not disable the package cache.
        r = self.run_cli("run", "--package-cache", self.cache, env={"CHARMI_NO_CACHE": "1"})
        self.assertEqual(r.returncode, 6, r.stderr)

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_fetch_without_dependencies_and_outside_a_package(self):
        self.write({"app/charmi.toml": pkg_toml("app"), "app/src/main.charmi": MAIN})
        r = self.run_cli("fetch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no dependencies", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.root, "app", "charmi.lock")))
        os.makedirs(os.path.join(self.root, "empty"))
        r = self.run_cli("fetch", cwd=os.path.join(self.root, "empty"))
        self.assertEqual(r.returncode, 2)

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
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

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
    def test_charmi_test_runs_the_roots_tests_only(self):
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


if __name__ == "__main__":
    unittest.main()

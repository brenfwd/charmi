"""The `charmi` command from the outside: each test
drives the binary in a fresh temporary directory with a private
``XDG_CACHE_HOME`` and ``HOME``, every call under a timeout.

* ``charmi new`` / ``init``: the files, the name rules, the refusals, ``--lib``,
  ``--vcs``; then ``run``, ``test``, ``check`` and ``build`` work on the new
  package with no other step;
* ``build`` in a package writes ``target/<profile>/<name>`` beside charmi.toml;
* ``charmi`` / ``help`` / ``help CMD`` / ``--version``; an unknown command;
* ``[package] edition``;
* ``add`` / ``remove`` (path and git dependencies, the manifest kept byte for
  byte around the entry, put back when the fetch fails), ``tree``, ``update``'s
  report, ``clean`` (part 2);
* profiles: ``--release``, ``--profile``, ``[profile.*]``, ``-O1`` / ``-O3``,
  ``target/<profile>/`` and the cache shared by equal settings.

    uv run python -m unittest tests.charmc.test_charmi_cmd   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests import gitrepo  # noqa: E402

TIMEOUT = 300.0

# What `charmi new` / `init` add to charmi.toml (decision manifest-lints).
NEW_LINTS = "\n[lints]\nmax_file_lines = 1000\n\n[audit]\ndeny_unsafe = true\n"


class CharmiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-cmd-")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.work = os.path.join(self.tmp, "work")
        os.makedirs(self.work)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def charmi(self, *args: str, cwd: str | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        # git must not read the user's configuration (init.defaultBranch hints, hooks)
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        return subprocess.run([*_compiler.command(), *args], cwd=cwd or self.work, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def read(self, *parts: str) -> str:
        with open(os.path.join(self.work, *parts), encoding="utf-8") as f:
            return f.read()

    def run_exe(self, path: str) -> subprocess.CompletedProcess:
        return subprocess.run([path], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)


class NewTests(CharmiTest):
    def test_new_then_run_test_build(self) -> None:
        r = self.charmi("new", "hello")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "     Created program package `hello` in hello/\n"
                                   "        Next: cd hello && charmi run (and `charmi test`)\n")
        self.assertEqual(self.read("hello", "charmi.toml"), '[package]\nname = "hello"\nversion = "0.1.0"\n' + NEW_LINTS)
        self.assertEqual(self.read("hello", ".gitignore"), "/target/\n")
        self.assertIn("pub fn main(env: &Env) !void", self.read("hello", "src", "main.charmi"))
        if shutil.which("git"):
            self.assertTrue(os.path.isdir(os.path.join(self.work, "hello", ".git")))
        pkg = os.path.join(self.work, "hello")
        r = self.charmi("run", cwd=pkg)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "Hello, world!\n", ""))
        r = self.charmi("test", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('test main: "greeting" ... ok', r.stdout)
        self.assertIn("1 passed; 0 failed", r.stdout)
        r = self.charmi("check", cwd=pkg)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        r = self.charmi("fmt", "--check", cwd=pkg)  # the template is in the one style
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        # build: target/dev/hello beside charmi.toml, also from a subdirectory; -O2: target/release
        r = self.charmi("build", cwd=os.path.join(pkg, "src"))
        self.assertEqual(r.returncode, 0, r.stderr)
        exe = os.path.join(pkg, "target", "dev", "hello")
        self.assertTrue(os.path.isfile(exe), os.listdir(pkg))
        self.assertFalse(os.path.exists(os.path.join(pkg, "src", "hello")))
        self.assertFalse(os.path.exists(os.path.join(pkg, "hello")))
        self.assertEqual(self.run_exe(exe).stdout, "Hello, world!\n")
        r = self.charmi("build", "-O2", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.run_exe(os.path.join(pkg, "target", "release", "hello")).stdout, "Hello, world!\n")
        # -o still wins; a FILE still builds to ./<stem>
        r = self.charmi("build", "-o", "x", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(pkg, "x")))
        r = self.charmi("build", "src/main.charmi", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(pkg, "main")))

    def test_new_lib(self) -> None:
        r = self.charmi("new", "my-lib", "--lib", "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Created library package `my-lib` in my-lib/", r.stderr)
        self.assertIn("Next: cd my-lib && charmi test", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.work, "my-lib", ".git")))
        self.assertIn("import my_lib", self.read("my-lib", "src", "my_lib.charmi"))
        self.assertFalse(os.path.exists(os.path.join(self.work, "my-lib", "src", "main.charmi")))
        r = self.charmi("test", cwd=os.path.join(self.work, "my-lib"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('test my_lib: "add" ... ok', r.stdout)
        r = self.charmi("fmt", "--check", cwd=os.path.join(self.work, "my-lib"))
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_new_web_template(self) -> None:
        """`--template web`: a JSON API over an ORM database and a page; it tests, checks, is formatted, builds
        and packages with no edit."""
        r = self.charmi("new", "shop", "--template", "web", "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Created web app package `shop` in shop/", r.stderr)
        pkg = os.path.join(self.work, "shop")
        main = self.read("shop", "src", "main.charmi")
        for want in ("orm.Database(", "http.serve_with(", "res.json(&todos)", "@embed_file(\"page.html\")"):
            self.assertIn(want, main)
        self.assertIn("fetch(\"/api/todos\")", self.read("shop", "src", "page.html"))
        r = self.charmi("test", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("2 passed; 0 failed", r.stdout)
        r = self.charmi("fmt", "--check", cwd=pkg)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        r = self.charmi("build", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(pkg, "target", "dev", "shop")))
        r = self.charmi("package", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.charmi("new", "both", "--lib", "--template", "web")
        self.assertEqual(r.returncode, 2)
        self.assertIn("pick one", r.stderr)
        r = self.charmi("new", "x", "--template", "cli")
        self.assertEqual(r.returncode, 2)
        self.assertIn("`--template` takes `web`, not `cli`", r.stderr)

    def test_init(self) -> None:
        d = os.path.join(self.work, "tool")
        os.makedirs(d)
        with open(os.path.join(d, "notes.txt"), "w", encoding="utf-8") as f:
            f.write("keep\n")
        with open(os.path.join(d, ".gitignore"), "w", encoding="utf-8") as f:
            f.write("*.log\n")
        r = self.charmi("init", "--vcs=none", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "     Created program package `tool`\n        Next: charmi run (and `charmi test`)\n")
        self.assertEqual(self.read("tool", "notes.txt"), "keep\n")
        self.assertEqual(self.read("tool", ".gitignore"), "*.log\n")  # an existing file is kept
        self.assertEqual(self.read("tool", "charmi.toml"), '[package]\nname = "tool"\nversion = "0.1.0"\n' + NEW_LINTS)
        # twice: refused, nothing written
        r = self.charmi("init", cwd=d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("this directory is a package already", r.stderr)
        self.assertIn("= help:", r.stderr)
        # init PATH with --name
        r = self.charmi("init", "other", "--name", "renamed", "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read("other", "charmi.toml"), '[package]\nname = "renamed"\nversion = "0.1.0"\n' + NEW_LINTS)

    def test_refusals(self) -> None:
        os.makedirs(os.path.join(self.work, "taken"))
        r = self.charmi("new", "taken")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: `taken` already exists\n"
                                   " = help: pick another directory, or make a package in this one with "
                                   "`charmi init taken`\n")
        for bad, why in (("2fast", "`2fast` is not a package name"),
                         ("std", "`std` cannot name a package: `std` is the standard library's name"),
                         ("fn", "`fn` cannot name a package: `fn` is a keyword")):
            r = self.charmi("new", bad)
            self.assertEqual(r.returncode, 1, bad)
            self.assertIn("error: " + why, r.stderr)
            self.assertIn("pass `--name NAME`", r.stderr)
            self.assertFalse(os.path.exists(os.path.join(self.work, bad)), bad)
        r = self.charmi("new", "ok-dir", "--name", "a.b")
        self.assertEqual(r.returncode, 1)
        self.assertIn("pass another `--name`", r.stderr)
        r = self.charmi("new")
        self.assertEqual(r.returncode, 2)
        self.assertIn("`charmi new` needs the new package's directory", r.stderr)
        self.assertIn("usage: charmi new PATH", r.stderr)
        r = self.charmi("new", "x", "--frob")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown option `--frob`", r.stderr)
        r = self.charmi("new", "x", "--vcs", "svn")
        self.assertEqual(r.returncode, 2)


class HelpTests(CharmiTest):
    def test_overview(self) -> None:
        for args in ((), ("help",), ("--help",), ("-h",)):
            r = self.charmi(*args)
            self.assertEqual(r.returncode, 0, args)
            self.assertTrue(r.stdout.startswith("charmi: the Charmi build tool and compiler"), r.stdout)
            self.assertIn("usage: charmi <command> [options]", r.stdout)
            self.assertIn("  new PATH ", r.stdout)
            self.assertLess(len(r.stdout.splitlines()), 40)

    def test_help_command(self) -> None:
        r = self.charmi("help", "build")
        self.assertEqual(r.returncode, 0)
        self.assertIn("--link-arg FLAG", r.stdout)
        self.assertIn("target/<profile>/<package name>", r.stdout)
        r = self.charmi("help", "new")
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stdout.startswith("usage: charmi new PATH"))
        r = self.charmi("help", "fmt")
        self.assertEqual(r.returncode, 0)
        self.assertIn("fmt [--check]", r.stdout)
        r = self.charmi("help", "lsp")  # its usage, not a server waiting on stdin
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stdout.startswith("usage: charmi lsp"))
        r = self.charmi("help", "frob")
        self.assertEqual(r.returncode, 2)
        self.assertIn("error: no command `frob`", r.stderr)

    def test_unknown_command(self) -> None:
        r = self.charmi("frob")
        self.assertEqual(r.returncode, 2)
        # the error and one help line, not the whole overview
        self.assertEqual(r.stderr, "error: unknown command `frob`\n  = help: `charmi help` lists the commands\n")
        r = self.charmi("help", "frob")
        self.assertEqual((r.returncode, r.stderr),
                         (2, "error: no command `frob`\n  = help: `charmi help` lists the commands\n"))

    def test_overview_names_clean_cache(self) -> None:
        self.assertIn("clean --cache", self.charmi().stdout)

    def test_no_package_refusals_share_one_wording(self) -> None:
        for cmd in ("tree", "clean", "add ../x"):
            r = self.charmi(*cmd.split())
            self.assertEqual(r.returncode, 1, cmd)
            self.assertIn("works on a package, and there is no charmi.toml here or above\n  = help: make a package with "
                          "`charmi init`, or cd into one\n", r.stderr, cmd)
        for cmd in ("build", "test"):
            r = self.charmi(cmd)
            self.assertEqual(r.returncode, 2, cmd)
            self.assertIn("must run inside a package (a directory with `charmi.toml`, here or above)\n"
                          "  = help: make one with `charmi new NAME`, or name a file: `charmi " + cmd + " FILE.charmi`",
                          r.stderr, cmd)

    def test_version(self) -> None:
        for args in (("--version",), ("-V",), ("version",)):
            r = self.charmi(*args)
            self.assertEqual(r.returncode, 0, args)
            self.assertRegex(r.stdout, r"^charmi \d+\.\d+\.\d+ \(edition 2026; charmc [0-9a-f]{12}\)\n$")


class StatusAndJsonTests(CharmiTest):
    """Part 3: status lines, --json, per-command usage, the cache directory, the PATH link."""

    def new_package(self, name: str = "hello") -> str:
        r = self.charmi("new", name, "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        return os.path.join(self.work, name)

    def test_status_lines(self) -> None:
        pkg = self.new_package()
        manifest = os.path.join(pkg, "charmi.toml")
        with open(manifest, encoding="utf-8") as f:
            text = f.read().replace('version = "0.1.0"', 'version = "0.2.0"')
        with open(manifest, "w", encoding="utf-8") as f:
            f.write(text)
        # piped stderr: no status line, hit or miss (spec 8.7)
        r = self.charmi("check", cwd=pkg)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        r = self.charmi("build", "-v", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stderr.splitlines()
        self.assertEqual(lines[0], "   Compiling hello v0.2.0")
        self.assertRegex(lines[1], r"^    Finished dev \[-O0\] target/dev/hello in \d+\.\d\ds$")
        r = self.charmi("build", "-v", cwd=pkg)  # a cache hit: no Compiling
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stderr, r"^    Finished dev \[-O0\] target/dev/hello in \d+\.\d\ds\n$")
        r = self.charmi("run", "--verbose", "-O2", cwd=pkg)
        self.assertEqual(r.stdout, "Hello, world!\n")
        self.assertIn("    Finished release [-O2] in ", r.stderr)
        self.assertTrue(r.stderr.endswith("     Running hello\n"), r.stderr)
        r = self.charmi("check", "-v", "-q", cwd=pkg)  # -q wins
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        r = self.charmi("check", "-v", "src/main.charmi", cwd=pkg)
        self.assertRegex(r.stderr, r"^(   Compiling main \(src/main.charmi\)\n)?    Finished check in ")

    def test_json(self) -> None:
        pkg = self.new_package()
        r = self.charmi("build", "--json", cwd=pkg)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        events = [json.loads(line) for line in r.stdout.splitlines()]
        self.assertEqual(events, [{"type": "artifact", "path": os.path.realpath(os.path.join(pkg, "target", "dev", "hello")),
                                   "profile": "dev"},
                                  {"type": "finished", "status": "ok", "exit": 0, "profile": "dev"}])
        with open(os.path.join(pkg, "src", "main.charmi"), "a", encoding="utf-8") as f:
            f.write("\nfn bad() i32 { true }\n")
        r = self.charmi("check", "--json", cwd=pkg)
        self.assertEqual((r.returncode, r.stderr), (1, ""))
        events = [json.loads(line) for line in r.stdout.splitlines()]
        self.assertEqual(events[-1], {"type": "finished", "status": "failed", "exit": 1})
        d = events[0]
        self.assertEqual((d["type"], d["level"], d["file"]), ("diagnostic", "error", "src/main.charmi"))
        self.assertNotIn("[", d["level"])  # the code is its own field
        self.assertRegex(d["code"], r"^[A-Z]\d{4}$")
        self.assertIsInstance(d["line"], int)
        self.assertIsInstance(d["column"], int)
        self.assertIsInstance(d["labels"], list)
        self.assertIsInstance(d["notes"], list)
        self.assertIn("help", d)
        tj = self.new_package("tj")
        with open(os.path.join(tj, "src", "main.charmi"), "a", encoding="utf-8") as f:
            f.write('\ntest "bad" {\n    testing.expect(false)?\n}\n')
        r = self.charmi("test", "--json", cwd=tj)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        events = [json.loads(line) for line in r.stdout.splitlines()]
        tests = {e["name"]: e for e in events if e["type"] == "test"}
        self.assertEqual(tests['main: "greeting"']["result"], "ok")
        self.assertEqual(tests['main: "bad"']["result"], "failed")
        self.assertIsInstance(tests['main: "greeting"']["time"], float)
        self.assertIn("stderr", tests['main: "bad"'])
        self.assertEqual(events[-1], {"type": "finished", "status": "failed", "exit": 1, "profile": "dev"})
        r = self.charmi("--version", "--json")
        v = json.loads(r.stdout)
        self.assertEqual((v["type"], v["edition"]), ("version", "2026"))
        self.assertRegex(v["compiler"], r"^[0-9a-f]{12}$")
        r = self.charmi("debug", "hir", "--json", cwd=pkg)
        self.assertEqual(r.returncode, 2)
        self.assertIn("`--json` cannot be combined with a dump", r.stderr)

    def test_usage_per_command(self) -> None:
        r = self.charmi("build", "--frob")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, "error: unknown option `--frob`\n\n"
                                   "usage: charmi build [FILE...] [options]   (`charmc` is the same program)\n"
                                   "run `charmi help build` for its options\n")
        r = self.charmi("test", "--frob")
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.endswith("run `charmi help test` for its options\n"), r.stderr)
        self.assertLess(len(r.stderr.splitlines()), 5)
        r = self.charmi("run")  # outside a package
        self.assertEqual(r.returncode, 2)
        self.assertIn("= help: make one with `charmi new NAME`, or name a file: `charmi run FILE.charmi`", r.stderr)
        for cmd, first in (("run", "usage: charmi run "), ("check", "usage: charmi check "),
                           ("test", "usage: charmi test ")):
            r = self.charmi("help", cmd)
            self.assertEqual(r.returncode, 0)
            self.assertTrue(r.stdout.startswith(first), r.stdout)
            self.assertNotIn("--emit-obj PATH (build)", r.stdout)
        r = self.charmi("check", "--help")
        self.assertTrue(r.stdout.startswith("usage: charmi check "))
        r = self.charmi("help", "fetch")
        self.assertIn("charmi fetch [--offline]", r.stdout)
        self.assertNotIn("charmc fetch", r.stdout)

    def test_cache_dir_is_charmi(self) -> None:
        r = self.charmi("cache", "dir")
        self.assertEqual((r.returncode, r.stdout), (0, os.path.join(self.home, ".cache", "charmi") + "\n"))

    def test_path_link_finds_std(self) -> None:
        # build/bin/charmi is a symlink to HEAD's charmc (tests/charmc/wasm_build.py): std is found through it.
        bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(bin_dir)
        os.symlink(os.path.realpath(_compiler.command()[0]), os.path.join(bin_dir, "charmi"))
        pkg = self.new_package()
        env = dict(os.environ)
        env.pop("CHARMI_STDLIB", None)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
        r = subprocess.run(["charmi", "run"], cwd=pkg, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=TIMEOUT)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "Hello, world!\n", ""))


class EditionTests(CharmiTest):
    def package(self, edition: str) -> str:
        d = os.path.join(self.work, "ed")
        os.makedirs(os.path.join(d, "src"), exist_ok=True)
        with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "ed"\nedition = "{edition}"\n')
        with open(os.path.join(d, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 { 0 }\n")
        return d

    def test_edition(self) -> None:
        r = self.charmi("check", cwd=self.package("2026"))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        r = self.charmi("check", "--error-format=short", cwd=self.package("2030"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0001]", r.stderr)
        self.assertIn("`package.edition` in `", r.stderr)
        self.assertIn("names no edition this charmi knows: `2030`", r.stderr)
        r = self.charmi("check", cwd=self.package("2030"))
        self.assertIn('write `edition = "2026"`, or leave the key out', r.stderr)


class PackageCommandTests(CharmiTest):
    """add, remove, tree, update, clean."""

    def tearDown(self) -> None:
        gitrepo.rmtree_force(self.tmp)  # the package cache is read-only

    def write(self, rel: str, text: str) -> None:
        full = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def app(self, manifest: str = '[package]\nname = "app"\n') -> str:
        self.write("app/charmi.toml", manifest)
        self.write("app/src/main.charmi", "pub fn main() i32 { 0 }\n")
        return os.path.join(self.work, "app")

    def test_add_path_tree_remove(self) -> None:
        self.assertEqual(self.charmi("new", "util", "--lib", "--vcs", "none").returncode, 0)
        original = '[package]\nname = "app"   # the app\n\n# what it needs\n[dependencies]\n'
        app = self.app(original)
        self.write("app/src/main.charmi",
                   "import util\npub fn main() i32 { if util.add(2, 3) == Some(5) { 0 } else { 1 } }\n")
        r = self.charmi("add", "../util", cwd=app)
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertEqual(r.stderr, "      Adding util (path ../util) to [dependencies]\n")
        self.assertEqual(self.read("app", "charmi.toml"), original + 'util = { path = "../util" }\n')
        self.assertIn('name = "util"', self.read("app", "charmi.lock"))
        r = self.charmi("run", cwd=app)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        # from a subdirectory: the same entry (re-adding the same source is no error)
        os.makedirs(os.path.join(app, "src", "deep"))
        r = self.charmi("add", "../../../util", cwd=os.path.join(app, "src", "deep"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "   Unchanged util (path ../util) is already in [dependencies]\n")
        r = self.charmi("add", "../util", "--tag", "v1", cwd=app)
        self.assertEqual(r.returncode, 2)
        self.assertIn("`--tag`, `--branch` and `--rev` are for a git dependency, and `../util` is a directory", r.stderr)
        r = self.charmi("add", "lib", "--path", "../util", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: the package in `../util` is `util`, not `lib`", r.stderr)
        self.assertEqual(self.read("app", "charmi.toml"), original + 'util = { path = "../util" }\n')
        r = self.charmi("tree", cwd=app)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "app\n└── util v0.1.0 (path ../util)\n", ""))
        r = self.charmi("tree", "--json", cwd=app)  # One `package` event per line
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual([json.loads(line) for line in r.stdout.splitlines()], [
            {"type": "package", "name": "app", "version": "0.0.0", "source": "root", "depth": 0, "dev": False, "repeat": False},
            {"type": "package", "name": "util", "version": "0.1.0", "source": "path", "path": "../util", "depth": 1,
             "dev": False, "repeat": False},
            {"type": "finished", "status": "ok", "exit": 0}])
        r = self.charmi("remove", "util", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "    Removing util from [dependencies]\n")
        self.assertEqual(self.read("app", "charmi.toml"), original)
        r = self.charmi("remove", "util", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: `util` is not in [dependencies]\n  = help: [dependencies] is empty\n")

    def test_add_refusals(self) -> None:
        r = self.charmi("add", "../x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: `charmi add` works on a package, and there is no charmi.toml here or above", r.stderr)
        app = self.app()
        r = self.charmi("add", cwd=app)
        self.assertEqual(r.returncode, 2)
        self.assertIn("usage: charmi add PATH", r.stderr)
        r = self.charmi("add", "nothere", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: `nothere` is not a package: it has no charmi.toml", r.stderr)
        self.assertIn("charmi add github.com/OWNER/REPO", r.stderr)
        self.assertIn("there is no package registry yet", r.stderr)
        r = self.charmi("add", "x", "--tag", "a", "--rev", "b", cwd=app)
        self.assertEqual(r.returncode, 2)
        self.assertIn("give one of `--tag`, `--branch` and `--rev`", r.stderr)
        r = self.charmi("help", "add")
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stdout.startswith("usage: charmi add PATH"))
        r = self.charmi("remove", "x", "--frob", cwd=app)
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown option `--frob`", r.stderr)

    def test_failed_fetch_restores_the_manifest(self) -> None:
        original = '[package]\r\nname = "app"\r\n# keep me\r\n[dependencies]\r\nx = { path = "x" } # odd   spacing'
        app = self.app(original)
        self.write("app/x/charmi.toml", '[package]\nname = "x"\n')
        self.write("app/x/src/x.charmi", "pub fn f() i32 { 1 }\n")
        r = self.charmi("add", "file://" + os.path.join(self.tmp, "nope.git"), "--tag", "v1", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: cannot fetch `file://", r.stderr)  # before charmi.toml is touched
        with open(os.path.join(app, "charmi.toml"), encoding="utf-8", newline="") as f:
            self.assertEqual(f.read(), original)
        # written, then the resolver fails (a dependency of the dependency is missing): put back
        self.write("bad/charmi.toml", '[package]\nname = "bad"\n[dependencies]\nnone = { path = "../none" }\n')
        self.write("bad/src/bad.charmi", "pub fn f() i32 { 1 }\n")
        r = self.charmi("add", "../bad", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("      Adding bad (path ../bad) to [dependencies]", r.stderr)
        self.assertIn("error: `charmi add` failed: charmi.toml is as it was", r.stderr)
        with open(os.path.join(app, "charmi.toml"), encoding="utf-8", newline="") as f:
            self.assertEqual(f.read(), original)

    @unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
    def test_add_git_tree_update(self) -> None:
        repos = os.path.join(self.tmp, "repos")
        os.makedirs(repos)
        files = {"charmi.toml": '[package]\nname = "gl"\nversion = "1.0.0"\n',
                 "src/gl.charmi": "pub fn triple(x: i32) i32 { x *% 3 }\n"}
        repo = gitrepo.make_bare_repo(repos, "gl-repo", files, "v1.0.0")  # named by its package, not the repo
        files["charmi.toml"] = files["charmi.toml"].replace("1.0.0", "1.10.0")
        c110 = repo.commit(files, "1.10", "v1.10.0")
        repo.commit({"README": "x"}, "pre", "v2.0.0-rc1")
        repo.push()
        app = self.app()
        r = self.charmi("add", repo.url, cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, f"      Adding gl (git {repo.url}, tag v1.10.0) to [dependencies]\n")
        self.assertEqual(self.read("app", "charmi.toml"),
                         f'[package]\nname = "app"\n\n[dependencies]\ngl = "{repo.url}@v1.10.0"\n')
        r = self.charmi("tree", cwd=app)
        self.assertEqual(r.stdout, f"app\n└── gl v1.10.0 (git {repo.url}, tag v1.10.0 @ {c110[:7]})\n")
        r = self.charmi("tree", "--json", "--depth", "1", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.splitlines()[1]),
                         {"type": "package", "name": "gl", "version": "1.10.0", "source": "git", "url": repo.url,
                          "tag": "v1.10.0", "commit": c110, "depth": 1, "dev": False, "repeat": False})
        # the same source with another ref replaces the entry; a branch follows `update`
        r = self.charmi("add", repo.url, "--branch", "main", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f'gl = {{ git = "{repo.url}", branch = "main" }}\n', self.read("app", "charmi.toml"))
        head = gitrepo.git(repo.work, "rev-parse", "HEAD")
        new = repo.commit({"NEWS": "y"}, "more")
        repo.push()
        r = self.charmi("update", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, f"    Updating gl main ({head[:7]}) -> main ({new[:7]})\n")
        r = self.charmi("update", cwd=app)
        self.assertEqual(r.stderr, "   Unchanged 1 package\n")
        # a re-add of the same URL without a ref flag keeps the entry as written
        before = self.read("app", "charmi.toml")
        r = self.charmi("add", repo.url, cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read("app", "charmi.toml"), before)
        # without a lock `update` says `Locking`, not `Adding`
        os.remove(os.path.join(app, "charmi.lock"))
        r = self.charmi("update", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stderr, r"^     Locking gl main \([0-9a-f]{7}\)\n$")
        # another source under the same name is refused
        self.write("other/charmi.toml", '[package]\nname = "gl"\n')
        r = self.charmi("add", "../other", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: `gl` is already in [dependencies] with another source", r.stderr)
        self.assertIn("`charmi remove gl`", r.stderr)
        # a repository without a version tag
        bare = gitrepo.make_bare_repo(repos, "plain", files)
        r = self.charmi("add", bare.url, cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"error: `{bare.url}` has no version tag (like v1.2.3)", r.stderr)
        self.assertIn("`--tag T`, `--branch B` or `--rev COMMIT`", r.stderr)

    def test_remove_cuts_the_blank_lines_of_a_sub_table(self) -> None:
        app = self.app('[package]\nname = "app"\n\n[dependencies.x]\npath = "x"\n\n\n# next\n[profile.dev]\n')
        self.write("app/x/charmi.toml", '[package]\nname = "x"\n')
        self.write("app/x/src/x.charmi", "pub fn f() i32 { 1 }\n")
        r = self.charmi("remove", "x", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read("app", "charmi.toml"), '[package]\nname = "app"\n\n# next\n[profile.dev]\n')

    def test_clean(self) -> None:
        app = self.app()
        r = self.charmi("build", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(app, "target", "dev", "app")))
        self.write("app/keep.txt", "x")
        r = self.charmi("clean", cwd=app)
        self.assertEqual(r.returncode, 0)
        self.assertRegex(r.stderr, r"^     Removed target/ \(1 file, \d+ (KiB|MiB|bytes)\)\n$")
        self.assertFalse(os.path.exists(os.path.join(app, "target")))
        self.assertTrue(os.path.isfile(os.path.join(app, "keep.txt")))
        r = self.charmi("clean", cwd=os.path.join(app, "src"))
        self.assertEqual((r.returncode, r.stderr), (0, "       Clean ../target/ (there is none)\n"))

    def test_add_audit_summary_prints_for_unsafe_and_stays_quiet_for_clean(self) -> None:
        app = self.app()
        self.write("cleanpkg/charmi.toml", '[package]\nname = "cleanpkg"\n')
        self.write("cleanpkg/src/cleanpkg.charmi", "pub fn ok() i32 { 1 }\n")
        r = self.charmi("add", "../cleanpkg", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")

        self.write("unsafepkg/charmi.toml", '[package]\nname = "unsafepkg"\n')
        self.write("unsafepkg/src/unsafepkg.charmi", "pub unsafe fn raw() i32 { 2 }\n")
        r = self.charmi("add", "../unsafepkg", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("audit: unsafepkg uses unsafe in 1 module\n", r.stdout)

        # Adding an already-present dependency does not re-print the audit line.
        r = self.charmi("add", "../unsafepkg", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


if not _available():
    raise unittest.SkipTest("no charmc built (uv run python tests/charmc/wasm_build.py)")

LEAKS = """import std.mem
import std.mem.Box

fn run(env: &Env) !void {
    let b = Box(u32).init(env.allocator(), 7)?
    // SAFETY: a deliberate leak, for the check to find.
    unsafe { mem.leak(Box(u32), b) }
    Ok({})
}

pub fn main(env: Env) !void {
    let r = run(&env)
    env.finish()
    r
}
"""


class ProfileTests(CharmiTest):
    """Profiles: built-in and `[profile.*]`, flags over profiles, target/, the cache, --json, errors."""

    def package(self, profiles: str = "", main: str | None = None) -> str:
        r = self.charmi("new", "hello", "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        pkg = os.path.join(self.work, "hello")
        with open(os.path.join(pkg, "charmi.toml"), "a", encoding="utf-8") as f:
            f.write(profiles)
        if main is not None:
            with open(os.path.join(pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
                f.write(main)
        return pkg

    def finished(self, pkg: str, *args: str) -> str:
        """The `Finished` line of `build -v ARGS` (the build must succeed)."""
        r = self.charmi("build", "-v", *args, cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        line = r.stderr.splitlines()[-1]
        return re.sub(r" in \d+\.\d\ds$", "", line.strip())

    def test_builtin_profiles(self) -> None:
        pkg = self.package()
        self.assertEqual(self.finished(pkg), "Finished dev [-O0] target/dev/hello")
        self.assertEqual(self.finished(pkg, "--release"), "Finished release [-O2] target/release/hello")
        self.assertEqual(self.finished(pkg, "--profile", "small"), "Finished small [-Os] target/small/hello")
        self.assertEqual(self.finished(pkg, "-O2"), "Finished release [-O2] target/release/hello")  # 12c's spelling
        self.assertEqual(self.finished(pkg, "-O3"), "Finished dev [-O3] target/dev/hello")
        self.assertEqual(self.finished(pkg, "--release", "-O1", "-g"), "Finished release [-O1 -g] target/release/hello")
        self.assertEqual(self.run_exe(os.path.join(pkg, "target", "release", "hello")).stdout, "Hello, world!\n")
        r = self.charmi("run", "--release", "-v", cwd=pkg)
        self.assertEqual((r.returncode, r.stdout), (0, "Hello, world!\n"), r.stderr)
        self.assertIn("    Finished release [-O2] in ", r.stderr)
        r = self.charmi("test", "--release", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_manifest_profiles(self) -> None:
        pkg = self.package("\n[profile.release]\ndebug = true\n\n[profile.bench]\ninherits = \"release\"\nopt-level = 3\n"
                           "\n[profile.tiny]\nopt-level = \"s\"\n")
        self.assertEqual(self.finished(pkg), "Finished dev [-O0] target/dev/hello")  # dev unchanged
        self.assertEqual(self.finished(pkg, "--release"), "Finished release [-O2 -g] target/release/hello")
        self.assertEqual(self.finished(pkg, "--profile", "bench"), "Finished bench [-O3 -g] target/bench/hello")
        self.assertEqual(self.finished(pkg, "--profile=bench", "-O1", "-g0"), "Finished bench [-O1] target/bench/hello")
        self.assertEqual(self.finished(pkg, "--profile", "tiny"), "Finished tiny [-Os] target/tiny/hello")  # inherits dev
        self.assertEqual(self.run_exe(os.path.join(pkg, "target", "bench", "hello")).stdout, "Hello, world!\n")
        r = self.charmi("build", "--json", "--profile", "bench", cwd=pkg)
        events = [json.loads(line) for line in r.stdout.splitlines()]
        self.assertEqual(events, [{"type": "artifact", "path": os.path.realpath(os.path.join(pkg, "target", "bench", "hello")),
                                   "profile": "bench"},
                                  {"type": "finished", "status": "ok", "exit": 0, "profile": "bench"}])
        r = self.charmi("check", "--profile", "bench", cwd=pkg)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        # the profile comes from the package being built, not the working directory's
        for args in (("test", "--profile", "bench", pkg), ("test", "--profile", "bench", os.path.join(pkg, "src", "main.charmi")),
                     ("build", "--profile", "bench", os.path.join(pkg, "src", "main.charmi"), "-o", "x")):
            with self.subTest(args=args):
                r = self.charmi(*args, cwd=self.tmp)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_leak_check_order(self) -> None:
        pkg = self.package("\n[profile.dev]\nleak-check = true\n", main=LEAKS)
        manifest = os.path.join(pkg, "charmi.toml")  # `charmi new` denies `unsafe`, which LEAKS uses
        with open(manifest, encoding="utf-8") as f:
            text = f.read()
        with open(manifest, "w", encoding="utf-8") as f:
            f.write(text.replace("deny_unsafe = true", "deny_unsafe = false"))
        r = self.charmi("run", cwd=pkg)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error: 1 allocations (4 bytes) still live at exit", r.stderr)
        r = self.charmi("run", "--release", cwd=pkg)  # release does not inherit dev's table
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        # a profile over [build]: `leak-check = false` turns [build]'s off
        with open(os.path.join(pkg, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "hello"\n\n[build]\nleak_check = true\n\n[profile.release]\nleak-check = false\n')
        self.assertEqual(self.charmi("run", cwd=pkg).returncode, 1)
        self.assertEqual(self.charmi("run", "--release", cwd=pkg).returncode, 0)
        self.assertEqual(self.charmi("run", "--release", "--leak-check", cwd=pkg).returncode, 1)  # the flag wins

    def test_cache_keyed_by_settings(self) -> None:
        pkg = self.package("\n[profile.fast]\ninherits = \"release\"\n\n[profile.faster]\ninherits = \"release\"\nopt-level = 3\n")
        r = self.charmi("build", "-v", "--release", cwd=pkg)
        self.assertIn("Compiling hello", r.stderr)
        r = self.charmi("build", "-v", "--profile", "fast", cwd=pkg)  # the same settings: a hit
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Compiling", r.stderr)
        self.assertTrue(os.path.exists(os.path.join(pkg, "target", "fast", "hello")))
        r = self.charmi("build", "-v", "--profile", "faster", cwd=pkg)  # -O3: its own entry
        self.assertIn("Compiling hello", r.stderr)
        r = self.charmi("build", "-v", "--release", "-O3", cwd=pkg)  # faster's settings (LTO too) in another directory
        self.assertNotIn("Compiling", r.stderr)

    def test_profile_typos(self) -> None:
        pkg = self.package("\n[profile.bench]\ninherits = \"release\"\n")
        r = self.charmi("build", "--profile", "benc", cwd=pkg)
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stderr.startswith("error: there is no profile `benc` (did you mean `bench`?)\n"), r.stderr)
        r = self.charmi("build", "--profile", "a b", cwd=pkg)
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stderr.startswith("error: `a b` is not a profile name (letters, digits, `-` and `_`)\n"),
                        r.stderr)

    def test_f0104_names_the_setting_the_user_wrote(self) -> None:
        pkg = self.package('\n[profile.dev]\nleak-check = "all"\n')
        r = self.charmi("build", cwd=pkg)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[F0104]: `leak-check = \"all\"` of `[profile.dev]` needs `--c-malloc=charmi`", r.stderr)
        r = self.charmi("build", "--leak-check=all", cwd=pkg)
        self.assertIn("error[F0104]: `--leak-check=all` needs `--c-malloc=charmi`", r.stderr)

    def test_check_release_sets_the_profile(self) -> None:
        pkg = self.package(main='import std.build\n'
                                'pub fn main() void {\n'
                                '    comptime if build.profile() == build.Profile.Release { @compile_error("is release") }\n'
                                '}\n')
        self.assertEqual(self.charmi("check", cwd=pkg).returncode, 0)
        r = self.charmi("check", "--release", cwd=pkg)
        self.assertEqual(r.returncode, 1)
        self.assertIn("is release", r.stderr)

    def test_errors(self) -> None:
        pkg = self.package("\n[profile.bench]\ninherits = \"release\"\n")
        r = self.charmi("build", "--profile", "nope", cwd=pkg)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: there is no profile `nope`\n  = help: the profiles are dev, release, small, "
                                   "bench, or one you define: `[profile.nope]` in charmi.toml\n")
        r = self.charmi("build", "--release", "--profile", "bench", cwd=pkg)
        self.assertEqual(r.returncode, 2)
        self.assertIn("`--release` is `--profile release`: give one of them, not `--profile bench` too", r.stderr)
        r = self.charmi("build", "--profile", cwd=pkg)
        self.assertEqual(r.returncode, 2)
        r = self.charmi("build", "-O4", cwd=pkg)
        self.assertEqual(r.returncode, 2)
        self.assertIn("error: unknown optimization level `-O4` (the levels are -O0, -O1, -O2, -O3 and -Os; or `--release`)",
                      r.stderr)
        cases = [
            ('[profile.release]\nopt-level = 5\n',
             "`profile.release.opt-level` in `charmi.toml` must be 0, 1, 2, 3 or `\"s\"`", "opt-level = 3"),
            ('[profile.release]\ndebug = "yes"\n',
             "`profile.release.debug` in `charmi.toml` must be `true` or `false`", "debug = true"),
            ('[profile.release]\ninherits = "dev"\n',
             "`profile.release.inherits` in `charmi.toml`: a built-in profile inherits nothing", "[profile.bench]"),
            ('[profile.bench]\ninherits = "fast"\n',
             "`profile.bench.inherits` in `charmi.toml` names `fast`, which is not a profile", "inherit `dev`"),
            ('[profile.a]\ninherits = "b"\n[profile.b]\ninherits = "a"\n',
             "`profile.a.inherits` in `charmi.toml` makes a cycle: `a` inherits `b` inherits `a`",
             "make one profile of the cycle inherit a built-in one"),
            ('[profile."a b"]\n',
             "`[profile.a b]`: a profile name is a directory name of `target/`", "letters, digits"),
            ('[profile.dev]\nleak-check = 1\n',
             "`profile.dev.leak-check` in `charmi.toml` must be `true`, `false` or `\"all\"`", "leak-check = true"),
        ]
        for toml, message, help_text in cases:
            with self.subTest(toml=toml):
                with open(os.path.join(pkg, "charmi.toml"), "w", encoding="utf-8") as f:
                    f.write('[package]\nname = "hello"\n\n' + toml)
                r = self.charmi("build", cwd=pkg)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[K0001]: " + message, r.stderr)
                self.assertIn(help_text, r.stderr)
                self.assertEqual(r.stderr.count("error[K0001]"), 1, r.stderr)  # a cycle is reported once
        with open(os.path.join(pkg, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "hello"\n\n[profile.release]\nopt_level = 3\n')
        r = self.charmi("build", "--release", cwd=pkg)  # an unknown key is a note, as in [build]
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("`profile.release.opt_level` in `charmi.toml` is ignored", r.stderr)
        self.assertIn("did you mean `opt-level`?", r.stderr)


if __name__ == "__main__":
    unittest.main()

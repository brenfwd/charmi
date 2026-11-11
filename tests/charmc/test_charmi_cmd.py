"""The `charmi` command (phase 12c, D-2018 / D-2019) from the outside: each test
drives the binary in a fresh temporary directory with a private
``XDG_CACHE_HOME`` and ``HOME``, every call under a timeout.

* ``charmi new`` / ``init``: the files, the name rules, the refusals, ``--lib``,
  ``--vcs``; then ``run``, ``test``, ``check`` and ``build`` work on the new
  package with no other step;
* ``build`` in a package writes ``target/<profile>/<name>`` beside charmi.toml;
* ``charmi`` / ``help`` / ``help CMD`` / ``--version``; an unknown command;
* ``[package] edition``.

    uv run python -m unittest tests.charmc.test_charmi_cmd   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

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

TIMEOUT = 300.0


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
                                   "        Next: cd hello && charmi run\n")
        self.assertEqual(self.read("hello", "charmi.toml"), '[package]\nname = "hello"\n')
        self.assertEqual(self.read("hello", ".gitignore"), "/target/\n")
        self.assertIn("pub fn main(env: Env) !void", self.read("hello", "src", "main.charmi"))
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

    def test_init(self) -> None:
        d = os.path.join(self.work, "tool")
        os.makedirs(d)
        with open(os.path.join(d, "notes.txt"), "w", encoding="utf-8") as f:
            f.write("keep\n")
        with open(os.path.join(d, ".gitignore"), "w", encoding="utf-8") as f:
            f.write("*.log\n")
        r = self.charmi("init", "--vcs=none", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "     Created program package `tool`\n        Next: charmi run\n")
        self.assertEqual(self.read("tool", "notes.txt"), "keep\n")
        self.assertEqual(self.read("tool", ".gitignore"), "*.log\n")  # an existing file is kept
        self.assertEqual(self.read("tool", "charmi.toml"), '[package]\nname = "tool"\n')
        # twice: refused, nothing written
        r = self.charmi("init", cwd=d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("this directory is a package already", r.stderr)
        self.assertIn("= help:", r.stderr)
        # init PATH with --name
        r = self.charmi("init", "other", "--name", "renamed", "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read("other", "charmi.toml"), '[package]\nname = "renamed"\n')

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
        self.assertTrue(r.stderr.startswith("error: unknown command `frob`\n\ncharmi: the Charmi build tool"))

    def test_version(self) -> None:
        for args in (("--version",), ("-V",), ("version",)):
            r = self.charmi(*args)
            self.assertEqual(r.returncode, 0, args)
            self.assertRegex(r.stdout, r"^charmi \d+\.\d+\.\d+ \(edition 2026; charmc [0-9a-f]{12}\)\n$")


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
        self.assertIn("error[D004]", r.stderr)
        self.assertIn("`package.edition` in `", r.stderr)
        self.assertIn("names no edition this charmi knows: `2030`", r.stderr)
        r = self.charmi("check", cwd=self.package("2030"))
        self.assertIn('write `edition = "2026"`, or leave the key out', r.stderr)


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


if not _available():
    raise unittest.SkipTest("no charmc built (uv run python tests/charmc/build.py)")

if __name__ == "__main__":
    unittest.main()

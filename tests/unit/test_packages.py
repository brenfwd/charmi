"""Unit tests for: Java-style packages and imports (spec 7.6)
.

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

from tests.unit.gaps import gap
from tests import compiler


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def write_tree(root: str, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = os.path.join(root, rel)
        d = os.path.dirname(path)
        if d != "":
            os.makedirs(d, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(text))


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


class PackageTestCase(unittest.TestCase):
    """Programs in a package: ``charmi.toml`` + ``src/`` (entry
    ``src/main.charmi``) unless ``files`` has its own ``charmi.toml``."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self) -> None:
        self.tmp.cleanup()


# ---------------------------------------------------------------------------
# Module paths, the package line, the import forms


# ---------------------------------------------------------------------------
# Conflicts


# ---------------------------------------------------------------------------
# pub(package)


# ---------------------------------------------------------------------------
# Shadowing (N0205) and warnings


# ---------------------------------------------------------------------------
# The language server's view of a package (entry_main, overlay)


# ---------------------------------------------------------------------------
# Command line: no FILE, `main =`, FILE inside a package, -I


def charmi(args: list[str], cwd: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    return subprocess.run(compiler.command() + args, cwd=cwd, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True)


class CliTests(PackageTestCase):

    @gap("compiler/src/driver/build/TODO.md", "package entry: `main` override, missing entry, `-I`")
    def test_build_without_file_in_a_package(self):
        write_tree(self.root, {
            "charmi.toml": '[package]\nname = "demo"\n[extra]\nx = 1\n',
            "src/main.charmi": 'import tool\nextern "c" { fn puts(s: *u8) i32 }\n'
                               'pub fn main() i32 { unsafe { puts("hi".ptr) }\n tool.code() }\n',
            "src/tool.charmi": "pub fn code() i32 { 3 }\n",
        })
        sub = os.path.join(self.root, "src")
        proc = charmi(["run"], sub)  # found by walking up from the working directory
        self.assertEqual((proc.returncode, proc.stdout), (3, "hi\n"), proc.stderr)
        self.assertIn("note: `extra` in", proc.stderr)
        proc = charmi(["build"], self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # named after the package, in target/dev
        self.assertTrue(os.path.isfile(os.path.join(self.root, "target", "dev", "demo")))
        proc = charmi(["check", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    @gap("compiler/src/driver/build/TODO.md", "package entry: `main` override, missing entry, `-I`")
    def test_main_override_and_missing_entry(self):
        write_tree(self.root, {
            "charmi.toml": '[package]\nmain = "app.cli"\n',
            "src/app/cli.charmi": "package app\npub fn main() i32 { 4 }\n",
            "src/main.charmi": "pub fn main() i32 { true }\n",
        })
        proc = charmi(["run"], self.root)
        self.assertEqual(proc.returncode, 4, proc.stderr)
        write_tree(self.root, {"charmi.toml": '[package]\nmain = "nope"\n'})
        proc = charmi(["check", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("charmi.toml:2:1: error[N0201]: cannot find the entry module `nope` of `charmi.toml`: "
                      "`src/nope.charmi` does not exist\n", proc.stderr)

    @gap("compiler/src/driver/build/TODO.md", "package entry: `main` override, missing entry, `-I`")
    def test_missing_entry_messages(self):
        # Review of: the message says which files do not exist, it
        # is located in charmi.toml even when `main` is defaulted, and the
        # help repeats no setting the user already made.
        write_tree(self.root, {"charmi.toml": '[package]\nname = "x"\n', "src/other.charmi": ""})
        proc = charmi(["check", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr, "charmi.toml:1:1: error[N0201]: cannot find the entry module `main` of "
                                      "`charmi.toml`: `src/main.charmi` does not exist\n")
        proc = charmi(["check"], self.root)
        self.assertIn("help: create `src/main.charmi`, or name another entry module with `main = \"app.cli\"`",
                      proc.stderr)
        write_tree(self.root, {"charmi.toml": '[package]\nmain = "app"\n[source]\nroots = ["src", "gen"]\n',
                               "src/app/cli.charmi": ""})
        proc = charmi(["check"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[N0201]: cannot find the entry module `app` of `charmi.toml`: neither "
                      "`src/app.charmi` nor `gen/app.charmi` exists (`src/app` is a directory: a package, not a "
                      "module)\n --> charmi.toml:2:1\n", proc.stderr)
        self.assertIn("help: create `src/app.charmi`, or set `main` to the module path of an existing module",
                      proc.stderr)

    @gap("compiler/src/driver/build/TODO.md", "package entry: `main` override, missing entry, `-I`")
    def test_without_file_outside_a_package(self):
        proc = charmi(["check"], self.root)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("needs a FILE, or must run inside a package", proc.stderr)

    @gap("compiler/src/driver/build/TODO.md", "package entry: `main` override, missing entry, `-I`")
    def test_top_level_main_key_gets_a_hint(self):
        write_tree(self.root, {"charmi.toml": 'main = "app"\n', "src/main.charmi": "pub fn main() i32 { 0 }\n"})
        proc = charmi(["check", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("charmi.toml:1:1: note: `main` in", proc.stderr)
        self.assertIn("`[package]` table", proc.stderr)

    def test_invalid_manifest_stops(self):
        write_tree(self.root, {"charmi.toml": "[package\n", "src/main.charmi": "pub fn main() i32 { 0 }\n"})
        proc = charmi(["check", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("charmi.toml:1:1: error[K0001]", proc.stderr)
        proc = charmi(["check", "src/main.charmi", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[K0001]", proc.stderr)

    @gap("compiler/src/driver/build/TODO.md", "package entry: `main` override, missing entry, `-I`")
    def test_file_inside_a_package_uses_its_roots(self):
        write_tree(self.root, {
            "charmi.toml": '[source]\nroots = ["lib"]\n',
            "lib/app/cmd.charmi": "import util.text\npub fn main() i32 { text.n() }\n",
            "lib/util/text.charmi": "pub fn n() i32 { 5 }\n",
        })
        proc = charmi(["run", os.path.join("lib", "app", "cmd.charmi")], self.root)
        self.assertEqual(proc.returncode, 5, proc.stderr)

    @gap("compiler/src/cli/TODO.md", "`-I DIR`: extra source roots")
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
        proc = charmi(["run", "-I", "inc", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 123, proc.stderr)
        warnings = sorted(line for line in proc.stderr.split("\n") if "warning[N0205]" in line)
        self.assertEqual(len(warnings), 2, proc.stderr)
        self.assertIn("module `a` in `inc/a.charmi` is shadowed by `src/a.charmi`", warnings[0])
        self.assertIn("module `b` in `inc/b.charmi` is shadowed by `vendor/b.charmi`", warnings[1])


class ReviewRegressionTests(PackageTestCase):
    """Review findings, mostly through the command line."""


    @gap("compiler/src/driver/build/TODO.md", "package entry: `main` override, missing entry, `-I`")
    def test_entry_file_in_a_later_root_is_shadowed_for_imports(self):
        # FILE is `vendor/util/a.charmi`, but `src` comes first on the search
        # path: `import util.a` names `src/util/a.charmi` (the first root
        # wins), and N0205 says the entry is compiled, not that it is not.
        write_tree(self.root, {
            "charmi.toml": '[source]\npath = ["vendor"]\n[lints]\nunformatted = "allow"\n',
            "src/util/a.charmi": "package util\npub fn who() i32 { 1 }\n",
            "vendor/util/a.charmi": "package util\nimport util.b\nimport util.a as again\n"
                                    "pub fn who() i32 { 2 }\n"
                                    "pub fn main() i32 { b.who_a() *% 10 +% again.who() *% 100 +% who() }\n",
            "vendor/util/b.charmi": "package util\nimport util.a\npub fn who_a() i32 { a.who() }\n",
        })
        proc = charmi(["run", "--error-format=short", os.path.join("vendor", "util", "a.charmi")], self.root)
        self.assertEqual(proc.returncode, 112, proc.stderr)
        self.assertEqual(proc.stderr, "vendor/util/a.charmi:3:1: warning[N0205]: module `util.a` in the entry file "
                                      "`vendor/util/a.charmi` is shadowed by `src/util/a.charmi`\n")
        proc = charmi(["run", os.path.join("vendor", "util", "a.charmi")], self.root)
        self.assertIn("the entry module `vendor/util/a.charmi` is compiled but cannot be imported by its path",
                      proc.stderr)
        self.assertNotIn("is not compiled", proc.stderr)

    @gap("compiler/src/driver/build/TODO.md", "package entry: `main` override, missing entry, `-I`")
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
        proc = charmi(["run", os.path.join("src", "net", "my-test.charmi")], self.root)
        self.assertEqual((proc.returncode, proc.stderr), (6, ""))
        proc = charmi(["check", "--error-format=short", os.path.join("src", "net", "odd-wrong.charmi")], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stderr, "src/net/odd-wrong.charmi:1:1: error[N0202]: `package other` does not match "
                                      "the directory of `src/net/odd-wrong.charmi`: it is in package `net`\n")


    @gap("compiler/src/driver/build/TODO.md", "package entry: `main` override, missing entry, `-I`")
    def test_package_name_must_be_a_file_name(self):
        # `[package] name` is the default executable: `..`, `.`, a
        # path or a name the linker would read as an option is K0001 at the
        # key; an output path that is a directory is a clean F0201, and an
        # explicit `-o -x` is a file, not a linker option.
        write_tree(self.root, {"src/main.charmi": "pub fn main() i32 { 0 }\n"})
        for name in ["..", ".", "-lm", "a/b", ""]:
            write_tree(self.root, {"charmi.toml": f'[package]\nname = "{name}"\n'})
            proc = charmi(["build", "--error-format=short"], self.root)
            self.assertEqual(proc.returncode, 1, name)
            self.assertEqual(proc.stderr, "charmi.toml:2:1: error[K0001]: `package.name` in `charmi.toml` must be "
                                          f"usable as the executable's file name, found `{name}`\n")
        # the executable goes to target/dev/<name>: a directory there is F0201
        write_tree(self.root, {"charmi.toml": '[package]\nname = "out"\n'})
        os.makedirs(os.path.join(self.root, "target", "dev", "out"))
        proc = charmi(["build", "--error-format=short"], self.root)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[F0201]: cannot write the executable `", proc.stderr)
        self.assertIn("out`: it is a directory", proc.stderr)
        self.assertNotIn("linking failed", proc.stderr)
        proc = charmi(["build", "-o", "-x"], self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "-x")))

    @gap("compiler/src/cli/TODO.md", "`-I DIR`: extra source roots")
    def test_search_roots_must_exist(self):
        # `-I=vendor` is no silent root named `=vendor`.
        write_tree(self.root, {"src/main.charmi": "pub fn main() i32 { 0 }\n", "charmi.toml": "",
                               "vendor/v.charmi": ""})
        for argv, msg in [(["check", "-I=vendor"], "`-I` / `--path` directory `=vendor` does not exist (write "
                                                    "`-I vendor`, `-Ivendor` or `--path=vendor`)"),
                          (["check", "--path", "nope"], "`-I` / `--path` directory `nope` does not exist"),
                          (["check", "--stdlib", "nope"], "`--stdlib` directory `nope` does not exist")]:
            proc = charmi(argv, self.root)
            self.assertEqual(proc.returncode, 2, argv)
            self.assertTrue(proc.stderr.startswith("error: " + msg + "\n"), proc.stderr)
        proc = charmi(["check", "-Ivendor", "--path=vendor"], self.root)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))


if __name__ == "__main__":
    unittest.main()

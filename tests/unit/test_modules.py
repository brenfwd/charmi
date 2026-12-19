"""Unit tests for: multiple files, ``import``, ``pub`` visibility and
L0103 across modules (spec 7.3).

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


class ModuleTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self) -> None:
        self.tmp.cleanup()


# ---------------------------------------------------------------------------
# Source roots, the search path and charmi.toml


# ---------------------------------------------------------------------------
# The module graph


# ---------------------------------------------------------------------------
# Qualified access and visibility


# ---------------------------------------------------------------------------
# Linear types across modules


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
    // Any fn of the defining module may take these apart.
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


# -------------------------------------------------------------------------
#  fixes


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


# ---------------------------------------------------------------------------
# Command line (--stdlib) and the driver


class CliTests(ModuleTestCase):

    @gap("compiler/src/driver/build/TODO.md", "the start-up package sees `std.target`; `--stdlib` module names")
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
        self.assertIn(os.path.join(self.root, "app", "util.charmi") + ":2:16: error[T0001]", proc.stderr)
        # A `--stdlib` that is not a directory is a usage error.
        argv[argv.index("--stdlib") + 1] = os.path.join(self.root, "nowhere")
        proc = subprocess.run(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("error: `--stdlib` directory `" + os.path.join(self.root, "nowhere") + "` does not exist",
                      proc.stderr)

    def test_check_import_of_a_directory(self):
        # The corpus cannot hold a directory named `*.charmi` (the LSP corpus
        # tests open every `*.charmi` path), so the N0201 case is here.
        write_tree(self.root, {
            "main.charmi": "// a module path that is a directory\nimport isdir\npub fn main() i32 { 0 }\n",
            "isdir.charmi/keep.txt": "",
        })
        entry = os.path.join(self.root, "main.charmi")
        argv = [*compiler.command(), "check", entry, "--error-format=short"]
        proc = subprocess.run(argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        lines = [line for line in proc.stderr.split("\n") if "error[" in line]
        self.assertEqual(lines, [f"{entry}:2:1: error[N0201]: cannot find module `isdir`: "
                                 f"`{os.path.join(self.root, 'isdir.charmi')}` is not a regular file"])


if __name__ == "__main__":
    unittest.main()

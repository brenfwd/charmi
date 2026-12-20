"""Unit tests for: ``@embed_file`` (spec 6.1, 7.6;
).

Every program is written to a fresh temporary directory, so the file
system cases (symbolic links, a FIFO, an unreadable file, a file over the
size limit) and the large files of the performance tests are generated
here and never committed.
"""

from __future__ import annotations

import os
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

from tests.unit.gaps import gap
from tests import compiler


def cpu_time() -> float:
    """CPU seconds of this process and its finished children (a linker):
    timing assertions measure it, not wall-clock time, so a loaded host or
    tests running in parallel shards do not fail them."""
    t = os.times()
    return t.user + t.system + t.children_user + t.children_system

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


STD_DIR = os.path.join(ROOT, "std") + os.sep


def without_std(text):
    """A depfile's text (str or bytes) without the lines of the standard library's modules: every program loads
    std.meta (derived `deinit`s) and its imports, listed by absolute path before the package's own files."""
    if isinstance(text, bytes):
        prefix = b" " + os.fsencode(STD_DIR)
        return b"".join(line for line in text.splitlines(keepends=True) if not line.startswith(prefix))
    return "".join(line for line in text.splitlines(keepends=True) if not line.startswith(" " + STD_DIR))


def cli_env() -> dict:
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = ROOT if old == "" else ROOT + os.pathsep + old
    return env


class EmbedCase(unittest.TestCase):
    """A temporary directory ``self.dir``; ``write`` puts files in it,
    ``check`` / ``build`` compile one of them in-process."""

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="charmi-embed-"))

    def tearDown(self) -> None:
        for base, dirs, files in os.walk(self.dir):
            for name in dirs + files:
                p = os.path.join(base, name)
                if not os.path.islink(p):
                    try:
                        os.chmod(p, 0o700)
                    except OSError:
                        pass
        shutil.rmtree(self.dir, ignore_errors=True)

    def path(self, rel: str) -> str:
        return os.path.join(self.dir, rel)

    def write(self, rel: str, data: object) -> str:
        p = self.path(rel)
        d = os.path.dirname(p)
        os.makedirs(d, exist_ok=True)
        if isinstance(data, bytes):
            with open(p, "wb") as f:
                f.write(data)
        else:
            assert isinstance(data, str)
            with open(p, "w", encoding="utf-8") as f:
                f.write(textwrap.dedent(data))
        return p


# ---------------------------------------------------------------------------
# Path rules (embed.py on its own)


# ---------------------------------------------------------------------------
# The file system


class FileSystemTests(EmbedCase):


    def symlinked_modules(self) -> None:
        self.write("charmi.toml", "[package]\nname = \"p\"\n")
        self.write("src/a/x.txt", "WRONG-A")
        self.write("src/b/x.txt", "RIGHT")
        self.write("src/b/m.charmi", "pub const X = @embed_file(\"x.txt\")\n")
        os.symlink("../b/m.charmi", self.path("src/a/m.charmi"))
        self.write("src/c/y.txt", "decoy")
        self.write("src/d/n.charmi", "pub const Y = @embed_file(\"y.txt\")\n")
        os.symlink("../d/n.charmi", self.path("src/c/n.charmi"))
        self.write("src/main.charmi", """\
            import a.m
            pub fn main() i32 { m.X.len.truncate(i32) }
            """)
        self.write("src/missing.charmi", """\
            import c.n
            pub fn main() i32 { n.Y.len.truncate(i32) }
            """)


    @gap("compiler/src/cli/TODO.md", "`--emit-deps`: depfiles")
    def test_symlinked_module_relative_printing(self):
        # The same, built from the package directory with relative paths:
        # the depfile lists src/b/x.txt, the file read.
        self.symlinked_modules()
        proc = subprocess.run([*compiler.command(), "check", "--emit-deps=deps.d", "src/main.charmi"],
                              cwd=self.dir, env=cli_env(), capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.path("deps.d")) as f:
            self.assertEqual(without_std(f.read()), "src/main.charmi: \\\n charmi.toml \\\n src/a/m.charmi \\\n src/b/x.txt \\\n"
                                       " src/main.charmi\n")
        proc = subprocess.run([*compiler.command(), "check", "--error-format=short", "src/missing.charmi"],
                              cwd=self.dir, env=cli_env(), capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("src/c/n.charmi:1:27: error[C0201]: cannot embed `src/d/y.txt`: no such file", proc.stderr)


# ---------------------------------------------------------------------------
# The package boundary


class PackageBoundaryTests(EmbedCase):
    """``@embed_file`` is confined to the package directory (the one holding
    ``charmi.toml``) for the modules of the package; a module of a root
    outside it, of the ``std`` root, or of no package keeps its own root."""

    def package(self, toml: str = "[package]\nname = \"p\"\n") -> None:
        self.write("pkg/charmi.toml", toml)
        self.write("pkg/data/table.txt", "abc")


# ---------------------------------------------------------------------------
# --emit-deps


class DepfileTests(EmbedCase):
    def package(self) -> None:
        self.write("charmi.toml", "[package]\nname = \"app\"\n")
        self.write("std/util.charmi", "pub fn one() i32 { 1 }\n")
        self.write("src/data/my table $1.txt", "x,y\n")
        self.write("src/lib/m.charmi", """\
            package lib
            pub const T = @embed_file("../data/my table $1.txt")
            """)
        self.write("src/main.charmi", """\
            import lib.m
            import std.util
            pub fn main() i32 { (m.T.len.truncate(i32)) +% util.one() }
            """)

    def run_cli(self, args: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(compiler.command() + args, cwd=self.dir, env=cli_env(),
                              capture_output=True, text=True, timeout=300)

    @gap("compiler/src/cli/TODO.md", "`--emit-deps`: depfiles")
    def test_build_writes_the_depfile(self):
        self.package()
        os.makedirs(self.path("out"))
        proc = self.run_cli(["build", "--stdlib", "std", "-o", "out/my app", "--emit-deps", "app.d"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.path("app.d")) as f:
            text = f.read()
        self.assertEqual(text, "out/my\\ app: \\\n charmi.toml \\\n src/data/my\\ table\\ $$1.txt \\\n"
                               " src/lib/m.charmi \\\n src/main.charmi \\\n std/util.charmi\n")
        self.assertEqual(sorted(os.listdir(self.dir)),
                         ["app.d", "charmi.toml", "out", "src", "std"])  # no temporary file left

    @gap("compiler/src/cli/TODO.md", "`--emit-deps`: depfiles")
    def test_files_beside_src_are_listed_once(self):
        # `data/table.txt` beside `src/` and
        # `charmi.toml` embedded as data are build inputs, the manifest once.
        self.write("charmi.toml", "[package]\nname = \"app\"\n")
        self.write("data/table.txt", "a,b\n")
        self.write("src/main.charmi", """\
            const T = @embed_file("../data/table.txt")
            const M = @embed_file("../charmi.toml")
            pub fn main() i32 { (T.len +% M.len).truncate(i32) }
            """)
        proc = self.run_cli(["check", "--emit-deps=app.d", "src/main.charmi"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.path("app.d")) as f:
            text = without_std(f.read())
        self.assertTrue(text.startswith("src/main.charmi: \\\n charmi.toml \\\n data/table.txt \\\n"), text)
        self.assertEqual(text.count("charmi.toml"), 1)

    @gap("compiler/src/cli/TODO.md", "`--emit-deps`: depfiles")
    def test_check_target_is_the_entry_file(self):
        self.package()
        proc = self.run_cli(["check", "--stdlib=std", "--emit-deps=deps/check.d", "src/main.charmi"])
        self.assertNotEqual(proc.returncode, 0)  # deps/ does not exist: F0201
        self.assertIn("F0201", proc.stderr)
        os.makedirs(self.path("deps"))
        proc = self.run_cli(["check", "--stdlib=std", "--emit-deps=deps/check.d", "src/main.charmi"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.path("deps/check.d")) as f:
            self.assertTrue(f.read().startswith("src/main.charmi: \\\n charmi.toml \\\n"))

    @gap("compiler/src/sema/TODO.md", "`@embed_file` options and diagnostics")
    def test_nothing_written_on_failure(self):
        self.package()
        self.write("app.d", "old\n")
        self.write("src/main.charmi", """\
            import lib.m
            pub fn main() i32 { @embed_file("data/missing.txt").len.truncate(i32) }
            """)
        proc = self.run_cli(["build", "--stdlib", "std", "--emit-deps", "app.d"])
        self.assertEqual(proc.returncode, 1)
        with open(self.path("app.d")) as f:
            self.assertEqual(f.read(), "old\n")
        proc = self.run_cli(["check", "--stdlib", "std", "--emit-deps", "new.d"])
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(os.path.exists(self.path("new.d")))


    @gap("compiler/src/cli/TODO.md", "`--emit-deps`: depfiles")
    @unittest.skipIf(sys.platform == "darwin", "APFS refuses file names that are not UTF-8")
    def test_non_utf8_path(self):
        # Review 4d #2: a path that is not UTF-8 is written as its
        # bytes; no internal error, no temporary file left.
        d = os.path.join(os.fsencode(self.dir), b"bad\xffdir")
        os.makedirs(d)
        with open(os.path.join(d, b"abc.txt"), "wb") as f:
            f.write(b"abc")
        with open(os.path.join(d, b"m.charmi"), "wb") as f:
            f.write(b'const D = @embed_file("abc.txt")\npub fn main() i32 { D.len.truncate(i32) }\n')
        os.makedirs(self.path("deps"))
        proc = subprocess.run([*compiler.command(), "check", "--emit-deps=deps/m.d",
                               os.fsdecode(b"bad\xffdir/m.charmi")], cwd=self.dir, env=cli_env(),
                              capture_output=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.path("deps/m.d"), "rb") as f:
            self.assertEqual(without_std(f.read()), b"bad\xffdir/m.charmi: \\\n bad\xffdir/abc.txt \\\n bad\xffdir/m.charmi\n")
        self.assertEqual(os.listdir(self.path("deps")), ["m.d"])

    @gap("compiler/src/cli/TODO.md", "`--emit-deps`: depfiles")
    def test_tab_colon_and_newline_paths(self):
        # Review 4d #12: a tab and a colon are escaped; a newline has
        # no Make spelling, so the depfile is refused (F0201), never wrong.
        self.write("a:b.txt", "1")
        self.write("tab\tx.txt", "22")
        self.write("main.charmi", """\
            const A = @embed_file("a:b.txt")
            const B = @embed_file("tab\\tx.txt")
            pub fn main() i32 { (A.len + B.len).truncate(i32) }
            """)
        proc = self.run_cli(["check", "--emit-deps=m.d", "main.charmi"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.path("m.d")) as f:
            self.assertEqual(without_std(f.read()), "main.charmi: \\\n a\\:b.txt \\\n main.charmi \\\n tab\\\tx.txt\n")
        self.write("new\nline.txt", "3")
        self.write("nl.charmi", """\
            const C = @embed_file("new\\nline.txt")
            pub fn main() i32 { C.len.truncate(i32) }
            """)
        proc = self.run_cli(["check", "--emit-deps=nl.d", "nl.charmi"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[F0201]: cannot write the dependency file `nl.d`: the path `new\\nline.txt` contains a "
                      "newline, which a Make rule cannot express", proc.stderr)
        self.assertFalse(os.path.exists(self.path("nl.d")))
        self.assertNotIn(".nl.d.tmp", " ".join(os.listdir(self.dir)))

    @gap("compiler/src/cli/TODO.md", "`--emit-deps`: depfiles")
    def test_usage_errors(self):
        self.package()
        for args in (["run", "--emit-deps", "a.d"], ["build", "a.charmi", "b.charmi", "--emit-deps=a.d"],
                     ["check", "--emit-deps="], ["build", "--emit-deps"]):
            proc = self.run_cli(args)
            self.assertEqual(proc.returncode, 2, args)
            self.assertIn("--emit-deps", proc.stderr)


# ---------------------------------------------------------------------------
# Messages (review 4d)


class MissingHintTests(EmbedCase):
    """`@embed_file(.., missing = "...")`: the help a missing file's C0201 shows (an input staged by a tool)."""

    def check(self, src: str) -> subprocess.CompletedProcess:
        self.write("main.charmi", src)
        return subprocess.run([*compiler.command(), "check", "main.charmi"], cwd=self.dir, env=cli_env(),
                              capture_output=True, text=True, timeout=300)

    def test_missing_file_shows_the_hint(self):
        proc = self.check("""\
            const BLOB: []u8 = @embed_file("staged/data.bin", missing = "run tools/regen-data.sh 26.3")
            pub fn main() i32 { BLOB.len.truncate(i32) }
            """)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("error[C0201]: cannot embed `staged/data.bin`: no such file", proc.stderr)
        self.assertIn("= help: run tools/regen-data.sh 26.3", proc.stderr)

    def test_present_file_ignores_the_hint(self):
        self.write("staged/data.bin", b"jar")
        proc = self.check("""\
            const BLOB: []u8 = @embed_file("staged/data.bin", missing = "run tools/stage.sh")
            pub fn main() i32 { BLOB.len.truncate(i32) }
            """)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    @gap("compiler/src/sema/TODO.md", "`@embed_file` options and diagnostics")
    def test_unknown_option_is_t0101(self):
        proc = self.check("""\
            const BLOB: []u8 = @embed_file("x.bin", max = 3)
            pub fn main() i32 { BLOB.len.truncate(i32) }
            """)
        self.assertIn("error[T0101]: `@embed_file` has no such option", proc.stderr)
        self.assertIn("missing = ", proc.stderr)


class SizeTests(EmbedCase):
    """No size cap: a file over the former 16 MiB limit embeds, at comptime and in the binary (ct-jar)."""

    def test_seventeen_megabytes_embed_and_run(self):
        self.write("charmi.toml", "[package]\nname = \"p\"\n")
        with open(self.write("src/big.bin", b""), "r+b") as f:
            f.truncate(17_000_000)
            f.seek(16_999_999)
            f.write(b"\x07")
        self.write("src/main.charmi", """\
            extern "c" {
                fn printf(fmt: *u8, ...) i32
            }
            const BIG: []u8 = @embed_file("big.bin")
            const N: usize = comptime { BIG.len }
            pub fn main() i32 {
                unsafe { printf("%zu %u\\n".ptr, N, BIG[BIG.len - 1] as u32) }
                0
            }
            """)
        b = subprocess.run([*compiler.command(), "build", "-o", "app", "src/main.charmi"], cwd=self.dir,
                           env=cli_env(), capture_output=True, text=True, timeout=600)
        self.assertEqual(b.returncode, 0, b.stderr)
        r = subprocess.run([self.path("app")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout, "17000000 7\n")


# ---------------------------------------------------------------------------
# Determinism and performance


class OutputTests(EmbedCase):
    PROGRAM = """\
        extern "c" {
            fn printf(fmt: *u8, ...) i32
        }
        const DATA = @embed_file("data/blob.bin")
        pub fn main() i32 {
            unsafe { printf("%zu %u\\n".ptr, DATA.len, DATA[DATA.len - 1] as u32) }
            0
        }
        """

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_identical_output_from_two_directories(self):
        for d in ("one/pkg", "two/deeper/pkg"):
            self.write(d + "/charmi.toml", "[package]\nname = \"pkg\"\n")
            self.write(d + "/src/main.charmi", self.PROGRAM)
            self.write(d + "/src/data/blob.bin", bytes(range(256)) * 4)
        a = subprocess.run([*compiler.command(), "build", "--emit-llvm=out.ll", "-o", "app"],
                           cwd=self.path("one/pkg"), env=cli_env(), capture_output=True, text=True, timeout=300)
        self.assertEqual(a.returncode, 0, a.stderr)
        # The other copy is built from elsewhere, through an absolute path.
        b = subprocess.run([*compiler.command(), "build", self.path("two/deeper/pkg/src/main.charmi"),
                            "--emit-llvm=" + self.path("two.ll"), "-o", self.path("two.app")],
                           cwd=self.dir, env=cli_env(), capture_output=True, text=True, timeout=300)
        self.assertEqual(b.returncode, 0, b.stderr)
        with open(self.path("one/pkg/out.ll"), "rb") as f:
            one = f.read()
        with open(self.path("two.ll"), "rb") as f:
            two = f.read()
        self.assertEqual(one, two)
        self.assertNotIn(self.dir.encode(), one)


    SCAN = """\
        fn newlines(data: []u8) usize {
            var n: usize = 0
            for b in data {
                if b == b'\\n' { n = n +% 1 }
            }
            n
        }
        """


if __name__ == "__main__":
    unittest.main()

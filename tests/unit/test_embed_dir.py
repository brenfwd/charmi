"""Unit tests for: ``@embed_dir`` (spec 6.1).

Every tree is written to a fresh temporary directory, so the file system cases
(symbolic links in and out of the package, a loop, the size limit through
sparse files) and the large trees of the performance test are generated here
and never committed.  The corpus (tests/run/embed_dir.charmi, tests/reject/)
covers the value and the messages.
"""

from __future__ import annotations

import os
import subprocess
import time
import unittest

from tests.unit.gaps import gap
from tests import compiler
from tests.unit.test_embed import EmbedCase, ROOT, cli_env, cpu_time

STDLIB = ["--stdlib", os.path.join(ROOT, "std")]


class EmbedDirCase(EmbedCase):
    def check(self, source: str, *args: str, sub: str = "") -> subprocess.CompletedProcess:
        self.write(os.path.join(sub, "charmi.toml"), "[package]\nname = \"p\"\n")
        self.write(os.path.join(sub, "src/main.charmi"), source)
        return subprocess.run([*compiler.command(), "check", *STDLIB, *args], cwd=self.path(sub), env=cli_env(),
                              capture_output=True, text=True, timeout=600)

    def build_run(self, source: str) -> subprocess.CompletedProcess:
        self.write("charmi.toml", "[package]\nname = \"p\"\n")
        self.write("src/main.charmi", source)
        b = subprocess.run([*compiler.command(), "build", *STDLIB, "-o", "app"], cwd=self.dir, env=cli_env(),
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(b.returncode, 0, b.stderr)
        return subprocess.run([self.path("app")], cwd=self.dir, capture_output=True, text=True, timeout=60)


COUNT = """\
    extern "c" {
        fn printf(fmt: *u8, ...) i32
    }
    const T = @embed_dir("t"%s)
    pub fn main() i32 {
        for e in T.entries() {
            unsafe { printf("%%.*s %%zu\\n".ptr, e.path.len.truncate(i32), e.path.ptr, e.size) }
        }
        0
    }
    """


class SymlinkTests(EmbedDirCase):
    def test_a_link_inside_the_package_is_followed(self):
        self.write("src/t/a.txt", "A")
        self.write("src/shared/b.txt", "BB")
        os.symlink("../shared", self.path("src/t/linked"))
        os.symlink("a.txt", self.path("src/t/alias.txt"))
        proc = self.build_run(COUNT % "")
        self.assertEqual(proc.stdout, "a.txt 1\nalias.txt 1\nlinked/b.txt 2\n")

    @gap("compiler/src/sema/TODO.md", "`@embed_dir` options, links and depfiles")
    def test_a_link_out_of_the_package_is_c0201(self):
        self.write("outside/x.txt", "X")
        self.write("pkg/src/t/a.txt", "A")
        os.symlink("../../../outside", self.path("pkg/src/t/out"))
        proc = self.check(COUNT % "", sub="pkg")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("error[C0201]", proc.stderr)
        self.assertIn("leads outside the package", proc.stderr)
        self.assertIn("through a symbolic link", proc.stderr)

    @gap("compiler/src/sema/TODO.md", "`@embed_dir` options, links and depfiles")
    def test_a_dangling_link_is_c0201(self):
        self.write("src/t/a.txt", "A")
        os.symlink("nowhere", self.path("src/t/dangling"))
        proc = self.check(COUNT % "")
        self.assertIn("error[C0201]", proc.stderr)
        self.assertIn("cannot embed `src/t/dangling`: no such file", proc.stderr)

    @gap("compiler/src/sema/TODO.md", "`@embed_dir` options, links and depfiles")
    def test_a_loop_is_c0201(self):
        self.write("src/t/a.txt", "A")
        self.write("src/t/sub/b.txt", "B")
        os.symlink("..", self.path("src/t/sub/up"))
        proc = self.check(COUNT % "")
        self.assertIn("error[C0201]", proc.stderr)
        self.assertIn("a symbolic link to a directory above it (a loop)", proc.stderr)

    def test_hidden_links_are_not_followed(self):
        self.write("src/t/a.txt", "A")
        os.symlink("nowhere", self.path("src/t/.dangling"))
        proc = self.build_run(COUNT % "")
        self.assertEqual(proc.stdout, "a.txt 1\n")


class OptionTests(EmbedDirCase):
    def tree(self) -> None:
        self.write("src/t/index.html", "<p>")
        self.write("src/t/css/a.css", "a")
        self.write("src/t/css/b.css.map", "m")
        self.write("src/t/.hidden", "h")
        self.write("src/t/notes~", "n")
        self.write("src/t/.git/config", "c")

    def test_defaults(self):
        self.tree()
        self.assertEqual(self.build_run(COUNT % "").stdout, "css/a.css 1\ncss/b.css.map 1\nindex.html 3\n")

    def test_hidden(self):
        self.tree()
        proc = self.build_run(COUNT % ", hidden = true")
        self.assertEqual(proc.stdout.split("\n")[:3], [".git/config 1", ".hidden 1", "css/a.css 1"])
        self.assertEqual(len(proc.stdout.strip().split("\n")), 6)

    def test_include_and_exclude(self):
        self.tree()
        proc = self.build_run(COUNT % ', include = ["**/*.{html,css}"], exclude = ["css/b*"]')
        self.assertEqual(proc.stdout, "css/a.css 1\nindex.html 3\n")

    def test_an_include_matching_nothing_is_c0201(self):
        self.tree()
        proc = self.check(COUNT % ', include = ["*.htm"]')
        self.assertIn("error[C0201]", proc.stderr)
        self.assertIn("the `include` pattern `*.htm` matches no file in", proc.stderr)
        self.assertIn("`**/*.html` files at any depth", proc.stderr)

    @gap("compiler/src/sema/TODO.md", "`@embed_dir` options, links and depfiles")
    def test_bad_options(self):
        self.tree()
        for opt, msg in ((', include = "x{"', "has a `{` with no `}`"),
                         (', include = [1]', "must be a list of string literals, found an expression"),
                         (', hidden = 1', "the `hidden` option of `@embed_dir` must be `true` or `false`"),
                         (', bogus = true', "`@embed_dir` has no option `bogus`"),
                         (', hidden = true, hidden = false', "the option `hidden` is given twice"),
                         (', exclude = ["a{b{c}}"]', "alternatives cannot be nested"),
                         (', include = ["["]', "there are no character classes")):
            with self.subTest(opt=opt):
                proc = self.check(COUNT % opt)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(msg, proc.stderr)


class LimitTests(EmbedDirCase):
    @gap("compiler/src/driver/build/TODO.md", "ICE: a file outside every source root, or an unreadable one")
    def test_the_total_limit_names_the_largest_files(self):
        # Sparse files past the text pool's 4 GiB: no policy cap, only that real limit (nothing is read before it).
        for i, n in enumerate((2000, 3000, 1000, 1600)):
            p = self.write(f"src/t/f{i}.bin", b"")
            with open(p, "r+b") as f:
                f.truncate(n * 1024 * 1024)
        proc = self.check(COUNT % "")
        self.assertIn("error[I0102]", proc.stderr)
        self.assertIn("together, more than one compilation holds", proc.stderr)
        self.assertIn("`f1.bin` (3000 MiB)", proc.stderr)

    @gap("compiler/src/driver/build/TODO.md", "ICE: a file outside every source root, or an unreadable one")
    def test_one_file_past_the_text_pool_is_i0102(self):
        self.write("src/t/big.bin", b"")
        with open(self.path("src/t/big.bin"), "r+b") as f:
            f.truncate(5 * 1024 * 1024 * 1024)  # sparse
        proc = self.check(COUNT % "")
        self.assertIn("error[I0102]", proc.stderr)
        self.assertIn("big.bin", proc.stderr)


class BuildInputTests(EmbedDirCase):
    @gap("compiler/src/sema/TODO.md", "`@embed_dir` options, links and depfiles")
    def test_depfile_lists_files_and_directories(self):
        self.write("src/t/a.txt", "A")
        self.write("src/t/sub/b.txt", "B")
        self.write("src/t/.skipped", "S")
        self.check(COUNT % "", "--emit-deps", "p.d")
        with open(self.path("p.d")) as f:
            text = f.read()
        for want in ("src/t/a.txt", "src/t/sub/b.txt", "src/t/sub", "src/main.charmi"):
            self.assertIn(want, text)
        self.assertNotIn(".skipped", text)


class DeterminismTests(EmbedDirCase):
    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_identical_output_from_two_directories(self):
        outs = []
        for d in ("one", "two/deeper"):
            self.write(d + "/charmi.toml", "[package]\nname = \"p\"\n")
            self.write(d + "/src/main.charmi", COUNT % "")
            for name in ("z.txt", "a/b.txt", "m.bin"):
                self.write(d + "/src/t/" + name, name * 7)
            ir = self.path(d.replace("/", "_") + ".ll")
            p = subprocess.run([*compiler.command(), "build", *STDLIB, "--emit-llvm=" + ir, "-o", self.path("app")],
                               cwd=self.path(d), env=cli_env(), capture_output=True, text=True, timeout=600)
            self.assertEqual(p.returncode, 0, p.stderr)
            with open(ir, "rb") as f:
                outs.append(f.read())
        self.assertEqual(outs[0], outs[1])
        self.assertNotIn(self.dir.encode(), outs[0])


class ScaleTests(EmbedDirCase):
    def test_a_thousand_files_of_ten_megabytes(self):
        data = bytes(range(256)) * 40  # 10,240 bytes
        for i in range(1000):
            self.write(f"src/t/d{i % 10}/f{i}.bin", data)
        t0 = cpu_time()
        proc = self.check(COUNT % "")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(cpu_time() - t0, 120)


if __name__ == "__main__":
    unittest.main()

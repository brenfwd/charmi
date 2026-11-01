"""Unit tests for phase 4d: ``@embed_file`` (spec 6.1, 7.6; decisions
D-162..D-166; docs/checklists/phase4d-embed-file.md).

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

from charmi0 import driver, embed, hir, lower, parser, resolve, sema
from charmi0.diagnostics import Diagnostics, SourceFile


def cpu_time() -> float:
    """CPU seconds of this process and its finished children (a linker):
    timing assertions measure it, not wall-clock time, so a loaded host or
    tests running in parallel shards do not fail them."""
    t = os.times()
    return t.user + t.system + t.children_user + t.children_system

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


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

    def check(self, rel: str = "main.charmi", opts: driver.Options | None = None):
        if opts is None:
            opts = driver.Options(check_only=True)
        diags = Diagnostics()
        res = driver.compile_file(self.path(rel), opts, diags)
        return res, diags

    def errors(self, diags: Diagnostics) -> list[tuple[str, int, str]]:
        """(code, line, message) of every error, in order."""
        out = []
        for d in diags.items:
            if d.severity != "error":
                continue
            line = d.span.line if d.span is not None else 0
            out.append((d.code, line, d.message))
        return out

    def one_error(self, diags: Diagnostics, code: str, line: int) -> object:
        errs = [d for d in diags.items if d.severity == "error"]
        self.assertEqual([(d.code, d.span.line if d.span else 0) for d in errs], [(code, line)],
                         diags.render("short"))
        return errs[0]


# ---------------------------------------------------------------------------
# Path rules (embed.py on its own)


class PathRuleTests(unittest.TestCase):
    def test_refused_before_the_file_system(self):
        self.assertIn("empty", embed.path_problem(b""))
        self.assertIn("NUL", embed.path_problem(b"a\x00b"))
        self.assertIn("UTF-8", embed.path_problem(b"\xff.txt"))
        self.assertIn("`\\`", embed.path_problem(b"data\\x.txt"))
        self.assertIn("absolute", embed.path_problem(b"/etc/hostname"))
        self.assertIn("ends in `/`", embed.path_problem(b"data/"))
        self.assertEqual(embed.path_problem(b"data/x.txt"), "")
        self.assertEqual(embed.path_problem(b"../src/x.txt"), "")

    def test_dot_dot_is_lexical_and_confined(self):
        # A module of the package `/p` (printed `.`) whose root is src/
        # (phase 4i, decisions D-206): `..` may climb to the package
        # directory, not beyond it.
        pkg = embed.package_boundary(".", "/p", "src", "/p/src")
        res = embed.resolve_path(b"../data/./x.txt", "src/util/m.charmi", "/p/src/util/m.charmi", pkg)
        self.assertEqual(res.problem, "")
        self.assertEqual(res.printed, "src/data/x.txt")
        self.assertEqual(res.lexical, "/p/src/data/x.txt")
        # `charmi.toml` and a sibling of `src` sharing its name prefix lie
        # inside the package, printed below the package directory.
        res = embed.resolve_path(b"../../charmi.toml", "src/util/m.charmi", "/p/src/util/m.charmi", pkg)
        self.assertEqual(res.problem, "")
        self.assertEqual(res.printed, "charmi.toml")
        res = embed.resolve_path(b"../src2/x", "src/m.charmi", "/p/src/m.charmi", pkg)
        self.assertEqual(res.problem, "")
        self.assertEqual(res.printed, "src2/x")
        res = embed.resolve_path(b"../../../outside.txt", "src/util/m.charmi", "/p/src/util/m.charmi", pkg)
        self.assertIn("leaves the package `.`", res.problem)
        self.assertIn("`../outside.txt`", res.note)
        # A sibling of the package sharing its name prefix is outside it.
        res = embed.resolve_path(b"../../p2/x", "src/m.charmi", "/p/src/m.charmi", pkg)
        self.assertIn("leaves the package `.`", res.problem)
        # Without a package the source root is the boundary, as before.
        root = embed.root_boundary("src", "/p/src")
        res = embed.resolve_path(b"../../charmi.toml", "src/util/m.charmi", "/p/src/util/m.charmi", root)
        self.assertIn("leaves the source root `src`", res.problem)
        self.assertIn("`charmi.toml`", res.note)
        res = embed.resolve_path(b"../src2/x", "src/m.charmi", "/p/src/m.charmi", root)
        self.assertNotEqual(res.problem, "")

    def test_inside(self):
        self.assertTrue(embed.inside("/a/b", "/a"))
        self.assertTrue(embed.inside("/a", "/a"))
        self.assertFalse(embed.inside("/ab", "/a"))
        self.assertTrue(embed.inside("/x", "/"))

    def test_depfile_text_escapes_sorts_and_dedups(self):
        text = embed.depfile_text("out dir/app", ["b.charmi", "a $x.txt", "b.charmi", "c#1"])
        self.assertEqual(text, "out\\ dir/app: \\\n a\\ $$x.txt \\\n b.charmi \\\n c\\#1\n")

    def test_make_escape_tabs_colons_and_backslashes(self):
        # Review 4d #12 (D-169): every path is one Make word.
        self.assertEqual(embed.make_escape("tab\tx.txt"), "tab\\\tx.txt")
        self.assertEqual(embed.make_escape("a:b.txt"), "a\\:b.txt")
        self.assertEqual(embed.make_escape("50%.txt"), "50%.txt")
        # Backslashes before a blank are doubled, and so are trailing ones,
        # so the separator after the word is not escaped.
        self.assertEqual(embed.make_escape("a\\ b"), "a\\\\\\ b")
        self.assertEqual(embed.make_escape("end\\"), "end\\\\")
        self.assertEqual(embed.make_escape("mid\\x"), "mid\\x")
        text = embed.depfile_text("out", ["a:b.txt", "tab\tx.txt"])
        self.assertEqual(text, "out: \\\n a\\:b.txt \\\n tab\\\tx.txt\n")
        with self.assertRaises(ValueError) as cm:
            embed.depfile_text("out", ["new\nline.txt"])
        self.assertIn("`new\\nline.txt` contains a newline", str(cm.exception))
        with self.assertRaises(ValueError):
            embed.depfile_text("out\r", [])

    def test_paths_ending_in_dot_components_are_refused(self):
        # Review 4d #13 (D-169): `f/.` and `f/..` never name a file, like `f/`.
        self.assertIn("ends in `/.`: it must name a file", embed.path_problem(b"sub/s.txt/."))
        self.assertIn("ends in `/..`: it must name a file", embed.path_problem(b"sub/s.txt/.."))
        self.assertIn("names a directory", embed.path_problem(b"."))
        self.assertIn("names a directory", embed.path_problem(b".."))
        self.assertEqual(embed.path_problem(b"./x.txt"), "")
        self.assertEqual(embed.path_problem(b"a/../x.txt"), "")

    def test_control_characters_are_escaped_in_messages(self):
        # Review 4d #14 (D-169).
        self.assertEqual(embed.show("a\nb\tc\rd\x1be\x7f"), "a\\nb\\tc\\rd\\x1be\\x7f")
        self.assertEqual(embed.show("ünï.txt"), "ünï.txt")
        self.assertIn("`a\\x1b.txt/`", embed.path_problem(b"a\x1b.txt/"))

    def test_printed_path_follows_the_real_directory(self):
        # Review 4d #1 / #8 (D-169): the printed path names the file read.
        pkg = embed.package_boundary(".", "/p", "src", "/p/src")
        res = embed.resolve_path(b"x.txt", "src/a/m.charmi", "/p/src/b/m.charmi", pkg)
        self.assertEqual(res.problem, "")
        self.assertEqual(res.lexical, "/p/src/b/x.txt")
        self.assertEqual(res.printed, "src/b/x.txt")
        self.assertEqual(res.from_dir, "src/b")
        self.assertEqual(res.module_shown, "src/b/m.charmi")
        # `../../x.txt` from src/b is the package's x.txt (phase 4i, D-206).
        res = embed.resolve_path(b"../../x.txt", "src/a/m.charmi", "/p/src/b/m.charmi", pkg)
        self.assertEqual(res.problem, "")
        self.assertEqual(res.printed, "x.txt")
        res = embed.resolve_path(b"../../../x.txt", "src/a/m.charmi", "/p/src/b/m.charmi", pkg)
        self.assertIn("leaves the package `.`", res.problem)
        self.assertIn("from `src/b` is `../x.txt`", res.note)
        root = embed.root_boundary("src", "/p/src")
        res = embed.resolve_path(b"../../x.txt", "src/a/m.charmi", "/p/src/b/m.charmi", root)
        self.assertIn("leaves the source root `src`", res.problem)
        self.assertIn("from `src/b` is `x.txt`", res.note)
        # A module whose real path lies outside its boundary embeds nothing.
        res = embed.resolve_path(b"x.txt", "elsewhere/main.charmi", "/q/main.charmi",
                                 embed.root_boundary("elsewhere", "/p/elsewhere"))
        self.assertIn("its real path `/q/main.charmi` lies outside its source root `elsewhere`", res.problem)
        self.assertNotIn("`..`", res.note)
        res = embed.resolve_path(b"x.txt", "src/main.charmi", "/q/main.charmi", pkg)
        self.assertIn("its real path `/q/main.charmi` lies outside its package `.`", res.problem)
        # A source root that is a symbolic link out of the package: what its
        # root holds stays accepted, printed below the root.
        linked = embed.package_boundary(".", "/p", "src", "/elsewhere/src")
        res = embed.resolve_path(b"data/x.txt", "src/main.charmi", "/elsewhere/src/main.charmi", linked)
        self.assertEqual(res.problem, "")
        self.assertEqual(res.printed, "src/data/x.txt")
        res = embed.resolve_path(b"../charmi.toml", "src/main.charmi", "/elsewhere/src/main.charmi", linked)
        self.assertIn("leaves the package `.`", res.problem)


# ---------------------------------------------------------------------------
# The file system


class FileSystemTests(EmbedCase):
    def test_symlink_escaping_the_root(self):
        self.write("outside.txt", "secret\n")
        self.write("pkg/main.charmi", """\
            const S = @embed_file("link.txt")
            pub fn main() i32 { 0 }
            """)
        os.symlink("../outside.txt", self.path("pkg/link.txt"))
        _, diags = self.check("pkg/main.charmi")
        d = self.one_error(diags, "C004", 1)
        self.assertIn("through a symbolic link", d.message)
        self.assertIn(self.path("outside.txt"), "\n".join(d.notes))

    def test_symlink_inside_the_root_is_followed(self):
        self.write("data/real.txt", "abc")
        self.write("main.charmi", """\
            const S = @embed_file("alias.txt")
            pub fn main() i32 { S.len.truncate(i32) }
            """)
        os.symlink("data/real.txt", self.path("alias.txt"))
        res, diags = self.check()
        self.assertEqual(self.errors(diags), [])
        self.assertEqual(res.hprog.embedded_files,
                         [(self.path("alias.txt"), self.path("data/real.txt"), 3)])

    def test_dangling_symlink_and_symlink_loop(self):
        self.write("main.charmi", """\
            const A = @embed_file("dangling.txt")
            const B = @embed_file("loop1")
            pub fn main() i32 { 0 }
            """)
        os.symlink("missing.txt", self.path("dangling.txt"))
        os.symlink("loop2", self.path("loop1"))
        os.symlink("loop1", self.path("loop2"))
        _, diags = self.check()
        errs = self.errors(diags)
        self.assertEqual([(c, l) for (c, l, _) in errs], [("C004", 1), ("C004", 2)], diags.render("short"))
        self.assertIn("symbolic link to `missing.txt`, which does not exist", errs[0][2])
        self.assertIn("too many levels of symbolic links", errs[1][2])

    def test_dangling_link_message_is_per_spelling(self):
        # Review 4d #10 (D-169): `dangling` and `nowhere.txt` reach one real
        # path; only the first spelling is a symbolic link.
        self.write("main.charmi", """\
            const A = @embed_file("dangling")
            const B = @embed_file("nowhere.txt")
            pub fn main() i32 { 0 }
            """)
        os.symlink("nowhere.txt", self.path("dangling"))
        _, diags = self.check()
        errs = self.errors(diags)
        self.assertEqual([(c, l) for (c, l, _) in errs], [("C004", 1), ("C004", 2)], diags.render("short"))
        self.assertIn("it is a symbolic link to `nowhere.txt`, which does not exist", errs[0][2])
        self.assertEqual(errs[1][2], f"cannot embed `{self.path('nowhere.txt')}`: no such file")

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

    def test_symlinked_module_prints_the_file_it_reads(self):
        # Review 4d #1 / #8 (D-163, D-169): the module src/a/m.charmi is a
        # link to src/b/m.charmi; "x.txt" is src/b/x.txt, read and printed.
        self.symlinked_modules()
        res, diags = self.check("src/main.charmi")
        self.assertEqual(self.errors(diags), [])
        self.assertEqual(res.hprog.embedded_files, [(self.path("src/b/x.txt"), self.path("src/b/x.txt"), 5)])
        self.assertEqual(driver.build_inputs(res),
                         sorted([self.path("charmi.toml"), self.path("src/a/m.charmi"),
                                 self.path("src/b/x.txt"), self.path("src/main.charmi")]))
        # The lookup that fails names the path it looked up.
        _, diags = self.check("src/missing.charmi")
        d = self.one_error(diags, "C004", 1)
        self.assertEqual(d.message, f"cannot embed `{self.path('src/d/y.txt')}`: no such file")
        note = "\n".join(d.notes)
        self.assertIn(f"is relative to `{self.path('src/d')}`, the directory of `{self.path('src/d/n.charmi')}`, "
                      f"the real path of `{self.path('src/c/n.charmi')}`", note)

    def test_symlinked_module_relative_printing(self):
        # The same, built from the package directory with relative paths:
        # the depfile lists src/b/x.txt, the file read.
        self.symlinked_modules()
        proc = subprocess.run([sys.executable, "-m", "charmi0", "check", "--emit-deps=deps.d", "src/main.charmi"],
                              cwd=self.dir, env=cli_env(), capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.path("deps.d")) as f:
            self.assertEqual(f.read(), "src/main.charmi: \\\n charmi.toml \\\n src/a/m.charmi \\\n src/b/x.txt \\\n"
                                       " src/main.charmi\n")
        proc = subprocess.run([sys.executable, "-m", "charmi0", "check", "--error-format=short", "src/missing.charmi"],
                              cwd=self.dir, env=cli_env(), capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("src/c/n.charmi:1:27: error[C004]: cannot embed `src/d/y.txt`: no such file", proc.stderr)

    def test_symlinked_entry_file_outside_its_root(self):
        # Review 4d #8 (D-169): an entry file that is a link to a file in
        # another directory: its real directory is outside its root (the
        # link's directory), so it embeds nothing -- with a message that
        # says so, never a `..` note.
        self.write("real/main.charmi", """\
            const A = @embed_file("data/abc.txt")
            pub fn main() i32 { A.len.truncate(i32) }
            """)
        self.write("real/data/abc.txt", "abc")
        os.makedirs(self.path("elsewhere"))
        os.symlink("../real/main.charmi", self.path("elsewhere/main.charmi"))
        res, diags = self.check("elsewhere/main.charmi")
        d = self.one_error(diags, "C004", 1)
        self.assertIn(f"its real path `{self.path('real/main.charmi')}` lies outside its source root "
                      f"`{self.path('elsewhere')}`", d.message)
        self.assertIn("reached through a symbolic link", "\n".join(d.notes))
        self.assertNotIn("may not leave", "\n".join(d.notes))
        # Compiled through its real path, it works.
        res, diags = self.check("real/main.charmi")
        self.assertEqual(self.errors(diags), [])

    def test_fifo_is_refused_without_blocking(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("no FIFOs here")
        self.write("main.charmi", """\
            const F = @embed_file("pipe")
            pub fn main() i32 { 0 }
            """)
        os.mkfifo(self.path("pipe"))
        # A blocking open of a FIFO with no writer would hang: run the CLI
        # under a timeout.
        proc = subprocess.run([sys.executable, "-m", "charmi0", "check", "--error-format=short", "main.charmi"],
                              cwd=self.dir, env=cli_env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("main.charmi:1:23: error[C004]: cannot embed `pipe`: it is a FIFO (named pipe)", proc.stderr)
        # read_file refuses it from `stat` alone; an `open` would not block
        # either (O_NONBLOCK), and `fstat` refuses it then.
        got = embed.read_file(self.path("pipe"), 100, None)
        self.assertFalse(got.ok)

    def test_unreadable_file(self):
        if os.geteuid() == 0:
            self.skipTest("root reads every file")
        self.write("secret.txt", "x")
        os.chmod(self.path("secret.txt"), 0)
        self.write("main.charmi", """\
            const S = @embed_file("secret.txt")
            pub fn main() i32 { 0 }
            """)
        _, diags = self.check()
        d = self.one_error(diags, "C004", 1)
        self.assertIn("permission denied", d.message)

    def test_directory_and_device(self):
        os.makedirs(self.path("dir"))
        self.write("main.charmi", """\
            const D = @embed_file("dir")
            pub fn main() i32 { 0 }
            """)
        _, diags = self.check()
        d = self.one_error(diags, "C004", 1)
        self.assertIn("a directory, not a regular file", d.message)
        if os.path.exists("/dev/null"):
            got = embed.read_file("/dev/null", 100, None)
            self.assertFalse(got.ok)
            self.assertIn("character device", got.what)

    def test_oversized_file_is_d003(self):
        with open(self.write("big.bin", b""), "wb") as f:
            f.truncate(embed.EMBED_LIMIT + 1)  # sparse: nothing is written
        self.write("main.charmi", """\
            const B = @embed_file("big.bin")
            pub fn main() i32 { 0 }
            """)
        _, diags = self.check()
        d = self.one_error(diags, "D003", 1)
        self.assertIn("16 MiB", d.message)

    def test_length_is_what_was_read_not_st_size(self):
        # /proc files report st_size 0 but have contents: N is the bytes
        # read, and the limit applies to them.
        if not os.path.isfile("/proc/self/status"):
            self.skipTest("no /proc")
        got = embed.read_file("/proc/self/status", embed.EMBED_LIMIT, None)
        self.assertTrue(got.ok)
        self.assertGreater(len(got.data), 0)
        self.assertEqual(os.stat("/proc/self/status").st_size, 0)
        small = embed.read_file("/proc/self/status", 10, None)
        self.assertEqual(small.code, "D003")

    def test_file_changed_during_the_build_is_read_once(self):
        # Two modules embed one file under two spellings; the file changes
        # right after the first read: both see the first bytes.
        self.write("charmi.toml", "[package]\nname = \"p\"\n")
        self.write("src/data/t.txt", "first")
        self.write("src/lib/m.charmi", """\
            package lib
            pub const T = @embed_file("../data/t.txt")
            """)
        self.write("src/main.charmi", """\
            import lib.m
            const U = @embed_file("data/t.txt")
            pub fn main() i32 { (U.len +% m.T.len).truncate(i32) }
            """)
        real_read = embed.read_file
        calls = []

        def read_then_change(real: str, limit: int, cache: object) -> embed.EmbedRead:
            got = real_read(real, limit, cache)
            calls.append(real)
            with open(self.path("src/data/t.txt"), "w") as f:
                f.write("second, longer")
            return got

        embed.read_file = read_then_change
        try:
            res, diags = self.check("src/main.charmi")
        finally:
            embed.read_file = real_read
        self.assertEqual(self.errors(diags), [])
        self.assertEqual(calls, [self.path("src/data/t.txt")])
        lens = sorted(u[1].pointee.length for u in res.hprog.embed_uses)
        self.assertEqual(lens, [5, 5])
        self.assertEqual(res.embeds.attempted, [self.path("src/data/t.txt")])

    def test_untaken_branch_is_not_read(self):
        self.write("main.charmi", """\
            const D = comptime if false { @embed_file("missing.txt") } else { "x" }
            fn f() usize {
                comptime if 1 > 2 { return @embed_file("also_missing.txt").len }
                0
            }
            pub fn main() i32 { (D.len +% f()).truncate(i32) }
            """)
        res, diags = self.check()
        self.assertEqual(self.errors(diags), [])
        self.assertEqual(res.hprog.embedded_files, [])
        self.assertEqual(res.embeds.attempted, [])

    def test_generic_resolves_where_written(self):
        self.write("charmi.toml", "[package]\nname = \"p\"\n")
        self.write("src/t.txt", "ten bytes!")
        self.write("src/lib/t.txt", "abc")
        self.write("src/lib/gen.charmi", """\
            package lib
            pub fn table_len(comptime T: type) usize { @embed_file("t.txt").len +% T.size }
            """)
        self.write("src/main.charmi", """\
            import lib.gen
            pub fn main() i32 { (gen.table_len(u8) +% gen.table_len(u32)).truncate(i32) }
            """)
        res, diags = self.check("src/main.charmi")
        self.assertEqual(self.errors(diags), [])
        self.assertEqual([e[2] for e in res.hprog.embedded_files], [3])
        self.assertTrue(res.hprog.embedded_files[0][0].endswith(os.path.join("src", "lib", "t.txt")))

    def test_c004_once_per_call_site_and_precheck(self):
        self.write("main.charmi", """\
            fn width(comptime T: type) usize { @embed_file("missing.txt").len +% T.size }
            pub fn unused(comptime T: type) usize { @embed_file("missing_too.txt").len }
            pub fn main() i32 { (width(u8) +% width(u16)).truncate(i32) }
            """)
        _, diags = self.check()
        d = self.one_error(diags, "C004", 1)
        self.assertNotIn("more instance", "\n".join(d.notes))

    def test_embedded_files_are_sorted(self):
        self.write("b.txt", "bb")
        self.write("a.txt", "a")
        self.write("main.charmi", """\
            const B = @embed_file("b.txt")
            const A = @embed_file("a.txt")
            const B2 = @embed_file("./b.txt")
            pub fn main() i32 { (A.len +% B.len +% B2.len).truncate(i32) }
            """)
        res, diags = self.check()
        self.assertEqual(self.errors(diags), [])
        self.assertEqual(res.hprog.embedded_files,
                         [(self.path("a.txt"), self.path("a.txt"), 1), (self.path("b.txt"), self.path("b.txt"), 2)])


# ---------------------------------------------------------------------------
# The package boundary (phase 4i, decisions D-206)


class PackageBoundaryTests(EmbedCase):
    """``@embed_file`` is confined to the package directory (the one holding
    ``charmi.toml``) for the modules of the package; a module of a root
    outside it, of the ``std`` root, or of no package keeps its own root."""

    def package(self, toml: str = "[package]\nname = \"p\"\n") -> None:
        self.write("pkg/charmi.toml", toml)
        self.write("pkg/data/table.txt", "abc")

    def test_data_beside_src_and_the_manifest(self):
        self.package()
        self.write("pkg/src/util/read.charmi", """\
            package util
            pub const T = @embed_file("../../data/table.txt")
            """)
        self.write("pkg/src/main.charmi", """\
            import util.read
            const A = @embed_file("../data/table.txt")
            const M = @embed_file("../charmi.toml")
            pub fn main() i32 { (A.len +% M.len +% read.T.len).truncate(i32) }
            """)
        res, diags = self.check("pkg/src/main.charmi")
        self.assertEqual(self.errors(diags), [])
        self.assertEqual([(e[0], e[2]) for e in res.hprog.embedded_files],
                         [(self.path("pkg/charmi.toml"), 21), (self.path("pkg/data/table.txt"), 3)])
        # The manifest embedded as data is one build input.
        deps = driver.build_inputs(res)
        self.assertEqual(deps.count(self.path("pkg/charmi.toml")), 1)
        self.assertIn(self.path("pkg/data/table.txt"), deps)

    def test_leaving_the_package_is_c004(self):
        self.package()
        self.write("outside.txt", "secret")
        self.write("pkg/src/main.charmi", """\
            const A = @embed_file("../../outside.txt")
            pub fn main() i32 { A.len.truncate(i32) }
            """)
        _, diags = self.check("pkg/src/main.charmi")
        d = self.one_error(diags, "C004", 1)
        self.assertEqual(d.message, f"the `@embed_file` path `../../outside.txt` leaves the package "
                                    f"`{self.path('pkg')}`")
        self.assertIn(f"is `{self.path('outside.txt')}`, outside the package `{self.path('pkg')}`",
                      "\n".join(d.notes))

    def test_symlink_from_data_out_of_the_package(self):
        self.package()
        self.write("outside.txt", "secret")
        os.symlink("../../outside.txt", self.path("pkg/data/link.txt"))
        self.write("pkg/src/main.charmi", """\
            const A = @embed_file("../data/link.txt")
            pub fn main() i32 { A.len.truncate(i32) }
            """)
        _, diags = self.check("pkg/src/main.charmi")
        d = self.one_error(diags, "C004", 1)
        self.assertIn(f"leads outside the package `{self.path('pkg')}` through a symbolic link", d.message)

    def test_symlink_from_src_to_data_is_followed(self):
        self.package()
        os.makedirs(self.path("pkg/src"))
        os.symlink("../data/table.txt", self.path("pkg/src/alias.txt"))
        self.write("pkg/src/main.charmi", """\
            const A = @embed_file("alias.txt")
            pub fn main() i32 { A.len.truncate(i32) }
            """)
        res, diags = self.check("pkg/src/main.charmi")
        self.assertEqual(self.errors(diags), [])
        self.assertEqual(res.hprog.embedded_files,
                         [(self.path("pkg/src/alias.txt"), self.path("pkg/data/table.txt"), 3)])

    def test_roots_outside_the_package_keep_their_own_root(self):
        # `[source] path` and `-I` roots outside the package belong to other
        # packages: confined to their own roots, with the root wording.
        self.package("[package]\nname = \"p\"\n[source]\npath = [\"../vendor/src\"]\n")
        self.write("vendor/data.txt", "vendor")
        self.write("vendor/src/v/m.charmi", """\
            package v
            pub const D = @embed_file("../../data.txt")
            pub const OK = @embed_file("x.txt")
            """)
        self.write("vendor/src/v/x.txt", "x")
        self.write("cli/data.txt", "cli")
        self.write("cli/src/c/n.charmi", """\
            package c
            pub const D = @embed_file("../../data.txt")
            """)
        self.write("pkg/src/main.charmi", """\
            import v.m
            import c.n
            pub fn main() i32 { (m.D.len +% m.OK.len +% n.D.len).truncate(i32) }
            """)
        opts = driver.Options(check_only=True, search_paths=[self.path("cli/src")])
        _, diags = self.check("pkg/src/main.charmi", opts)
        errs = self.errors(diags)
        self.assertEqual([(c, l) for (c, l, _) in errs], [("C004", 2), ("C004", 2)], diags.render("short"))
        msgs = sorted(m for (_, _, m) in errs)
        self.assertIn(f"leaves the source root `{self.path('cli/src')}`", msgs[0])
        self.assertIn("leaves the source root", msgs[1])
        self.assertIn("vendor", msgs[1])

    def test_cli_root_inside_the_package_is_the_package(self):
        self.package()
        self.write("pkg/extra/e/m.charmi", """\
            package e
            pub const D = @embed_file("../../data/table.txt")
            """)
        self.write("pkg/src/main.charmi", """\
            import e.m
            pub fn main() i32 { m.D.len.truncate(i32) }
            """)
        opts = driver.Options(check_only=True, search_paths=[self.path("pkg/extra")])
        res, diags = self.check("pkg/src/main.charmi", opts)
        self.assertEqual(self.errors(diags), [])
        self.assertEqual([e[1] for e in res.hprog.embedded_files], [self.path("pkg/data/table.txt")])

    def test_root_of_a_nested_package_keeps_its_own_root(self):
        # A `-I` root inside the package but below another `charmi.toml`
        # (a package nested in this one) belongs to that package: its
        # modules keep their own source root (phase 4i review, D-206).
        self.package()
        self.write("pkg/nested/vend/charmi.toml", "[package]\nname = \"vend\"\n")
        self.write("pkg/nested/vend/src/vmod.charmi", """\
            pub const OUTER = @embed_file("../../../data/table.txt")
            pub const OWN = @embed_file("own.txt")
            """)
        self.write("pkg/nested/vend/src/own.txt", "own")
        self.write("pkg/src/main.charmi", """\
            import vmod
            const N = @embed_file("../nested/vend/charmi.toml")
            pub fn main() i32 { (vmod.OUTER.len +% vmod.OWN.len +% N.len).truncate(i32) }
            """)
        opts = driver.Options(check_only=True, search_paths=[self.path("pkg/nested/vend/src")])
        _, diags = self.check("pkg/src/main.charmi", opts)
        d = self.one_error(diags, "C004", 1)
        self.assertEqual(d.message, "the `@embed_file` path `../../../data/table.txt` leaves the source root "
                                    f"`{self.path('pkg/nested/vend/src')}`")
        # Without the nested manifest the root is the package's.
        os.unlink(self.path("pkg/nested/vend/charmi.toml"))
        self.write("pkg/src/main.charmi", """\
            import vmod
            pub fn main() i32 { (vmod.OUTER.len +% vmod.OWN.len).truncate(i32) }
            """)
        _, diags = self.check("pkg/src/main.charmi", opts)
        self.assertEqual(self.errors(diags), [])

    def test_std_root_keeps_its_own_root(self):
        # Even a standard library inside the package directory is the `std`
        # package's own root.
        self.package()
        self.write("pkg/std/s.charmi", """\
            pub const D = @embed_file("../data/table.txt")
            """)
        self.write("pkg/src/main.charmi", """\
            import std.s
            pub fn main() i32 { s.D.len.truncate(i32) }
            """)
        opts = driver.Options(check_only=True, stdlib=self.path("pkg/std"))
        _, diags = self.check("pkg/src/main.charmi", opts)
        d = self.one_error(diags, "C004", 1)
        self.assertIn(f"leaves the source root `{self.path('pkg/std')}`", d.message)

    def test_no_manifest_keeps_the_file_directory(self):
        self.write("data.txt", "abc")
        self.write("app/main.charmi", """\
            const A = @embed_file("../data.txt")
            pub fn main() i32 { A.len.truncate(i32) }
            """)
        _, diags = self.check("app/main.charmi")
        d = self.one_error(diags, "C004", 1)
        self.assertIn(f"leaves the source root `{self.path('app')}`", d.message)

    def test_entry_file_outside_every_root_inside_the_package(self):
        self.package()
        self.write("pkg/tools/gen.charmi", """\
            const A = @embed_file("../data/table.txt")
            pub fn main() i32 { A.len.truncate(i32) }
            """)
        res, diags = self.check("pkg/tools/gen.charmi")
        self.assertEqual(self.errors(diags), [])
        self.assertEqual([e[1] for e in res.hprog.embedded_files], [self.path("pkg/data/table.txt")])

    def test_source_root_linked_out_of_the_package(self):
        # A root that is a symbolic link out of the package: every path its
        # modules embedded before is still accepted; beside it is the
        # package.
        self.package()
        self.write("elsewhere/src/main.charmi", """\
            const A = @embed_file("data/x.txt")
            const B = @embed_file("../charmi.toml")
            pub fn main() i32 { (A.len +% B.len).truncate(i32) }
            """)
        self.write("elsewhere/src/data/x.txt", "xy")
        self.write("elsewhere/charmi.toml", "[package]\nname = \"other\"\n")
        os.symlink("../elsewhere/src", self.path("pkg/src"))
        res, diags = self.check("pkg/src/main.charmi")
        errs = self.errors(diags)
        # `..` is relative to the real directory elsewhere/src: outside both
        # the root and the package.
        self.assertEqual([(c, l) for (c, l, _) in errs], [("C004", 2)], diags.render("short"))
        self.assertIn(f"leaves the package `{self.path('pkg')}`", errs[0][2])
        self.write("elsewhere/src/main.charmi", """\
            const A = @embed_file("data/x.txt")
            const B = @embed_file("../../pkg/data/table.txt")
            pub fn main() i32 { (A.len +% B.len).truncate(i32) }
            """)
        res, diags = self.check("pkg/src/main.charmi")
        self.assertEqual(self.errors(diags), [])
        self.assertEqual(res.hprog.embedded_files,
                         [(self.path("pkg/data/table.txt"), self.path("pkg/data/table.txt"), 3),
                          (self.path("pkg/src/data/x.txt"), self.path("elsewhere/src/data/x.txt"), 2)])

    def test_linked_entry_file_out_of_the_package(self):
        # D-169's linked entry file, in a package: src/main.charmi is a link
        # to a file outside the package -- "outside its package".
        self.package()
        self.write("real/main.charmi", """\
            const A = @embed_file("abc.txt")
            pub fn main() i32 { A.len.truncate(i32) }
            """)
        self.write("real/abc.txt", "abc")
        os.makedirs(self.path("pkg/src"))
        os.symlink("../../real/main.charmi", self.path("pkg/src/main.charmi"))
        _, diags = self.check("pkg/src/main.charmi")
        d = self.one_error(diags, "C004", 1)
        self.assertIn(f"its real path `{self.path('real/main.charmi')}` lies outside its package "
                      f"`{self.path('pkg')}`", d.message)
        self.assertIn("reached through a symbolic link", "\n".join(d.notes))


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
        return subprocess.run([sys.executable, "-m", "charmi0"] + args, cwd=self.dir, env=cli_env(),
                              capture_output=True, text=True, timeout=300)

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

    def test_files_beside_src_are_listed_once(self):
        # Phase 4i (decisions D-206): `data/table.txt` beside `src/` and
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
            text = f.read()
        self.assertTrue(text.startswith("src/main.charmi: \\\n charmi.toml \\\n data/table.txt \\\n"), text)
        self.assertEqual(text.count("charmi.toml"), 1)

    def test_check_target_is_the_entry_file(self):
        self.package()
        proc = self.run_cli(["check", "--stdlib=std", "--emit-deps=deps/check.d", "src/main.charmi"])
        self.assertNotEqual(proc.returncode, 0)  # deps/ does not exist: D002
        self.assertIn("D002", proc.stderr)
        os.makedirs(self.path("deps"))
        proc = self.run_cli(["check", "--stdlib=std", "--emit-deps=deps/check.d", "src/main.charmi"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.path("deps/check.d")) as f:
            self.assertTrue(f.read().startswith("src/main.charmi: \\\n charmi.toml \\\n"))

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

    def test_atomic_replace(self):
        p = self.path("x.d")
        self.write("x.d", "old\n")
        embed.write_atomic(p, "new\n")
        with open(p) as f:
            self.assertEqual(f.read(), "new\n")
        self.assertEqual(os.listdir(self.dir), ["x.d"])
        with self.assertRaises(OSError):
            embed.write_atomic(self.path("no/such/dir/x.d"), "y")

    def test_non_utf8_path(self):
        # Review 4d #2 (D-169): a path that is not UTF-8 is written as its
        # bytes; no internal error, no temporary file left.
        d = os.path.join(os.fsencode(self.dir), b"bad\xffdir")
        os.makedirs(d)
        with open(os.path.join(d, b"abc.txt"), "wb") as f:
            f.write(b"abc")
        with open(os.path.join(d, b"m.charmi"), "wb") as f:
            f.write(b'const D = @embed_file("abc.txt")\npub fn main() i32 { D.len.truncate(i32) }\n')
        os.makedirs(self.path("deps"))
        proc = subprocess.run([sys.executable, "-m", "charmi0", "check", "--emit-deps=deps/m.d",
                               os.fsdecode(b"bad\xffdir/m.charmi")], cwd=self.dir, env=cli_env(),
                              capture_output=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.path("deps/m.d"), "rb") as f:
            self.assertEqual(f.read(), b"bad\xffdir/m.charmi: \\\n bad\xffdir/abc.txt \\\n bad\xffdir/m.charmi\n")
        self.assertEqual(os.listdir(self.path("deps")), ["m.d"])

    def test_tab_colon_and_newline_paths(self):
        # Review 4d #12 (D-169): a tab and a colon are escaped; a newline has
        # no Make spelling, so the depfile is refused (D002), never wrong.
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
            self.assertEqual(f.read(), "main.charmi: \\\n a\\:b.txt \\\n main.charmi \\\n tab\\\tx.txt\n")
        self.write("new\nline.txt", "3")
        self.write("nl.charmi", """\
            const C = @embed_file("new\\nline.txt")
            pub fn main() i32 { C.len.truncate(i32) }
            """)
        proc = self.run_cli(["check", "--emit-deps=nl.d", "nl.charmi"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[D002]: cannot write the dependency file `nl.d`: the path `new\\nline.txt` contains a "
                      "newline, which a Make rule cannot express", proc.stderr)
        self.assertFalse(os.path.exists(self.path("nl.d")))
        self.assertNotIn(".nl.d.tmp", " ".join(os.listdir(self.dir)))

    def test_usage_errors(self):
        self.package()
        for args in (["run", "--emit-deps", "a.d"], ["build", "a.charmi", "b.charmi", "--emit-deps=a.d"],
                     ["check", "--emit-deps="], ["build", "--emit-deps"]):
            proc = self.run_cli(args)
            self.assertEqual(proc.returncode, 2, args)
            self.assertIn("--emit-deps", proc.stderr)


# ---------------------------------------------------------------------------
# Messages (review 4d, D-169)


class MessageTests(EmbedCase):
    def test_short_format_stays_one_line(self):
        # Review 4d #14: a control character in the path is escaped.
        self.write("main.charmi", """\
            const D = @embed_file("s.txt\\n")
            const E = @embed_file("e\\x1b[2Jx.txt")
            pub fn main() i32 { 0 }
            """)
        _, diags = self.check()
        lines = diags.render("short").strip().split("\n")
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(lines[0].endswith(f"error[C004]: cannot embed `{self.path('s.txt')}\\n`: no such file"),
                        lines[0])
        self.assertIn("e\\x1b[2Jx.txt", lines[1])
        self.assertNotIn("\x1b", diags.render("human"))

    def test_keyword_argument_label(self):
        # Review 4d #6: the label names the keyword argument.
        self.write("data.txt", "abc")
        self.write("main.charmi", """\
            const D = @embed_file(path = "data.txt")
            const E = @embed_file()
            comptime { @compile_error(msg = "x") }
            const S = struct { f: u8, fn g() @This(x = 1) { S { f: 0 } } }
            pub fn main() i32 { 0 }
            """)
        _, diags = self.check()
        got = [(d.code, d.span.line, d.label) for d in diags.items if d.code == "T002"]
        self.assertEqual(got, [("T002", 1, "keyword argument `path` is not accepted"),
                               ("T002", 2, "0 arguments given"),
                               ("T002", 3, "keyword argument `msg` is not accepted"),
                               ("T002", 4, "keyword argument `x` is not accepted")], diags.render("short"))

    def test_shared_bytes_are_named_after_every_source(self):
        # Review 4d #5 / #9: a literal and an embedded file with the same
        # bytes are one comptime object (as they are one global); a message
        # about it names both, in the order the evaluation met them, never
        # just the first.
        self.write("data/abc.txt", "abc")
        self.write("main.charmi", """\
            const D = @embed_file("data/abc.txt")
            fn peek(d: &[3]u8, i: usize) u8 { unsafe { d.ptr.add(i).read() } }
            fn lit_only() u8 { peek("abc", 3) }
            fn file_only() u8 { peek(@embed_file("data/abc.txt"), 4) }
            fn lit_then_file() u8 { peek("abc", 0) +% peek(D, 5) }
            const A = lit_only()
            const B = file_only()
            const C = lit_then_file()
            pub fn main() i32 { 0 }
            """)
        _, diags = self.check()
        msgs = [d.message for d in diags.items if d.code == "C009"]
        self.assertEqual(msgs, [
            "this raw pointer points to element 3 of a string literal, which has 3 elements",
            f"this raw pointer points to element 4 of the embedded file `{self.path('data/abc.txt')}`, which has "
            "3 elements",
            f"this raw pointer points to element 5 of the bytes shared by a string literal and the embedded file "
            f"`{self.path('data/abc.txt')}`, which has 3 elements"], diags.render("short"))

    def test_unsaved_module_has_no_directory(self):
        # Review 4d #3 / #15: the language server marks an `untitled:`
        # document; its calls are C004 whatever the working directory has.
        self.write("here.txt", "SECRET")
        src = SourceFile("untitled:Untitled-1", 'const D = @embed_file("here.txt")\npub fn main() i32 { 0 }\n')
        diags = Diagnostics()
        module = parser.parse(src, diags)
        cwd = os.getcwd()
        os.chdir(self.dir)
        try:
            scope = resolve.resolve(module, diags)
            session = embed.EmbedSession()
            session.unsaved.add("untitled:Untitled-1")
            hprog = sema.check(module, scope, diags, session)
        finally:
            os.chdir(cwd)
        d = self.one_error(diags, "C004", 1)
        self.assertIn("`untitled:Untitled-1`: it is not saved to a file", d.message)
        self.assertEqual(hprog.embedded_files, [])
        self.assertEqual(session.attempted, [])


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

    def test_identical_output_from_two_directories(self):
        for d in ("one/pkg", "two/deeper/pkg"):
            self.write(d + "/charmi.toml", "[package]\nname = \"pkg\"\n")
            self.write(d + "/src/main.charmi", self.PROGRAM)
            self.write(d + "/src/data/blob.bin", bytes(range(256)) * 4)
        a = subprocess.run([sys.executable, "-m", "charmi0", "build", "--emit-llvm=out.ll", "-o", "app"],
                           cwd=self.path("one/pkg"), env=cli_env(), capture_output=True, text=True, timeout=300)
        self.assertEqual(a.returncode, 0, a.stderr)
        # The other copy is built from elsewhere, through an absolute path.
        b = subprocess.run([sys.executable, "-m", "charmi0", "build", self.path("two/deeper/pkg/src/main.charmi"),
                            "--emit-llvm=" + self.path("two.ll"), "-o", self.path("two.app")],
                           cwd=self.dir, env=cli_env(), capture_output=True, text=True, timeout=300)
        self.assertEqual(b.returncode, 0, b.stderr)
        with open(self.path("one/pkg/out.ll"), "rb") as f:
            one = f.read()
        with open(self.path("two.ll"), "rb") as f:
            two = f.read()
        self.assertEqual(one, two)
        self.assertNotIn(self.dir.encode(), one)

    def compile_lowered(self, rel: str):
        path = self.path(rel)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        diags = Diagnostics()
        module = parser.parse(SourceFile(path, text), diags)
        scope = resolve.resolve(module, diags)
        hprog = sema.check(module, scope, diags)
        self.assertFalse(diags.has_errors, diags.render("short"))
        prog = lower.lower_program(hprog, diags)
        return hprog, prog

    def test_large_file_is_one_constant(self):
        rng = random.Random(7)
        big = bytes(rng.randrange(256) for _ in range(1 << 20))
        self.write("big/data/blob.bin", big)
        self.write("big/main.charmi", self.PROGRAM)
        self.write("small/data/blob.bin", b"z")
        self.write("small/main.charmi", self.PROGRAM)
        # No per-byte HIR or CIR: the same number of HIR expressions and of
        # CIR instructions, one `HStrLit` holding the bytes.
        counts = []
        for d in ("small", "big"):
            hprog, prog = self.compile_lowered(d + "/main.charmi")
            nodes = 0
            lits = 0
            stack: list[hir.HExpr] = []
            for fn in hprog.functions:
                if fn.body is not None:
                    stack.append(fn.body)
            while len(stack) > 0:
                e = stack.pop()
                nodes += 1
                if isinstance(e, hir.HStrLit) and e.origin != "":
                    lits += 1
                for c in hir.expr_children(e):
                    stack.append(c)
            insts = 0
            for fn in prog.functions:
                for bb in fn.blocks:
                    insts += len(bb.insts)
            counts.append((nodes, insts, lits))
        self.assertEqual(counts[0], counts[1])
        self.assertEqual(counts[1][2], 1)  # `DATA.len` folds; `DATA[..]` reads the one literal
        # Build times at -O0: the 1 MiB file adds less than a second.
        times = []
        for d in ("small", "big", "small", "big"):
            opts = driver.Options(emit_llvm_path=self.path(d + ".ll"))
            diags = Diagnostics()
            t0 = cpu_time()
            res = driver.compile_file(self.path(d + "/main.charmi"), opts, diags)
            times.append(cpu_time() - t0)
            self.assertTrue(res.ok, diags.render("short"))
        extra = min(times[1], times[3]) - min(times[0], times[2])
        self.assertLess(extra, 1.0, f"a 1 MiB embedded file added {extra:.2f} s")
        with open(self.path("big.ll")) as f:
            ir = f.read()
        self.assertEqual(ir.count("[1048577 x i8] c\""), 1)

    def test_comptime_access_does_not_copy(self):
        self.write("data/blob.bin", bytes(range(256)) * 4096)  # 1 MiB
        self.write("main.charmi", """\
            const DATA = @embed_file("data/blob.bin")
            fn probe(d: []u8, i: usize) usize {
                let s = d.slice(i, d.len) ?? return 0
                if s.len > 1 { (s[1] as usize) +% d.len } else { 0 }
            }
            fn many(d: []u8) usize {
                var total: usize = 0
                var i: usize = 0
                while i < 2000 {
                    total = total +% probe(d, i *% 509)
                    i = i + 1
                }
                total
            }
            const X = many(DATA)
            pub fn main() i32 { X.truncate(i32) }
            """)
        t0 = cpu_time()
        res, diags = self.check()
        elapsed = cpu_time() - t0
        self.assertEqual(self.errors(diags), [])
        # 2,000 calls on the 1 MiB slice: copying it even once per call would
        # exceed the comptime memory bound or take minutes.
        self.assertLess(elapsed, 10.0)

    SCAN = """\
        fn newlines(data: []u8) usize {
            var n: usize = 0
            for b in data {
                if b == b'\\n' { n = n +% 1 }
            }
            n
        }
        """

    def test_scan_over_the_quota_is_c002(self):
        self.write("data/blob.bin", b"ab\n" * 350_000)  # 1,050,000 bytes
        self.write("main.charmi", self.SCAN + """\
            const N = newlines(@embed_file("data/blob.bin"))
            pub fn main() i32 { N.truncate(i32) }
            """)
        _, diags = self.check()
        d = self.one_error(diags, "C002", 3)
        self.assertIn("@set_eval_quota", d.help or "")

    def test_scan_with_a_raised_quota_passes(self):
        self.write("data/blob.bin", b"ab\n" * 350_000)
        self.write("main.charmi", self.SCAN + """\
            const N: usize = {
                @set_eval_quota(2_000_000)
                newlines(@embed_file("data/blob.bin"))
            }
            pub fn main() i32 { (N == 350_000) as i32 }
            """)
        res, diags = self.check()
        self.assertEqual(self.errors(diags), [])


class SessionTests(EmbedCase):
    def test_session_reads_each_file_once(self):
        p = self.write("t.txt", "one")
        res = embed.resolve_path(b"t.txt", self.path("m.charmi"), self.path("m.charmi"),
                                 embed.root_boundary(self.dir, self.dir))
        s = embed.EmbedSession()
        first = s.read(res)
        with open(p, "w") as f:
            f.write("two!")
        self.assertIs(s.read(res), first)
        self.assertEqual(first.data, b"one")
        self.assertEqual(embed.EmbedSession().read(res).data, b"two!")

    def test_file_cache_reuses_unchanged_bytes(self):
        p = self.write("t.txt", "one")
        res = embed.resolve_path(b"t.txt", self.path("m.charmi"), self.path("m.charmi"),
                                 embed.root_boundary(self.dir, self.dir))
        cache = embed.FileCache()
        self.assertEqual(embed.EmbedSession(cache).read(res).data, b"one")
        self.assertEqual(embed.EmbedSession(cache).read(res).data, b"one")
        self.assertEqual(cache.reads, 1)
        with open(p, "w") as f:
            f.write("three")
        self.assertEqual(embed.EmbedSession(cache).read(res).data, b"three")
        self.assertEqual(cache.reads, 2)


if __name__ == "__main__":
    unittest.main()

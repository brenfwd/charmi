"""Phase 5.2 item 7: ``charmi0 fmt`` on the command line (decisions D-309,
D-310): exit codes, ``--check`` output, stdin, ``--error-format``,
rejected flags, package mode, the ignore directive, read-only files,
symlinks, CRLF / lone CR / BOM input, an unchanged file's mtime, a crash
between write and rename, and a start-up without llvmlite."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from charmi0.fmt import cli

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

UGLY = "fn main()   i32 {\n  0\n}\n"
PRETTY = "fn main() i32 {\n    0\n}\n"


def run(args: list[str], cwd: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    return subprocess.run([sys.executable, "-m", "charmi0", "fmt"] + args, cwd=cwd, input=stdin,
                          capture_output=True, text=True, env=env, timeout=120)


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="charmi-fmt-cli-")

    def tearDown(self) -> None:
        for dirpath, dirnames, filenames in os.walk(self.dir):
            for n in filenames + dirnames:
                p = os.path.join(dirpath, n)
                if not os.path.islink(p):
                    os.chmod(p, 0o755)
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, rel: str, text: str) -> str:
        p = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return p

    def read(self, p: str) -> str:
        with open(p, encoding="utf-8", newline="") as f:
            return f.read()

    def test_formats_in_place_silently(self) -> None:
        p = self.write("a.charmi", UGLY)
        r = run(["a.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.read(p), PRETTY)

    def test_check_prints_a_diff_and_writes_nothing(self) -> None:
        p = self.write("a.charmi", UGLY)
        self.write("b.charmi", PRETTY)
        r = run(["--check", "a.charmi", "b.charmi"], self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stdout.startswith("Diff in a.charmi:\n--- a.charmi\n+++ a.charmi (formatted)\n"), r.stdout)
        self.assertIn("-fn main()   i32 {\n", r.stdout)
        self.assertEqual(r.stderr, "1 of 2 files would be reformatted\n")
        self.assertEqual(self.read(p), UGLY)

    def test_check_clean_is_zero(self) -> None:
        self.write("b.charmi", PRETTY)
        r = run(["--check", "b.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_stdin(self) -> None:
        r = run(["-"], self.dir, UGLY)
        self.assertEqual((r.returncode, r.stdout), (0, PRETTY))
        r = run(["--check", "-"], self.dir, UGLY)
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stdout.startswith("--- <stdin>\n+++ <stdin> (formatted)\n"))
        r = run(["--check", "-"], self.dir, PRETTY)
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        r = run(["-"], self.dir, "fn main( {\n")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        r = run(["-"], self.dir, "// fmt: ignore-file\nfn  main() i32 { 0 }\n")
        self.assertEqual((r.returncode, r.stdout), (0, "// fmt: ignore-file\nfn  main() i32 { 0 }\n"))

    def test_stdin_with_paths_is_a_usage_error(self) -> None:
        self.write("a.charmi", UGLY)
        r = run(["-", "a.charmi"], self.dir, UGLY)
        self.assertEqual(r.returncode, 2)

    def test_syntax_errors(self) -> None:
        p = self.write("bad.charmi", "fn main( {\n")
        q = self.write("ok.charmi", UGLY)
        r = run(["bad.charmi", "ok.charmi"], self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[S", r.stderr)
        self.assertIn("error: bad.charmi not formatted: it has syntax errors\n", r.stderr)
        self.assertIn("note: charmi0 fmt is frozen at charmi0-seed-1; syntax added later is not supported "
                      "(docs/bootstrap.md)\n", r.stderr)
        self.assertEqual(self.read(p), "fn main( {\n")
        self.assertEqual(self.read(q), PRETTY, "the other files are still processed")
        r = run(["--error-format=short", "bad.charmi"], self.dir)
        self.assertRegex(r.stderr, r"bad\.charmi:1:\d+: error\[S\d+\]")

    def test_rejected_flags(self) -> None:
        self.write("a.charmi", UGLY)
        for flag in (["--stdlib", "x"], ["-I", "x"], ["-O2"], ["--emit-llvm"], ["--error-format=json"]):
            r = run(flag + ["a.charmi"], self.dir)
            self.assertEqual(r.returncode, 2, flag)
            self.assertTrue(r.stderr.startswith("error: "), flag)

    def test_directory_walk(self) -> None:
        self.write("d/b.charmi", UGLY)
        self.write("d/a.charmi", UGLY)
        self.write("d/.hidden/c.charmi", UGLY)
        self.write("d/node_modules/n.charmi", UGLY)
        self.write("d/notes.txt", UGLY)
        r = run(["--check", "d"], self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Diff in d/a.charmi:", r.stdout)
        self.assertLess(r.stdout.index("d/a.charmi"), r.stdout.index("d/b.charmi"))
        self.assertNotIn("hidden", r.stdout)
        self.assertNotIn("node_modules", r.stdout)
        self.assertEqual(r.stderr, "2 of 2 files would be reformatted\n")

    def test_package_mode(self) -> None:
        self.write("pkg/charmi.toml", '[package]\nname = "p"\n[source]\nroots = ["src", "gen"]\n')
        a = self.write("pkg/src/main.charmi", UGLY)
        b = self.write("pkg/gen/x.charmi", UGLY)
        c = self.write("pkg/tests/t.charmi", UGLY)
        d = self.write("pkg/other/o.charmi", UGLY)
        r = run([], os.path.join(self.dir, "pkg", "src"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([self.read(a), self.read(b), self.read(c)], [PRETTY, PRETTY, PRETTY])
        self.assertEqual(self.read(d), UGLY)

    def test_outside_a_package(self) -> None:
        r = run([], self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertIn("`fmt` needs a FILE or DIR, or must run inside a package", r.stderr)

    def test_ignore_directive(self) -> None:
        text = "fn  main() i32 { 0 }\n// fmt: ignore-file\n"
        p = self.write("a.charmi", text)
        r = run(["--check", "a.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stderr), (0, "skipped a.charmi\n"))
        r = run(["a.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.read(p), text)
        # Right after an expect-output block it is part of the block.
        text2 = "// expect-output:\n// fmt: ignore-file\nfn  main() i32 { 0 }\nfn g() void {}\n"
        q = self.write("b.charmi", text2)
        run(["b.charmi"], self.dir)
        self.assertNotEqual(self.read(q), text2)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can write read-only files")
    def test_read_only_file(self) -> None:
        p = self.write("a.charmi", UGLY)
        os.chmod(p, 0o444)
        r = run(["a.charmi"], self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertIn("cannot write", r.stderr)
        self.assertEqual(self.read(p), UGLY)

    def test_symlink_is_written_through(self) -> None:
        target = self.write("real/a.charmi", UGLY)
        link = os.path.join(self.dir, "link.charmi")
        os.symlink(target, link)
        r = run(["link.charmi"], self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.islink(link))
        self.assertEqual(self.read(target), PRETTY)

    def test_crlf_bom_lone_cr(self) -> None:
        p = self.write("crlf.charmi", "fn main() i32 {\r\n    0\r\n}\r\nconst S =\r\n    \\\\ab\r\n")
        r = run(["crlf.charmi"], self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read(p), "fn main() i32 {\n    0\n}\nconst S =\n    \\\\ab\n")
        q = self.write("bom.charmi", "﻿" + PRETTY)
        run(["bom.charmi"], self.dir)
        self.assertEqual(self.read(q), PRETTY)
        lone = "fn main() i32 { 0 }\rconst X = 1\n"
        s = self.write("cr.charmi", lone)
        r = run(["cr.charmi"], self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: cr.charmi not formatted: it contains a carriage return that does not end a line",
                      r.stderr)
        self.assertEqual(self.read(s), lone)

    def test_non_utf8_and_missing(self) -> None:
        p = os.path.join(self.dir, "bin.charmi")
        with open(p, "wb") as f:
            f.write(b"fn \xff() void {}\n")
        r = run(["bin.charmi"], self.dir)
        self.assertEqual(r.returncode, 2)
        r = run(["missing.charmi"], self.dir)
        self.assertEqual(r.returncode, 2)

    def test_unchanged_file_keeps_its_mtime(self) -> None:
        p = self.write("a.charmi", PRETTY)
        os.utime(p, (1000000000, 1000000000))
        r = run(["a.charmi"], self.dir)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(os.stat(p).st_mtime, 1000000000)

    def test_crash_between_write_and_replace(self) -> None:
        p = self.write("a.charmi", UGLY)
        old = cli.replace_file

        def boom(tmp: str, target: str) -> None:
            raise OSError(5, "injected failure")

        cli.replace_file = boom
        try:
            err = cli.write_atomic(p, PRETTY)
        finally:
            cli.replace_file = old
        self.assertIsNotNone(err)
        self.assertEqual(self.read(p), UGLY)
        self.assertEqual(sorted(os.listdir(self.dir)), ["a.charmi"], "the temporary file is removed")

    def test_mode_is_kept(self) -> None:
        p = self.write("a.charmi", UGLY)
        os.chmod(p, 0o640)
        run(["a.charmi"], self.dir)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o640)

    def test_no_llvmlite_at_start_up(self) -> None:
        code = ("import io, sys\n"
                "sys.stdin = io.TextIOWrapper(io.BytesIO(b'fn main() i32 { 0 }\\n'))\n"
                "from charmi0.__main__ import main\n"
                "st = main(['fmt', '-'])\n"
                "print('llvmlite' in sys.modules, 'charmi0.driver' in sys.modules, 'charmi0.codegen' in sys.modules, st)\n")
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT
        r = subprocess.run([sys.executable, "-c", code], cwd=self.dir, capture_output=True, text=True, env=env,
                           timeout=120)
        self.assertEqual(r.stdout.strip().split("\n")[-1], "False False False 0", r.stderr)


if __name__ == "__main__":
    unittest.main()

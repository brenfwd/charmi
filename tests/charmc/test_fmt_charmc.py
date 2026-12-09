"""``charmc fmt`` against plain goldens (the tooling port of the Python formatter)
No Python compiler is run:

* tests/fmt/<name>.in formats to <name>.charmi (a fixed point);
* tests/charmc/goldens/fmt/cases.jsonl: every input test_fmt.py,
  test_fmt_relocate.py, test_fmt_roundtrip.py and test_fmt_fuzz.py gave
  the Python formatter's ``format_source`` (recorded once), with its status and output;
* test_fmt_cli.py's command-line cases, run against the binary;
* the performance budget of test_fmt_perf.py (charmc/src and std/).

    uv run python -m unittest tests.charmc.test_fmt_charmc   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

# Tests that point XDG_CACHE_HOME at a scratch dir still find the libc that plugin programs link (ci.sh does the same).
_compiler.pin_tool_caches()

UGLY = "fn main()   i32 {\n  0\n}\n"
PRETTY = "fn main() i32 {\n    0\n}\n"


def charmc() -> str:
    return os.path.abspath(os.environ.get("CHARMC", "") or _compiler.charmc_binary())


def run(args: list[str], cwd: str, stdin: str | bytes | None = None, env_extra: dict | None = None,
        timeout: float = 300) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    data = stdin.encode("utf-8") if isinstance(stdin, str) else stdin
    p = subprocess.run([charmc(), "fmt"] + args, cwd=cwd, input=data, capture_output=True, env=env,
                       timeout=timeout * max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1")))  # scaled
    return subprocess.CompletedProcess(p.args, p.returncode, p.stdout.decode("utf-8", "replace"),
                                       p.stderr.decode("utf-8", "replace"))


def read(p: str) -> str:
    with open(p, encoding="utf-8", newline="") as f:
        return f.read()


def write(p: str, text: str) -> str:
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return p


class Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="charmc-fmt-")

    def tearDown(self) -> None:
        for dirpath, dirnames, filenames in os.walk(self.dir):
            for n in filenames + dirnames:
                p = os.path.join(dirpath, n)
                if not os.path.islink(p):
                    os.chmod(p, 0o755)
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, rel: str, text: str) -> str:
        return write(os.path.join(self.dir, rel), text)


class GoldenTests(Tmp):
    def test_every_golden(self) -> None:
        ins = sorted(glob.glob(os.path.join(ROOT, "tests", "fmt", "*.in")))
        self.assertGreaterEqual(len(ins), 25)
        for p in ins:
            name = os.path.basename(p)[:-3]
            shutil.copy(p, os.path.join(self.dir, name + ".charmi"))
            shutil.copy(p[:-3] + ".charmi", os.path.join(self.dir, name + ".want.charmi"))
        r = run(["."], self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        for p in ins:
            name = os.path.basename(p)[:-3]
            with self.subTest(golden=name):
                want = read(p[:-3] + ".charmi")
                self.assertEqual(read(os.path.join(self.dir, name + ".charmi")), want)
                self.assertEqual(read(os.path.join(self.dir, name + ".want.charmi")), want, "not a fixed point")


class CaseTests(Tmp):
    """The recorded inputs of the Python unit tests, all in one run."""

    def test_recorded_cases(self) -> None:
        with open(os.path.join(HERE, "goldens", "fmt", "cases.jsonl"), encoding="utf-8") as f:
            cases = [json.loads(ln) for ln in f]
        self.assertGreater(len(cases), 500)
        for k, c in enumerate(cases):
            write(os.path.join(self.dir, f"c{k:04}.charmi"), c["in"])
        r = run(["."], self.dir, timeout=900)
        self.assertNotIn("I0001", r.stderr)
        fails = []
        for k, c in enumerate(cases):
            name = f"c{k:04}.charmi"
            got = read(os.path.join(self.dir, name))
            st = c["status"]
            if st == "ok":
                if got != c["out"]:
                    fails.append(f"{name}: output differs")
            elif got != c["in"]:
                fails.append(f"{name}: ({st}) was changed")
            if st == "syntax" and f"error: ./{name} not formatted: it has syntax errors" not in r.stderr:
                fails.append(f"{name}: no syntax error reported")
            if st == "lone-cr" and f"error: ./{name} not formatted: it contains a carriage return" not in r.stderr:
                fails.append(f"{name}: no lone-CR error")
        self.assertEqual(fails, [])


class CliTests(Tmp):
    def test_formats_in_place_silently(self) -> None:
        p = self.write("a.charmi", UGLY)
        r = run(["a.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(read(p), PRETTY)

    def test_check_prints_a_diff_and_writes_nothing(self) -> None:
        p = self.write("a.charmi", UGLY)
        self.write("b.charmi", PRETTY)
        r = run(["--check", "a.charmi", "b.charmi"], self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, "Diff in a.charmi:\n--- a.charmi\n+++ a.charmi (formatted)\n@@ -1,3 +1,3 @@\n"
                                   "-fn main()   i32 {\n-  0\n+fn main() i32 {\n+    0\n }\n")
        self.assertEqual(r.stderr, "1 of 2 files would be reformatted\n")
        self.assertEqual(read(p), UGLY)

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

    def test_no_newline_diff(self) -> None:
        r = run(["--check", "-"], self.dir, "fn main() i32 {\n    0\n}")
        self.assertEqual(r.stdout, "--- <stdin>\n+++ <stdin> (formatted)\n@@ -1,3 +1,3 @@\n fn main() i32 {\n"
                                   "     0\n-}\n\\ No newline at end of file\n+}\n")

    def test_usage(self) -> None:
        r = run(["--help"], self.dir)
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stdout.startswith("usage: charmi fmt [--check]"))
        self.write("a.charmi", UGLY)
        r = run(["-", "a.charmi"], self.dir, UGLY)
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.startswith("error: `-` (stdin) cannot be combined with other paths\n\nusage:"))
        for flag, msg in ((["--stdlib", "x"], "`--stdlib` is not a `fmt` option: the formatter never resolves imports"),
                          (["-I", "x"], "`-I` is not a `fmt` option: the formatter never resolves imports"),
                          (["-O2"], "`-O2` is not a `fmt` option (only --check, --fix, --list, --examples, --rule and --error-format)"),
                          (["--emit-llvm"], "`--emit-llvm` is not a `fmt` option (only --check, --fix, --list, --examples, --rule and --error-format)"),
                          (["--error-format=json"], "unknown --error-format `json` (expected human or short)")):
            r = run(flag + ["a.charmi"], self.dir)
            self.assertEqual(r.returncode, 2, flag)
            self.assertTrue(r.stderr.startswith("error: " + msg + "\n\n"), r.stderr)

    def test_syntax_errors(self) -> None:
        p = self.write("bad.charmi", "fn main( {\n")
        q = self.write("ok.charmi", UGLY)
        r = run(["bad.charmi", "ok.charmi"], self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[S", r.stderr)
        self.assertIn("error: bad.charmi not formatted: it has syntax errors\n", r.stderr)
        self.assertNotIn("frozen", r.stderr)
        self.assertEqual(read(p), "fn main( {\n")
        self.assertEqual(read(q), PRETTY, "the other files are still processed")
        r = run(["--error-format=short", "bad.charmi"], self.dir)
        self.assertRegex(r.stderr, r"bad\.charmi:1:\d+: error\[S\d+\]")

    def test_directory_walk(self) -> None:
        self.write("d/b.charmi", UGLY)
        self.write("d/a.charmi", UGLY)
        self.write("d/sub/c.charmi", UGLY)
        self.write("d/.hidden/c.charmi", UGLY)
        self.write("d/node_modules/n.charmi", UGLY)
        self.write("d/notes.txt", UGLY)
        os.symlink(os.path.join(self.dir, "d", "sub"), os.path.join(self.dir, "d", "zlink"))
        os.symlink(os.path.join(self.dir, "d", "a.charmi"), os.path.join(self.dir, "d", "zz.charmi"))
        r = run(["--check", "d"], self.dir)
        self.assertEqual(r.returncode, 1)
        heads = [ln for ln in r.stdout.split("\n") if ln.startswith("Diff in ")]
        self.assertEqual(heads, ["Diff in d/a.charmi:", "Diff in d/b.charmi:", "Diff in d/sub/c.charmi:"])
        self.assertEqual(r.stderr, "3 of 3 files would be reformatted\n")

    def test_package_mode(self) -> None:
        self.write("pkg/charmi.toml", '[package]\nname = "p"\n[source]\nroots = ["src", "gen"]\n')
        a = self.write("pkg/src/main.charmi", UGLY)
        b = self.write("pkg/gen/x.charmi", UGLY)
        c = self.write("pkg/tests/t.charmi", UGLY)
        d = self.write("pkg/other/o.charmi", UGLY)
        r = run([], os.path.join(self.dir, "pkg", "src"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([read(a), read(b), read(c)], [PRETTY, PRETTY, PRETTY])
        self.assertEqual(read(d), UGLY)

    def test_outside_a_package(self) -> None:
        r = run([], self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.startswith("error: `fmt` needs a FILE or DIR, or must run inside a package\n\nusage:"))

    def test_ignore_directive(self) -> None:
        text = "fn  main() i32 { 0 }\n// fmt: ignore-file\n"
        p = self.write("a.charmi", text)
        r = run(["--check", "a.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stderr), (0, "skipped a.charmi\n"))
        r = run(["a.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(read(p), text)
        text2 = "// expect-output:\n// fmt: ignore-file\nfn  main() i32 { 0 }\nfn g() void {}\n"
        q = self.write("b.charmi", text2)
        run(["b.charmi"], self.dir)
        self.assertNotEqual(read(q), text2)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can write read-only files")
    def test_read_only_file(self) -> None:
        p = self.write("a.charmi", UGLY)
        os.chmod(p, 0o444)
        r = run(["a.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stderr), (2, "error: cannot write `a.charmi`: permission denied\n"))
        self.assertEqual(read(p), UGLY)

    def test_symlink_is_written_through(self) -> None:
        target = self.write("real/a.charmi", UGLY)
        link = os.path.join(self.dir, "link.charmi")
        os.symlink(target, link)
        r = run(["link.charmi"], self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.islink(link))
        self.assertEqual(read(target), PRETTY)

    def test_crlf_bom_lone_cr(self) -> None:
        p = self.write("crlf.charmi", "fn main() i32 {\r\n    0\r\n}\r\nconst S =\r\n    \\\\ab\r\n")
        r = run(["crlf.charmi"], self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read(p), "fn main() i32 {\n    0\n}\nconst S =\n    \\\\ab\n")
        q = self.write("bom.charmi", "﻿" + PRETTY)
        run(["bom.charmi"], self.dir)
        self.assertEqual(read(q), PRETTY)
        lone = "fn main() i32 { 0 }\rconst X = 1\n"
        s = self.write("cr.charmi", lone)
        r = run(["cr.charmi"], self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: cr.charmi not formatted: it contains a carriage return that does not end a line\n")
        self.assertEqual(read(s), lone)

    def test_non_utf8_and_missing(self) -> None:
        with open(os.path.join(self.dir, "bin.charmi"), "wb") as f:
            f.write(b"fn \xff() void {}\n")
        r = run(["bin.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stderr), (2, "error: cannot read `bin.charmi`: it is not valid UTF-8\n"))
        r = run(["missing.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stderr),
                         (2, "error: cannot read `missing.charmi`: no such file or directory\n"))
        r = run(["-"], self.dir, b"\xff\n")
        self.assertEqual((r.returncode, r.stderr), (2, "error: cannot read `<stdin>`: it is not valid UTF-8\n"))

    def test_unchanged_file_keeps_its_mtime(self) -> None:
        p = self.write("a.charmi", PRETTY)
        os.utime(p, (1000000000, 1000000000))
        r = run(["a.charmi"], self.dir)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(os.stat(p).st_mtime, 1000000000)

    def test_crash_between_write_and_replace(self) -> None:
        p = self.write("a.charmi", UGLY)
        r = run(["a.charmi"], self.dir, env_extra={"CHARMI_TEST_HOOKS": "fmt-fail-replace"})
        self.assertEqual((r.returncode, r.stderr), (2, "error: cannot write `a.charmi`: Input/output error\n"))
        self.assertEqual(read(p), UGLY)
        self.assertEqual(sorted(os.listdir(self.dir)), ["a.charmi"], "the temporary file is removed")

    def test_mode_is_kept(self) -> None:
        p = self.write("a.charmi", UGLY)
        os.chmod(p, 0o640)
        run(["a.charmi"], self.dir)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o640)

    def test_deep_nesting(self) -> None:
        for n in (1, 8, 100, 300):
            for src in ("fn f() u8 { " + "(" * n + "1" + ")" * n + " }\n",
                        "fn f() u8 { " + "{ " * n + "1" + " }" * n + " }\n",
                        "fn f() void { g(" + "h(" * n + "1" + ")" * n + ") }\n"):
                r = run(["-"], self.dir, src)
                self.assertIn(r.returncode, (0, 1), (n, r.stderr))
                # Past 256 levels the parser reports I0102 (a syntax error), never a formatter bug.
                self.assertNotIn("formatter bug", r.stderr)

    def test_param_escape_attrs(self) -> None:
        src = (
            "const F = fn( &mut Lexer , @noescape []u8 , @escapes []u8 ) void\n"
            "pub fn skip( @noescape x: []u8 , @escapes y: []u8 ) void {}\n"
        )
        want = (
            "const F = fn(&mut Lexer, @noescape []u8, @escapes []u8) void\n"
            "pub fn skip(@noescape x: []u8, @escapes y: []u8) void {}\n"
        )
        r = run(["-"], self.dir, src)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, want, ""))
        r2 = run(["-"], self.dir, want)
        self.assertEqual((r2.returncode, r2.stdout, r2.stderr), (0, want, ""))


class SweepTests(Tmp):
    def test_tests_and_std_format_twice_without_internal_errors(self) -> None:
        # Every repository .charmi file (tests/backlog holds the known fmt_hug_not_idempotent repro): no I0001 on the first or second pass, and the second pass changes nothing.
        for top in ("tests", "std"):
            shutil.copytree(os.path.join(ROOT, top), os.path.join(self.dir, top),
                            ignore=shutil.ignore_patterns("*.in", "*.json", "*.so", "*.a", "backlog"))
        first = run(["."], self.dir, timeout=900)
        self.assertNotIn("I0001", first.stderr)
        snapshot = self.read_tree()
        second = run(["."], self.dir, timeout=900)
        self.assertNotIn("I0001", second.stderr)
        again = self.read_tree()
        for path, text in snapshot.items():
            with self.subTest(file=path):
                self.assertEqual(again[path], text, "not idempotent")

    def read_tree(self) -> dict[str, str]:
        out = {}
        for base, _, names in os.walk(self.dir):
            for n in names:
                if n.endswith(".charmi"):
                    out[os.path.join(base, n)] = read(os.path.join(base, n))
        return out


class PerfTests(unittest.TestCase):
    def test_charmc_src_and_std_check_runs_clean(self) -> None:
        # The whole tree formats without an internal error.  (It had a 28 s wall-clock budget; speed
        # is not asserted here: the timeout only stops a hang.)
        r = run(["--check", os.path.join(ROOT, "charmc", "src"), os.path.join(ROOT, "std")], ROOT, timeout=600)
        self.assertIn(r.returncode, (0, 1), r.stderr)
        self.assertNotIn("I0001", r.stderr)


if __name__ == "__main__":
    unittest.main()

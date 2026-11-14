"""`bench` blocks and `charmi bench` (phase 12i unit 2, D-2069..D-2071), from the outside.

Nothing here depends on how fast anything runs: the report's shape, the records and the
diagnostics are checked, never a time (benchrun.charmi's own tests check the statistics on
hand-written samples).

    uv run python -m unittest tests.charmc.test_bench   (CHARMC=path overrides the binary)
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

TIMEOUT = 300.0

MAIN = """import std.bench
import std.testing

pub fn main(env: Env) !void {
    env.finish()
    Ok()
}

fn sum(xs: []u64) u64 {
    var t: u64 = 0
    for x in xs { t = t +% x }
    t
}

test "sum adds" {
    testing.expect(sum(&[1u64, 2]) == 3)?
}

bench "sum" {
    let xs = [1u64, 2, 3, 4, 5, 6, 7, 8]
    measure { _ = bench.keep(sum(&xs)) }
}

bench "sum twice" {
    let xs = [1u64, 2, 3]
    measure {
        _ = bench.keep(sum(&xs))
        _ = bench.keep(sum(&xs))
    }
}
"""

LINE = re.compile(r'^bench main: "(sum|sum twice)" \.\.\. [0-9.]+ (ns|us|ms|s)/iter \(\+- [0-9.]+%, min [0-9.]+ '
                  r'(ns|us|ms|s), wall [0-9.]+ (ns|us|ms|s), [0-9.]+ allocs?, 3 samples\)$')

FAST = ["--samples", "3", "--time", "0.01"]


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


if not _available():
    raise unittest.SkipTest("no charmc built (uv run python tests/charmc/wasm_build.py)")


class TestBench(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="charmi-bench-")
        cls.pkg = os.path.join(cls.tmp, "b")
        os.makedirs(os.path.join(cls.pkg, "src"))
        with open(os.path.join(cls.pkg, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "b"\n')
        with open(os.path.join(cls.pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(MAIN)
        cls.env = dict(os.environ, HOME=cls.tmp, XDG_CACHE_HOME=os.path.join(cls.tmp, ".cache"))

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_cmd(self, *args: str, cwd: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([*_compiler.command(), *args], cwd=cwd or self.pkg, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def test_report(self) -> None:
        r = self.run_cmd("bench", *FAST)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual(len(lines), 2, r.stdout)
        for line in lines:
            self.assertRegex(line, LINE)
        self.assertNotIn("sum adds", r.stdout)
        self.assertNotIn("unoptimized", r.stderr)

    def test_test_skips_benches(self) -> None:
        r = self.run_cmd("test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('test main: "sum adds" ... ok\n', r.stdout)
        self.assertNotIn("bench", r.stdout)
        self.assertIn("1 passed", r.stdout)

    def test_filter_list_and_debug_warning(self) -> None:
        r = self.run_cmd("bench", "--list")
        self.assertEqual((r.returncode, r.stdout), (0, 'main: "sum"\nmain: "sum twice"\n\n2 benchmarks\n'))
        r = self.run_cmd("bench", *FAST, "--filter", "twice", "-O0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('bench main: "sum twice" ... ', r.stdout)
        self.assertNotIn('"sum" ...', r.stdout)
        self.assertIn("warning: timing an unoptimized build (-O0)", r.stderr)

    def test_json(self) -> None:
        r = self.run_cmd("bench", *FAST, "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        events = [json.loads(line) for line in r.stdout.splitlines()]
        benches = [e for e in events if e["type"] == "bench"]
        self.assertEqual([e["name"] for e in benches], ['main: "sum"', 'main: "sum twice"'])
        for e in benches:
            self.assertEqual(e["samples"], 3)
            self.assertGreaterEqual(e["median_ps"], e["min_ps"])
            for key in ("mad_ps", "wall_ps", "allocs_milli", "iters"):
                self.assertIsInstance(e[key], int)

    def test_save_and_compare(self) -> None:
        r = self.run_cmd("bench", *FAST, "--save", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        path = os.path.join(self.pkg, "target", "bench", "base.json")
        self.assertIn("saved to target/bench/base.json\n", r.stdout)
        with open(path, encoding="utf-8") as f:
            saved = [json.loads(line) for line in f]
        self.assertEqual(len(saved), 2)
        for rec in saved:
            self.assertTrue(rec["compiler"] and rec["target"] == "host", rec)
        r = self.run_cmd("bench", *FAST, "--compare", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for line in r.stdout.splitlines():
            self.assertRegex(line, r"samples\)  [+-][0-9.]+% (faster|slower|\(within the spread\))$")
        r = self.run_cmd("bench", "--compare", "nothing")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, "error: there are no saved results `nothing` (target/bench/nothing.json)\n"
                         "  = help: save them first: `charmi bench --save nothing`\n")
        r = self.run_cmd("bench", "--save", "../x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("invalid --save name `../x`", r.stderr)

    def test_misuse_diagnostics(self) -> None:
        d = os.path.join(self.tmp, "misuse")
        os.makedirs(d, exist_ok=True)
        f = os.path.join(d, "m.charmi")
        with open(f, "w", encoding="utf-8") as h:
            h.write('pub fn main() void {}\n\nbench "none" {\n    let x = 1\n}\n\n'
                    'bench "two" {\n    measure {}\n    measure {}\n}\n')
        r = self.run_cmd("check", "m.charmi", cwd=d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[S010]: bench `none` has no `measure { .. }` block\n", r.stderr)
        self.assertIn("nothing here is measured", r.stderr)
        self.assertIn("= help: put the code to time in `measure { .. }` inside the bench; the code before it is setup and runs once (decisions D-2069)", r.stderr)
        self.assertIn("error[S010]: a bench has one `measure { .. }` block\n", r.stderr)
        self.assertIn("= help: split it into two `bench` blocks, one per thing to time (decisions D-2069)", r.stderr)
        with open(f, "w", encoding="utf-8") as h:
            h.write('pub fn main() void {\n    bench "x" {}\n}\n')
        r = self.run_cmd("check", "m.charmi", cwd=d)
        self.assertIn("`bench` blocks are only allowed at module level", r.stderr)

    def write_pkg(self, name: str, body: str) -> str:
        d = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(d, "src"), exist_ok=True)
        with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "%s"\n' % name)
        with open(os.path.join(d, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("import std.bench\n\npub fn main() void {}\n\n" + body)
        return d

    def test_review_fixes(self) -> None:
        # The correctness review: `measure` as a variable / struct name, early exit, a loop around
        # `measure`, `--json` failure events, `--save` with `--filter` keeping the other records.
        d = self.write_pkg("rv", 'const measure_t = struct { x: u32 }\n\n'
                           'bench "var named measure" {\n    let measure = true\n'
                           '    if measure { }\n    measure { _ = bench.keep(u32, 1) }\n}\n\n'
                           'bench "left early" {\n    measure { break }\n}\n\n'
                           'bench "in a loop" {\n    for _ in 0u32..2 {\n        measure { _ = bench.keep(u32, 1) }\n    }\n}\n')
        r = self.run_cmd("bench", *FAST, cwd=d)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r'bench main: "var named measure" \.\.\. [0-9.]+ ns/iter')
        self.assertIn("it left its `measure { .. }` block early (a `break` or `return` inside it)", r.stdout)
        self.assertIn("its `measure { .. }` block ran more than once (is it inside a loop?)", r.stdout)
        self.assertIn("bench result: FAILED. 3 benchmarks run; 2 failed; 0 filtered out", r.stdout)
        r = self.run_cmd("bench", *FAST, "--json", "--filter", "early", cwd=d)
        ev = [json.loads(line) for line in r.stdout.splitlines()]
        self.assertEqual(ev[0]["result"], "failed")
        self.assertEqual(ev[0]["name"], 'main: "left early"')
        r = self.run_cmd("bench", *FAST, "--filter", "zzz", cwd=d)
        self.assertEqual(r.stdout, "no benchmark matched the filter (3 filtered out; `charmi bench --list` names them)\n")
        # A filtered save keeps the records it did not time; a failed run writes nothing new.
        self.assertEqual(self.run_cmd("bench", *FAST, "--filter", "var", "--save", "b", cwd=d).returncode, 0)
        path = os.path.join(d, "target", "bench", "b.json")
        before = open(path, encoding="utf-8").read()
        r = self.run_cmd("bench", *FAST, "--filter", "early", "--save", "b", cwd=d)
        self.assertIn("nothing saved to `b`: no benchmark was timed", r.stdout)
        self.assertEqual(open(path, encoding="utf-8").read(), before)

    def test_measure_outside_bench(self) -> None:
        d = os.path.join(self.tmp, "outside")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "m.charmi"), "w", encoding="utf-8") as h:
            h.write("pub fn main() void {\n    measure { let x = 1 }\n}\n")
        r = self.run_cmd("check", "m.charmi", cwd=d)
        self.assertIn("error[S010]: `measure { .. }` is the measured block of a `bench`\n", r.stderr)

    def test_no_benches(self) -> None:
        d = os.path.join(self.tmp, "none")
        os.makedirs(os.path.join(d, "src"), exist_ok=True)
        with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "none"\n')
        with open(os.path.join(d, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() void {}\n\ntest \"t\" {}\n")
        r = self.run_cmd("bench", cwd=d)
        self.assertEqual((r.returncode, r.stdout), (0, "no `bench` blocks to run\n"), r.stderr)

    def package_without_blocks(self, name: str) -> str:
        d = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(d, "src"), exist_ok=True)
        with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "%s"\n' % name)
        with open(os.path.join(d, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn main() void {}\n")
        return d

    def test_compare_with_a_missing_file_fails_before_the_build(self) -> None:
        d = self.package_without_blocks("cmp")
        r = self.run_cmd("bench", "--compare", "nothing", cwd=d)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, "error: there are no saved results `nothing` (target/bench/nothing.json)\n"
                         "  = help: save them first: `charmi bench --save nothing`\n")
        self.assertFalse(os.path.exists(os.path.join(d, "target", "dev")), "the build ran")
        self.assertFalse(os.path.exists(os.path.join(d, "target", "release")), "the build ran")

    def test_test_without_tests_says_so(self) -> None:
        d = self.package_without_blocks("none2")
        r = self.run_cmd("test", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no tests found\ntest result: ok. 0 passed; 0 failed; 0 filtered out\n", r.stdout)

    def test_test_with_only_benches_names_charmi_bench(self) -> None:
        # BN1 (D-2701): sema leaves the benches out of `charmi test`, but counts them; the second run is a
        # build cache hit, which must still know them.
        d = self.package_without_blocks("onlybench")
        with open(os.path.join(d, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(MAIN.replace(MAIN[MAIN.index('test "sum adds"'):MAIN.index('bench "sum"')], ""))
        note = "note: 2 `bench` blocks are not run by `charmi test`: `charmi bench` runs them\n"
        for run in ("compiled", "cached"):
            r = self.run_cmd("test", cwd=d)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("no tests found\ntest result: ok. 0 passed; 0 failed; 0 filtered out\n" + note, r.stdout, run)
        r = self.run_cmd("test", "--list", cwd=d)
        self.assertNotIn("bench", r.stdout)

    def test_fmt(self) -> None:
        d = os.path.join(self.tmp, "fmt")
        os.makedirs(d, exist_ok=True)
        f = os.path.join(d, "f.charmi")
        with open(f, "w", encoding="utf-8") as h:
            h.write('import std.bench\n\nbench   "x"{\n  let a=1\n  measure{ _ = bench.keep(a+1) }\n}\n')
        r = self.run_cmd("fmt", "f.charmi", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(f, encoding="utf-8") as h:
            self.assertEqual(h.read(), 'import std.bench\n\nbench "x" {\n    let a = 1\n'
                             '    measure { _ = bench.keep(a + 1) }\n}\n')

    def test_std_and_minecraft_benches(self) -> None:
        r = self.run_cmd("bench", *FAST, "--json",
                         "std/json.charmi", "std/json/write.charmi", "std/hash.charmi", "std/collections.charmi",
                         cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        names = [json.loads(ln)["name"] for ln in r.stdout.splitlines() if json.loads(ln).get("type") == "bench"]
        for expected in (
            'std.json: "parse 200 KB of records"',
            'std.json.write: "write 200 KB of records"',
            'std.hash: "crc32 of 64 KiB"',
            'std.hash: "sha256 of 64 KiB"',
            'std.hash: "fxhash of 64 KiB"',
            'std.hash: "sha1 of 64 KiB"',
            'std.hash: "md5 of 64 KiB"',
            'std.hash: "siphash24 of 64 KiB"',
            'std.collections: "List push 1000"',
            'std.collections: "List push 1000, reserved"',
            'std.collections: "Map insert and get 1000"',
        ):
            self.assertIn(expected, names)
        mc_dir = os.path.join(ROOT, "examples", "minecraft")
        r_list = self.run_cmd("bench", "--list", cwd=mc_dir)
        self.assertEqual(r_list.returncode, 0, r_list.stdout + r_list.stderr)
        for expected in (
            'mc.proto.codec: "encode LoginSuccess packet"',
            'mc.proto.codec: "dispatch HandshakeIn packet"',
            'mc.world.anvil: "compress flat chunk"',
            'mc.world.anvil: "decode flat chunk payload"',
        ):
            self.assertIn(expected, r_list.stdout)
        r_mc = self.run_cmd("bench", *FAST, "--filter", "HandshakeIn", "--json", cwd=mc_dir)
        self.assertEqual(r_mc.returncode, 0, r_mc.stdout + r_mc.stderr)
        mc_ev = [json.loads(ln) for ln in r_mc.stdout.splitlines() if json.loads(ln).get("type") == "bench"]
        self.assertEqual([e["name"] for e in mc_ev], ['mc.proto.codec: "dispatch HandshakeIn packet"'])

    def test_help(self) -> None:
        r = self.run_cmd("help", "bench")
        self.assertIn("usage: charmi bench [FILE...|DIR] [options]", r.stdout)
        self.assertIn("--save NAME writes the results to target/bench/NAME.json", r.stdout)
        r = self.run_cmd("help")
        self.assertIn("  bench            time its `bench` blocks", r.stdout)


if __name__ == "__main__":
    unittest.main()

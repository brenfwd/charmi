"""Fuzz testing runner, shrinking, corpus replay, and compiler frontend fuzz tests (phase 12j, D-2074..D-2081).

    uv run python -m unittest tests.charmc.test_fuzz   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import json
import os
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


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


if not _available():
    raise unittest.SkipTest("no charmc built (uv run python tests/charmc/wasm_build.py)")


def _make_pkg(parent: str, name: str, main_src: str, extra_toml: str = "") -> str:
    pkg = os.path.join(parent, name)
    os.makedirs(os.path.join(pkg, "src"), exist_ok=True)
    with open(os.path.join(pkg, "charmi.toml"), "w", encoding="utf-8") as f:
        f.write(f'[package]\nname = "{name}"\n{extra_toml}')
    with open(os.path.join(pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
        f.write(main_src)
    return pkg


class FuzzTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-fuzz-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = dict(os.environ, HOME=self.tmp, XDG_CACHE_HOME=os.path.join(self.tmp, ".cache"))

    def run_cli(self, pkg: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*_compiler.command(), *args],
            cwd=pkg,
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        )

    def test_tuple_array_tagged_enum_and_arbitrary_override(self) -> None:
        src = """import std.testing

const Msg = enum { Empty, Num(i16), Pair(u8, u8) }

const Fixed42 = struct {
    pub v: u8,

    pub fn arbitrary(_: &mut testing.Fuzz) Fixed42 {
        Fixed42 { v: 42 }
    }
}

fuzz "generates composite and custom arbitrary types" (
    pair: (u8, bool),
    arr: [3]u16,
    msg: Msg,
    custom: Fixed42,
) {
    testing.expect_eq(u8, 42, custom.v)?
    let _ = pair.0 +% arr[0].truncate(u8)
    match msg {
        Msg.Empty => {},
        Msg.Num(_) => {},
        Msg.Pair(_, _) => {},
    }
}
"""
        pkg = _make_pkg(self.tmp, "gen_types", src)
        r = self.run_cli(pkg, "fuzz", "--cases", "32", "--seed", "11")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("32 cases", r.stdout)

    def test_seed_reproducibility(self) -> None:
        src = """import std.testing

fuzz "repro" (n: u16, bs: []u8) {
    if n >= 50 and bs.len > 0 {
        return Err(testing.fail("hit"))
    }
}
"""
        pkg_a = _make_pkg(self.tmp, "repro_a", src)
        pkg_b = _make_pkg(self.tmp, "repro_b", src)
        ra = self.run_cli(pkg_a, "fuzz", "--cases", "512", "--seed", "12345")
        rb = self.run_cli(pkg_b, "fuzz", "--cases", "512", "--seed", "12345")
        self.assertEqual(ra.returncode, 1, ra.stdout + ra.stderr)
        self.assertEqual(rb.returncode, 1, rb.stdout + rb.stderr)
        self.assertIn("CHARMI_FUZZ_SEED=0x3039", ra.stdout)
        # Extract the failure detail lines to ensure both shrink identically.
        fail_a = [ln for ln in ra.stdout.splitlines() if "failed with " in ln]
        fail_b = [ln for ln in rb.stdout.splitlines() if "failed with " in ln]
        self.assertEqual(len(fail_a), 1, ra.stdout)
        self.assertEqual(fail_a, fail_b)

    def test_shrinking_and_corpus_save_and_replay_first(self) -> None:
        failing_src = """import std.testing

fuzz "threshold" (n: u16) {
    testing.expect(n < 100)?
}
"""
        pkg = _make_pkg(self.tmp, "corpus_pkg", failing_src)
        r1 = self.run_cli(pkg, "fuzz", "--cases", "512", "--seed", "7")
        self.assertEqual(r1.returncode, 1, r1.stdout + r1.stderr)
        self.assertIn("failed with n = 100 ", r1.stdout)

        corpus_root = os.path.join(pkg, "fuzz", "corpus")
        self.assertTrue(os.path.isdir(corpus_root), "fuzz/corpus should be created on failure")
        saved: list[str] = []
        for root, _, files in os.walk(corpus_root):
            for name in files:
                if name.endswith(".bin"):
                    saved.append(os.path.join(root, name))
        self.assertEqual(len(saved), 1, saved)
        with open(saved[0], "rb") as f:
            self.assertTrue(f.read().startswith(b"CHRMFUZ1"))

        # Even with --cases 1 and a seed that would otherwise pass on random input,
        # corpus replay runs first and immediately reproduces the failure.
        r2 = self.run_cli(pkg, "fuzz", "--cases", "1", "--seed", "99999")
        self.assertEqual(r2.returncode, 1, r2.stdout + r2.stderr)
        self.assertIn("failed with n = 100 ", r2.stdout)

        # Fixing the property should replay the saved corpus entry cleanly and pass.
        fixed_src = """import std.testing

fuzz "threshold" (n: u16) {
    let _ = n
}
"""
        with open(os.path.join(pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(fixed_src)
        r3 = self.run_cli(pkg, "fuzz", "--cases", "16", "--seed", "7")
        self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
        self.assertIn("17 cases", r3.stdout)
        self.assertIn("corpus 1", r3.stdout)

    def test_fuzz_list_filter_jobs_and_json(self) -> None:
        src = """import std.testing

test "unit one" {}

fuzz "target alpha" (x: u8) {
    testing.expect_eq(u8, x, x)?
}

fuzz "target beta" (y: bool) {
    testing.expect(y or not y)?
}
"""
        pkg = _make_pkg(self.tmp, "cli_pkg", src)

        # `charmi fuzz --list` excludes plain `test` blocks.
        rlist = self.run_cli(pkg, "fuzz", "--list")
        self.assertEqual(rlist.returncode, 0, rlist.stdout + rlist.stderr)
        self.assertIn("target alpha", rlist.stdout)
        self.assertIn("target beta", rlist.stdout)
        self.assertNotIn("unit one", rlist.stdout)

        # Positional NAME filters targets and -j 2 + --json emits structured fuzz events.
        rjson = self.run_cli(pkg, "fuzz", "alpha", "--cases", "25", "-j", "2", "--seed", "5", "--json")
        self.assertEqual(rjson.returncode, 0, rjson.stdout + rjson.stderr)
        events = [json.loads(line) for line in rjson.stdout.splitlines() if line.strip()]
        fuzz_events = [e for e in events if e.get("type") == "fuzz"]
        self.assertEqual(len(fuzz_events), 1, events)
        self.assertEqual(fuzz_events[0]["result"], "ok")
        self.assertEqual(fuzz_events[0]["cases"], 25)
        self.assertIn("cases_per_sec", fuzz_events[0])
        self.assertIn("corpus", fuzz_events[0])
        fin = [e for e in events if e.get("type") == "finished"]
        self.assertEqual(len(fin), 1, events)
        self.assertEqual(fin[0]["status"], "ok")

        # `charmi test --fuzz-cases N` also runs both test and fuzz blocks cleanly.
        rtest = self.run_cli(pkg, "test", "--fuzz-cases", "17", "--seed", "9")
        self.assertEqual(rtest.returncode, 0, rtest.stdout + rtest.stderr)
        self.assertIn("3 passed; 0 failed", rtest.stdout)

    def test_x0001_ungeneratable_type(self) -> None:
        src = """import std.testing

fuzz "bad result param" (r: u8!u8) {
    let _ = r
}
"""
        pkg = _make_pkg(self.tmp, "bad_x0001", src)
        r = self.run_cli(pkg, "fuzz", "--no-run")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("X0001", r.stderr)

    def test_charmc_lexer_parser_fuzz_never_panics(self) -> None:
        src = """import diagnostics.Abort
import diagnostics.Diagnostics
import frontend.ast.Ast
import frontend.lexer
import frontend.lexer.token_list.TokenArena
import frontend.parser
import std.heap
import std.mem
import std.testing

fn fuzz_parse_one(raw: []u8) Abort!void {
    let alloc = heap.page()
    var ds = Diagnostics.init(alloc)
    defer ds.deinit()
    var tk = TokenArena.init(alloc)
    defer tk.deinit()
    let fid = ds.add_file_bytes("fuzz.charmi", raw)?
    let before = ds.error_count()
    let toks = lexer.lex(&mut ds, &mut tk, fid)?
    let owned_ds = mem.replace(&mut ds, Diagnostics.init(alloc))
    let owned_tk = mem.replace(&mut tk, TokenArena.init(alloc))
    var p = parser.init(Ast.init(alloc), owned_ds, owned_tk, fid, toks, 64)?
    let _ = parser.parse(&mut p, before)
    p.done().deinit()
    Ok()
}

fuzz "charmc lexer and parser never panic" (raw: []u8) {
    _ = fuzz_parse_one(raw)
}
"""
        pkg = _make_pkg(self.tmp, "parser_fuzz", src, extra_toml='main-stack = "64M"\n')
        charmc_src = os.path.join(ROOT, "charmc", "src")
        r = self.run_cli(pkg, "fuzz", "--cases", "64", "--seed", "42", "-I", charmc_src)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("64 cases", r.stdout)


if __name__ == "__main__":
    unittest.main()

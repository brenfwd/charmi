"""Phase 11i (D-1680): a 23-arm keyword `match` on a byte slice is not slower than the `mem.eql` if-chain it
replaces (CPU time of the compiled program at -O2, best of three, so a loaded host does not fail it)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from tests import compiler
from tests.procs import performance

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROGRAM = """\
import std.mem

const WORDS: [28][]u8 = ["fn", "let", "var", "const", "pub", "import", "struct", "enum", "match", "if", "else", "while", "for", "loop", "return", "break", "continue", "defer", "errdefer", "comptime", "linear", "test", "as", "name", "x", "returns", "fnord", "matcher"]

fn kw_match(s: []u8) u32 {
    match s {
        "fn" => 0,
        "let" => 1,
        "var" => 2,
        "const" => 3,
        "pub" => 4,
        "import" => 5,
        "struct" => 6,
        "enum" => 7,
        "match" => 8,
        "if" => 9,
        "else" => 10,
        "while" => 11,
        "for" => 12,
        "loop" => 13,
        "return" => 14,
        "break" => 15,
        "continue" => 16,
        "defer" => 17,
        "errdefer" => 18,
        "comptime" => 19,
        "linear" => 20,
        "test" => 21,
        "as" => 22,
        _ => 99,
    }
}

fn kw_eql(s: []u8) u32 {
    if mem.eql(u8, s, "fn") { return 0 }
    if mem.eql(u8, s, "let") { return 1 }
    if mem.eql(u8, s, "var") { return 2 }
    if mem.eql(u8, s, "const") { return 3 }
    if mem.eql(u8, s, "pub") { return 4 }
    if mem.eql(u8, s, "import") { return 5 }
    if mem.eql(u8, s, "struct") { return 6 }
    if mem.eql(u8, s, "enum") { return 7 }
    if mem.eql(u8, s, "match") { return 8 }
    if mem.eql(u8, s, "if") { return 9 }
    if mem.eql(u8, s, "else") { return 10 }
    if mem.eql(u8, s, "while") { return 11 }
    if mem.eql(u8, s, "for") { return 12 }
    if mem.eql(u8, s, "loop") { return 13 }
    if mem.eql(u8, s, "return") { return 14 }
    if mem.eql(u8, s, "break") { return 15 }
    if mem.eql(u8, s, "continue") { return 16 }
    if mem.eql(u8, s, "defer") { return 17 }
    if mem.eql(u8, s, "errdefer") { return 18 }
    if mem.eql(u8, s, "comptime") { return 19 }
    if mem.eql(u8, s, "linear") { return 20 }
    if mem.eql(u8, s, "test") { return 21 }
    if mem.eql(u8, s, "as") { return 22 }
    99
}

pub fn main() i32 {
    var sum: u64 = 0
    var round: u32 = 0
    while round < 400000 {
        for w in &WORDS { sum = sum +% (MODE(w) as u64) }
        round = round +% 1
    }
    if sum % 7 == 8 { 1 } else { 0 }
}
"""


class StringMatchPerf(unittest.TestCase):

    @performance
    def test_keyword_match_is_not_slower_than_eql_chain(self) -> None:
        tmp = tempfile.mkdtemp(prefix="charmi-matchstr-")
        self.addCleanup(shutil.rmtree, tmp, True)
        times = {}
        for mode in ("kw_match", "kw_eql"):
            src = os.path.join(tmp, mode + ".charmi")
            with open(src, "w", encoding="utf-8") as fh:
                fh.write(PROGRAM.replace("MODE", mode))
            exe = os.path.join(tmp, mode)
            r = subprocess.run([*compiler.command(), "build", src, "-O2", "-o", exe], cwd=ROOT,
                               capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stderr)
            best = None
            for _ in range(3):
                before = os.times()
                r = subprocess.run([exe], capture_output=True, text=True, timeout=120)
                after = os.times()
                self.assertEqual(r.returncode, 0, r.stderr)
                t = (after.children_user - before.children_user) + (after.children_system - before.children_system)
                best = t if best is None else min(best, t)
            times[mode] = best
        # the same comparisons in the same order: allow timer noise only
        self.assertLessEqual(times["kw_match"], times["kw_eql"] * 1.1 + 0.05, times)


if __name__ == "__main__":
    unittest.main()

"""Before/after pairs through `charmc fix` (phase 11aa item 7, D-2279): a linear struct holding a
`Map` of linear values gets its `deinit` generated (drained) and its `defer` added in one fix, a
value live at an early `?` return, at a `break` and in a loop body gets `defer`; the fixed file
then passes `charmc check`."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402

BEFORE = """\
import std.collections.Map
import std.mem

const E = enum { Bad }

const Msg = linear struct {
    id: u32,
}

const Hub = linear struct {
    name: u32,
    by_id: Map(u32, Msg),
}

const Conn = linear struct {
    fd: i32,
    pub fn close(self: Self) void { let Conn { fd: _ } = self }
}

fn open(fd: i32) Conn { Conn { fd: fd } }

fn check(ok: bool) E!u32 { if ok { Ok(1) } else { Err(E.Bad) } }

fn early(ok: bool) E!u32 {
    let c = open(1)
    let n = check(ok)?
    Ok(n)
}

fn looped(n: u32) u32 {
    var total: u32 = 0
    var i: u32 = 0
    while i < n {
        let c = open(2)
        if i == 3 { break }
        total = total +% 1
        i = i +% 1
    }
    total
}

fn hub(a: mem.Allocator) void {
    let h = Hub { name: 1, by_id: Map(u32, Msg).init(a) }
}

pub fn main() void {}
"""


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([compiler.charmc_binary(), *args], capture_output=True, text=True, timeout=300)


class FixPairsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "pairs.charmi")
        with open(self.path, "w") as f:
            f.write(BEFORE)

    def tearDown(self) -> None:
        self.dir.cleanup()

    def test_dry_run_diff_shows_each_pair(self):
        r = run("fix", "--dry-run", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("+    defer c.close()", r.stdout)
        self.assertEqual(r.stdout.count("defer c.close()"), 2, r.stdout)
        self.assertIn("would apply", r.stderr)
        with open(self.path) as f:
            self.assertEqual(f.read(), BEFORE)

    def test_fixed_file_checks_clean_for_the_applied_fixes(self):
        r = run("fix", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.path) as f:
            after = f.read()
        self.assertIn("    let c = open(1)\n    defer c.close()\n    let n = check(ok)?\n", after)
        self.assertIn("        let c = open(2)\n        defer c.close()\n        if i == 3 { break }\n", after)
        self.assertIn("        for (_, v) in by_id.drain() { v.deinit() } |> _.free_empty()\n", after)
        self.assertIn("    defer h.deinit()\n", after)
        check = run("check", self.path)
        self.assertEqual(check.returncode, 0, check.stderr)


if __name__ == "__main__":
    unittest.main()

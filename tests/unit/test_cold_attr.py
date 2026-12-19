"""`@cold` (spec 8.3): LLVM `cold` + `noinline`, so a tiny rarely-called function stays out of line at -O2
and its hot caller stays small (perf F1: `List.reserve`'s growth path).  IR shape only, no timing.

Run: ``./x q test tests.unit.test_cold_attr``
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROGRAM = """\
import std.collections.List

@cold
fn rare(x: u64) u64 { x *% 3 }

fn often(x: u64) u64 { x +% 1 }

pub fn main(env: Env) !void {
    defer env.finish()
    var xs = List(u64).init(env.allocator())
    defer xs.deinit()
    var t: u64 = 0
    for i in 0..100 {
        t = if i % 50 == 49 { rare(t) } else { often(t) }
        xs.push(t)?
    }
    if xs.len() != 100 { return Err(error.Wrong) }
}
"""


def defines(ll: str) -> dict[str, str]:
    """Each defined function's attributes (groups `#N` expanded), keyed by its Charmi name's last segment."""
    groups = dict(re.findall(r"^attributes (#\d+) = \{(.*)\}$", ll, re.M))
    out = {}
    for line in ll.splitlines():
        m = re.match(r'define [^@]*@"?([^"(]*)"?\(.*\)(.*)$', line)
        if m:
            attrs = " ".join(groups.get(w, w) for w in m.group(2).split())
            out[m.group(1).rsplit(".", 1)[-1]] = attrs
    return out


class ColdAttrTests(unittest.TestCase):
    def setUp(self) -> None:
        compiler.skip_without_charmi(self)
        self.tmp = tempfile.mkdtemp(prefix="charmi-cold-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def build(self, level: str) -> str:
        src = os.path.join(self.tmp, "cold.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(PROGRAM)
        exe = os.path.join(self.tmp, "cold" + level)
        proc = subprocess.run(compiler.command() + ["build", src, "-" + level, "-o", exe, "--emit-llvm=" + exe + ".ll",
                                                    "--error-format=short"],
                              cwd=ROOT, capture_output=True, text=True, timeout=600)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(subprocess.run([exe], capture_output=True, timeout=30).returncode, 0)
        with open(exe + ".ll", encoding="utf-8") as f:
            return f.read()

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_cold_function_is_cold_and_noinline(self):
        fns = defines(self.build("O0"))
        self.assertIn("rare", fns)
        self.assertIn("cold", fns["rare"].split())
        self.assertIn("noinline", fns["rare"].split())
        self.assertNotIn("cold", fns["often"].split())


if __name__ == "__main__":
    unittest.main()

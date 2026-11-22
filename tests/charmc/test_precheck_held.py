"""The generic pre-check's error expressions keep their operands (`sema.expr.keep_error_operands`): finding the
operands no other expression holds scans the expressions made while checking the error expression and the
functions made meanwhile, never every function of the program.  The test counts that work (``precheck_held_scans``
in the ``CHARMI_PHASE_TIMES`` line), never time.

    uv run python -m unittest tests.charmc.test_precheck_held   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_charmi_cmd import CharmiTest, TIMEOUT  # noqa: E402

# `val_of(f)` (`F.result`) has no type in the pre-check: `+%` becomes an error expression that keeps `eat(t)`.
GENERIC = """const Tok = linear struct { n: u32 }

fn eat(t: Tok) u32 {
    let Tok { n } = t
    n
}

fn val_of(comptime F: type, f: &F) F.result { f.get() }

pub fn keeps(comptime F: type, f: &F) u32 {
    let t = Tok { n: 0 }
    eat(t) +% val_of(f)
}

pub fn main() void {}
"""

FILLER = """
fn filler_{k}(x: u32) u32 {{
    x +% {k}
}}
"""


class PrecheckHeldTest(CharmiTest):
    def scans(self, fillers: int) -> int:
        """The held-check scans of `keeps`' pre-check in a program with `fillers` other functions."""
        src = os.path.join(self.work, "main.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(GENERIC + "".join(FILLER.format(k=k) for k in range(fillers)))
        phase = os.path.join(self.tmp, "phase.jsonl")
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["CHARMI_PHASE_TIMES"] = phase
        r = subprocess.run([*_compiler.command(), "check", src], cwd=self.work, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(phase) as f:
            lines = f.read().splitlines()
        os.remove(phase)
        return sum(json.loads(line).get("counters", {}).get("precheck_held_scans", 0) for line in lines)

    def test_scans_do_not_grow_with_the_program(self) -> None:
        small = self.scans(0)
        self.assertGreater(small, 0)
        self.assertEqual(self.scans(100), small)
        self.assertEqual(self.scans(1000), small)


if __name__ == "__main__":
    unittest.main()

"""The front end's memory on examples/minecraft stays bounded (memregress, 2026-11-11).

`charmi check` of the Minecraft server once took 3.7 GB (allocator peak 5.1 GiB, against 0.6 GB before it moved onto
std.wire): every comptime body checked alone (`lower.lower_for_checks`) built the check-only `match` of every error
widening of the whole program, so checking grew with (comptime bodies) x (widens).  It now widens that body's own
(`lower.widen_body`).  The bound is the allocator's peak (`CHARMI_MEM_STATS`), which does not depend on the host's
load; the cache is off so the front end really runs.
"""

from __future__ import annotations

import os
import re
import subprocess
import unittest

from tests.unit.gaps import gap
from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MINECRAFT = os.path.join(ROOT, "examples", "minecraft")

# About 230 MiB at the fix; 5,117 MiB before it.
PEAK_MIB_MAX = 1024

STAT = re.compile(r"^charmi mem: (\S+) live (\d+) MiB, peak (\d+) MiB$", re.M)


class MinecraftCheckMemory(unittest.TestCase):

    @gap("compiler/src/sema/TODO.md", "not implemented: or_dispose of a generic type")
    def test_minecraft_check_peak_is_bounded(self) -> None:
        env = dict(os.environ, CHARMI_MEM_STATS="1", CHARMI_NO_CACHE="1")
        r = subprocess.run([*compiler.command(), "check", "src/main.charmi"], cwd=MINECRAFT, env=env,
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stderr)
        stages = {m.group(1): int(m.group(3)) for m in STAT.finditer(r.stderr)}
        self.assertIn("sema", stages, r.stderr)
        peak = max(stages.values())
        self.assertLess(peak, PEAK_MIB_MAX,
                        f"charmi check examples/minecraft peaked at {peak} MiB (stages: {stages}); "
                        "a front-end pass grew superlinearly (see this file's docstring)")


if __name__ == "__main__":
    unittest.main()

"""`CHARMI_PHASE_TIMES` (BC8): a `total` stage, `-` for a table on stderr, and the variable named in `--help`."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

MAIN = "pub fn main() i32 { 0 }\n"


class PhaseTimesTests(unittest.TestCase):
    def check(self, times: str) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "a.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(MAIN)
            env = dict(os.environ, CHARMI_PHASE_TIMES=times, CHARMI_NO_CACHE="1")
            return subprocess.run([*compiler.command(), "check", src], env=env, capture_output=True, text=True,
                                  timeout=120)

    @gap("compiler/src/cli/TODO.md", "`--timings` names (phases, build hits, CHARMI_PHASE_TIMES)")
    def test_a_file_gets_a_total_stage(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "times.json")
            self.check(out)
            with open(out, encoding="utf-8") as f:
                line = json.loads(f.readline())
        self.assertIn("total", line["stages"])
        self.assertGreaterEqual(line["stages"]["total"], line["stages"]["stage_sema"])

    @gap("compiler/src/cli/TODO.md", "`--timings` names (phases, build hits, CHARMI_PHASE_TIMES)")
    def test_a_build_cache_hit_times_its_replay(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "a.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(MAIN)
            env = dict(os.environ, CHARMI_PHASE_TIMES="-", XDG_CACHE_HOME=os.path.join(d, "cache"))
            argv = [*compiler.command(), "build", src, "-o", os.path.join(d, "a.bin")]
            subprocess.run(argv, env=env, capture_output=True, text=True, timeout=300, check=True)
            hit = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=300, check=True)
        self.assertIn("build_hits", hit.stderr)
        self.assertRegex(hit.stderr, r"(?m)^  stage_cache_replay +\d+\.\d{3} ms$")

    @gap("compiler/src/cli/TODO.md", "`--timings` names (phases, build hits, CHARMI_PHASE_TIMES)")
    def test_dash_prints_a_table_on_stderr(self):
        r = self.check("-")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("charmi phases:", r.stderr)
        self.assertRegex(r.stderr, r"(?m)^  total +\d+\.\d{3} ms$")
        self.assertNotIn("{", r.stderr)
        self.assertEqual(r.stdout, "")

    @gap("compiler/src/cli/TODO.md", "`--timings` names (phases, build hits, CHARMI_PHASE_TIMES)")
    def test_help_names_the_variable(self):
        # Documented under `charmi help build` (the top-level overview stays under 40 lines).
        r = subprocess.run([*compiler.command(), "help", "build"], capture_output=True, text=True, timeout=60)
        self.assertIn("CHARMI_PHASE_TIMES", r.stdout)


if __name__ == "__main__":
    unittest.main()

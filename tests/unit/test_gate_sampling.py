"""The train's sampled gate (`./ci.sh --sample`, tests/run_tests.py --sample-seed): deterministic per seed, every
variant still covered, a different seed picks different work, master-ci runs unsampled."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import run_tests  # noqa: E402

SETS = [["-O2"], ["-Os"], ["-g"], ["-O2", "-g"], ["-Os", "-g"]]
NAMES = [f"run/case_{n:03d}" for n in range(400)]


class SampleTests(unittest.TestCase):
    def test_deterministic_per_seed(self) -> None:
        a = [run_tests.sample_variants(n, SETS, "tree1") for n in NAMES]
        self.assertEqual(a, [run_tests.sample_variants(n, SETS, "tree1") for n in NAMES])
        self.assertNotEqual(a, [run_tests.sample_variants(n, SETS, "tree2") for n in NAMES])

    def test_every_case_builds_and_every_set_is_covered(self) -> None:
        got = [run_tests.sample_variants(n, SETS, "tree1") for n in NAMES]
        self.assertTrue(all(len(g) >= 1 for g in got))
        for s in SETS:
            self.assertGreater(sum(1 for g in got if s in g), len(NAMES) // 10, s)
        work = sum(len(g) for g in got)
        self.assertLess(work, len(NAMES) * len(SETS) // 2)

    def test_cache_smoke_rotates_with_the_seed(self) -> None:
        tests_dir = os.path.join(ROOT, "tests")
        cases = [run_tests.TestCase("run", os.path.join(tests_dir, f"{n}.charmi"), tests_dir) for n in NAMES]
        names = lambda seed: [c.name for c in run_tests.select_cache_smoke(cases, seed)]  # noqa: E731
        self.assertEqual(names("tree1"), names("tree1"))
        self.assertNotEqual(names("tree1"), names("tree2"))
        self.assertEqual(len(names("tree1")), len(names("")))
        self.assertEqual(run_tests.sample_hash("", "x"), run_tests.zlib.crc32(b"x"))  # unseeded picks are unchanged

    def test_ci_sh_and_gate_wiring(self) -> None:
        def read(p: str) -> str:
            with open(os.path.join(ROOT, p), encoding="utf-8") as f:
                return f.read()
        ci, gate, master = read("ci.sh"), read("tools/coord/gate.sh"), read("tools/master_ci.sh")
        self.assertIn("--sample-seed=$sample_seed", ci)
        self.assertIn('main="./ci.sh$aff$npf$smp"', gate)
        self.assertNotIn("--sample", master)  # master-ci keeps the full, unsampled tier


if __name__ == "__main__":
    unittest.main()

"""`charmi build` frees each function's lowering and machine code once they are in the object.

A program of a thousand functions once kept all of them to the end: its build took 120 MB more than its check, which
runs the same analyses.  The peaks are the children's ru_maxrss, a count, not a timing.
"""

from __future__ import annotations

import os
import tempfile
import unittest

from tests.unit.test_testing import peak_rss_kb

FUNCTIONS = 1000
BRANCHES = 40
# What a build may take over a check: about 25 MB with each function's code freed, 120 MB without.
OVER_CHECK_KB = 70 * 1024


def program() -> str:
    parts = []
    for n in range(FUNCTIONS):
        body = "".join(f"    if a % {k + 2} == 0 {{ total +%= b ^ {k} }} else {{ total +%= a / {k + 3} }}\n"
                       for k in range(BRANCHES))
        parts.append(f"fn step_{n}(a: u32, b: u32) u32 {{\n    var total = a\n{body}    total\n}}\n")
    calls = "".join(f"    sum +%= step_{n}(sum, {n})\n" for n in range(FUNCTIONS))
    return "".join(parts) + f"pub fn main() i32 {{\n    var sum: u32 = 1\n{calls}    if sum == 7 {{ 1 }} else {{ 0 }}\n}}\n"


class BuildMemory(unittest.TestCase):
    def test_a_build_takes_little_more_than_a_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-build-memory-") as work:
            path = os.path.join(work, "many.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(program())
            peaks = []
            for args in (["check", "--no-cache", path], ["build", "--no-cache", path, "-o", os.path.join(work, "many")]):
                status, peak, said = peak_rss_kb(args)
                self.assertEqual(status, 0, said)
                peaks.append(peak)
        check, build = peaks
        self.assertLess(build, check + OVER_CHECK_KB, f"check {check} KB, build {build} KB")


if __name__ == "__main__":
    unittest.main()

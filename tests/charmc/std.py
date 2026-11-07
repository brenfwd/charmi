"""``charmc test std`` against ``charmi0 test std`` at -O0 (phase 8b,
decisions D-485): the standard library's `test` blocks under both
compilers, compared like any harness case.  charmc runs `test` once 8x
ports it (testrun.py's slice in tests/charmc/port_map.txt); until then this
prints why it is skipped and exits 0.

    uv run python tests/charmc/std.py [--compiler charmc|CMD]
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness  # noqa: E402

TEST_SLICE = "8x"  # testrun.run_tests


def main(argv: list[str]) -> int:
    compiler = "charmc"
    if len(argv) == 2 and argv[0] == "--compiler":
        compiler = argv[1]
    elif len(argv) != 0:
        print("usage: std.py [--compiler charmc|CMD]", file=sys.stderr)
        return 2
    if TEST_SLICE not in harness.done_slices():
        print(f"std: skipped: charmc ports `test` in {TEST_SLICE} (charmc/PORTED.md lists "
              f"{', '.join(sorted(harness.done_slices())) or 'nothing'})")
        return 0
    cmd = harness.resolve_compiler(compiler)
    ref = harness.Reference(use_cache=False)
    try:
        want, _ = ref.run(["test", "std", "-O0"], harness.ROOT, False)
    finally:
        ref.close()
    got = harness.run_under_test(cmd, ["test", "std", "-O0"], harness.ROOT, 1800.0)
    diff = harness.compare(want, got)
    if diff != "":
        print(f"std: FAIL: {diff}")
        return 1
    print("std: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

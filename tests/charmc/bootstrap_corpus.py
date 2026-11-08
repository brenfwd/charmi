"""The corpus under a bootstrap stage's charmc (phase 8z item 2; ci.sh
--bootstrap): tests/run, tests/reject and tests/test through
`tests/run_tests.py --compiler CHARMC`, which counts the cases of
tests/known_failures.txt as known failures (D-1374) and fails on any other
failure, and on a listed case that passes.

    uv run python tests/charmc/bootstrap_corpus.py CHARMC
"""

from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    charmc = os.path.abspath(argv[0])
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "run_tests.py"), "--compiler", charmc,
                        "-k", "run/", "-k", "reject/", "-k", "test/"], cwd=ROOT, capture_output=True, text=True)
    lines = p.stdout.split("\n")
    summary = [x for x in lines if " passed, " in x]
    if not summary:
        sys.stdout.write(p.stdout + p.stderr)
        print("bootstrap_corpus: run_tests.py printed no summary (a crash?)")
        return 1
    for x in lines:
        if x.startswith("FAIL ") or x.startswith("TEST BUG"):
            print("  " + x)
    print("bootstrap_corpus: " + summary[-1].strip())
    return p.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

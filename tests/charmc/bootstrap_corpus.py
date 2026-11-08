"""The corpus under a bootstrap stage's charmc (phase 8z item 2; ci.sh
--bootstrap): tests/run, tests/reject and tests/test through
`tests/run_tests.py --compiler CHARMC`, whose failures must be exactly the
cases listed in tests/charmc/bootstrap_known_failures.txt (the cases charmc
does not pass yet, the same for charmc1 and charmc2).  A new failure fails;
a listed case that now passes fails too, so the list only shrinks.

    uv run python tests/charmc/bootstrap_corpus.py CHARMC [--update]
"""

from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
KNOWN = os.path.join(HERE, "bootstrap_known_failures.txt")


def main(argv: list[str]) -> int:
    if len(argv) < 1:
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
    failed = sorted(x.split()[1] for x in lines if x.startswith("FAIL "))
    if "--update" in argv:
        with open(KNOWN, "w") as f:
            f.write("".join(x + "\n" for x in failed))
        print(f"bootstrap_corpus: wrote {len(failed)} cases")
        return 0
    with open(KNOWN) as f:
        known = sorted(x.strip() for x in f if x.strip())
    new = [x for x in failed if x not in known]
    fixed = [x for x in known if x not in failed]
    print("bootstrap_corpus: " + summary[-1].strip())
    for x in new:
        print(f"  new failure: {x}")
    for x in fixed:
        print(f"  now passes (remove it from bootstrap_known_failures.txt): {x}")
    return 1 if new or fixed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

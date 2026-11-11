#!/usr/bin/env python3
"""The `charmc-build` stage: HEAD's charmc from the bootstrap chain (scripts/bootstrap_chain.sh, D-1374), cached in
build/chain/head/<hash>/charmc.  `uv run python tests/charmc/build.py` prints its path.  tests/compiler.py finds the
same binary, `$CHARMC` overrides it."""

from __future__ import annotations

import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from tests import compiler  # noqa: E402

BUILD_TIMEOUT = 3600 * max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1"))  # scaled (D-1478)


def main() -> int:
    t0 = time.monotonic()
    p = subprocess.run(["sh", os.path.join(ROOT, "scripts", "bootstrap_chain.sh")], cwd=ROOT, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=BUILD_TIMEOUT)
    sys.stdout.write(p.stdout)
    sys.stderr.write(p.stderr)
    out = compiler.charmc_binary()
    if p.returncode != 0 or not os.path.isfile(out):
        print(f"charmc-build: FAIL: the bootstrap chain exited with {p.returncode}", file=sys.stderr)
        return 1
    print(f"charmc-build: chain: {os.path.relpath(out, ROOT)} ({time.monotonic() - t0:.1f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

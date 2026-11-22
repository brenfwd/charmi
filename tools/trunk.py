"""The trunk's name: the one branch every lane lands on.  The value is the single line of tools/TRUNK.

Python imports TRUNK / ORIGIN_TRUNK; shell reads `$(cat tools/TRUNK)` (tools/coord/lib.sh sets TRUNK and
ORIGIN_TRUNK); `python3 tools/trunk.py [--remote]` prints it.  tests/unit/test_trunk_const.py fails on a trunk name
written anywhere else.
"""

from __future__ import annotations

import os
import sys

TRUNK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "TRUNK")


def _read() -> str:
    with open(TRUNK_FILE, encoding="utf-8") as f:
        return f.read().strip()


TRUNK = _read()
ORIGIN_TRUNK = f"origin/{TRUNK}"

if __name__ == "__main__":
    print(ORIGIN_TRUNK if "--remote" in sys.argv[1:] else TRUNK)

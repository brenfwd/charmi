"""Sweep the seeds of the build cache's differential fuzzer (phase 7c, decisions
D-440): more seeds than tests/unit/test_incremental.py's ``FuzzTests`` runs.

    uv run python tests/perf/incremental_fuzz.py [--seeds A..B] [--steps N] [--only ast,check,obj]

Defaults: seeds 0..9, 30 steps each (about 20 s per seed).  Exits 1 if a seed
shows a compile with a warm cache that differs from the same compile with the
cache off.  ``--only ast,check,obj`` keeps the ``build`` namespace off, so
every warm compile runs the front end and takes the CIR checkers' results
from ``check`` (D-446).  See tests/incremental_fuzz.py.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import incremental_fuzz  # noqa: E402

if __name__ == "__main__":
    argv = sys.argv[1:]
    if "--seeds" not in argv:
        argv = ["--seeds", "0..9"] + argv
    sys.exit(incremental_fuzz.main(argv))

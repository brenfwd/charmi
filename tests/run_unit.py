#!/usr/bin/env python3
"""Run the unit tests (tests/unit) in parallel: the land gate's `unit` stage.

Usage (from the repo root)::

    uv run python tests/run_unit.py [-v] [-j N]

As tests/run_lsp.py does for tests/lsp: every module is a unittest process of its own, ``-j`` at a time (default
``CHARMI_UNIT_JOBS``, else min(8, CPUs/2)), the longest first.  The output is the failing modules' output and then
unittest's summary for the whole run.  Exit status: 0 if every test passed, 1 otherwise.
"""

from __future__ import annotations

import argparse
import sys

import run_tests as rt
from corpus_runner.shards import run_unit_tests


def main(argv: list[str]) -> int:
    rt.use_private_tmp("run-unit-")
    ap = argparse.ArgumentParser(description="Run tests/unit in parallel shards.")
    ap.add_argument("-v", "--verbose", action="store_true", help="print every module's output")
    ap.add_argument("-j", "--jobs", type=int, default=0,
                    help="parallel unittest processes (default: CHARMI_UNIT_JOBS or min(8, CPUs/2))")
    args = ap.parse_args(argv)
    ok, text = run_unit_tests(args.verbose, args.jobs)
    print(text, end="")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

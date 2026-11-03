#!/usr/bin/env python3
"""Run the language server tests (tests/lsp, docs/lsp.md) in parallel.

Usage (from the repo root)::

    uv run python tests/run_lsp.py [-v] [-j N]

Equivalent to ``python -m unittest discover -s tests/lsp -t .``, but every
``tests/lsp/test*.py`` module runs as its own unittest process, ``-j`` at a
time (default ``CHARMI_LSP_JOBS``, else min(8, CPUs/2)), the longest modules
first, each with its own TMPDIR.  The output is the failing modules' output
(every module's with ``-v``) and then unittest's summary for the whole run::

    Ran N tests in Xs

    OK

(or ``FAILED (failures=F, errors=E)``).  Exit status: 0 if every test
passed, 1 otherwise.
"""

from __future__ import annotations

import argparse
import os
import sys

import run_tests as rt

# Seconds each shard took (measured 2026-10-31 like rt.UNIT_WEIGHTS, which
# explains the keys); a shard missing here counts as long and starts early.
LSP_WEIGHTS: dict[str, float] = {
    # Both corpus tests, from one analysis per file (test_units.corpus_results).
    "test_units.PipelineCorpusTest": 60,  # * (rt.UNIT_WEIGHTS)
    "test_macros": 44.9,
    "test_env": 16,  # 2026-11-01, 21 s alone at load ~45
    "test_minecraft": 35,  # 2026-11-02: every module of examples/minecraft
    "test_robustness": 17.6, "test_features": 11.5, "test_units.QuoteIndexTest": 4.6,
    "test_testing": 3.9, "test_packages": 3.6, "test_protocol": 3.3, "test_comptime": 2.9,
    "test_units.LinearDynTest": 1.7, "test_units.CoalesceTest": 0.5,
    "test_units.GenericWalkTest": 0.4,
    "test_units.PipelineTest.test_recursion_is_the_fourth_cir_checker": 0.4,
    "test_units.ErrorSetHoverTest": 0.4, "test_units.PipeOperatorTest": 0.4, "test_iterators": 0.4,
    "test_units.ConstructedMemberTest": 0.4,
    "test_units.PipelineTest.test_too_many_errors_truncates_like_driver": 0.3,
    "test_units.InterfaceIndexTest": 0.3, "test_units.LineIndexTest": 0.3,
    "test_units.PipelineTest.test_range_analysis_is_the_third_cir_checker": 0.3,
    "test_units.GenericsTest": 0.2, "test_units.DynViewReviewTest": 0.2,
    "test_units.PipelineTest.test_stray_stage_exception_is_i001": 0.2,
    "test_units.FramingTest": 0.2, "test_units.DynViewTest": 0.2,
    "test_units.PipelineTest.test_constant_oob_move_publishes_p005_only": 0.2,
}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Run tests/lsp in parallel shards.")
    ap.add_argument("-v", "--verbose", action="store_true", help="print every module's output")
    ap.add_argument("-j", "--jobs", type=int, default=0,
                    help="parallel unittest processes (default: CHARMI_LSP_JOBS or min(8, CPUs/2))")
    args = ap.parse_args(argv)
    jobs = args.jobs if args.jobs > 0 else rt.default_shard_jobs("CHARMI_LSP_JOBS")
    ok, results, wall = rt.run_sharded(os.path.join(rt.TESTS_DIR, "lsp"), jobs, args.verbose, LSP_WEIGHTS)
    out = rt.shard_output(results, args.verbose)
    if out != "":
        print(out)
    ran, verdict = rt.shard_summary(results, wall)
    print("-" * 70)
    print(ran)
    print()
    print(verdict)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

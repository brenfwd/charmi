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

# Seconds each shard took (measured 2026-11-03 like rt.UNIT_WEIGHTS, which
# explains the keys); a shard missing here counts as long and starts early.
LSP_WEIGHTS: dict[str, float] = {
    "test_units.PipelineCorpusTest": 761, "test_macros.MacroIndexTest": 80, "test_features.CryptoFeatureTest": 50,
    "test_packages.CompressFeatureTest": 41, "test_math_hash.MathHashFeatureTest": 37,
    "test_features.NetEventFeatureTest": 30, "test_math_hash.StdFilesPublishNothingTest": 29,
    "test_features.JsonFeatureTest": 26, "test_features.ThreadSyncFeatureTest": 26,
    "test_features.FiberFeatureTest": 24, "test_env": 20, "test_minecraft": 60, "test_robustness": 20,
    "test_targets": 16,
    "test_testing": 8.8, "test_units.QuoteIndexTest": 8.4, "test_t0905": 6.3, "test_units.LinearDynTest": 5.6,
    "test_features.StrFmtFeatureTest": 4.7, "test_simd.SimdFeatureTest": 4.6, "test_features.DiagnosticsTest": 4.4,
    "test_protocol": 4.2, "test_features.LinearDynFeatureTest": 3.5, "test_features.StdHeapTest": 3.5,
    "test_satisfies.SatisfiesFeatureTest": 3.4, "test_features.ItemSymbolsTest": 3.2, "test_comptime": 2.2,
    "test_formatting": 2.2, "test_packages.EmbedPackageTest": 2.0, "test_features.LinearDynDiagnosticsTest": 1.3,
    "test_packages.EmbedGlobTest": 1.3, "test_macros.MacroFeatureTest": 1.2, "test_features.StdDocsHoverTest": 1.1,
    "test_packages.PackageFeatureTest": 1.0, "test_errdefer": 0.7, "test_units.PipeOperatorTest": 0.7,
    "test_features.DynViewFeatureTest": 0.6, "test_features.EmbedFeatureTest": 0.5,
    "test_units.PipelineTest.test_range_analysis_is_the_third_cir_checker": 0.5,
    "test_features.BindgenFeatureTest": 0.4, "test_features.CompilerFailureTest": 0.4,
    "test_features.DynViewDiagnosticsTest": 0.4, "test_features.FeatureTest": 0.4,
    "test_features.FfiFeatureTest": 0.4, "test_features.InterfaceDiagnosticsTest": 0.4,
    "test_features.ReflectionFeatureTest": 0.4, "test_features.TypingSimulationTest": 0.4,
    "test_satisfies.SatisfiesDiagnosticsTest": 0.4, "test_units.CoalesceTest": 0.4,
    "test_units.ErrorSetHoverTest": 0.4, "test_units.InterfaceIndexTest": 0.4, "test_units.LineIndexTest": 0.4,
    "test_units.PipelineTest.test_recursion_is_the_fourth_cir_checker": 0.4,
    "test_features.InterfaceFeatureTest": 0.3, "test_features.QuoteFeatureTest": 0.3, "test_iterators": 0.3,
    "test_units.ConstructedMemberTest": 0.3, "test_units.DynViewReviewTest": 0.3, "test_units.DynViewTest": 0.3,
    "test_units.GenericWalkTest": 0.3, "test_units.PipelineTest.test_constant_oob_move_publishes_p0001_only": 0.3,
    "test_units.PipelineTest.test_stray_stage_exception_is_i0001": 0.3,
    "test_units.PipelineTest.test_too_many_errors_truncates_like_driver": 0.3, "test_units.StrFmtHelperTest": 0.3,
    "test_units.FramingTest": 0.2, "test_units.GenericsTest": 0.2,
}


def main(argv: list[str]) -> int:
    rt.use_private_tmp("run-lsp-")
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

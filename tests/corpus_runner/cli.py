"""`main`: select the cases, run them, report."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import sys
from concurrent.futures import ThreadPoolExecutor

try:
    import jobserver
except ImportError:  # imported as tests.run_tests
    from tests import jobserver

from .constants import FAIL, PASS, SKIP, TESTS_DIR, TEST_BUG, XFAIL
from .process import Options, REMOTE_EVERY, Result
from .cases import TestCase, discover, select
from .args import apply_known, build_arg_parser, lint_frozen_trees, print_result, read_known_failures
from .diagnostics import clip
from .sampling import changed_paths, parse_flag_sets, parse_shard, select_cache_smoke, select_rotation, select_shard, touched_cases
from .shards import run_perf_tests, run_unit_tests, unit_summary
from .execute import timed_case


def use_private_tmp(prefix: str) -> None:
    """Every test and compiler child this runner starts makes its temp files in a per-run dir, never in /tmp."""
    try:
        import compiler
    except ImportError:  # imported as tests.run_tests
        from tests import compiler
    compiler.use_private_tmp(prefix)


def main(argv: list[str]) -> int:
    jobserver.nested()
    use_private_tmp("run-tests-")
    args = build_arg_parser().parse_args(argv)
    if args.perf:
        return run_perf_tests(args.verbose)
    if args.compiler in ("", "charmc") and not args.lint:
        # charmc, the compiler (D-1374): HEAD's charmc as the wasm route builds
        # it (D-1951), against the expectations; its known failures are listed.
        import compiler as charmc_compiler
        binary = charmc_compiler.charmc_binary()
        if not os.path.isfile(binary):
            print(f"run_tests: no charmc at {binary}; build it with `{charmc_compiler.build_command()}`",
                  file=sys.stderr)
            return 2
        args.compiler = shlex.quote(binary)
    opts = Options()
    opts.known = read_known_failures()
    if args.compiler != "":
        opts.compiler = shlex.split(args.compiler)
    opts.run_timeout = args.timeout
    opts.compile_timeout = args.compile_timeout
    opts.verbose = args.verbose
    opts.lint_only = args.lint
    if args.variants.strip() != "":
        opts.variants = parse_flag_sets(args.variants)
    if args.also_variants.strip() != "":
        opts.also_variants = parse_flag_sets(args.also_variants)
    opts.sample_seed = args.sample_seed
    opts.share_front_end = not args.no_shared_front_end
    # The unit tests these replace are skipped (CHARMI_FRONT_DIGESTS=corpus,
    # CHARMI_TRAP_AUDIT=corpus) only when the corpus does their whole job:
    # when it cannot (no shared front end, another compiler) or covers only
    # some cases (-k), the variable is dropped and the unit test runs.
    if args.check_front_unchanged:
        if len(opts.also_variants) == 0 or not opts.share_front_end or args.compiler != "":
            print("run_tests.py: note: --check-front-unchanged needs --also-variants, a shared front end and the "
                  "default compiler; tests/unit/test_variants.py's CodegenUnchangedTests checks it instead",
                  file=sys.stderr)
            os.environ.pop("CHARMI_FRONT_DIGESTS", None)
        else:
            opts.check_front = True
    if args.trap_audit:
        if len(opts.also_variants) == 0 or opts.variants != [[]] or not opts.share_front_end or args.compiler != "":
            print("run_tests.py: note: --trap-audit needs --also-variants (and no --variants), a shared front end "
                  "and the default compiler; tests/unit/test_trap_audit.py's test_every_program audits every "
                  "program instead", file=sys.stderr)
            os.environ.pop("CHARMI_TRAP_AUDIT", None)
        else:
            opts.trap_audit = True
    if len(args.filters) > 0:
        os.environ.pop("CHARMI_FRONT_DIGESTS", None)
        os.environ.pop("CHARMI_TRAP_AUDIT", None)

    cases = select(discover(TESTS_DIR), args.filters)
    if args.shard != "":
        shard = parse_shard(args.shard)
        cases = select_shard(cases, shard)
        args.unit = args.unit and shard[0] == 1
    touched = touched_cases(cases, changed_paths(args.touched_since)) if args.touched_since != "" else []
    if args.cache_smoke and not args.cache_twice and len(args.filters) == 0:
        cases = select_cache_smoke(cases, args.sample_seed, touched)
    elif args.cache_twice and args.cache_sample_every > 1 and len(args.filters) == 0:
        cases = select_rotation(cases, args.sample_seed, args.cache_sample_every, touched)
    if args.cache_twice or args.cache_smoke:
        opts.cache_twice = True
        default_remote = 8 if (args.cache_smoke and not args.cache_twice and args.cache_twice_remote == REMOTE_EVERY) else args.cache_twice_remote
        opts.remote_every = max(default_remote, 0)
        for c in cases:
            if c.kind == "run" and not c.multi:
                opts.cache_twice_debug = c.name
                break
    # CHARMI_TEST_JOBS: the default when -j is not given (a gate running beside another one lowers it, D-1478)
    jobs = args.jobs if args.jobs > 0 else (int(os.environ.get("CHARMI_TEST_JOBS") or os.environ.get("CHARMI_CI_JOBS") or 0) or os.cpu_count() or 1)
    server_tmp = None
    try:
        return run_main(args, opts, cases, jobs)
    finally:
        if opts.server is not None:
            opts.server.close()  # type: ignore[attr-defined]
        if server_tmp is not None:
            server_tmp.cleanup()


def run_main(args: argparse.Namespace, opts: Options, cases: list[TestCase], jobs: int) -> int:

    # The unit tests run alongside the corpus (their line is printed after
    # it): they are separate processes, CHARMI_UNIT_JOBS of them at a time.
    unit_pool: ThreadPoolExecutor | None = None
    unit_future = None
    if args.unit and not opts.lint_only:
        unit_pool = ThreadPoolExecutor(max_workers=1)
        unit_future = unit_pool.submit(run_unit_tests, opts.verbose)

    results: list[Result] = []
    also: list[Result] = []
    if len(cases) > 0:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(timed_case, c, opts) for c in cases]
            for fut in futures:
                r, more = fut.result()
                r = apply_known(r, opts.known, opts.lint_only)
                results.append(r)
                if more is not None:
                    also.append(apply_known(more, opts.known, opts.lint_only))
                print_result(r, opts.verbose)
    also_ok = True
    if len(opts.also_variants) > 0:
        # The second list: every run/test case over the extra flag sets.
        print(f"\n== the run/test cases built with {'; '.join(' '.join(f) for f in opts.also_variants)} ==")
        for r in also:
            print_result(r, opts.verbose)
        a_passed = sum(1 for r in also if r.status == PASS)
        a_failed = sum(1 for r in also if r.status == FAIL)
        a_bugs = sum(1 for r in also if r.status == TEST_BUG)
        also_ok = a_failed == 0 and a_bugs == 0
        print(f"\nvariants: {a_passed} passed, {a_failed} failed, {a_bugs} test bugs (of {len(also)} tests)\n")
        if opts.check_front:
            # tests/unit/test_variants.py's CodegenUnchangedTests (skipped
            # there under CHARMI_FRONT_DIGESTS=corpus) wants more than 100.
            checked = sum(1 for r in also if getattr(r, "front_checked", False))
            enough = checked > 100 or len(args.filters) > 0
            print(f"{PASS if enough else FAIL:8} front end unchanged by every back end: {checked} cases checked"
                  f"{'' if enough else ' (want more than 100)'}\n")
            also_ok = also_ok and enough

    if opts.trap_audit:
        audited = sum(1 for r in results if getattr(r, "trap_audited", False))
        enough = audited > 100 or len(args.filters) > 0
        print(f"\n{PASS if enough else FAIL:8} trap audit of the run programs' -O0 IR (tests/trap_audit_hook.py): "
              f"{audited} programs audited{'' if enough else ' (want more than 100)'}")
        also_ok = also_ok and enough

    passed = sum(1 for r in results if r.status == PASS)
    failed = sum(1 for r in results if r.status == FAIL)
    bugs = sum(1 for r in results if r.status == TEST_BUG)
    skipped = sum(1 for r in results if r.status == SKIP)
    xfailed = sum(1 for r in results if r.status == XFAIL)
    if opts.lint_only:
        for problem in lint_frozen_trees():
            print(f"{TEST_BUG:8} {problem}")
            bugs += 1
    ok = failed == 0 and bugs == 0 and also_ok

    unit_text = ""
    if unit_future is not None and unit_pool is not None:
        unit_ok, unit_out = unit_future.result()
        unit_pool.shutdown()
        status = PASS if unit_ok else FAIL
        print(f"{status:8} unit tests: {unit_summary(unit_out)}", flush=True)
        if not unit_ok or opts.verbose:
            for line in clip(unit_out, 200).split("\n"):
                print("    " + line)
        unit_skips = re.search(r"skipped=([0-9]+)", unit_out)
        unit_text = ", unit tests " + ("ok" if unit_ok else "FAILED")
        unit_text += f" ({unit_skips.group(1)} skipped)" if unit_skips else ""
        ok = ok and unit_ok

    mode = ", lint only" if opts.lint_only else ""
    skip_text = f", skipped (charmc-only): {skipped}" if skipped > 0 else ""
    skip_text += f", known failures: {xfailed}" if xfailed > 0 else ""
    print(
        f"\n{passed} passed, {failed} failed, {bugs} test bugs"
        f" (of {len(results)} tests{mode}){skip_text}{unit_text}"
    )
    if len(results) == 0 and len(args.filters) > 0:
        print("warning: no tests matched the -k filter")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

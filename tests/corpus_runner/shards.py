"""The unit-test stage: sharded unittest processes, perf tests, summaries."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

try:
    import jobserver
except ImportError:  # imported as tests.run_tests
    from tests import jobserver

from .constants import FAIL, PASS, ROOT, TESTS_DIR
from .diagnostics import clip


# Seconds each shard took (measured 2026-11-03 by ./ci.sh's full tier on a
# 16-core host with nothing else running, under its job server, with
# CHARMI_SHARD_TIMES=FILE, which records every shard's wall and CPU
# seconds; a sliced shard's time is the sum of its slices): shards start longest first so they finish
# together.  The keys are shard names without the package
# (``test_lower.CallTests``); a shard missing here (a new module) counts as
# long and starts early -- add it with its time.
UNIT_WEIGHTS: dict[str, float] = {
    "test_lower.SourceTests.test_corpus_lowers_with_invariants": 381, "test_harness": 329,
    "test_fmt_roundtrip": 317, "test_phase5_1b.SweepTests.test_examples_have_no_t0905": 220,
    "test_trap_audit.TrapAuditTests.test_every_program": 153, "test_phase5i.WorklistTests": 125,
    "test_trap_audit.TrapAuditTests.test_every_test_executable": 122, "test_forkserver.EnvMainRunTests": 66,
    "test_incremental.InvalidationTests": 40, "test_incremental.InteractionTests": 40,
    "test_incremental.StoreTests": 15, "test_incremental.FuzzTests": 45, "test_incremental.WarmTests": 8,
    "test_incremental.CheckCacheTests": 40, "test_incremental.CheckCacheBuildTests": 12,
    "test_cross.StdTests": 62, "test_satisfies.StdAdoptionTests": 58, "test_std_perf": 52,
    "test_cross.IrTests": 50, "test_phase5i.AstCacheTests": 46, "test_testing": 39,
    "test_cross.InteractionTests": 39, "test_std_crypto.Differential": 38, "test_phase5f": 35,
    "test_phase5_1b.SweepTests.test_std_and_its_tests_have_no_t0905": 26, "test_forkserver.ForkServerTests": 26,
    "test_std_compress": 25, "test_phase5c": 24, "test_std_str": 23, "test_simd.CrossTests": 22,
    "test_phase5i.RangeCheckReplayTests": 21, "test_embed": 17, "test_std_json": 17, "test_fiber.SwitchTests": 17,
    "test_simd.IrTests": 16, "test_phase6d": 15, "test_sema": 14, "test_std_fmt.DeterminismTests": 12,
    "test_cross.DeterminismTests": 12, "test_std_fmt.MessageTests": 12, "test_variants.VariantsCliTests": 12,
    "test_cross.HeaderTests": 12, "test_macros.DeterminismTests": 12, "test_phase6c": 11,
    "test_phase5h.LayerStackTests": 11, "test_fiber.StackTests": 11, "test_codegen": 10, "test_phase5d": 9.9,
    "test_phase5h.LinearDynBoxInlineTests": 9.2, "test_std_hash": 8.8, "test_std_fmt.BoundTests": 8.4,
    "test_std_fmt.ReviewFixTests": 8.4, "test_std_math": 8.3, "test_fmt_fuzz": 8.1, "test_quote": 7.8,
    "test_std": 7.8, "test_phase5h.DisposablePrecheckTests": 7.7, "test_std_crypto.Rsa": 7.3,
    "test_phase5h.RobustnessTests": 7.0, "test_reflect": 6.8, "test_satisfies.ScaleTests": 6.6,
    "test_cross.TripleTests": 6.3, "test_bindgen": 5.9, "test_fmt": 5.8, "test_phase5i.CopyOnWriteTests": 5.5,
    "test_std_fmt.ExpansionTests": 5.5, "test_callgraph": 5.4, "test_phase2b": 4.9, "test_simd.TargetTests": 4.8,
    "test_phase5i.TypeMemoTests": 4.6, "test_phase4b": 4.5, "test_phase4h": 4.5,
    "test_phase5i.PhaseTimeTests": 4.3, "test_phase2c": 4.0, "test_phase5i.ImportTests": 3.9,
    "test_std_crypto.IrChecks": 3.8, "test_fmt_cli": 3.6, "test_packages.ReviewRegressionTests": 3.4,
    "test_phase5h.StoredReferenceNoteTests": 3.4, "test_phase2e": 3.2, "test_phase5i.LexerTests": 3.2,
    "test_std_crypto.Source": 3.0, "test_packages.CliTests": 2.7, "test_parser": 2.7, "test_cross.ProbeTests": 2.6,
    "test_debuginfo": 2.6, "test_ffi": 2.3, "test_comptime": 2.1, "test_indexing": 2.1,
    "test_satisfies.ParseTests": 1.7, "test_macros.HygieneTests": 1.5, "test_std_crypto.Signatures": 1.5,
    "test_std_tests": 1.3, "test_ranges": 1.2, "test_phase4g": 1.0, "test_phase5i.ShapeTests": 1.0,
    "test_macros.ArgumentErrorTests": 0.9, "test_modules": 0.9, "test_phase5_1": 0.9,
    "test_trap_audit.AuditRuleTests": 0.9, "test_phase2a": 0.8, "test_cabi": 0.7, "test_error_sets": 0.7,
    "test_phase2b_review": 0.7, "test_simd.FoldTests": 0.7, "test_diagnostic_messages": 0.6,
    "test_trap_audit.TrapAuditHookTests": 0.6, "test_std_crypto.Reference": 0.5,
    "test_variants.FrontDigestHookTests": 0.5, "test_macros.SpanTests": 0.4, "test_phase5_1b.DedupTests": 0.4,
    "test_satisfies.NoDotTupleTests": 0.4, "test_cross.CorpusTests": 0.3, "test_lower.ControlFlowTests": 0.3,
    "test_lower.OperandTests": 0.3, "test_lower.ProgramStructureTests": 0.3, "test_lower.ScopeTests": 0.3,
    "test_lower.SourceTests.test_control_flow_source": 0.3, "test_lower.SourceTests.test_spec_9_2_source": 0.3,
    "test_lower.VerifierSelfTests": 0.3, "test_macros.PerformanceTests": 0.3, "test_macros.UnsafeSiteTests": 0.3,
    "test_packages.WarningTests": 0.3, "test_phase2_3": 0.3, "test_phase2c_review": 0.3,
    "test_phase5_1b.MacroOriginTests": 0.3, "test_phase5_1b.NestingTests": 0.3, "test_phase5i.KindCacheTests": 0.3,
    "test_simd.LayoutTests": 0.3, "test_borrow": 0.2, "test_fiber.StressTests": 0.2, "test_fmt_perf": 0.2,
    "test_fmt_relocate": 0.2, "test_lexer": 0.2, "test_lower.CallTests": 0.2, "test_lower.FormatTests": 0.2,
    "test_lower.LinearTempTests": 0.2, "test_lower.Spec92Tests": 0.2, "test_lower.StatementTests": 0.2,
    "test_macros.ConversionTests": 0.2, "test_packages.AnalysisOptionsTests": 0.2,
    "test_packages.ConflictTests": 0.2, "test_packages.ImportFormTests": 0.2, "test_phase2_2": 0.2,
    "test_phase5_1b.RuleTests": 0.2, "test_linearity": 0.1, "test_packages.PackageVisibilityTests": 0.1,
    "test_phase5h.AllocatorDepthTests": 0.1, "test_variants.CodegenUnchangedTests": 0.1,
}
# Re-measured 2026-12-12 (CHARMI_SHARD_TIMES, a whole --unit run, the host shared with other agents): the shards
# the table above lacks or puts near the end.  test_cross.CorpusTests (0.3 above: zig was missing then) took 770 s
# and, started last, was the stage's tail.  Slicing it 4 ways (SLICED_SHARDS) was tried: each slice took 450 s and
# 1,150 CPU-s on the saturated host, more CPU in total, so it runs whole and early instead.
UNIT_WEIGHTS.update({
    "test_cross.CorpusTests": 770, "test_wasm.WasmCorpusTests": 427, "test_wasm.SeedTests": 168,
    "test_wasm.SeedStackTests": 542,
    "test_discarded_error_union": 341, "test_fuzz_front": 261, "test_by_example": 253,
    "test_cross.CharmcTests": 212, "test_orm_example": 186, "test_codegen_split": 170,
    "test_std_crypto_awslc": 119, "test_doc_programs": 108, "test_cross.StdTests": 103, "test_check_threads": 100,
    "test_incremental.InvalidationTests": 99, "test_incremental.FuzzTests": 97, "test_service_lifecycle": 89,
    "test_diagnostic_messages": 87, "test_testing": 85, "test_vendored_link": 78, "test_c_malloc": 74,
    "test_incremental.InteractionTests": 69, "test_incremental.CheckCacheBuildTests": 63, "test_compiler_perf": 63,
    "test_fmt_perf": 62, "test_std": 49, "test_static": 48, "test_protobuf_example": 46, "test_check_memory": 39,
    "test_notes_example": 38,
})
UNKNOWN_WEIGHT = 1000.0

# Long modules (of tests/unit or tests/lsp) run as one process per TestCase
# class, and the classes listed here as one process per test method (each
# process repeats only the module's import and the class's setUpClass).
SPLIT_MODULES = {"test_forkserver", "test_lower", "test_trap_audit", "test_units", "test_variants",
                 "test_cross", "test_phase5_1b", "test_phase5i", "test_simd", "test_satisfies", "test_features",
                 "test_macros", "test_math_hash", "test_packages", "test_std_fmt",
                 "test_phase5h", "test_fiber", "test_incremental", "test_wasm"}
SPLIT_CLASSES = {"TrapAuditTests", "PipelineTest", "SourceTests", "SweepTests"}

# Corpus-wide shards run as N shards each (``name#K/N``), shard K with
# ``CHARMI_CORPUS_SLICE=K/N`` (tests/procs.py ``corpus_slice``: the test's
# ``each_result`` items K, K+N, ...): N slices check every item once, as N
# processes of CHARMI_TEST_PROCS workers instead of one.  Each slice
# reports the shard's tests, so ``Ran`` counts them N times.
SLICED_SHARDS: dict[str, int] = {
    "test_units.PipelineCorpusTest": 2,
}

# unittest's counts in a verdict line, in the order unittest prints them.
VERDICT_KEYS = ("failures", "errors", "skipped", "expected failures", "unexpected successes")
RAN_RE = re.compile(r"^Ran ([0-9]+) tests? in ([0-9.]+)s$")
VERDICT_RE = re.compile(r"^(OK|FAILED)(?: \((.*)\))?$")


def default_shard_jobs(env_var: str) -> int:
    """Parallel unittest processes: ``env_var`` if set, else min(8, CPUs/2)."""
    raw = os.environ.get(env_var, "").strip()
    if raw != "":
        try:
            n = int(raw)
        except ValueError:
            n = 0
        if n > 0:
            return n
    ci_jobs = os.environ.get("CHARMI_CI_JOBS", "").strip()
    cpus = int(ci_jobs) if ci_jobs.isdigit() and int(ci_jobs) > 0 else os.cpu_count() or 2
    return max(1, min(8, cpus // 2))


def test_modules(test_dir: str) -> list[str]:
    """Dotted names of the ``test*.py`` modules of ``test_dir`` (below ROOT),
    what ``unittest discover -s test_dir -t .`` would load."""
    pkg = os.path.relpath(test_dir, ROOT).replace(os.sep, ".")
    names = []
    for name in sorted(os.listdir(test_dir)):
        if name.startswith("test") and name.endswith(".py"):
            names.append(pkg + "." + name[:-3])
    return names


class ShardResult:
    def __init__(self, module: str, ok: bool, text: str, ran: int, counts: dict[str, int],
                 seconds: float, cpu: float = 0.0) -> None:
        self.module = module
        self.ok = ok
        self.text = text
        self.ran = ran
        self.counts = counts
        self.seconds = seconds
        self.cpu = cpu  # CPU seconds of the process and every descendant it waited for


def parse_unittest_tail(text: str) -> tuple[int | None, dict[str, int], str]:
    """(tests run or None, verdict counts, "OK"/"FAILED"/"") of unittest output."""
    ran: int | None = None
    counts: dict[str, int] = {}
    verdict = ""
    for line in text.split("\n"):
        s = line.strip()
        m = RAN_RE.match(s)
        if m is not None:
            ran = int(m.group(1))
            continue
        m = VERDICT_RE.match(s)
        if m is not None:
            verdict = m.group(1)
            counts = {}
            if m.group(2):
                for part in m.group(2).split(","):
                    key, _, val = part.strip().partition("=")
                    if key in VERDICT_KEYS and val.isdigit():
                        counts[key] = int(val)
        elif s.startswith("NO TESTS RAN"):
            verdict = "OK"
    return ran, counts, verdict


def run_test_module(module: str, verbose: bool, names: list[str] | None = None) -> ShardResult:
    """One ``python -m unittest NAME`` process (NAME a module, a class or a
    test method, or ``NAME#K/N`` for slice K of N of a ``SLICED_SHARDS``
    one; ``names`` instead, when given, several of them) with its own
    TMPDIR (so tests of different shards never share temporary files)."""
    target, _, piece = module.partition("#")
    argv = [sys.executable, "-m", "unittest"] + (names if names is not None else [target])
    if verbose:
        argv.append("-v")
    tmp = tempfile.mkdtemp(prefix="charmi-shard-")
    env = dict(os.environ)
    env["TMPDIR"] = tmp
    if piece != "":
        env["CHARMI_CORPUS_SLICE"] = piece
    held = jobserver.active() and names is None  # not the serial --perf stage
    if held:
        env[jobserver.HELD_ENV] = "1"
    if held:
        jobserver.acquire()
    t0 = time.monotonic()
    cpu = 0.0
    try:
        proc = subprocess.Popen(argv, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert proc.stdout is not None
        with proc.stdout:
            text = proc.stdout.read().decode("utf-8", "replace")
        # wait4, not wait: the shard's CPU time (CHARMI_SHARD_TIMES).
        _pid, status, usage = os.wait4(proc.pid, 0)
        code = os.waitstatus_to_exitcode(status)
        proc.returncode = code
        cpu = usage.ru_utime + usage.ru_stime
    except OSError as e:
        text = f"cannot run unittest: {e}"
        code = -1
    finally:
        if held:
            jobserver.release()
        shutil.rmtree(tmp, ignore_errors=True)
    seconds = time.monotonic() - t0
    ran, counts, verdict = parse_unittest_tail(text)
    # Exit 5 is unittest's "no tests ran": not a failure for one module of
    # a discovery that runs others.
    ok = (code == 0 or (code == 5 and ran == 0)) and ran is not None and verdict == "OK"
    if not ok and verdict != "FAILED":
        # Crashed before unittest's summary (a signal, an interpreter error):
        # count it as one error so the totals say FAILED.
        counts = dict(counts)
        counts["errors"] = counts.get("errors", 0) + 1
    return ShardResult(module, ok, text, ran or 0, counts, seconds, cpu)


LIST_TESTS = """\
import sys, unittest
def ids(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from ids(t)
        else:
            yield t.id()
for i in ids(unittest.defaultTestLoader.loadTestsFromName(sys.argv[1])):
    print(i)
"""


def split_module(module: str) -> list[str]:
    """The shards of a module in SPLIT_MODULES: its TestCase classes, the
    methods of those in SPLIT_CLASSES; the module itself if listing fails
    (so its import error is reported by running it)."""
    try:
        proc = subprocess.run([sys.executable, "-c", LIST_TESTS, module], cwd=ROOT,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except OSError:
        return [module]
    ids = proc.stdout.split()
    if proc.returncode != 0 or len(ids) == 0 or any(not i.startswith(module + ".") for i in ids):
        return [module]
    shards: list[str] = []
    for i in ids:
        cls = i[len(module) + 1:].split(".")[0]
        name = i if cls in SPLIT_CLASSES else module + "." + cls
        if name not in shards:
            shards.append(name)
    return shards


def run_sharded(test_dir: str, jobs: int, verbose: bool,
                weights: dict[str, float] | None = None) -> tuple[bool, list[ShardResult], float]:
    """Every test module of ``test_dir`` as its own unittest process (split
    further for SPLIT_MODULES), ``jobs`` at a time, longest (by ``weights``,
    seconds per shard) first.  Returns (all passed, results in module order,
    wall seconds)."""
    t0 = time.monotonic()
    shards: list[str] = []
    modules = test_modules(test_dir)
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        lists = [pool.submit(split_module, m) if m.rsplit(".", 1)[-1] in SPLIT_MODULES else None
                 for m in modules]
        for m, fut in zip(modules, lists):
            shards.extend([m] if fut is None else fut.result())
    pkg = os.path.relpath(test_dir, ROOT).replace(os.sep, ".") + "."
    w = weights or {}
    sliced: list[str] = []
    for name in shards:
        n = SLICED_SHARDS.get(name[len(pkg):], 1)
        sliced.extend([name] if n == 1 else [f"{name}#{k}/{n}" for k in range(n)])
    shards = sliced

    def weight(name: str) -> float:
        base, _, piece = name.partition("#")
        n = int(piece.split("/")[1]) if piece != "" else 1
        return w.get(base[len(pkg):], UNKNOWN_WEIGHT) / n

    order = sorted(shards, key=lambda n: -weight(n))
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {n: pool.submit(run_test_module, n, verbose) for n in order}
        results = [futures[n].result() for n in shards]
    wall = time.monotonic() - t0
    record_shard_times(pkg, results)
    return all(r.ok for r in results), results, wall


def record_shard_times(pkg: str, results: list[ShardResult]) -> None:
    """With ``CHARMI_SHARD_TIMES=FILE``, append "SECONDS<TAB>SHARD<TAB>TESTS<TAB>CPU
    SECONDS" per shard to FILE (the measurements behind UNIT_WEIGHTS and
    run_lsp.LSP_WEIGHTS, whose keys are the shards without ``pkg``)."""
    path = os.environ.get("CHARMI_SHARD_TIMES", "")
    if path == "":
        return
    with open(path, "a", encoding="utf-8") as f:
        for r in results:
            f.write(f"{r.seconds:.1f}\t{r.module}\t{r.ran}\t{r.cpu:.1f}\n")


def shard_summary(results: list[ShardResult], wall: float) -> tuple[str, str]:
    """unittest's own two summary lines for the whole sharded run:
    ("Ran N tests in Xs", "OK" / "OK (skipped=K)" / "FAILED (failures=F, ...)")."""
    run = sum(r.ran for r in results)
    totals: dict[str, int] = {}
    for r in results:
        for k, v in r.counts.items():
            totals[k] = totals.get(k, 0) + v
    ok = all(r.ok for r in results)
    infos = [f"{k}={totals[k]}" for k in VERDICT_KEYS if totals.get(k, 0) > 0]
    if ok and run == 0:
        verdict = "NO TESTS RAN"
    else:
        verdict = "OK" if ok else "FAILED"
        if len(infos) > 0:
            verdict += " (" + ", ".join(infos) + ")"
    ran = f"Ran {run} test{'s' if run != 1 else ''} in {wall:.3f}s"
    return ran, verdict


def shard_output(results: list[ShardResult], verbose: bool) -> str:
    """The output of the failing modules (of every module with ``verbose``),
    each under a ``== MODULE ==`` header."""
    parts = []
    for r in results:
        if verbose or not r.ok:
            parts.append(f"== {r.module} ({r.seconds:.1f}s) ==\n{r.text.rstrip()}")
    return "\n".join(parts)


REQUIRES_CHARMC_MARKER = "REQUIRES_CHARMC = True"
REQUIRE_CHARMC_ENV = "CHARMI_REQUIRE_CHARMC"  # the gate sets it: a skip in a marked module fails the unit stage


def required_charmc_skips(results: list[ShardResult], unit_dir: str) -> list[str]:
    """Modules of ``unit_dir`` that carry ``REQUIRES_CHARMC = True`` (their tests skip silently without a built
    charmc) and skipped something in ``results``."""
    found = []
    for r in results:
        name = r.module.partition("#")[0].rpartition(".")[2]
        if r.counts.get("skipped", 0) == 0 or name in found:
            continue
        try:
            with open(os.path.join(unit_dir, name + ".py"), encoding="utf-8") as f:
                marked = any(line.startswith(REQUIRES_CHARMC_MARKER) for line in f)
        except OSError:
            continue
        if marked:
            found.append(name)
    return found


def run_unit_tests(verbose: bool, jobs: int | None = None) -> tuple[bool, str]:
    """tests/unit in parallel shards (CHARMI_UNIT_JOBS, default min(8,
    CPUs/2)); the text is the failing modules' output followed by unittest's
    summary lines for the whole run, so ``unit_summary`` reads it."""
    n = jobs if jobs is not None and jobs > 0 else default_shard_jobs("CHARMI_UNIT_JOBS")
    unit_dir = os.path.join(TESTS_DIR, "unit")
    ok, results, wall = run_sharded(unit_dir, n, verbose, UNIT_WEIGHTS)
    ran, verdict = shard_summary(results, wall)
    out = shard_output(results, verbose)
    if os.environ.get(REQUIRE_CHARMC_ENV) == "1":
        silent = required_charmc_skips(results, unit_dir)
        if len(silent) > 0:
            ok = False
            verdict = "FAILED (" + verdict + "; " + ", ".join(silent) + ")"
            out += ("\n" if out != "" else "") + "".join(
                f"{m}: skipped without a built charmc, but it is marked {REQUIRES_CHARMC_MARKER}\n" for m in silent)
    return ok, (out + "\n" if out != "" else "") + ran + "\n\n" + verdict + "\n"


LIST_PERF_TESTS = """\
import sys, unittest
from tests.procs import performance_ids
for i in performance_ids(unittest.defaultTestLoader.discover(sys.argv[1], top_level_dir=".")):
    print(i)
"""


def run_perf_tests(verbose: bool) -> int:
    """``--perf``: only the performance-marked tests of tests/unit
    (tests/procs.py ``performance``), one process per module, one process at
    a time, so nothing else competes for the CPU they time (./ci.sh's
    serial performance stage).  Prints each module's line and unittest's
    summary for the whole run; 0 if every test passed."""
    # Neither tier switch may skip the very tests this mode exists to run
    # (a CHARMI_QUICK=1 left in the shell would turn every one into a skip).
    os.environ.pop("CHARMI_PERF", None)
    os.environ.pop("CHARMI_QUICK", None)
    # The budgets time the compiler, not a replay of a compile from the build
    # cache (D-440): only the parsed files (as when they were calibrated, D-287).
    os.environ["CHARMI_CACHE_ONLY"] = "ast"
    t0 = time.monotonic()
    proc = subprocess.run([sys.executable, "-c", LIST_PERF_TESTS, os.path.join(TESTS_DIR, "unit")],
                          cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    ids = proc.stdout.split()
    if proc.returncode != 0 or len(ids) == 0:
        print(f"{FAIL:8} performance tests: cannot list them (exit {proc.returncode})")
        for line in clip(proc.stdout + proc.stderr, 200).split("\n"):
            print("    " + line)
        return 1
    groups: dict[str, list[str]] = {}
    for i in ids:
        groups.setdefault(i.split(".")[2], []).append(i)  # tests.unit.MODULE.Class.method
    results: list[ShardResult] = []
    for module, names in groups.items():
        r = run_test_module(module, verbose, names)
        results.append(r)
        print(f"{PASS if r.ok else FAIL:8} {module}: {r.ran} performance test{'s' if r.ran != 1 else ''}"
              f" ({r.seconds:.1f}s)", flush=True)
        if not r.ok or verbose:
            for line in clip(r.text, 200).split("\n"):
                print("    " + line)
    ran, verdict = shard_summary(results, time.monotonic() - t0)
    print(f"\nperformance tests: {ran}, {verdict}")
    return 0 if all(r.ok for r in results) else 1


def unit_summary(text: str) -> str:
    """The `Ran N tests` line plus the OK/FAILED line of unittest output."""
    ran = ""
    verdict = ""
    for line in text.split("\n"):
        s = line.strip()
        if s.startswith("Ran "):
            ran = s
        elif s.startswith("OK") or s.startswith("FAILED") or s.startswith("NO TESTS RAN"):
            verdict = s
    if ran == "" and verdict == "":
        return "no unittest summary found"
    return (ran + ", " + verdict).strip(", ")

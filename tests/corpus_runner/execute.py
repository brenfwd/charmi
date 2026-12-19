"""Loading a case's spec and running it (retries, remote leg, run/reject dispatch)."""

from __future__ import annotations

import copy
import os
import re
import tempfile
import time
import zlib

try:  # from the repository root: tests.compiler (a bare `compiler` is the compiler/ directory there)
    from tests import compiler as charmi_compiler
    from tests import jobserver
except ImportError:  # run as a script of tests/
    import compiler as charmi_compiler
    import jobserver

from .spec import CaseSpec, load_case
from .constants import FAIL, MANIFEST_NAME, PASS, TEST_BUG
from .process import Options, Result
from .cases import TestCase
from .build import compile_variants, host_skip, skip_bindgen
from .judge import judge_variant, run_reject_test, with_messages
from .sampling import sample_variants


def run_case(case: TestCase, opts: Options) -> Result:
    return run_case_also(case, opts)[0]


def run_case_also(case: TestCase, opts: Options) -> tuple[Result, Result | None]:
    """The result of ``case``, and for a run/test case with
    ``opts.also_variants`` its result over those flag sets (else None).
    With ``--cache-twice`` the case is judged three times and the results must
    agree: the second build is served by the build cache, the third runs the
    front end again and takes LLVM's output from ``obj`` (and the CIR checkers'
    results from ``check``), so everything the
    test's directives check (``expect-error``, ``// <-``, ``expect-output``)
    must hold on a hit exactly as on a miss."""
    if not opts.cache_twice:
        return run_case_once(case, opts)
    if case.name == opts.cache_twice_debug:
        opts = copy.copy(opts)
        opts.variants = opts.variants + [["-g"]]  # one case also with DWARF
    first, first_more = run_case_once(case, opts)
    second, second_more = run_case_once(case, opts)
    # The third build runs the front end again with the `build` namespace off:
    # the object comes from `obj` (and the CIR checkers' results from `check`).
    third_opts = copy.copy(opts)
    third_opts.compiler_env = dict(opts.compiler_env)
    third_opts.compiler_env["CHARMI_CACHE_ONLY"] = "ast,check,obj"
    third, third_more = run_case_once(case, third_opts)
    legs = [(first, second, "second build"), (first_more, second_more, "second build (variants)"),
            (first, third, "third build (front end again, object from `obj`)"),
            (first_more, third_more, "third build (variants, object from `obj`)")]
    if remote_leg_selected(case, opts):
        legs += remote_leg(case, opts, first, first_more)
    for a, b, what in legs:
        if a is None or b is None:
            continue
        if a.status != b.status or same_tmp(a.detail) != same_tmp(b.detail):
            detail = (f"the {what} (from the build cache) differs from the first:\n"
                      f"first: {a.status}\n{a.detail}\nlater: {b.status}\n{b.detail}")
            return Result(case, FAIL, detail), first_more
    return first, first_more


def remote_leg_selected(case: TestCase, opts: Options) -> bool:
    """Whether ``case`` also takes the remote leg: every ``opts.remote_every``-th case by a stable hash."""
    return opts.remote_every > 0 and zlib.crc32(case.name.encode("utf-8")) % opts.remote_every == 0


def remote_leg(case: TestCase, opts: Options, first: Result, first_more: Result | None) -> list:
    """The remote leg of ``--cache-twice``: a writer, then a reader, of a ``file://`` remote in a
    temporary directory, each with its own empty local cache; their results join the comparison with the first
    build's (a remote hit is byte for byte a local compile: spec 8.7)."""
    out = []
    with tempfile.TemporaryDirectory(prefix="charmi-remote-leg-") as d:
        remote = os.path.join(d, "remote")
        os.mkdir(remote)
        for who, write in (("writer", True), ("reader", False)):
            leg = copy.copy(opts)
            leg.compiler_env = dict(opts.compiler_env)
            leg.compiler_env["XDG_CACHE_HOME"] = os.path.join(d, "xdg-" + who)
            charmi_compiler.share_c_facts(leg.compiler_env["XDG_CACHE_HOME"])
            leg.compiler_env["CHARMI_REMOTE_CACHE"] = "file://" + remote
            leg.compiler_env["CHARMI_REMOTE_CACHE_WRITE"] = "1" if write else "0"
            leg.compiler_env.pop("CHARMI_CACHE_ONLY", None)
            got, got_more = run_case_once(case, leg)
            out.append((first, got, f"remote {who} build (file:// remote, empty local cache)"))
            out.append((first_more, got_more, f"remote {who} build (variants)"))
    return out


def same_tmp(text: str) -> str:
    """``text`` with the name of each build's temporary directory made the same."""
    return re.sub(r"charmi-test-[A-Za-z0-9_]+", "charmi-test-DIR", text)


def run_case_once(case: TestCase, opts: Options) -> tuple[Result, Result | None]:
    if opts.sample_seed != "" and len(opts.also_variants) > 0:
        opts = copy.copy(opts)
        opts.also_variants = sample_variants(case.name, opts.also_variants, opts.sample_seed)
    also = (case.kind == "run" or case.kind == "test") and len(opts.also_variants) > 0
    if case.path == "":
        r = Result(case, TEST_BUG, f"cannot read the {MANIFEST_NAME} of this package test")
        return r, (r if also else None)
    if case.multi and not os.path.isfile(case.path):
        r = Result(case, TEST_BUG, f"the entry module {case.entry} of this package test does not exist")
        return r, (r if also else None)
    try:
        spec = load_case(case)
    except OSError as e:
        r = Result(case, TEST_BUG, f"cannot read test file: {e}")
        return r, (r if also else None)
    if len(spec.problems) > 0:
        r = Result(case, TEST_BUG, "\n".join(spec.problems))
        return r, (r if also else None)
    if opts.lint_only:
        r = Result(case, PASS, "headers ok")
        return r, (r if also else None)
    if len(spec.exp.bindgens) > 0 and skip_bindgen():
        r = Result(case, PASS, "skipped: CHARMI_SKIP_BINDGEN=1 (needs libclang)")
        return r, (r if also else None)
    why = host_skip(spec.exp)
    if why != "":
        r = Result(case, PASS, why)
        return r, (r if also else None)
    if case.kind == "run" or case.kind == "test":
        if not also:
            return with_messages(case, spec, opts, run_run_test(case, spec, opts, opts.variants)), None
        sets = opts.variants + opts.also_variants
        n = len(opts.variants)
        with tempfile.TemporaryDirectory(prefix="charmi-test-") as tmp:
            builds = compile_variants(case, opts, sets, tmp)
            main = judge_variants(case, spec, opts, opts.variants, builds[:n])
            more = judge_variants(case, spec, opts, opts.also_variants, builds[n:])
        return with_messages(case, spec, opts, main), more
    return with_messages(case, spec, opts, run_reject_test(case, spec, opts)), None


def timed_case(case: TestCase, opts: Options) -> tuple[Result, Result | None]:
    """``run_case_also`` with a job server token (tests/jobserver.py); with
    ``CHARMI_SHARD_TIMES=FILE``, its seconds appended to FILE
    ("SECONDS<TAB>CASE")."""
    t0 = time.monotonic()
    try:
        with jobserver.token(low=True):
            return run_case_also(case, opts)
    finally:
        path = os.environ.get("CHARMI_SHARD_TIMES", "")
        if path != "":
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{time.monotonic() - t0:.1f}\tcorpus {case.name}\n")


def run_run_test(case: TestCase, spec: CaseSpec, opts: Options, sets: list[list[str]]) -> Result:
    """Build and run ``case`` once per flag set of ``sets``; the first
    failure is the result."""
    with tempfile.TemporaryDirectory(prefix="charmi-test-") as tmp:
        return judge_variants(case, spec, opts, sets, compile_variants(case, opts, sets, tmp))


def judge_variants(case: TestCase, spec: CaseSpec, opts: Options, sets: list[list[str]],
                   builds: list["Build"]) -> Result:
    details: list[str] = []
    for flags, b in zip(sets, builds):
        r = judge_variant(case, spec, opts, flags, b)
        if r.status != PASS:
            if len(sets) > 1:
                r.detail = "with build flags `" + " ".join(flags) + "`:\n" + r.detail
            return r
        details.append(r.detail)
    return Result(case, PASS, "\n".join(details))

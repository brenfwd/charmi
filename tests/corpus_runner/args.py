"""Known failures, result printing and the argument parser."""

from __future__ import annotations

import argparse
import os

from .constants import (
    DEFAULT_COMPILE_TIMEOUT,
    DEFAULT_RUN_TIMEOUT,
    DIRECTIVE_RE,
    FAIL,
    KNOWN_FAILURES,
    PASS,
    ROOT,
    SKIP,
    XFAIL,
)
from .sampling import FULL_VARIANTS_EVERY
from .process import REMOTE_EVERY, Result
from .util import read_source


def read_known_failures(path: str = KNOWN_FAILURES) -> dict[str, str]:
    """``CASE  # reason`` lines -> {case: reason}."""
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                head, _, reason = line.partition("#")
                name = head.strip()
                if name != "" and not line.lstrip().startswith("#"):
                    out[name] = reason.strip()
    except OSError:
        pass
    return out


def apply_known(r: "Result", known: dict[str, str], lint_only: bool = False) -> "Result":
    """A listed case's failure is XFAIL; a listed case that passes fails, except under `--lint`, where a case
    whose failure is at run time passes its lint and stays listed."""
    if r.case.name not in known:
        return r
    if lint_only and r.status == PASS:
        return r
    if r.status == FAIL:
        return Result(r.case, XFAIL, f"known failure ({known[r.case.name]})\n{r.detail}")
    if r.status == PASS:
        return Result(r.case, FAIL, "listed in tests/known_failures.txt but passes now: remove the line")
    return r


def lint_frozen_trees(root: str = ROOT) -> list[str]:
    """`// expect-compiler:` in std/ or charmc/ (phase 8za, D-1366): both stay
    in the language the seed accepts until a later seed is cut."""
    out: list[str] = []
    for tree in ("std", "charmc"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(root, tree)):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for fn in sorted(filenames):
                if not fn.endswith(".charmi"):
                    continue
                path = os.path.join(dirpath, fn)
                try:
                    text = read_source(path)
                except OSError:
                    continue
                for n, line in enumerate(text.split("\n"), 1):
                    m = DIRECTIVE_RE.match(line)
                    if m is not None and m.group(1) == "expect-compiler":
                        out.append(f"{os.path.relpath(path, root)}:{n}: `// expect-compiler:` is not allowed in "
                                   f"{tree}/, which stays in the seed language (docs/bootstrap.md)")
    return out


def print_result(r: Result, verbose: bool) -> None:
    print(f"{r.status:8} {r.case.name}", flush=True)
    if (r.status != PASS and r.status != SKIP and r.status != XFAIL) or verbose:
        if r.detail != "":
            for line in r.detail.split("\n"):
                print("    " + line)


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Run the Charmi test suite.")
    ap.add_argument("-k", dest="filters", action="append", default=[],
                    metavar="SUBSTR", help="only run tests whose path contains SUBSTR (repeatable)")
    ap.add_argument("-v", "--verbose", action="store_true", help="show details for passing tests too")
    ap.add_argument("-j", "--jobs", type=int, default=0, help="parallel jobs (default: CPU count)")
    ap.add_argument("--unit", action="store_true", help="also run tests/unit (python -m unittest)")
    ap.add_argument("--perf", action="store_true",
                    help="only run tests/unit's performance-marked tests, one process at a time "
                         "(no corpus; ./ci.sh's serial performance stage)")
    ap.add_argument("--lint", action="store_true",
                    help="only check test headers and markers; do not run the compiler")
    ap.add_argument("--compiler", default="",
                    help="charmc (the default: HEAD's charmc from the bootstrap chain, D-1374) or a "
                         "compiler command")
    ap.add_argument("--timeout", type=float, default=DEFAULT_RUN_TIMEOUT,
                    help="seconds a test program may run")
    ap.add_argument("--compile-timeout", type=float, default=DEFAULT_COMPILE_TIMEOUT,
                    help="seconds one compiler invocation may take")
    ap.add_argument("--variants", default="", metavar="FLAGS;FLAGS...",
                    help="build every run test once per semicolon-separated set of extra build "
                         "flags (e.g. '-O0;-O2;-Os;-O0 -g'); each must print the expected output")
    ap.add_argument("--also-variants", default="", metavar="FLAGS;FLAGS...",
                    help="also build every run/test case with each of these flag sets, from the front end of "
                         "its default build, and report them as a second list (what a separate "
                         "`-k run/ -k test/ --variants FLAGS` run reports)")
    ap.add_argument("--no-shared-front-end", action="store_true",
                    help="compile every flag set of a test separately (no `charmc --variants`)")
    ap.add_argument("--check-front-unchanged", action="store_true",
                    help="with --also-variants: also check that no flag set's back end changes the shared front "
                         "end's CIR/HIR (tests/front_digest.py; what tests/unit/test_variants.py's "
                         "CodegenUnchangedTests checks, which CHARMI_FRONT_DIGESTS=corpus then skips)")
    ap.add_argument("--trap-audit", action="store_true",
                    help="with --also-variants: also trap-audit the -O0 IR of the single-file run programs "
                         "(tests/trap_audit_hook.py; what tests/unit/test_trap_audit.py's test_every_program checks "
                         "for them, which CHARMI_TRAP_AUDIT=corpus then leaves out)")
    ap.add_argument("--cache-twice", action="store_true",
                    help="judge every case three times (the second build from the build cache, the third with the "
                         "checkers' results from its `check` namespace, phase 7c) and fail if the results differ; "
                         "at -O0, plus one run case also built with -g")
    ap.add_argument("--cache-smoke", action="store_true",
                    help="fast pre-merge subset of --cache-twice (~32 representative run/reject/test/package cases, "
                         "including -g and file:// remote cache legs; D-2485)")
    ap.add_argument("--cache-sample-every", type=int, default=0, metavar="N",
                    help="with --cache-twice: judge one case in N (chosen by --sample-seed, so the picks rotate) "
                         "plus every case --touched-since names, not all of them; 0: all (the default)")
    ap.add_argument("--touched-since", default="", metavar="REF",
                    help="the cases whose files differ from REF (git diff) are always in --cache-smoke's and "
                         "--cache-sample-every's selection")
    ap.add_argument("--sample-seed", default="", metavar="SEED",
                    help="sample the gate's work, deterministically from SEED (./ci.sh --sample: HEAD's tree hash): "
                         "each case is built with one of the --also-variants flag sets, every "
                         f"{FULL_VARIANTS_EVERY}th case with all of them, and --cache-smoke picks its cases by SEED; "
                         "the same SEED reproduces the same run (master-ci runs unsampled)")
    ap.add_argument("--shard", default="", metavar="K/N",
                    help="run only shard K of N of the corpus cases (a stable hash of the case's path); tests/unit "
                         "(--unit) runs in shard 1 only (master-ci's fast tier runs the corpus as N shards)")
    ap.add_argument("--cache-twice-remote", type=int, default=REMOTE_EVERY, metavar="N",
                    help="with --cache-twice: every Nth case (by a stable hash of its name) is also built by a writer "
                         "and a reader of a file:// remote with empty local caches (phase 12l); 0: none, 1: all "
                         f"(default {REMOTE_EVERY})")
    return ap

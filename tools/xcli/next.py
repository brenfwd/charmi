"""./x next: the new compiler's package (charmc2/): check, build, test, corpus and its own lint.

The package's binary, build/next/charmc, is built by stage 0 (xcli/stage0.py: the pinned prebuilt `charmi`, else the
old compiler); `check` and `test` use the installed compiler (`$CHARMC`, build/dev/charmc or the cached HEAD one: the
same lookup as `./x check`).  `corpus` runs tests/run_tests.py with that binary and counts a
case as not yet supported when the compiler says so (`charmc: not implemented: WHAT`, exit status 70: charmc2/PLAN.md
section 1) or does not exist, as a failure for any other wrong result.  Results are kept in build/next/corpus.json so
the next run can name the cases that started or stopped passing; build/corpus/last.log keeps the last run per case,
and `--diff OLDLOG` names the cases that fail or pass now against such a log.  build/next/corpus.jsonl keeps the
reason of every case that did not pass (next_reasons); `corpus --reasons [-n TOP]` prints their histogram.  `gate` and `selfhost` are in next_gate."""

from __future__ import annotations

import json
import hashlib
import os
import re
import shlex
import subprocess
import sys

from xcli.build import find_fast_charmc, llvm_link_words, llvm_lld_words
from xcli import next_affected, next_gate, next_land, next_reasons, next_smoke, stage0
from xcli.common import ROOT

PACKAGE = os.path.join(ROOT, "charmc2")
SOURCES = os.path.join(PACKAGE, "src")
OUT_DIR = os.path.join(ROOT, "build", "next")
BINARY = os.path.join(OUT_DIR, "charmc")
RESULTS = os.path.join(OUT_DIR, "corpus.json")
CHECKS = ("layers.py", "clean.py", "foundations.py", "sizes.py", "workarounds.py", "tables.py", "fallbacks.py", "patterns.py", "encodings.py", "testonly.py", "pinned_deps.py", "exports_header.py", "pub_doc.py",
          "stub_rows.py", "module_state.py", "no_catch_all.py", "cli_flags.py", "diag_codes.py")
SOURCE_CHECKS = ("clones.py", "magic_numbers.py")  # under tools/, given the source directory
CORPUS_DIR = os.path.join(ROOT, "build", "corpus")
REASONS = os.path.join(OUT_DIR, "corpus.jsonl")  # one JSON reason per case that did not pass (next_reasons)
LAST_LOG = os.path.join(CORPUS_DIR, "last.log")  # one `verdict<TAB>case` line per case of the last run
USAGE = ("usage: ./x next check [--own] | build | test [--own] [DIR...] | test --affected [REV] [--dry-run] | corpus [-k PATTERN]... [-j N] [--diff OLDLOG] | corpus --reasons [-n TOP] | lint | "
         "fmt [--write] | gate [--push] | selfhost [--backend native|llvm] | selfbuild [--prepare] | smoke | land BOOKMARK... [--dry-run] [--workspace DIR]")

ERROR_LINE = re.compile(r"^error(\[\w+\])?: ", re.MULTILINE)
STEP_ERROR_LINE = re.compile(r"^error\[K\d+\]: ", re.MULTILINE)  # the manifest and its build steps
# The state (`std_copy_state`) for which a build here last made target/embedded-std.
STD_COPY_RECORD = os.path.join(PACKAGE, "target", "embedded-std.checked")
TEST_BLOCK = re.compile(r'^\s*test\s+"', re.MULTILINE)
CASE_LINE = re.compile(r"^(PASS|FAIL|TEST BUG|SKIP)\s+(\S.*)$")
UNSUPPORTED = re.compile(r"^\s*charmc: not implemented:", re.MULTILINE)
STATUS_70 = re.compile(r"(?:exit|status)[^\n]*\b70\b")

PASS, FAIL, NOT_YET = "pass", "fail", "not yet supported"
DEFAULT_TOP = 30  # rows of `corpus --reasons`


def own_std_env() -> dict[str, str]:
    """The environment in which the installed compiler reads this checkout's `std/`, not its own copy."""
    return {**os.environ, "CHARMI_STDLIB": os.path.join(ROOT, "std"), "CHARMC2_STD_STAMP": stage0.std_stamp(ROOT)}


def run(argv: list[str], cwd: str = ROOT, env: dict[str, str] | None = None) -> int:
    return subprocess.run(argv, cwd=cwd, env=env or own_std_env(), check=False).returncode


OWN = "--own"
OWN_UNBUILT = "x next: build/next/charmc could not be built (run `./x next build`)"


def split_test_words(argv: list[str]) -> tuple[list[str], list[str]]:
    """The options of a `test` command line (`--no-run`, `--filter TEXT`, ...) and its directories."""
    flags, dirs = [], []
    words = iter(argv)
    for word in words:
        if word == "--filter":
            flags += [word, next(words, "")]
        elif word.startswith("-"):
            flags.append(word)
        else:
            dirs.append(word)
    return flags, dirs


def own_test(argv: list[str]) -> int:
    """`test --own [--no-run] [DIR...]`: this tree's compiler (build/next/charmc, made current first) runs the
    package's tests, as `whole_package_test` and `test DIR...` run them with the installed compiler.  It reads this
    checkout's std, skips the cache and links LLVM by handing each `--link-arg` to ld.lld (`llvm_lld_words`)."""
    if not current_binary():
        print(OWN_UNBUILT, file=sys.stderr)
        return 1
    flags, dirs = split_test_words(argv)
    files = [f for d in dirs for f in test_files(source_dir(d))]
    if dirs and not files:
        print("0 tests (no `test` block in " + ", ".join(dirs) + ")")
        return 0
    env = {**own_std_env(), "CHARMI_NO_CACHE": "1"}
    return run([BINARY, "test", *llvm_lld_words(), *flags, *files], cwd=PACKAGE, env=env)


def cmd_check(argv: list[str]) -> int:
    """Every module of the package, its `test` blocks included, through the front end and the CIR checks.

    `charmc check` covers only what `main` reaches (nothing, while `main` is a stub), and `check --tests` stops
    before the CIR checks (linearity, borrows).  A test build of the whole package checks every module, and its
    calls through `dyn` views see every implementation the package has; `--no-run` stops before running.
    A test build of one file checks only that file's program, so it can miss errors the package shows.
    `test` does not build `bench` blocks, so `bench --list` (which builds them without running) runs beside it.
    `--own`: this tree's compiler builds the test executable of the whole package and runs nothing (`test --own
    --no-run`); it has no `bench` command yet, so the bench blocks are left to the installed compiler."""
    if argv[:1] == [OWN]:
        return own_test(["--no-run", *argv[1:]])
    charmc = find_fast_charmc()
    llvm = llvm_link_words()
    steps = {
        "test": [charmc, "test", "--no-run", *llvm, *argv],
        "bench": [charmc, "bench", "--list", *llvm, *argv],
    }
    status = 0
    for name, (out, returncode) in check_steps(steps, own_std_env()).items():
        sys.stdout.write(out)
        # an error line fails the step even when the compiler exits 0 for it
        step_status = returncode or (1 if ERROR_LINE.search(out) else 0)
        if step_status:
            print(f"x next check: the {name} step failed (exit {returncode})", file=sys.stderr)
        status = status or step_status
    return status


def std_copy_state(env: dict[str, str]) -> str:
    """What decides whether a build runs charmc2/charmi.toml's `[[build.step]]` (the copy of std/) again."""
    with open(os.path.join(PACKAGE, "charmi.toml"), "rb") as f:
        return f"{env.get('CHARMC2_STD_STAMP', '')} {hashlib.sha256(f.read()).hexdigest()}\n"


def check_steps(steps: dict[str, list[str]], env: dict[str, str]) -> dict[str, tuple[str, int]]:
    """Runs the builds of `x next check`; returns each one's (output, exit status).

    They run side by side when a build here has already made the build step's copy of this std: none runs the step
    then.  Otherwise they run one after the other: two builds that both run the step copy into one directory at
    once, and `cp` fails (K0206)."""
    state = std_copy_state(env)
    beside = os.path.isfile(STD_COPY_RECORD) and open(STD_COPY_RECORD, encoding="utf-8").read() == state
    jobs, outputs = {}, {}
    for name, step in steps.items():
        jobs[name] = subprocess.Popen(step, cwd=PACKAGE, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True)
        if not beside:
            outputs[name], _ = jobs[name].communicate()
    for name, job in jobs.items():
        if name not in outputs:
            outputs[name], _ = job.communicate()
    # A build that reports no manifest or build-step error (K....) got past the step.
    if not beside and not any(STEP_ERROR_LINE.search(out) for out in outputs.values()):
        os.makedirs(os.path.dirname(STD_COPY_RECORD), exist_ok=True)
        with open(STD_COPY_RECORD, "w", encoding="utf-8") as f:
            f.write(state)
    return {name: (outputs[name], job.returncode) for name, job in jobs.items()}


def failed(job: subprocess.CompletedProcess[str]) -> bool:
    """Whether a build of the compiler failed: its status, or an error line in what it printed."""
    return bool(job.returncode or ERROR_LINE.search(job.stdout))


def build_binary(argv: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Stage 0 (xcli/stage0.py) builds build/next/charmc, `argv` passed on; its output is captured."""
    compiler = stage0.for_next()
    print(f"x next: stage 0 is {compiler.origin} ({compiler.path})", file=sys.stderr)
    if compiler.kind == stage0.CHARMI:
        stage0.embed_std(PACKAGE, os.path.join(ROOT, "std"))
    os.makedirs(OUT_DIR, exist_ok=True)
    command = [*stage0.build_argv(compiler, BINARY), *argv]
    job = subprocess.run(command, cwd=PACKAGE, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         check=False)
    if compiler.kind == stage0.CHARMI and failed(job) and not env.get("CHARMI_NO_CACHE"):
        # The pinned stage 0 trusts a saved query table that an earlier tree left in the shared cache: a computation
        # that reads a type's annotations, a type function's members or a closure's shape stays green when they
        # changed, so it dies (`internal error ...: body`) or reports a method or a type the edit made right (N0004,
        # T0001).  charmc2 has the fixes (sema/decl/written.charmi `Written.of_type`, sema/decl/typedecl.charmi
        # `closure_decl`; driver/build/warm_edits_test.charmi); drop this retry when stage 0 is re-pinned to a build
        # with them.
        print("x next: stage 0 failed with its saved query table; building again without its cache", file=sys.stderr)
        job = subprocess.run(command, cwd=PACKAGE, env={**env, "CHARMI_NO_CACHE": "1"}, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, check=False)
    return job


def cmd_build(argv: list[str]) -> int:
    """Builds build/next/charmc and says so: a compile error fails the build and is followed by a verdict line."""
    job = build_binary(argv, own_std_env())
    sys.stdout.write(job.stdout)
    # an error line fails the build even when the compiler exits 0 for it
    if job.returncode or ERROR_LINE.search(job.stdout):
        print(f"x next build: FAILED (exit {job.returncode})", file=sys.stderr)
        return job.returncode or 1
    print(f"x next build: ok ({BINARY})")
    return 0


def source_dir(arg: str) -> str:
    """The directory a `test` argument names: `base`, `src/base` or `charmc2/src/base`."""
    for base in (SOURCES, PACKAGE, ROOT):
        path = os.path.join(base, arg)
        if os.path.isdir(path):
            return path
    sys.exit(f"x next: no source directory {arg!r} (try one under charmc2/src)")


def test_files(directory: str) -> list[str]:
    """The modules below `directory` that hold `test` blocks (fixture directories hold inputs, not tests)."""
    found = []
    for folder, dirs, names in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d != "fixtures")
        for name in sorted(names):
            path = os.path.join(folder, name)
            if name.endswith(".charmi") and TEST_BLOCK.search(read_text(path)):
                found.append(path)
    return found


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def parse_affected(argv: list[str]) -> tuple[str, bool]:
    """`--affected [REV] [--dry-run]`: the base revision (default rewrite@origin) and whether to only print."""
    rest = [a for a in argv[1:] if a != "--dry-run"]
    if len(rest) > 1 or any(a.startswith("-") for a in rest):
        sys.exit(f"x next test: unexpected {rest[-1]!r}\n{USAGE}")
    return (rest[0] if rest else next_affected.DEFAULT_BASE), "--dry-run" in argv


def affected_tests(base: str) -> list[str] | None:
    """The test modules (repository-relative paths) a change since `base` reaches, after printing what was selected and why;
    None when the change reaches every module (run the whole package)."""
    graph = next_affected.build_graph(ROOT)
    changed = next_affected.changed_files(ROOT, base)
    selection = next_affected.select(graph, changed)
    print("\n".join(next_affected.report(selection, changed, len(graph.tests))), flush=True)
    if selection.everything:
        return None
    return selection.tests


def whole_package_test(extra: list[str]) -> int:
    """One test executable for the whole package (`extra`: e.g. `--filter` words choosing the tests it runs).
    The old compiler's whole-package test cache misses edits to `@embed_file` fixtures and replays stale
    results; per-file runs are correct.  The old compiler is stage 0 only and is being retired, so this run
    skips its cache rather than fixing it.  Goes with the old compiler at cutover."""
    os.environ["CHARMI_NO_CACHE"] = "1"
    return run([find_fast_charmc(), "test", *llvm_link_words(), *extra], cwd=PACKAGE)


def cmd_test(argv: list[str]) -> int:
    if argv[:1] == [OWN]:
        return own_test(argv[1:])
    if argv and argv[0] == "--affected":
        base, dry_run = parse_affected(argv)
        files = affected_tests(base)
        if dry_run:
            return 0
        if files is None:
            return whole_package_test([])
        if not files:
            print("x next test --affected: nothing to run (no test module imports a changed file)")
            return 0
        if len(files) <= next_affected.PER_FILE_MAX:
            return run([find_fast_charmc(), "test", *llvm_link_words(), *(os.path.join(ROOT, f) for f in files)],
                       cwd=PACKAGE)
        print(f"x next test --affected: more than {next_affected.PER_FILE_MAX} modules: one whole-package build, "
              "running only their tests", flush=True)
        return whole_package_test([w for f in files for w in ("--filter", next_affected.module_filter(f))])
    if not argv:
        return whole_package_test([])
    charmc = find_fast_charmc()
    # backend/llvm calls LLVM through std.llvm, which links it statically (tools/llvm_config.py).
    llvm = llvm_link_words()
    files = [f for d in argv for f in test_files(source_dir(d))]
    if not files:
        print("0 tests (no `test` block in " + ", ".join(argv) + ")")
        return 0
    return run([charmc, "test", *llvm, *files], cwd=PACKAGE)


def binary_is_current() -> bool:
    """Is build/next/charmc newer than every source file of the package (so it is this tree's compiler)?"""
    if not os.path.exists(BINARY):
        return False
    built = os.path.getmtime(BINARY)
    for folder, _, names in os.walk(SOURCES):
        if any(n.endswith(".charmi") and os.path.getmtime(os.path.join(folder, n)) > built for n in names):
            return False
    return True


def current_binary() -> bool:
    """Makes build/next/charmc this tree's compiler: rebuilt first when a source file is newer.  Building uses the
    build cache even under CHARMI_NO_CACHE (the gate's uncached test run is about test results, not this binary).
    False when it could not be built."""
    if binary_is_current():
        return True
    env = {k: v for k, v in own_std_env().items() if k != "CHARMI_NO_CACHE"}
    job = build_binary([], env)
    return not failed(job) and os.path.exists(BINARY)


def fmt_compiler() -> str:
    """The formatter the tree is judged by: build/next/charmc (the new compiler's own `fmt`), made current first.
    Only when it cannot be built is the installed compiler's `fmt` used, and that is said."""
    if not current_binary():
        print("x next fmt: build/next/charmc could not be built; using the installed compiler's fmt",
              file=sys.stderr)
        return find_fast_charmc()
    return BINARY


def cmd_fmt(argv: list[str]) -> int:
    """Is every source file of the new tree formatted, by the new compiler's `fmt`?  `--write` formats them."""
    mode = [] if argv == ["--write"] else ["--check"]
    if argv not in ([], ["--write"]):
        sys.exit(f"x next fmt: unexpected {argv[0]!r}\n{USAGE}")
    status = run([fmt_compiler(), "fmt", *mode, SOURCES], cwd=PACKAGE)
    print("x next fmt: " + ("ok" if status == 0 else "FAILED (run `./x next fmt --write`)"))
    return status


def cmd_lint(argv: list[str]) -> int:
    """The tests that need no compiler: layering, clean room, `unsafe` only in the foundations, file sizes, test-only
    modules named `*_test`, no silent fallback on a lookup that cannot miss, the table, pattern and encoding
    lints, and the source checks (duplicated code, magic numbers)."""
    failed = [name for name in CHECKS if run([sys.executable, os.path.join(PACKAGE, "tests", name), *argv]) != 0]
    failed += [name for name in SOURCE_CHECKS if run([sys.executable, os.path.join(ROOT, "tools", name), SOURCES]) != 0]
    print("x next lint: " + ("FAILED: " + ", ".join(failed) if failed else "ok"))
    return 1 if failed else 0


class CorpusArgs:
    """The words of `corpus`: what is forwarded to the runner, the `--diff` log, `--reasons` and its `-n` row count."""

    def __init__(self, forwarded: list[str], diff: str, reasons: bool, top: int, rest: list[str]):
        self.forwarded, self.diff, self.reasons, self.top, self.rest = forwarded, diff, reasons, top, rest


def parse_corpus_args(argv: list[str]) -> CorpusArgs:
    """`-k` and `-j` are forwarded; `--reasons` prints the histogram of the last run's reasons (after a run when others are given)."""
    forwarded: list[str] = []
    diff = ""
    reasons = False
    top = DEFAULT_TOP
    rest = list(argv)
    while rest and rest[0] in ("-k", "-j", "--diff", "--reasons", "-n"):
        flag = rest[0]
        if flag == "--reasons":
            reasons = True
            rest = rest[1:]
            continue
        if len(rest) < 2:
            sys.exit(f"x next corpus: {flag} needs a value")
        if flag == "--diff":
            diff = rest[1]
        elif flag == "-n":
            top = parse_top(rest[1])
        else:
            forwarded += rest[:2]
        rest = rest[2:]
    return CorpusArgs(forwarded, diff, reasons, top, rest)


def parse_top(word: str) -> int:
    if not word.isdigit() or int(word) == 0:
        sys.exit("x next corpus: -n needs a positive number")
    return int(word)


def format_log(results: dict[str, str]) -> str:
    return "".join(f"{v}\t{n}\n" for n, v in sorted(results.items()))


def read_log(path: str) -> dict[str, str]:
    """case -> verdict from a corpus log; exits when the file is missing."""
    try:
        text = read_text(path)
    except OSError as e:
        sys.exit(f"x next corpus: cannot read {path}: {e.strerror}")
    return {name: verdict for verdict, _, name in (line.partition("\t") for line in text.splitlines()) if name}


def diff_logs(old: dict[str, str], new: dict[str, str]) -> tuple[list[str], list[str]]:
    """(newly failing, newly passing) case names; a case missing from `old` was not passing, one missing from `new` is ignored."""
    failing = [n for n, v in sorted(new.items()) if v != PASS and old.get(n) == PASS]
    passing = [n for n, v in sorted(new.items()) if v == PASS and old.get(n, NOT_YET) != PASS]
    return failing, passing


def show_diff(old: dict[str, str], new: dict[str, str]) -> None:
    failing, passing = diff_logs(old, new)
    for label, names in (("newly failing", failing), ("newly passing", passing)):
        print(f"{label}: {len(names)}")
        for n in names:
            print("  " + n)


def binary_problem() -> str:
    """Why build/next/charmc cannot be trusted ("" when it can): missing, or older than a source of charmc2/src."""
    if not os.access(BINARY, os.X_OK):
        return f"no {os.path.relpath(BINARY, ROOT)} (run `./x next build`)"
    built = os.path.getmtime(BINARY)
    newest = max((os.path.getmtime(os.path.join(d, f)) for d, _, names in os.walk(SOURCES) for f in names), default=0.0)
    if newest > built:
        return f"{os.path.relpath(BINARY, ROOT)} is older than charmc2/src (run `./x next build`)"
    return ""


def runner_command(extra: list[str]) -> list[str]:
    return ["uv", "run", "python", os.path.join(ROOT, "tests", "run_tests.py"), *extra]


def runner_lines(extra: list[str], env: dict[str, str]) -> list[str]:
    done = subprocess.run(runner_command(extra), cwd=ROOT, env=env, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, check=False)
    return done.stdout.splitlines()


def split_cases(lines: list[str]) -> dict[str, tuple[str, str]]:
    """case name -> (runner status, detail) from the runner's output (a case line, then its indented detail)."""
    detail: dict[str, list[str]] = {}
    status: dict[str, str] = {}
    current = ""
    for line in lines:
        m = CASE_LINE.match(line)
        if m and not line.startswith("    "):
            current = m.group(2)
            status[current] = m.group(1)
            detail[current] = []
        elif current and line.startswith("    "):
            detail[current].append(line)
    return {name: (status[name], "\n".join(detail[name])) for name in sorted(status)}


def classify(cases: dict[str, tuple[str, str]]) -> dict[str, str]:
    """case name -> pass | fail | not yet supported."""
    return {name: verdict(status, detail) for name, (status, detail) in cases.items()}


def reason_records(cases: dict[str, tuple[str, str]], results: dict[str, str]) -> list[dict[str, str]]:
    return [next_reasons.record(name, results[name], detail) for name, (_, detail) in cases.items() if results[name] != PASS]


def store_reasons(cases: dict[str, tuple[str, str]], results: dict[str, str]) -> None:
    """Writes build/next/corpus.jsonl: the reasons of this run's cases that did not pass, beside the earlier ones of cases not run now."""
    kept = [r for r in load_reasons() if r["case"] not in results]
    os.makedirs(OUT_DIR, exist_ok=True)
    next_reasons.write_records(REASONS, kept + reason_records(cases, results))


def load_reasons() -> list[dict[str, str]]:
    try:
        return next_reasons.read_records(REASONS)
    except (OSError, ValueError):
        return []


def show_reasons(top: int) -> None:
    records = load_reasons()
    print(f"{len(records)} cases did not pass (build/next/corpus.jsonl); top {top} reasons:")
    for line in next_reasons.histogram(records, top):
        print(line)


def verdict(runner_status: str, detail: str) -> str:
    if runner_status in ("PASS", "SKIP"):
        return PASS
    if UNSUPPORTED.search(detail) and STATUS_70.search(detail):
        return NOT_YET
    return FAIL


def load_results() -> dict[str, str]:
    try:
        with open(RESULTS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def store_results(results: dict[str, str]) -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(RESULTS, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=0, sort_keys=True)
        f.write("\n")


def show_changes(before: dict[str, str], now: dict[str, str]) -> None:
    gained = [n for n, v in now.items() if v == PASS and before.get(n, NOT_YET) != PASS]
    lost = [n for n, v in now.items() if v != PASS and before.get(n) == PASS]
    for label, names in (("newly passing", gained), ("no longer passing", lost)):
        if names:
            print(f"{label}: {len(names)}")
            for n in names[:20]:
                print("  " + n)
            if len(names) > 20:
                print(f"  ... and {len(names) - 20} more")


def cmd_corpus(argv: list[str]) -> int:
    args = parse_corpus_args(argv)
    if args.rest:
        sys.exit(f"x next corpus: unexpected {args.rest[0]!r}\n{USAGE}")
    if args.reasons and not args.forwarded and not args.diff:
        show_reasons(args.top)
        return 0
    problem = binary_problem()
    if problem:
        print(f"x next corpus: {problem}", file=sys.stderr)
        return 1
    cases = split_cases(runner_lines(["--compiler", shlex.quote(BINARY), *args.forwarded], own_std_env()))
    results = classify(cases)
    before = load_results()
    counts = {v: sum(1 for r in results.values() if r == v) for v in (PASS, FAIL, NOT_YET)}
    show_changes(before, results)
    if args.diff:
        show_diff(read_log(args.diff), results)
    for name in (n for n, v in results.items() if v == FAIL):
        print(f"FAIL {name}")
    print(f"{counts[PASS]} passed, {counts[FAIL]} failed, {counts[NOT_YET]} not yet supported (of {len(results)})")
    store_results({**before, **results})
    store_reasons(cases, results)
    os.makedirs(CORPUS_DIR, exist_ok=True)
    with open(LAST_LOG, "w", encoding="utf-8") as f:
        f.write(format_log(results))
    if args.reasons:
        show_reasons(args.top)
    return 0 if counts[FAIL] == 0 else 1


COMMANDS = {"check": cmd_check, "build": cmd_build, "test": cmd_test, "corpus": cmd_corpus, "lint": cmd_lint, "fmt": cmd_fmt,
            "gate": next_gate.cmd_gate, "selfhost": next_gate.cmd_selfhost,
            "selfbuild": next_gate.cmd_selfbuild, "smoke": next_smoke.cmd_smoke,
            "land": lambda argv: next_land.main(argv, ROOT)}


def main(cmd: str, argv: list[str]) -> int:
    if not argv or argv[0] not in COMMANDS:
        print(USAGE, file=sys.stderr)
        return 2
    return COMMANDS[argv[0]](argv[1:])

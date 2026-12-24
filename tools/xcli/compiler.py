"""./x check | build | test | corpus | lint | fmt (and gate, selfhost, selfbuild, land: compiler_gate,
compiler_land): the compiler's package, compiler/.

`build` makes build/bin/charmi with stage 0 (xcli/stage0.py: the pinned prebuilt `charmi`, else the bootstrap
chain's).  `check`, `test`, `fmt` and `corpus` judge the tree with that binary, this tree's own compiler, made current
first, so no other compiler judges the package.  `corpus` runs
tests/run_tests.py with that binary and counts a case as not yet supported when the compiler says so
(`charmi: not implemented: WHAT`, exit status 70: compiler/PLAN.md section 1), as a failure for any other wrong
result.  Results are kept in build/compiler/corpus.json so the next run can name the cases that started or stopped
passing; build/corpus/last.log keeps the last run per case, and `--diff OLDLOG` names the cases that fail or pass now
against such a log.  `--no-regressions OLDLOG` does the same and judges only that: it exits 1 when a case that passed
in OLDLOG does not pass now, after a second run alone of those that timed out (the land gate's corpus stage).  build/compiler/corpus.jsonl keeps the reason of every case that did not pass (compiler_reasons);
`corpus --reasons [-n TOP]` prints their histogram."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time

from xcli.build import llvm_lld_words, unittest_arguments
from xcli import compiler_affected, compiler_gate, compiler_land, compiler_reasons, compiler_smoke, stage0
from xcli.common import ROOT

PACKAGE = os.path.join(ROOT, "compiler")
SOURCES = os.path.join(PACKAGE, "src")
OUT_DIR = os.path.join(ROOT, "build", "compiler")  # what the commands keep between runs
BINARY = os.path.join(ROOT, "build", "bin", "charmi")
RESULTS = os.path.join(OUT_DIR, "corpus.json")
CHECKS = ("layers.py", "foundations.py", "sizes.py", "workarounds.py", "tables.py", "fallbacks.py", "patterns.py", "encodings.py", "testonly.py", "pinned_deps.py", "exports_header.py", "pub_doc.py",
          "stub_rows.py", "module_state.py", "no_catch_all.py", "cli_flags.py", "diag_codes.py")
SOURCE_CHECKS = ("clones.py", "magic_numbers.py")  # under tools/, given the source directory
CORPUS_DIR = os.path.join(ROOT, "build", "corpus")
REASONS = os.path.join(OUT_DIR, "corpus.jsonl")  # one JSON reason per case that did not pass (compiler_reasons)
LAST_LOG = os.path.join(CORPUS_DIR, "last.log")  # one `verdict<TAB>case` line per case of the last run
USAGE = ("usage: ./x check [FILE...] | build [--optimized] | test [--no-run] [--filter TEXT] [DIR|FILE|UNITTEST...] | "
         "test --affected [REV] [--dry-run] | corpus [-k PATTERN]... [-j N] [--diff OLDLOG] [--no-regressions OLDLOG] | "
         "corpus --reasons [-n TOP] | "
         "lint | fmt [--write] | gate [--push] | selfhost [--backend native|llvm] | selfbuild | smoke | "
         "land BOOKMARK... [--dry-run] [--workspace DIR]")
OPTIMIZED = "--optimized"
LOOP_USAGE = "usage: ./x loop [-k CASE]... [FILE|DIR|UNITTEST...]"
UNBUILT = "x: build/bin/charmi could not be built (run `./x build`)"

ERROR_LINE = re.compile(r"^error(\[\w+\])?: ", re.MULTILINE)
TEST_BLOCK = re.compile(r'^\s*test\s+"', re.MULTILINE)
CASE_LINE = re.compile(r"^(PASS|FAIL|TEST BUG|SKIP)\s+(\S.*)$")
UNSUPPORTED = re.compile(r"^\s*charmi: not implemented:", re.MULTILINE)
TIMED_OUT = re.compile(r"\btimed out after [\d.]+s$", re.MULTILINE)  # tests/corpus_runner/judge.py
STATUS_70 = re.compile(r"(?:exit|status)[^\n]*\b70\b")

PASS, FAIL, NOT_YET = "pass", "fail", "not yet supported"
DEFAULT_TOP = 30  # rows of `corpus --reasons`


def own_std_env() -> dict[str, str]:
    """The environment in which a compiler reads this checkout's `std/`, not its own copy."""
    return {**os.environ, "CHARMI_STDLIB": os.path.join(ROOT, "std"), "CHARMI_STD_STAMP": stage0.std_stamp(ROOT)}


def run(argv: list[str], cwd: str = ROOT, env: dict[str, str] | None = None) -> int:
    return subprocess.run(argv, cwd=cwd, env=env or own_std_env(), check=False).returncode


def failed(job: subprocess.CompletedProcess[str]) -> bool:
    """Whether a compiler run failed: its status, or an error line in what it printed (even with exit 0)."""
    return bool(job.returncode or ERROR_LINE.search(job.stdout))


def checker_of(target: str) -> str | None:
    """The compiler `./x check FILE` runs: stage 0 for a file of compiler/, which is written in the language stage 0
    accepts and is built by it (optimized, so seconds; no build first); this tree's compiler for any other file.
    None when that one could not be built."""
    if target.startswith(PACKAGE + os.sep):
        return stage0.find().path
    return BINARY if current_binary() else None


def cmd_check(argv: list[str]) -> int:
    """`charmi check` of each FILE given (`checker_of` says by which compiler).  No FILE: every module of the package, its `test`
    blocks included, through the front end and the CIR checks: the compiler builds the test executable of the whole
    package and runs nothing (`test --no-run`).

    `charmi check` covers only what `main` reaches, and a test build of one file checks only that file's program, so
    it can miss errors the package shows.  A test build of the whole package checks every module, and its calls
    through `dyn` views see every implementation the package has.  `bench` blocks are not built: charmi has no
    `bench` command yet (compiler/src/cli/TODO.md)."""
    if not argv:
        return own_test(["--no-run"], [])
    status = 0
    for target in (os.path.abspath(f) for f in argv):
        compiler = checker_of(target)
        if not compiler:
            print(UNBUILT, file=sys.stderr)
            return 1
        done = subprocess.run([compiler, "check", target], cwd=PACKAGE, env=own_std_env(), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, check=False)
        sys.stdout.write(done.stdout)
        if failed(done):
            print(f"x check: {os.path.relpath(target, ROOT)} failed (exit {done.returncode})", file=sys.stderr)
            status = 1
    return status


def build_binary(argv: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Stage 0 builds build/bin/charmi, `argv` passed on; its output is captured.  `--optimized` builds it at -O2: four
    times slower to build than the native back end's -O0, over four times faster to run, so it pays when the whole
    corpus and the whole package's tests follow (the land gate)."""
    backend = "llvm" if OPTIMIZED in argv else "native"
    flags = ["-O2" if a == OPTIMIZED else a for a in argv]
    compiler = stage0.find()
    print(f"x build: stage 0 is {compiler.origin} ({compiler.path})", file=sys.stderr)
    if compiler.kind == stage0.CHARMI:
        stage0.embed_std(PACKAGE, os.path.join(ROOT, "std"))
    os.makedirs(os.path.dirname(BINARY), exist_ok=True)
    return subprocess.run([*stage0.build_argv(compiler, BINARY, backend), *flags], cwd=PACKAGE, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False)


def cmd_build(argv: list[str]) -> int:
    """Builds build/bin/charmi and says so: a compile error fails the build and is followed by a verdict line."""
    job = build_binary(argv, own_std_env())
    sys.stdout.write(job.stdout)
    if failed(job):
        print(f"x build: FAILED (exit {job.returncode})", file=sys.stderr)
        return job.returncode or 1
    print(f"x build: ok ({os.path.relpath(BINARY, ROOT)})")
    return 0


def source_dir(arg: str) -> str | None:
    """The compiler source directory a `test` argument names (`base`, `src/base` or `compiler/src/base`), if any."""
    for base in (SOURCES, PACKAGE):
        path = os.path.join(base, arg)
        if os.path.isdir(path):
            return path
    return None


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


def test_folders(directory: str) -> list[str]:
    """The directories below `directory` with a module that holds `test` blocks: `charmi test DIR` builds one executable
    of a directory's own modules, where a file each is an executable each."""
    return sorted({os.path.dirname(path) for path in test_files(directory)})


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def parse_affected(argv: list[str]) -> tuple[str, bool]:
    """`--affected [REV] [--dry-run]`: the base revision (default rewrite@origin) and whether to only print."""
    rest = [a for a in argv[1:] if a != "--dry-run"]
    if len(rest) > 1 or any(a.startswith("-") for a in rest):
        sys.exit(f"x test: unexpected {rest[-1]!r}\n{USAGE}")
    return (rest[0] if rest else compiler_affected.DEFAULT_BASE), "--dry-run" in argv


def affected_tests(base: str) -> list[str] | None:
    """The test modules (repository-relative paths) a change since `base` reaches, after printing what was selected and why;
    None when the change reaches every module (run the whole package)."""
    graph = compiler_affected.build_graph(ROOT)
    changed = compiler_affected.changed_files(ROOT, base)
    selection = compiler_affected.select(graph, changed)
    print("\n".join(compiler_affected.report(selection, changed, len(graph.tests))), flush=True)
    if selection.everything:
        return None
    return selection.tests


def own_test(flags: list[str], files: list[str]) -> int:
    """This tree's compiler (build/bin/charmi, made current first) builds and runs the tests of `files`, or of the
    whole package when there are none: one test executable.  It reads this checkout's std, skips the cache and links
    LLVM statically by handing each `--link-arg` to ld.lld (`llvm_lld_words`; backend/llvm reaches LLVM through
    std.llvm, tools/llvm_config.py)."""
    if not current_binary():
        print(UNBUILT, file=sys.stderr)
        return 1
    env = {**own_std_env(), "CHARMI_NO_CACHE": "1"}
    return run([BINARY, "test", *llvm_lld_words(), *flags, *files], cwd=PACKAGE, env=env)


# The options of `charmi test` whose value is the next word.
VALUE_FLAGS = ("--filter", "-j", "--jobs", "-o", "--output")


def split_test_words(argv: list[str]) -> tuple[list[str], list[str]]:
    """The options of a `test` command line (`--no-run`, `--filter TEXT`, ...) and its other words."""
    flags, words = [], []
    rest = iter(argv)
    for word in rest:
        if word in VALUE_FLAGS:
            flags += [word, next(rest, "")]
        elif word.startswith("-"):
            flags.append(word)
        else:
            words.append(word)
    return flags, words


def charmi_target(arg: str) -> list[str] | None:
    """The test modules an argument names: a compiler source directory, or a `.charmi` file or directory anywhere
    (std/, tests/); None when it names none (it may be a unittest module)."""
    found = source_dir(arg)
    if found is not None:
        return test_folders(found)
    if os.path.isdir(arg):
        return test_folders(os.path.abspath(arg))
    if arg.endswith(".charmi") and os.path.isfile(arg):
        return [os.path.abspath(arg)]
    return None


def affected_test(argv: list[str]) -> int:
    """`test --affected [REV] [--dry-run]`: the test modules a change since REV reaches, in one executable; past
    PER_FILE_MAX modules, one whole-package build that runs only their tests."""
    base, dry_run = parse_affected(argv)
    files = affected_tests(base)
    if dry_run:
        return 0
    if files is None:
        return own_test([], [])
    if not files:
        print("x test --affected: nothing to run (no test module imports a changed file)")
        return 0
    if len(files) <= compiler_affected.PER_FILE_MAX:
        return own_test([], [os.path.join(ROOT, f) for f in files])
    print(f"x test --affected: more than {compiler_affected.PER_FILE_MAX} modules: one whole-package build, "
          "running only their tests", flush=True)
    return own_test([w for f in files for w in ("--filter", compiler_affected.module_filter(f))], [])


def cmd_test(argv: list[str]) -> int:
    """No argument: the whole package, one executable.  `--affected`: the modules a change reaches.  Otherwise each
    argument is a compiler source directory, a `.charmi` file or directory (their test modules run in one
    executable), or a tests/unit module (unittest)."""
    if argv[:1] == ["--affected"]:
        return affected_test(argv)
    flags, words = split_test_words(argv)
    files, unittests = [], []
    for word in words:
        named = charmi_target(word)
        if named is None:
            unittests.append(word)
        else:
            files += named
    if words and not files and not unittests:
        print("0 tests (no `test` block in " + ", ".join(words) + ")")
        return 0
    status = own_test(flags, files) if files or not unittests else 0
    if unittests:
        modules = unittest_arguments(unittests)
        if modules is None:
            sys.exit(f"x test: {' '.join(unittests)}: no compiler directory, .charmi path or tests/unit module\n{USAGE}")
        status = run(["uv", "run", "python", "-m", "unittest", *modules]) or status
    return status


def binary_is_current() -> bool:
    """Is build/bin/charmi newer than every source file of the package (so it is this tree's compiler)?"""
    if not os.path.exists(BINARY):
        return False
    built = os.path.getmtime(BINARY)
    for folder, _, names in os.walk(SOURCES):
        if any(n.endswith(".charmi") and os.path.getmtime(os.path.join(folder, n)) > built for n in names):
            return False
    return True


def current_binary() -> bool:
    """Makes build/bin/charmi this tree's compiler: rebuilt first when a source file is newer.  Building uses the
    build cache even under CHARMI_NO_CACHE (the gate's uncached test run is about test results, not this binary).
    False when it could not be built."""
    if binary_is_current():
        return True
    env = {k: v for k, v in own_std_env().items() if k != "CHARMI_NO_CACHE"}
    job = build_binary([], env)
    if failed(job):
        sys.stdout.write(job.stdout)
        return False
    return os.path.exists(BINARY)


def cmd_fmt(argv: list[str]) -> int:
    """Is every source file of the compiler formatted by its own `fmt` (build/bin/charmi, made current first)?
    `--write` formats them."""
    mode = [] if argv == ["--write"] else ["--check"]
    if argv not in ([], ["--write"]):
        sys.exit(f"x fmt: unexpected {argv[0]!r}\n{USAGE}")
    if not current_binary():
        print(UNBUILT, file=sys.stderr)
        return 1
    status = run([BINARY, "fmt", *mode, SOURCES], cwd=PACKAGE)
    print("x fmt: " + ("ok" if status == 0 else "FAILED (run `./x fmt --write`)"))
    return status


def cmd_lint(argv: list[str]) -> int:
    """The checks that need no compiler: the compiler's own (layering, `unsafe` only in the foundations,
    file sizes, test-only modules named `*_test`, no silent fallback on a lookup that cannot miss, the table,
    pattern and encoding lints), the source checks (duplicated code, magic numbers) and the repository's
    (tools/lint.py: std style, corpus lint, ...)."""
    failed = [name for name in CHECKS if run([sys.executable, os.path.join(PACKAGE, "tests", name), *argv]) != 0]
    failed += [name for name in SOURCE_CHECKS if run([sys.executable, os.path.join(ROOT, "tools", name), SOURCES]) != 0]
    if run([sys.executable, "-I", os.path.join(ROOT, "tools", "lint.py")]) != 0:
        failed.append("tools/lint.py")
    print("x lint: " + ("FAILED: " + ", ".join(failed) if failed else "ok"))
    return 1 if failed else 0


class CorpusArgs:
    """The words of `corpus`: what is forwarded to the runner, the `--diff` log (and whether only regressions
    against it fail the run), `--reasons` and its `-n` row count."""

    def __init__(self, forwarded: list[str], diff: str, reasons: bool, top: int, rest: list[str],
                 regressions_only: bool = False):
        self.forwarded, self.diff, self.reasons, self.top, self.rest = forwarded, diff, reasons, top, rest
        self.regressions_only = regressions_only


def parse_corpus_args(argv: list[str]) -> CorpusArgs:
    """`-k` and `-j` are forwarded; `--reasons` prints the histogram of the last run's reasons (after a run when others are given)."""
    forwarded: list[str] = []
    diff = ""
    regressions_only = False
    reasons = False
    top = DEFAULT_TOP
    rest = list(argv)
    while rest and rest[0] in ("-k", "-j", "--diff", "--no-regressions", "--reasons", "-n"):
        flag = rest[0]
        if flag == "--reasons":
            reasons = True
            rest = rest[1:]
            continue
        if len(rest) < 2:
            sys.exit(f"x corpus: {flag} needs a value")
        if flag in ("--diff", "--no-regressions"):
            diff = rest[1]
            regressions_only = flag == "--no-regressions"
        elif flag == "-n":
            top = parse_top(rest[1])
        else:
            forwarded += rest[:2]
        rest = rest[2:]
    return CorpusArgs(forwarded, diff, reasons, top, rest, regressions_only)


def parse_top(word: str) -> int:
    if not word.isdigit() or int(word) == 0:
        sys.exit("x corpus: -n needs a positive number")
    return int(word)


def format_log(results: dict[str, str]) -> str:
    return "".join(f"{v}\t{n}\n" for n, v in sorted(results.items()))


def read_log(path: str) -> dict[str, str]:
    """case -> verdict from a corpus log; exits when the file is missing."""
    try:
        text = read_text(path)
    except OSError as e:
        sys.exit(f"x corpus: cannot read {path}: {e.strerror}")
    return {name: verdict for verdict, _, name in (line.partition("\t") for line in text.splitlines()) if name}


def diff_logs(old: dict[str, str], new: dict[str, str]) -> tuple[list[str], list[str]]:
    """(newly failing, newly passing) case names; a case missing from `old` was not passing, one missing from `new` is ignored."""
    failing = [n for n, v in sorted(new.items()) if v != PASS and old.get(n) == PASS]
    passing = [n for n, v in sorted(new.items()) if v == PASS and old.get(n, NOT_YET) != PASS]
    return failing, passing


def show_diff(old: dict[str, str], new: dict[str, str]) -> list[str]:
    """Prints both lists of `diff_logs`; the newly failing cases."""
    failing, passing = diff_logs(old, new)
    for label, names in (("newly failing", failing), ("newly passing", passing)):
        print(f"{label}: {len(names)}")
        for n in names:
            print("  " + n)
    return failing


def binary_problem() -> str:
    """Why build/bin/charmi cannot be trusted ("" when it can): missing, or older than a source of compiler/src."""
    if not os.access(BINARY, os.X_OK):
        return f"no {os.path.relpath(BINARY, ROOT)} (run `./x build`)"
    built = os.path.getmtime(BINARY)
    newest = max((os.path.getmtime(os.path.join(d, f)) for d, _, names in os.walk(SOURCES) for f in names), default=0.0)
    if newest > built:
        return f"{os.path.relpath(BINARY, ROOT)} is older than compiler/src (run `./x build`)"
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
    return [compiler_reasons.record(name, results[name], detail) for name, (_, detail) in cases.items() if results[name] != PASS]


def store_reasons(cases: dict[str, tuple[str, str]], results: dict[str, str]) -> None:
    """Writes build/compiler/corpus.jsonl: the reasons of this run's cases that did not pass, beside the earlier ones of cases not run now."""
    kept = [r for r in load_reasons() if r["case"] not in results]
    os.makedirs(OUT_DIR, exist_ok=True)
    compiler_reasons.write_records(REASONS, kept + reason_records(cases, results))


def load_reasons() -> list[dict[str, str]]:
    try:
        return compiler_reasons.read_records(REASONS)
    except (OSError, ValueError):
        return []


def show_reasons(top: int) -> None:
    records = load_reasons()
    print(f"{len(records)} cases did not pass (build/compiler/corpus.jsonl); top {top} reasons:")
    for line in compiler_reasons.histogram(records, top):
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
    for label, names in (("passing, not in this checkout's last run", gained), ("no longer passing", lost)):
        if names:
            print(f"{label}: {len(names)}")
            for n in names[:20]:
                print("  " + n)
            if len(names) > 20:
                print(f"  ... and {len(names) - 20} more")


def rerun_timeouts(cases: dict[str, tuple[str, str]], old: dict[str, str], env: dict[str, str]) -> None:
    """Runs the cases that passed in `old` and timed out now again, one at a time, and puts their second results in
    `cases`: a loaded machine makes a case slow, only a hang times out twice.  Any other failure stands."""
    slow = [n for n, (_, detail) in cases.items() if old.get(n) == PASS and TIMED_OUT.search(detail)]
    if not slow:
        return
    print("timed out, run again one at a time: " + ", ".join(slow))
    picks = [word for name in slow for word in ("-k", name.removesuffix(".charmi").rstrip("/"))]
    again = split_cases(runner_lines(["--compiler", shlex.quote(BINARY), "-j", "1", *picks], env))
    cases.update({name: again[name] for name in slow if name in again})


def cmd_corpus(argv: list[str]) -> int:
    args = parse_corpus_args(argv)
    if args.rest:
        sys.exit(f"x corpus: unexpected {args.rest[0]!r}\n{USAGE}")
    if args.reasons and not args.forwarded and not args.diff:
        show_reasons(args.top)
        return 0
    problem = binary_problem()
    if problem:
        print(f"x corpus: {problem}", file=sys.stderr)
        return 1
    cases = split_cases(runner_lines(["--compiler", shlex.quote(BINARY), *args.forwarded], own_std_env()))
    if args.regressions_only:
        rerun_timeouts(cases, read_log(args.diff), own_std_env())
    results = classify(cases)
    before = load_results()
    regressed: list[str] = []
    counts = {v: sum(1 for r in results.values() if r == v) for v in (PASS, FAIL, NOT_YET)}
    show_changes(before, results)
    if args.diff:
        regressed = show_diff(read_log(args.diff), results)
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
    if args.regressions_only:
        if not results:
            print("x corpus: the runner reported no case", file=sys.stderr)
        return 1 if regressed or not results else 0
    return 0 if counts[FAIL] == 0 else 1


def loop_steps(argv: list[str]) -> list[tuple[str, object]]:
    """What `./x loop` runs after the build: the corpus cases of the `-k` words together, then the tests of each file or
    directory (and tests/unit module) named."""
    cases, targets, rest = [], [], list(argv)
    while rest:
        word = rest.pop(0)
        if word == "-k" and rest:
            cases += ["-k", rest.pop(0)]
        elif word.startswith("-"):
            sys.exit(f"x loop: unknown option {word}\n{LOOP_USAGE}")
        else:
            targets.append(word)
    steps: list[tuple[str, object]] = [("corpus", lambda: cmd_corpus(cases))] if cases else []
    return steps + [(f"test {t}", lambda t=t: cmd_test([t])) for t in targets]


def cmd_loop(argv: list[str]) -> int:
    """One turn of the inner loop: the compiler made current, then the named cases and tests, stopping at the first
    step that fails; the last line gives the time of each step."""
    steps = loop_steps(argv)
    if not steps:
        print(LOOP_USAGE, file=sys.stderr)
        return 2
    times, status = [], 0
    for name, step in [("build", lambda: 0 if current_binary() else 1), *steps]:
        began = time.monotonic()
        status = step()
        times.append(f"{name} {time.monotonic() - began:.0f} s")
        if status:
            break
    print(f"x loop: {'FAILED' if status else 'ok'} ({', '.join(times)})")
    return status


HANDLERS = {"loop": cmd_loop, "check": cmd_check, "build": cmd_build, "test": cmd_test, "corpus": cmd_corpus, "lint": cmd_lint, "fmt": cmd_fmt,
            "gate": compiler_gate.cmd_gate, "selfhost": compiler_gate.cmd_selfhost,
            "selfbuild": compiler_gate.cmd_selfbuild, "smoke": compiler_smoke.cmd_smoke,
            "land": lambda argv: compiler_land.main(argv, ROOT)}


def main(cmd: str, argv: list[str]) -> int:
    if argv[:1] in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    return HANDLERS[cmd](argv)

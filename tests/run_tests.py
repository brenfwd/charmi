#!/usr/bin/env python3
"""Test runner for charmi0 (spec 8.4, 10; docs/internals.md "Tests").

Test kinds:

* ``tests/run/**/*.charmi``: must compile and run.  Expected stdout comes from
  a ``// expect-output:`` comment block, the expected exit status from
  ``// expect-exit: N`` (default 0).
* ``tests/reject/**/*.charmi``: must fail to compile with exactly the listed
  errors, ``// expect-error: CODE at line N`` (one line per error).  The set of
  distinct (code, line) pairs reported by ``charmi0 check --error-format=short``
  must equal the expected set (decisions D-022).  Offending lines carry a
  trailing ``// <- CODE`` marker; markers and ``expect-error`` lines must agree
  or the test is reported as a TEST BUG (decisions D-032).
* ``tests/unit/test_*.py``: unittest modules, run with ``--unit``.

Usage::

    uv run python tests/run_tests.py [-k SUBSTR] [-v] [-j N] [--unit] [--lint]

``--lint`` only parses and cross-checks the test headers (no compiler needed).
Exit status: 0 if everything passed, 1 otherwise, 2 on usage errors.
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import shlex
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS_DIR)

DEFAULT_COMPILE_TIMEOUT = 120.0
DEFAULT_RUN_TIMEOUT = 10.0

# How much compiler/program output to show for a failing test.
MAX_DETAIL_LINES = 60

PASS = "PASS"
FAIL = "FAIL"
TEST_BUG = "TEST BUG"


# ---------------------------------------------------------------------------
# Header parsing

# A directive is a whole-line comment `// expect-<name>: <rest>`.
DIRECTIVE_RE = re.compile(r"^\s*//\s*expect-([a-z]+)\s*:(.*)$")
EXPECT_ERROR_RE = re.compile(r"^\s*([A-Z][0-9]{3})\s+at\s+line\s+([0-9]+)\s*$")
EXPECT_EXIT_RE = re.compile(r"^\s*(-?[0-9]+)\s*$")
# `// <- L001` or `// <- L001, L003`, optionally followed by free text.
MARKER_RE = re.compile(r"//\s*<-\s*([A-Z][0-9]{3}(?:\s*,\s*[A-Z][0-9]{3})*)?")
CODE_RE = re.compile(r"[A-Z][0-9]{3}")
KNOWN_DIRECTIVES = ("output", "exit", "error")


class Expectations:
    """Everything a test file's comments say about the expected outcome."""

    def __init__(self) -> None:
        self.output: str | None = None  # None: no expect-output block
        self.output_line = 0  # line of the `// expect-output:` directive
        self.exit_code = 0
        self.has_exit = False
        self.errors: list[tuple[str, int]] = []  # expect-error (code, line)
        self.markers: list[tuple[str, int]] = []  # `// <- CODE` (code, line)
        self.problems: list[str] = []  # malformed headers (test bugs)


def is_comment_line(line: str) -> bool:
    return line.lstrip().startswith("//")


def strip_output_comment(line: str) -> str:
    """`// text` -> `text`, `//` -> `` (only the first space is removed)."""
    s = line.lstrip()
    s = s[2:]
    if s.startswith(" "):
        s = s[1:]
    return s


def parse_expectations(text: str) -> Expectations:
    exp = Expectations()
    lines = text.split("\n")
    for i in range(len(lines)):
        if lines[i].endswith("\r"):
            lines[i] = lines[i][:-1]

    i = 0
    while i < len(lines):
        line = lines[i]
        lineno = i + 1
        m = DIRECTIVE_RE.match(line)
        if m is None:
            find_markers(line, lineno, exp)
            i += 1
            continue
        name = m.group(1)
        rest = m.group(2)
        if name == "output":
            if rest.strip() != "":
                exp.problems.append(
                    f"line {lineno}: `// expect-output:` must be alone on its line"
                )
            if exp.output is not None:
                exp.problems.append(
                    f"line {lineno}: second `// expect-output:` block "
                    f"(first at line {exp.output_line})"
                )
            out_lines: list[str] = []
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                if not is_comment_line(nxt):
                    break
                if DIRECTIVE_RE.match(nxt) is not None:
                    break
                out_lines.append(strip_output_comment(nxt))
                j += 1
            if exp.output is None:
                exp.output_line = lineno
                if len(out_lines) == 0:
                    exp.output = ""
                else:
                    exp.output = "\n".join(out_lines) + "\n"
            i = j
            continue
        if name == "exit":
            em = EXPECT_EXIT_RE.match(rest)
            if em is None:
                exp.problems.append(f"line {lineno}: malformed `// expect-exit: N`")
            elif exp.has_exit:
                exp.problems.append(f"line {lineno}: duplicate `// expect-exit:`")
            else:
                exp.exit_code = int(em.group(1))
                exp.has_exit = True
        elif name == "error":
            rm = EXPECT_ERROR_RE.match(rest)
            if rm is None:
                exp.problems.append(
                    f"line {lineno}: malformed `// expect-error: CODE at line N`"
                )
            else:
                pair = (rm.group(1), int(rm.group(2)))
                if pair in exp.errors:
                    exp.problems.append(
                        f"line {lineno}: duplicate expectation {pair[0]} at line {pair[1]}"
                    )
                else:
                    exp.errors.append(pair)
        else:
            exp.problems.append(f"line {lineno}: unknown directive `expect-{name}`")
        i += 1
    return exp


def find_markers(line: str, lineno: int, exp: Expectations) -> None:
    """Record `// <- CODE` (or `// <- CODE, CODE`) markers on a source line."""
    m = MARKER_RE.search(line)
    if m is None:
        return
    codes: list[str] = []
    if m.group(1) is not None:
        codes = CODE_RE.findall(m.group(1))
    if len(codes) == 0:
        exp.problems.append(f"line {lineno}: `// <-` marker without an error code")
        return
    for code in codes:
        pair = (code, lineno)
        if pair not in exp.markers:
            exp.markers.append(pair)


def lint_expectations(kind: str, exp: Expectations, num_lines: int) -> list[str]:
    """Header problems that make the test itself wrong (reported as TEST BUG)."""
    problems = list(exp.problems)
    if kind == "run":
        if len(exp.errors) > 0:
            problems.append("run test has `// expect-error:` lines")
        if len(exp.markers) > 0:
            problems.append("run test has `// <-` error markers")
        return problems
    # reject
    if exp.output is not None:
        problems.append("reject test has an `// expect-output:` block")
    if exp.has_exit:
        problems.append("reject test has `// expect-exit:`")
    if len(exp.errors) == 0:
        problems.append("reject test has no `// expect-error: CODE at line N` line")
    for code, line in exp.errors:
        if line < 1 or line > num_lines:
            problems.append(f"expect-error {code} at line {line}: line out of range")
    expected = set(exp.errors)
    marked = set(exp.markers)
    for code, line in sorted(expected - marked, key=pair_key):
        problems.append(f"expect-error {code} at line {line} has no `// <- {code}` marker on line {line}")
    for code, line in sorted(marked - expected, key=pair_key):
        problems.append(f"marker `// <- {code}` on line {line} has no `// expect-error: {code} at line {line}`")
    return problems


def pair_key(pair: tuple[str, int]) -> tuple[int, str]:
    return (pair[1], pair[0])


# ---------------------------------------------------------------------------
# Compiler output parsing

# `path:line:col: severity[CODE]: message` (diagnostics.render_short)
SHORT_DIAG_RE = re.compile(
    r"^(.+?):([0-9]+):([0-9]+): (error|warning|note)\[([A-Z][0-9]{3})\]: (.*)$"
)


class ShortDiag:
    def __init__(self, path: str, line: int, col: int, severity: str, code: str, message: str):
        self.path = path
        self.line = line
        self.col = col
        self.severity = severity
        self.code = code
        self.message = message


def parse_short_diagnostics(text: str) -> list[ShortDiag]:
    diags: list[ShortDiag] = []
    for raw in text.split("\n"):
        line = raw.rstrip("\r")
        m = SHORT_DIAG_RE.match(line)
        if m is None:
            continue
        diags.append(
            ShortDiag(
                m.group(1),
                int(m.group(2)),
                int(m.group(3)),
                m.group(4),
                m.group(5),
                m.group(6),
            )
        )
    return diags


def error_pairs(diags: list[ShortDiag]) -> set[tuple[str, int]]:
    """Distinct (code, line) pairs of the *errors* (warnings/notes ignored)."""
    pairs: set[tuple[str, int]] = set()
    for d in diags:
        if d.severity == "error":
            pairs.add((d.code, d.line))
    return pairs


def format_pairs(pairs: set[tuple[str, int]] | list[tuple[str, int]]) -> str:
    items = sorted(set(pairs), key=pair_key)
    if len(items) == 0:
        return "(none)"
    return ", ".join(f"{code} at line {line}" for code, line in items)


def output_diff(expected: str, actual: str) -> str:
    diff = difflib.unified_diff(
        expected.splitlines(keepends=True),
        actual.splitlines(keepends=True),
        fromfile="expected stdout",
        tofile="actual stdout",
    )
    out = []
    for d in diff:
        if d.endswith("\n"):
            out.append(d)
        else:
            out.append(d + "\n\\ No newline at end of output\n")
    return "".join(out)


def clip(text: str, max_lines: int = MAX_DETAIL_LINES) -> str:
    lines = text.rstrip("\n").split("\n")
    if len(lines) <= max_lines:
        return "\n".join(lines)
    head = lines[:max_lines]
    head.append(f"... ({len(lines) - max_lines} more lines)")
    return "\n".join(head)


def looks_like_crash(stderr: str) -> bool:
    """An uncaught Python exception (not an I001 diagnostic, which carries its
    traceback in a note on purpose)."""
    return "Traceback (most recent call last)" in stderr and "[I001]" not in stderr


def is_internal_error(stderr: str) -> bool:
    return "[I001]" in stderr


# ---------------------------------------------------------------------------
# Discovery


class TestCase:
    def __init__(self, kind: str, path: str, tests_dir: str):
        self.kind = kind  # "run" | "reject"
        self.path = path  # absolute
        # Display name and -k filter target, e.g. "reject/l001_early_return.charmi".
        self.name = os.path.relpath(path, tests_dir).replace(os.sep, "/")


def discover(tests_dir: str = TESTS_DIR) -> list[TestCase]:
    cases: list[TestCase] = []
    for kind in ("run", "reject"):
        base = os.path.join(tests_dir, kind)
        found: list[str] = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            for fn in filenames:
                if fn.endswith(".charmi"):
                    found.append(os.path.join(dirpath, fn))
        found.sort()
        for p in found:
            cases.append(TestCase(kind, p, tests_dir))
    return cases


def select(cases: list[TestCase], filters: list[str]) -> list[TestCase]:
    if len(filters) == 0:
        return cases
    out = []
    for c in cases:
        for f in filters:
            if f in c.name:
                out.append(c)
                break
    return out


# ---------------------------------------------------------------------------
# Running


class Options:
    def __init__(self) -> None:
        self.compiler: list[str] = [sys.executable, "-m", "charmi0"]
        self.compile_timeout = DEFAULT_COMPILE_TIMEOUT
        self.run_timeout = DEFAULT_RUN_TIMEOUT
        self.verbose = False
        self.lint_only = False


class Result:
    def __init__(self, case: TestCase, status: str, detail: str = ""):
        self.case = case
        self.status = status
        self.detail = detail


def read_source(path: str) -> str:
    with open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


class ProcResult:
    def __init__(self) -> None:
        self.returncode = 0
        self.timed_out = False
        self.start_error = ""  # non-empty if the process could not be started
        self.stdout = ""
        self.stderr = ""

    def describe(self) -> str:
        if self.start_error != "":
            return self.start_error
        if self.timed_out:
            return "timed out"
        if self.returncode < 0:
            return f"killed by signal {-self.returncode}"
        return f"exit status {self.returncode}"


def run_process(argv: list[str], timeout: float, cwd: str) -> ProcResult:
    res = ProcResult()
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        res.timed_out = True
        if e.stdout:
            res.stdout = e.stdout.decode("utf-8", "replace")
        if e.stderr:
            res.stderr = e.stderr.decode("utf-8", "replace")
        return res
    except OSError as e:
        res.start_error = f"cannot execute {argv[0]}: {e}"
        return res
    res.returncode = proc.returncode
    res.stdout = proc.stdout.decode("utf-8", "replace")
    res.stderr = proc.stderr.decode("utf-8", "replace")
    return res


def command_line(argv: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)


def run_case(case: TestCase, opts: Options) -> Result:
    try:
        text = read_source(case.path)
    except OSError as e:
        return Result(case, TEST_BUG, f"cannot read test file: {e}")
    exp = parse_expectations(text)
    problems = lint_expectations(case.kind, exp, len(text.split("\n")))
    if len(problems) > 0:
        return Result(case, TEST_BUG, "\n".join(problems))
    if opts.lint_only:
        return Result(case, PASS, "headers ok")
    if case.kind == "run":
        return run_run_test(case, exp, opts)
    return run_reject_test(case, exp, opts)


def run_run_test(case: TestCase, exp: Expectations, opts: Options) -> Result:
    expected_out = exp.output if exp.output is not None else ""
    with tempfile.TemporaryDirectory(prefix="charmi-test-") as tmp:
        exe = os.path.join(tmp, "a.out")
        argv = opts.compiler + ["build", case.path, "-o", exe]
        cmd = command_line(argv)
        comp = run_process(argv, opts.compile_timeout, ROOT)
        if comp.timed_out:
            return Result(case, FAIL, f"compiler timed out after {opts.compile_timeout:g}s\n$ {cmd}")
        if comp.start_error != "" or comp.returncode != 0 or not os.path.isfile(exe):
            what = "compile failed"
            if looks_like_crash(comp.stderr):
                what = "compiler crashed"
            elif is_internal_error(comp.stderr):
                what = "internal compiler error (I001)"
            elif comp.returncode == 0:
                what = "compiler reported success but wrote no executable"
            detail = f"{what} ({comp.describe()})\n$ {cmd}"
            if (comp.stderr + comp.stdout).strip() != "":
                detail = detail + "\n" + clip(comp.stderr + comp.stdout)
            return Result(case, FAIL, detail)
        prog = run_process([exe], opts.run_timeout, tmp)
        if prog.start_error != "":
            return Result(case, FAIL, prog.start_error)
        if prog.timed_out:
            return Result(
                case,
                FAIL,
                f"program timed out after {opts.run_timeout:g}s\nstdout so far:\n{clip(prog.stdout)}",
            )
        msgs: list[str] = []
        if prog.stdout != expected_out:
            msgs.append("stdout differs:\n" + clip(output_diff(expected_out, prog.stdout)))
        if prog.returncode != exp.exit_code:
            msgs.append(f"expected exit status {exp.exit_code}, got {prog.describe()}")
        if len(msgs) > 0:
            if prog.stderr.strip() != "":
                msgs.append("program stderr:\n" + clip(prog.stderr))
            return Result(case, FAIL, "\n".join(msgs))
        detail = f"$ {cmd}\n{prog.describe()}"
        if opts.verbose and prog.stdout != "":
            detail = detail + "\nstdout:\n" + clip(prog.stdout)
        return Result(case, PASS, detail)


def run_reject_test(case: TestCase, exp: Expectations, opts: Options) -> Result:
    argv = opts.compiler + ["check", case.path, "--error-format=short"]
    cmd = command_line(argv)
    comp = run_process(argv, opts.compile_timeout, ROOT)
    if comp.timed_out:
        return Result(case, FAIL, f"compiler timed out after {opts.compile_timeout:g}s\n$ {cmd}")
    if comp.start_error != "":
        return Result(case, FAIL, comp.start_error)
    expected = set(exp.errors)
    actual = error_pairs(parse_short_diagnostics(comp.stderr))
    msgs = compare_reject(expected, actual, comp.returncode, comp.stderr)
    if len(msgs) > 0:
        msgs.append(f"$ {cmd}  ({comp.describe()})")
        if (comp.stderr + comp.stdout).strip() != "":
            msgs.append(clip(comp.stderr + comp.stdout))
        return Result(case, FAIL, "\n".join(msgs))
    return Result(case, PASS, f"$ {cmd}\nreported: {format_pairs(actual)}")


def compare_reject(
    expected: set[tuple[str, int]], actual: set[tuple[str, int]], returncode: int, stderr: str
) -> list[str]:
    """Reasons a reject test failed; empty if it passed (decisions D-022)."""
    msgs: list[str] = []
    if looks_like_crash(stderr):
        msgs.append("compiler crashed (Python traceback on stderr)")
    if returncode == 0:
        msgs.append("compiler accepted the program (exit status 0); expected a compile error")
    if actual != expected:
        msgs.append("expected:   " + format_pairs(expected))
        msgs.append("reported:   " + format_pairs(actual))
        missing = expected - actual
        extra = actual - expected
        if len(missing) > 0:
            msgs.append("missing:    " + format_pairs(missing))
        if len(extra) > 0:
            msgs.append("unexpected: " + format_pairs(extra))
    return msgs


def run_unit_tests(verbose: bool) -> tuple[bool, str]:
    argv = [sys.executable, "-m", "unittest", "discover", "-s", "tests/unit", "-t", "."]
    if verbose:
        argv.append("-v")
    try:
        proc = subprocess.run(
            argv,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
    except OSError as e:
        return False, f"cannot run unittest: {e}"
    text = proc.stdout.decode("utf-8", "replace")
    return proc.returncode == 0, text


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


# ---------------------------------------------------------------------------
# Main


def print_result(r: Result, verbose: bool) -> None:
    print(f"{r.status:8} {r.case.name}", flush=True)
    if r.status != PASS or verbose:
        if r.detail != "":
            for line in r.detail.split("\n"):
                print("    " + line)


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Run the charmi0 test suite.")
    ap.add_argument("-k", dest="filters", action="append", default=[],
                    metavar="SUBSTR", help="only run tests whose path contains SUBSTR (repeatable)")
    ap.add_argument("-v", "--verbose", action="store_true", help="show details for passing tests too")
    ap.add_argument("-j", "--jobs", type=int, default=0, help="parallel jobs (default: CPU count)")
    ap.add_argument("--unit", action="store_true", help="also run tests/unit (python -m unittest)")
    ap.add_argument("--lint", action="store_true",
                    help="only check test headers and markers; do not run the compiler")
    ap.add_argument("--compiler", default="",
                    help="compiler command (default: '<python> -m charmi0')")
    ap.add_argument("--timeout", type=float, default=DEFAULT_RUN_TIMEOUT,
                    help="seconds a test program may run")
    ap.add_argument("--compile-timeout", type=float, default=DEFAULT_COMPILE_TIMEOUT,
                    help="seconds one compiler invocation may take")
    return ap


def main(argv: list[str]) -> int:
    args = build_arg_parser().parse_args(argv)
    opts = Options()
    if args.compiler != "":
        opts.compiler = shlex.split(args.compiler)
    opts.run_timeout = args.timeout
    opts.compile_timeout = args.compile_timeout
    opts.verbose = args.verbose
    opts.lint_only = args.lint

    cases = select(discover(TESTS_DIR), args.filters)
    jobs = args.jobs if args.jobs > 0 else (os.cpu_count() or 1)

    results: list[Result] = []
    if len(cases) > 0:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(run_case, c, opts) for c in cases]
            for fut in futures:
                r = fut.result()
                results.append(r)
                print_result(r, opts.verbose)

    passed = sum(1 for r in results if r.status == PASS)
    failed = sum(1 for r in results if r.status == FAIL)
    bugs = sum(1 for r in results if r.status == TEST_BUG)
    ok = failed == 0 and bugs == 0

    unit_text = ""
    if args.unit and not opts.lint_only:
        unit_ok, unit_out = run_unit_tests(opts.verbose)
        status = PASS if unit_ok else FAIL
        print(f"{status:8} unit tests: {unit_summary(unit_out)}", flush=True)
        if not unit_ok or opts.verbose:
            for line in clip(unit_out, 200).split("\n"):
                print("    " + line)
        unit_text = ", unit tests " + ("ok" if unit_ok else "FAILED")
        ok = ok and unit_ok

    mode = ", lint only" if opts.lint_only else ""
    print(
        f"\n{passed} passed, {failed} failed, {bugs} test bugs"
        f" (of {len(results)} tests{mode}){unit_text}"
    )
    if len(results) == 0 and len(args.filters) > 0:
        print("warning: no tests matched the -k filter")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

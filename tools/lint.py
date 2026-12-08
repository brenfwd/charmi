"""./x lint: the fast lint tests that catch cross-lane breaks before a gate (seconds; no compiler build).

`LINT_CHECKS` is the list to extend: each check is a unittest target and the fix to name when it fails.  A check
prints nothing when it passes; a failing one prints one line naming its first failing test and the fix, and the
exit status is 1.  A test that needs a compiler skips itself (unittest skip) and is counted in the summary line.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import NamedTuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ratchet  # noqa: E402  (the counts that may only fall)
import style_lint  # noqa: E402  (the style rules of std and charmc/src)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED_TEST = re.compile(r"^(?:FAIL|ERROR): (\S+) \(([\w.]+)\)")
SKIPPED_COUNT = re.compile(r"skipped=(\d+)")


class LintCheck(NamedTuple):
    name: str
    target: str  # a unittest target: module, class or test
    fix: str


LINT_CHECKS = (
    LintCheck("error codes", "tests.unit.test_codes",
              "keep the error-code table sorted, unique, counted and every code summarized (the test names the row)"),
    LintCheck("check keys", "tests.charmc.test_checkkey.FieldListTests",
              "update the check-key field list so it matches the struct the failing test names"),
    LintCheck("corpus lint", "tests.unit.test_harness.CorpusLintTests",
              "fix the corpus file the failing test names (tests/run|reject|test), or its expected-output header"),
    LintCheck("cli flags", "tests.unit.test_cli_flags",
              "regenerate the long-flag suggestion list to match the parser (the failing test prints the diff)"),
    # Three checks that bounced or held up merge-queue batches on 2026-11-15, each a few seconds without a compiler.
    LintCheck("by-example code", "tests.unit.test_by_example.ByExample.test_every_page_shows_its_program",
              "make docs/by-example/NN-topic.charmi match the page's code block (or run the test with --update)"),
    LintCheck("std module tests", "tests.unit.test_std_tests",
              "give the std module the failing test names a `test` block"),
    LintCheck("std.str source", "tests.unit.test_std_str.StdStrSource",
              "add the `///` doc comment (or remove the extern/unsafe) the failing test names in std/str.charmi"),
    LintCheck("decision numbers", "tests.unit.test_decision_ids",
              "renumber the later `### D-NNNN` heading in docs/decisions.md (`tools/coord/decisions.py next-id`)"),
)


class LintResult(NamedTuple):
    check: LintCheck
    ok: bool
    first_failure: str  # "TEST (module.Class)" of the first FAIL/ERROR, or the last output line
    skipped: int


def run_check(check: LintCheck, root: str = ROOT) -> LintResult:
    r = subprocess.run([sys.executable, "-m", "unittest", check.target], cwd=root, text=True,
                       capture_output=True, env={**os.environ, "PYTHONPATH": root})
    output = r.stderr + r.stdout
    skipped = sum(int(n) for n in SKIPPED_COUNT.findall(output))
    if r.returncode == 0:
        return LintResult(check, True, "", skipped)
    failed = next((m for line in output.splitlines() if (m := FAILED_TEST.match(line))), None)
    lines = [line for line in output.splitlines() if line.strip()]
    first = f"{failed.group(1)} ({failed.group(2)})" if failed else (lines[-1] if lines else f"exit {r.returncode}")
    return LintResult(check, False, first, skipped)


def failure_line(result: LintResult) -> str:
    return f"lint: FAIL {result.check.name}: {result.first_failure}; fix: {result.check.fix}"


def run_lint(root: str = ROOT, checks: tuple[LintCheck, ...] = LINT_CHECKS, quiet: bool = False) -> int:
    """Run every check; print one FAIL line per failing check on stderr; 0 when all pass, else 1."""
    results = [run_check(c, root) for c in checks]
    failed = [r for r in results if not r.ok]
    # Both print their own messages: the counter that rose, the rule and its fix.
    ratchet_failed = checks is LINT_CHECKS and ratchet.run(root, quiet=True) != 0
    style_failed = checks is LINT_CHECKS and style_lint.run(root, quiet=True) != 0
    for r in failed:
        print(failure_line(r), file=sys.stderr)
    if not quiet and not failed and not ratchet_failed and not style_failed:
        skipped = sum(r.skipped for r in results)
        note = f", {skipped} test(s) skipped" if skipped else ""
        print(f"lint: ok ({len(results)} checks{note})")
    return 1 if failed or ratchet_failed or style_failed else 0


def main(argv: list[str] | None = None) -> int:
    return run_lint(quiet="-q" in (argv or []))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

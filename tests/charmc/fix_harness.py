"""The test harness of `charmc fmt` rewrite rules (docs/proposals/w23-sprint.md section 8), for built-in rules and
plugins alike.

A rule declares `examples: &[(before, after)]` (whole programs; `std.syntax.Rule.examples`, `builtin.Spec.examples`);
`charmc fmt --examples` lists them.  `check_example` runs one and reports each broken promise:

* `before` and `after` type-check (`charmc check`), except that a rule which exists to fix a compile error
  (`REJECTED_BEFORE`) has a `before` that fails with that error;
* one rewrite of `before` is `after`;
* a second rewrite changes nothing (idempotence);
* every comment of `before` is still there (charmc refuses a rewrite that would drop one: that refusal counts too).

`check_fixtures` does the same for large cases kept in files, `NAME.in.charmi` and `NAME.out.charmi`;
`expect_rewrite` is the one-example form for a test of one's own.
"""

from __future__ import annotations

import glob
import os
import re
import subprocess
import tempfile
from typing import NamedTuple

from test_fmt_charmc import charmc, read, run, write


class Example(NamedTuple):
    rule: str
    before: str
    after: str


COMMENT = re.compile(r"//.*$", re.M)
ESCAPES = {"n": "\n", "t": "\t", "\\": "\\"}


def unescape(s: str) -> str:
    return re.sub(r"\\(.)", lambda m: ESCAPES.get(m.group(1), m.group(0)), s)


def list_examples(rule_args: list[str], cwd: str) -> list[Example]:
    """The examples `charmc fmt --examples RULE_ARGS` lists (`--rule FILE`, `--rule=builtin:NAME`, ..)."""
    r = run(["--examples", *rule_args], cwd)
    if r.returncode != 0:
        raise AssertionError(f"charmc fmt --examples {' '.join(rule_args)}: {r.stderr}")
    return [Example(*(unescape(f) for f in line.split("\t"))) for line in r.stdout.splitlines()]


def type_check(name: str, text: str, cwd: str) -> str:
    """Empty when `text` type-checks, else the compiler's output."""
    path = write(os.path.join(cwd, name), text)
    p = subprocess.run([charmc(), "check", path], cwd=cwd, capture_output=True, text=True, timeout=300)
    return "" if p.returncode == 0 else p.stderr.strip()


DROPS_COMMENT = "the rewrite would drop a comment"  # charmc's note on a rewrite it refused (fmt.plugins)


def rewrite_with_notes(rule_args: list[str], text: str, cwd: str) -> tuple[str, str]:
    """One `charmc code fix RULE_ARGS` over `text`: what the rules' rewrites make of it, and charmc's notes."""
    path = write(os.path.join(cwd, "ex.charmi"), text)
    r = subprocess.run([charmc(), "code", "fix", *rule_args, path], cwd=cwd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0 or "does not parse" in r.stderr:
        raise AssertionError(f"charmc code fix {' '.join(rule_args)} failed: {r.stderr}")
    return read(path), r.stderr


def rewrite(rule_args: list[str], text: str, cwd: str) -> str:
    """One `charmc code fix RULE_ARGS` over `text` (what the rules' rewrites make of it)."""
    return rewrite_with_notes(rule_args, text, cwd)[0]


# The built-in rules that rewrite code the compiler rejects, and the error their `before` must fail with.
REJECTED_BEFORE = {
    "option-release": "error[T0806]",  # `errdefer if x is Some(v) { v.deinit() }` (D-option-release)
}


def check_example(
    rule_args: list[str],
    before: str,
    after: str,
    cwd: str | None = None,
    rejected_with: str | None = None,
) -> list[str]:
    """The promises of one example that do not hold (empty: all hold).  `rejected_with`: the error `before` must fail
    with (a rule that fixes that error), instead of type-checking."""
    with tempfile.TemporaryDirectory(prefix="fix-example-") as tmp:
        cwd = cwd or tmp
        problems = []
        err = type_check("before.charmi", before, cwd)
        if rejected_with is None and err:
            problems.append(f"`before` does not type-check:\n{err}")
        elif rejected_with is not None and rejected_with not in err:
            problems.append(f"`before` is not rejected with {rejected_with}:\n{err or '(it type-checks)'}")
        if err := type_check("after.charmi", after, cwd):
            problems.append(f"`after` does not type-check:\n{err}")
        once, notes = rewrite_with_notes(rule_args, before, cwd)
        if once != after:
            problems.append(f"rewrite is not `after`:\n--- got\n{once}--- want\n{after}")
        if rewrite(rule_args, once, cwd) != once:
            problems.append("a second run changes the result (not idempotent)")
        lost = [c for c in COMMENT.findall(before) if c not in once]
        if lost:
            problems.append(f"comments dropped: {lost}")
        elif DROPS_COMMENT in notes:
            problems.append(f"comments dropped (the rewrite was refused): {notes.strip()}")
        return problems


def expect_rewrite(test, rule_args: list[str], before: str, after: str, rejected_with: str | None = None) -> None:
    """Fails `test` with every broken promise of the one example."""
    problems = check_example(rule_args, before, after, rejected_with=rejected_with)
    test.assertEqual(problems, [], "\n".join(problems))


def check_fixtures(rule_args: list[str], directory: str) -> dict[str, list[str]]:
    """`NAME.in.charmi` rewrites to `NAME.out.charmi` for each pair of DIRECTORY; the broken ones by name."""
    failed = {}
    for src in sorted(glob.glob(os.path.join(directory, "*.in.charmi"))):
        name = os.path.basename(src)[: -len(".in.charmi")]
        problems = check_example(rule_args, read(src), read(src[: -len(".in.charmi")] + ".out.charmi"))
        if problems:
            failed[name] = problems
    return failed

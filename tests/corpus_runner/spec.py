"""A case's spec: what its files say, loaded from its directives and sidecars."""

from __future__ import annotations

import os

from .constants import CODE_RE, MANIFEST_NAME, STD_PREFIX, TOML_MARKER_RE
from .expectations import Expectations, describe_error, lint_errors, lint_expectations, parse_expectations
from .cases import TestCase, has_directives
from .util import read_source


class CaseSpec:
    """What a test's files say: ``exp`` (the entry file's directives),
    ``expected`` errors and ``warnings`` as (file, code, line) with
    ``file`` relative to the test's root, and the header ``problems``
    (TEST BUG if any)."""

    def __init__(self, exp: Expectations) -> None:
        self.exp = exp
        self.expected: set[tuple[str, str, int]] = set()
        self.warnings: set[tuple[str, str, int]] = set()
        self.problems: list[str] = []


def load_case(case: TestCase) -> CaseSpec:
    """Read and lint a test's files (OSError if one cannot be read)."""
    spec = load_case_files(case)
    for f, code, line, _text in spec.exp.messages:
        key = (f if f is not None else case.entry, code, line)
        if key not in spec.expected and key not in spec.warnings:
            spec.problems.append(f"expect-message {describe_error(key[0], code, line, case.entry)} has no "
                                 f"matching `// expect-error:` or `// expect-warning:` line")
    return spec


def load_case_files(case: TestCase) -> CaseSpec:
    text = read_source(case.path)
    exp = parse_expectations(text)
    spec = CaseSpec(exp)
    for code, line in exp.errors:
        spec.expected.add((case.entry, code, line))
    for code, line in exp.warnings:
        spec.warnings.add((case.entry, code, line))
    if not case.multi:
        spec.problems = lint_expectations(case.kind, exp, len(text.split("\n")))
        for f, code, line in exp.other_errors:
            if f.startswith(STD_PREFIX):
                spec.expected.add((f, code, line))
        if not has_directives(exp):
            spec.problems.append("a test needs an `// expect-*` directive (`// expect-exit: 0` for a run test "
                                 "with no output); a file without one and without `pub fn main` is a helper "
                                 "module, not a test (decisions D-088)")
        return spec
    spec.problems = list(exp.problems)
    for f, code, line in exp.other_errors:
        spec.expected.add((f, code, line))
    for f, code, line in exp.other_warnings:
        spec.warnings.add((f, code, line))
    marked: set[tuple[str, str, int]] = set()
    for code, line in exp.markers:
        marked.add((case.entry, code, line))
    line_counts: dict[str, int] = {case.entry: len(text.split("\n"))}
    for rel in case.files[1:]:
        mtext = read_source(os.path.join(case.root, rel))
        mexp = parse_expectations(mtext)
        line_counts[rel] = len(mtext.split("\n"))
        for p in mexp.problems:
            spec.problems.append(f"{rel}: {p}")
        if (mexp.output is not None or mexp.has_exit or len(mexp.errors) > 0
                or len(mexp.other_errors) > 0 or len(mexp.warnings) > 0 or len(mexp.other_warnings) > 0):
            spec.problems.append(f"{rel}: `// expect-*` directives belong in the entry module {case.entry}")
        for code, line in mexp.markers:
            marked.add((rel, code, line))
    # The manifest of a package test may carry errors too (D0xx): `# <- CODE` markers in charmi.toml.
    mpath = os.path.join(case.root, MANIFEST_NAME)
    if os.path.isfile(mpath):
        with open(mpath, encoding="utf-8") as mf:
            mlines = mf.read().split("\n")
        line_counts[MANIFEST_NAME] = len(mlines)
        for lineno, mline in enumerate(mlines, 1):
            mm = TOML_MARKER_RE.search(mline)
            if mm is not None:
                for code in CODE_RE.findall(mm.group(1)):
                    marked.add((MANIFEST_NAME, code, lineno))
    spec.problems += lint_errors(case.kind, exp, spec.expected, marked, line_counts, case.entry, spec.warnings)
    return spec

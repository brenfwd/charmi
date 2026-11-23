"""Parsing of the compiler's diagnostics and their comparison with expectations."""

from __future__ import annotations

import difflib
import os
import re

from .constants import MAX_DETAIL_LINES, ROOT, STD_DIR, STD_PREFIX
from .expectations import describe_error, triple_key
from .stdloc import normalize_location


# `path:line:col: severity[CODE]: message` (diagnostics.render_short)
SHORT_DIAG_RE = re.compile(
    r"^(.+?):([0-9]+):([0-9]+): (error|warning|note)\[([A-Z][0-9]{4})\]: (.*)$"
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


def rel_file(path: str, root: str, cwd: str = ROOT) -> str:
    """A diagnostic's file relative to a test's directory (``/`` separated).
    Relative paths are relative to the compiler's working directory ``cwd``
    (ROOT, or a package test's directory)."""
    if path == "<unknown>":
        return path
    p = path
    if not os.path.isabs(p):
        p = os.path.join(cwd, p)
    p = os.path.normpath(p)
    rel = os.path.relpath(p, root)
    if rel.startswith(".."):
        std_rel = os.path.relpath(p, STD_DIR)
        if not std_rel.startswith(".."):
            return STD_PREFIX + std_rel.replace(os.sep, "/")
    return rel.replace(os.sep, "/")


def error_triples(diags: list[ShortDiag], root: str, cwd: str = ROOT,
                  severity: str = "error") -> set[tuple[str, str, int | str]]:
    """Distinct (file, code, line) of the diagnostics of ``severity``
    (errors by default); ``file`` relative to ``root``, a relative path in
    the output relative to the compiler's working directory ``cwd``; a std
    line inside a function is its function chain (D-1482)."""
    out: set[tuple[str, str, int | str]] = set()
    for d in diags:
        if d.severity == severity:
            f = rel_file(d.path, root, cwd)
            out.add((f, d.code, normalize_location(f, d.line)))
    return out


def format_errors(errors: set[tuple[str, str, int]], entry: str) -> str:
    """``L0001 at line 3, L0103 at line 5 in util.charmi`` (entry file first)."""
    first: list[tuple[str, str, int]] = []
    rest: list[tuple[str, str, int]] = []
    for t in errors:
        if t[0] == entry:
            first.append(t)
        else:
            rest.append(t)
    items = sorted(first, key=triple_key) + sorted(rest, key=triple_key)
    if len(items) == 0:
        return "(none)"
    return ", ".join(describe_error(f, code, line, entry) for f, code, line in items)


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
    """An uncaught Python exception (not an I0001 diagnostic, which carries its
    traceback in a note on purpose)."""
    return "Traceback (most recent call last)" in stderr and "[I0001]" not in stderr


def is_internal_error(stderr: str) -> bool:
    return "[I0001]" in stderr

"""Diagnostics as charmc prints them, parsed back into objects (M4: the message
tests run the compiler, `tests.compiler`, instead of charmi0's Python API).

    diags = check_file(path)        # `check` mode; the diagnostics, in print order
    d.code, d.severity, d.message, d.label, d.notes, d.help,
    d.span (.line, .col, .start/.end: columns of the first caret run),
    d.secondary ([Label(span, message)])
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field

from tests import compiler

HEAD = re.compile(r"^(error|warning)\[(\w+)\]: (.*)$")
LOC = re.compile(r"^\s*(?:-->|:::) (.+):(\d+):(\d+)$")
SRC = re.compile(r"^\s*(\d+) \| ?(.*)$")
MARGIN = re.compile(r"^\s*\| ?(.*)$")
# The underline row under a source line: runs of `^` (primary) and `-` (labels), the last run's label after it.
UNDERLINE = re.compile(r"^((?: *[\^-]+)+)(?: (.*))?$")
RUN = re.compile(r"[\^-]+")
# A label hung below the underline: `|` for the marks to its left, then the label at its mark's column.
HUNG = re.compile(r"^((?: *\|(?= |$))*) *(.*)$")
NOTE = re.compile(r"^\s*= (note|help): (.*)$")


@dataclass
class Span:
    path: str
    line: int
    col: int
    start: int = 0
    end: int = 0


@dataclass
class Label:
    span: Span
    message: str


@dataclass
class Diag:
    severity: str
    code: str
    message: str
    span: Span | None = None
    label: str = ""
    secondary: list[Label] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    help: str = ""
    lines: list[str] = field(default_factory=list)


@dataclass
class _Mark:
    """One run of an underline row: the primary's (`label` None) or a label's."""
    col: int
    label: Label | None
    named: bool = False


def _marks(cur: Diag, loc: Span, line: int, runs: str) -> list[_Mark]:
    out: list[_Mark] = []
    for run in RUN.finditer(runs):
        start, end = run.start(), run.end()
        if run.group(0).startswith("^"):
            if cur.span is not None and cur.span.end == 0:
                cur.span.start, cur.span.end = start, end
            out.append(_Mark(start, None))
        else:
            lab = Label(Span(loc.path, line, start + 1, start, end), "")
            cur.secondary.append(lab)
            out.append(_Mark(start, lab))
    return out


def _name(cur: Diag, mark: _Mark, text: str) -> None:
    mark.named = True
    if mark.label is None:
        cur.label = text
    else:
        mark.label.message = text


def parse(text: str) -> list[Diag]:
    """The excerpt of a file (after `-->` or `:::`) shows each marked line once:
    `N | source`, one underline row, then the labels that did not fit on it."""
    out: list[Diag] = []
    cur: Diag | None = None
    loc: Span | None = None
    line_no = 0
    marks: list[_Mark] = []
    for line in text.split("\n"):
        m = HEAD.match(line)
        if m:
            cur = Diag(m.group(1), m.group(2), m.group(3), lines=[line])
            out.append(cur)
            loc = None
            continue
        if cur is None:
            continue
        cur.lines.append(line)
        m = LOC.match(line)
        if m:
            loc = Span(m.group(1), int(m.group(2)), int(m.group(3)))
            if line.lstrip().startswith("-->"):
                cur.span = loc
            line_no, marks = 0, []
            continue
        m = SRC.match(line)
        if m and loc is not None:
            line_no, marks = int(m.group(1)), []
            continue
        m = MARGIN.match(line)
        if m and loc is not None and line_no > 0:
            row = m.group(1)
            u = UNDERLINE.match(row)
            if u and not marks:
                marks = _marks(cur, loc, line_no, u.group(1))
                if u.group(2) is not None and marks:
                    _name(cur, marks[-1], u.group(2))
                continue
            h = HUNG.match(row)
            if h and h.group(2):
                col = len(row) - len(h.group(2))
                mark = next((k for k in reversed(marks) if k.col == col and not k.named), None)
                if mark is not None:
                    _name(cur, mark, h.group(2))
                elif cur.span is not None and any(k.col == col and k.label is None for k in marks):
                    # A label on the primary's own span, hung below its named underline.
                    cur.secondary.append(Label(Span(cur.span.path, cur.span.line, cur.span.col, cur.span.start,
                                                    cur.span.end), h.group(2)))
            continue
        m = NOTE.match(line)
        if m:
            if m.group(1) == "help":
                cur.help = m.group(2)
            else:
                cur.notes.append(m.group(2))
    return out


def check_file(path: str, *extra: str, cwd: str | None = None) -> list[Diag]:
    p = subprocess.run([*compiler.command(), "check", path, *extra], cwd=cwd, capture_output=True, text=True,
                       timeout=300)
    return parse(p.stderr)

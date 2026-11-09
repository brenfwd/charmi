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
MARK = re.compile(r"^\s*\| ?( *)([\^-]+)(?: (.*))?$")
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


def parse(text: str) -> list[Diag]:
    out: list[Diag] = []
    cur: Diag | None = None
    loc: Span | None = None
    primary = True
    for line in text.split("\n"):
        m = HEAD.match(line)
        if m:
            cur = Diag(m.group(1), m.group(2), m.group(3), lines=[line])
            out.append(cur)
            loc = None
            primary = True
            continue
        if cur is None:
            continue
        cur.lines.append(line)
        m = LOC.match(line)
        if m:
            loc = Span(m.group(1), int(m.group(2)), int(m.group(3)))
            if line.lstrip().startswith("-->"):
                cur.span = loc
                primary = True
            else:
                primary = False
            continue
        m = MARK.match(line)
        if m and loc is not None:
            width = len(m.group(2))
            label = m.group(3) or ""
            if primary and m.group(2).startswith("^") and cur.label == "" and cur.span is not None and cur.span.end == 0:
                cur.span.start = len(m.group(1))
                cur.span.end = len(m.group(1)) + width
                cur.label = label
            elif not primary:
                sp = Span(loc.path, loc.line, loc.col, len(m.group(1)), len(m.group(1)) + width)
                cur.secondary.append(Label(sp, label))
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

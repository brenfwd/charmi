"""Coded diagnostics with rustc-style rendering.

Every error has a code (e.g. ``L001``), a primary span, optional labelled
secondary spans, notes, and an optional help line.  All compiler stages report
through a single ``Diagnostics`` sink.  Warnings (codes in ``WARNING_CODES``,
e.g. ``N013``, reported with ``Diagnostics.warning``) and code-less notes
(``Diagnostics.note``) are diagnostics of severity ``"warning"`` / ``"note"``:
they render as ``warning[N013]`` / ``note`` and never count as errors
(decisions D-101, D-106).

Two output formats exist:

* ``human`` (default) -- rustc-like, with source excerpt and carets::

      error[L001]: linear value `t` is not consumed on this path
        --> tests/reject/l001_early_return.charmi:9:15
         |
       9 |     if flag { return 0 }
         |               ^^^^^^^^ `t` goes out of scope here
         |
        ::: tests/reject/l001_early_return.charmi:8:9
         |
       8 |     let t = Ticket.new(7)
         |         - `t` created here
         = help: consume `t` before returning

* ``short`` -- one line per diagnostic, used by the test harness::

      tests/reject/l001_early_return.charmi:9:15: error[L001]: linear value `t` is not consumed on this path

Line and column numbers are 1-based; columns count Unicode code points.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field


class SourceFile:
    """A source file with precomputed line starts for offset -> line/col."""

    def __init__(self, path: str, text: str):
        self.path = path
        self.text = text
        self.line_starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.line_starts.append(i + 1)

    def line_col(self, offset: int) -> tuple[int, int]:
        """1-based (line, col) of a character offset."""
        lo = 0
        hi = len(self.line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.line_starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1, offset - self.line_starts[lo] + 1

    def line_text(self, line: int) -> str:
        start = self.line_starts[line - 1]
        if line < len(self.line_starts):
            end = self.line_starts[line] - 1
        else:
            end = len(self.text)
        return self.text[start:end]


@dataclass(frozen=True)
class Span:
    """Half-open character range [start, end) in ``file``."""

    file: SourceFile
    start: int
    end: int

    @property
    def line(self) -> int:
        return self.file.line_col(self.start)[0]

    @property
    def col(self) -> int:
        return self.file.line_col(self.start)[1]

    def to(self, other: "Span") -> "Span":
        """Span covering self through other (same file)."""
        return Span(self.file, min(self.start, other.start), max(self.end, other.end))

    def __repr__(self) -> str:
        return f"Span({self.file.path}:{self.line}:{self.col})"

    # Spans compare by identity of file and offsets; hashing must not walk the
    # file text, so hash on (id(file), start, end).
    def __hash__(self) -> int:
        return hash((id(self.file), self.start, self.end))

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Span)
            and self.file is other.file
            and self.start == other.start
            and self.end == other.end
        )


@dataclass
class Label:
    span: Span
    message: str


@dataclass
class Diagnostic:
    code: str
    message: str
    span: Span | None
    label: str = ""
    secondary: list[Label] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    help: str | None = None
    severity: str = "error"


# Registry of every error code.  Stages may only emit codes listed here; add
# new codes here (and to docs/decisions.md) rather than inventing them inline.
ERROR_CODES: dict[str, str] = {
    # Syntax / lexer
    "S001": "unexpected token",
    "S002": "unterminated string or char literal",
    "S003": "invalid escape sequence",
    "S004": "invalid number literal",
    "S005": "unclosed delimiter / unexpected end of file",
    "S006": "invalid character",
    "S007": "comparison operators cannot be chained",
    "S008": "invalid item or statement",
    # Names
    "N001": "unknown name",
    "N002": "duplicate definition",
    "N003": "unknown field",
    "N004": "unknown method or associated item",
    "N005": "expected a type",
    "N006": "expected a value, found a type",
    "N007": "item is private to its module",
    "N008": "field is private to its module",
    "N009": "cannot find module",
    # Packages and imports (spec 7.6; decisions D-100..D-107)
    "N010": "package declaration does not match the file's directory",
    "N011": "conflicting import",
    "N012": "ambiguous name from on-demand imports",
    "N013": "module shadowed by an earlier source root",
    "N014": "a module is not a value or a type",
    "N015": "`_` cannot name an item",
    # Types
    "T001": "type mismatch",
    "T002": "wrong number of arguments",
    "T003": "value is not callable",
    "T004": "integer literal out of range for its type",
    "T005": "cannot assign to immutable binding or place",
    "T006": "cannot mutably borrow immutable binding or place",
    "T007": "invalid operand types for operator",
    "T008": "struct literal fields missing, duplicated, or unknown",
    "T009": "not a struct type",
    "T010": "`if` without `else` must have type void",
    "T011": "`break`/`continue` outside a loop",
    "T012": "invalid cast",
    "T013": "invalid `main` signature",
    "T014": "field access on a value that has no fields",
    "T015": "feature not supported yet in this compiler phase",
    "T016": "invalid pattern",
    "T017": "invalid receiver for method call",
    "T018": "type cannot be inferred",
    "T019": "recursive struct type has infinite size",
    "T020": "invalid struct field type",
    "T021": "type is too large: its size exceeds `isize.MAX` bytes",
    "T022": "`match` is not exhaustive",
    "T023": "unreachable `match` arm",
    "T024": "control flow cannot leave a `defer` or `comptime` block",
    "T025": "a jump inside a `defer` block cannot run a nested `defer`",
    "T026": "conflicting declarations of an extern function",
    "T027": "invalid closure capture",
    "T028": "`??` needs an option `?T` on its left",
    "T029": "`break`/`continue` in the condition of a `while` loop",
    "T030": "conflicting variants in an inferred error set",
    "T031": "inferred error set needed before it is known",
    "T032": "invalid `@recursive` function",
    # Pipelines (spec 2 "Pipelines"; decisions D-133)
    "T033": "the right-hand side of a pipeline `|>` does not use `_`",
    "T034": "`_` used as a value outside the right-hand side of a pipeline",
    "T035": "`_` inside a closure in the right-hand side of a pipeline",
    # Unsafe
    "U001": "operation requires an `unsafe` block or function",
    # No-panic obligations
    "P001": "arithmetic not proven free of overflow",
    "P002": "divisor not proven nonzero",
    "P003": "signed division not proven free of MIN / -1 overflow",
    "P004": "shift amount not proven less than the bit width",
    "P005": "index not proven in range",
    "P006": "recursion in safe code",
    "P007": "thread stack bound exceeded",
    "P008": "value not proven in the bounds of its `Range` type",
    # Linearity
    "L001": "linear value not consumed on some path",
    "L002": "value used after being consumed",
    "L003": "branches disagree about consuming a linear value",
    "L004": "loop consumes a value defined outside the loop",
    "L005": "assignment overwrites an unconsumed linear value",
    "L006": "linear value discarded",
    "L007": "destructuring a linear type outside its defining module",
    "L008": "linear value consumed while borrowed",
    "L009": "linear capture by non-linear closure / linear closure called twice",
    "L010": "`defer` block mentions a linear value",
    "L011": "cannot move a linear value out of this place",
    # Borrows
    "B001": "use while mutably borrowed",
    "B002": "move, assignment, or mutable borrow while borrowed",
    "B003": "borrow outlives the borrowed value",
    "B004": "returned reference not derived from a parameter",
    # Comptime / macros (later phases)
    "C001": "comptime code performs I/O, calls extern, or creates linear values",
    "C002": "comptime evaluation quota exceeded",
    "C003": "generic linear pre-check failed",
    # Phase 4 (docs/checklists/phase4a-comptime-eval.md): C008 / C009 are
    # 4a's (decisions D-139), C010 4b's `assert_free`, C011 4c's `@compile_error`.
    "C008": "not evaluable at compile time",
    "C009": "comptime evaluation failed",
    "M001": "macro argument parse error",
    "M002": "unterminated brace group",
    "M003": "macro expansion depth limit exceeded",
    # Driver
    "D001": "cannot read input file",
    "D002": "linker or LLVM failure",
    "D003": "program exceeds a compiler implementation limit (nesting too deep, value too large to track)",
    "D004": "invalid `charmi.toml`",
    "I001": "internal compiler error",
}

# Codes reported as warnings (``Diagnostics.warning``); every other code is
# an error.  Warnings never fail a build and do not count towards MAX_ERRORS
# (decisions D-106).
WARNING_CODES: set[str] = {"N013"}

MAX_ERRORS = 50


class TooManyErrors(Exception):
    """Raised by Diagnostics.error once MAX_ERRORS errors have been reported."""


class Diagnostics:
    """Error sink shared by all stages."""

    def __init__(self) -> None:
        self.items: list[Diagnostic] = []

    def error(
        self,
        code: str,
        message: str,
        span: Span | None,
        label: str = "",
        secondary: list[Label] | None = None,
        notes: list[str] | None = None,
        help: str | None = None,
    ) -> Diagnostic:
        if code not in ERROR_CODES:
            raise ValueError(f"unregistered error code {code!r}; add it to ERROR_CODES")
        if code in WARNING_CODES:
            raise ValueError(f"{code} is a warning code; report it with Diagnostics.warning")
        d = Diagnostic(
            code=code,
            message=message,
            span=span,
            label=label,
            secondary=list(secondary or []),
            notes=list(notes or []),
            help=help,
        )
        self.items.append(d)
        if self.error_count() >= MAX_ERRORS:
            raise TooManyErrors()
        return d

    def warning(
        self,
        code: str,
        message: str,
        span: Span | None,
        label: str = "",
        secondary: list[Label] | None = None,
        notes: list[str] | None = None,
        help: str | None = None,
    ) -> Diagnostic:
        """Report a warning (a code in ``WARNING_CODES``): rendered as
        ``warning[CODE]``, never fails a build (decisions D-106)."""
        if code not in WARNING_CODES:
            raise ValueError(f"{code!r} is not a registered warning code; add it to WARNING_CODES")
        d = Diagnostic(
            code=code,
            message=message,
            span=span,
            label=label,
            secondary=list(secondary or []),
            notes=list(notes or []),
            help=help,
            severity="warning",
        )
        self.items.append(d)
        return d

    def note(self, message: str, span: Span | None, help: str | None = None) -> Diagnostic:
        """An informational note without a code (``note: ...``), e.g. an
        ignored ``charmi.toml`` key (decisions D-101)."""
        d = Diagnostic(code="", message=message, span=span, help=help, severity="note")
        self.items.append(d)
        return d

    def error_count(self) -> int:
        return sum(1 for d in self.items if d.severity == "error")

    def warning_count(self) -> int:
        return sum(1 for d in self.items if d.severity == "warning")

    @property
    def has_errors(self) -> bool:
        return self.error_count() > 0

    def codes(self) -> list[tuple[str, int]]:
        """(code, line) pairs, in report order (line 0 if no span)."""
        return [(d.code, d.span.line if d.span else 0) for d in self.items]

    def sorted(self) -> list[Diagnostic]:
        def key(d: Diagnostic):
            if d.span is None:
                return ("", 0, 0)
            return (d.span.file.path, d.span.start, 0)

        return sorted(self.items, key=key)

    def render(self, fmt: str = "human") -> str:
        out = []
        for d in self.sorted():
            out.append(render_short(d) if fmt == "short" else render_human(d))
        if fmt == "human" and self.items:
            n = self.error_count()
            w = self.warning_count()
            warned = ""
            if w > 0:
                warned = f"{w} warning{'s' if w != 1 else ''} emitted"
            if n > 0:
                tail = f"; {warned}" if warned != "" else ""
                out.append(f"error: aborting due to {n} previous error{'s' if n != 1 else ''}{tail}\n")
            elif warned != "":
                out.append(f"warning: {warned}\n")
        return "".join(out)


def severity_tag(d: Diagnostic) -> str:
    """``error[L001]``, ``warning[N013]``, or ``note`` for a code-less note."""
    if d.code == "":
        return d.severity
    return f"{d.severity}[{d.code}]"


def render_short(d: Diagnostic) -> str:
    if d.span is None:
        return f"<unknown>:0:0: {severity_tag(d)}: {d.message}\n"
    return f"{d.span.file.path}:{d.span.line}:{d.span.col}: {severity_tag(d)}: {d.message}\n"


TAB_WIDTH = 4


def char_width(ch: str) -> int:
    """Terminal columns of one code point in an excerpt: tabs are expanded to
    ``TAB_WIDTH`` spaces, wide (East Asian wide/fullwidth, e.g. emoji) code
    points take 2 columns, combining marks 0."""
    if ch == "\t":
        return TAB_WIDTH
    if unicodedata.combining(ch) != 0:
        return 0
    eaw = unicodedata.east_asian_width(ch)
    if eaw == "W" or eaw == "F":
        return 2
    return 1


def display_width(s: str) -> int:
    w = 0
    for ch in s:
        w += char_width(ch)
    return w


def expand_tabs(s: str) -> str:
    return s.replace("\t", " " * TAB_WIDTH)


def _excerpt(span: Span, label: str, mark: str, gutter: int) -> list[str]:
    # The `-->` line counts columns in code points; the excerpt is laid out in
    # display columns so the carets line up under tabs and wide characters.
    line, col = span.file.line_col(span.start)
    end_line, end_col = span.file.line_col(max(span.start, span.end - 1))
    text = span.file.line_text(line)
    before = display_width(text[: col - 1])
    if end_line == line:
        width = display_width(text[col - 1:end_col])
    else:
        width = display_width(text[col - 1:])
    pad = " " * gutter
    lines = [
        f"{pad} |\n",
        f"{str(line).rjust(gutter)} | {expand_tabs(text)}\n",
        f"{pad} | {' ' * before}{mark * max(1, width)}{(' ' + label) if label else ''}\n",
    ]
    return lines


def render_human(d: Diagnostic) -> str:
    out = [f"{severity_tag(d)}: {d.message}\n"]
    spans = [d.span] if d.span else []
    spans += [lab.span for lab in d.secondary]
    gutter = max([len(str(s.line)) for s in spans] + [1])
    pad = " " * gutter
    if d.span is not None:
        out.append(f"{pad}--> {d.span.file.path}:{d.span.line}:{d.span.col}\n")
        out.extend(_excerpt(d.span, d.label, "^", gutter))
    for lab in d.secondary:
        out.append(f"{pad}::: {lab.span.file.path}:{lab.span.line}:{lab.span.col}\n")
        out.extend(_excerpt(lab.span, lab.message, "-", gutter))
    for note in d.notes:
        out.append(f"{pad} = note: {note}\n")
    if d.help:
        out.append(f"{pad} = help: {d.help}\n")
    out.append("\n")
    return "".join(out)


class CompileError(Exception):
    """Raised to abort a stage after errors were reported to Diagnostics."""

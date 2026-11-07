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

from . import phases


class SourceFile:
    """A source file with precomputed line starts for offset -> line/col."""

    def __init__(self, path: str, text: str):
        self.path = path
        self.text = text
        # The path comptime code values show (``Span.file``) and instance
        # keys spell (phase 4e, decisions D-179): ``path``, or
        # ``<std>/meta/ast.charmi`` for a file of the standard library (set
        # by ``resolve.load_module``), so no install path reaches a binary.
        self.value_path = path
        # An editor buffer that is not the file on disk (the language
        # server's overlay): the build cache reads but never writes it.
        self.volatile = False
        self.line_starts = [0]
        i = text.find("\n")
        while i >= 0:
            self.line_starts.append(i + 1)
            i = text.find("\n", i + 1)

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


class ExpansionLink:
    """Where a token a macro made came from (phase 4f, decisions D-184): a
    span inside a macro expansion is the outermost caller-written call's,
    with this link -- the macro's qualified name and ``origin``, the token's
    own span (a ``quote`` token in the macro's definition, or the
    ``std.meta.lit`` / ``ident`` / ``gensym`` call that made it).  A
    diagnostic whose primary span has one gets a secondary label at
    ``origin`` and the note "in this expansion of `m`"."""

    def __init__(self, macro: str, origin: "Span"):
        self.macro = macro
        self.origin = origin

    def __repr__(self) -> str:
        return f"<expansion of {self.macro}>"


class CodegenError(Exception):
    """An LLVM-level failure: invalid IR, unknown target, emission error
    (raised by ``codegen``; defined here so that the driver can catch it
    without importing codegen and llvmlite, phase 5i, decisions D-285)."""


@dataclass(frozen=True)
class Span:
    """Half-open character range [start, end) in ``file``.  ``expansion``
    (phase 4f, decisions D-184): set on the span of code a macro made --
    then the range is the outermost caller-written call's -- else None.  It
    takes no part in equality or hashing."""

    file: SourceFile
    start: int
    end: int
    expansion: ExpansionLink | None = None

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
    # Reported while the generic pre-check ran (``Diagnostics.precheck_depth``
    # positive; phase 4b, decisions D-148): ``precheck_errors`` maps it to a
    # C003 or drops it.  Real work the pre-check causes (a real instance, a
    # constant, a real type constructor's evaluation) reports outside it.
    precheck: bool = False
    # Reported while ``Diagnostics.artefact_depth`` was positive (phase 4g,
    # decisions D-196): an artefact of a comptime value the generic
    # pre-check does not know (an ``HOpaque`` evaluated at compile time), so
    # a full definition check drops it even though it keeps the rest.
    artefact: bool = False
    # The pipeline stage that reported it (``phases.current()``, phase 8b,
    # decisions D-484): never rendered; tests/charmc/harness.py's eligibility
    # reads it through ``CHARMI0_PHASES_REACHED``.
    stage: str = ""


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
    "N016": "module or package names that differ only in case",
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
    "T036": "a test's error carries a linear value",
    "T037": "a test takes no parameter, `env: Env`, `alloc: Allocator` or both",
    "T038": "misplaced or malformed `errdefer`",
    "T039": "misplaced or malformed `@satisfies`",
    # Phase 5.3 (spec 3.6; decisions D-320): vectors and target features.
    "T040": "invalid vector shape or lane type",
    "T041": "a vector mask used as a condition",
    "T042": "`not` / `and` / `or` applied to a vector mask",
    "T043": "`for` or `match` over a vector",
    "T044": "vector shuffle index out of range or not known at compile time",
    "T045": "call needs a target feature the caller is not compiled with",
    "T046": "unknown target feature name",
    "T047": "misplaced or malformed `@target_features`",
    "T048": "a vector lane has no address",
    "T049": "a vector in an `extern \"c\"` signature or a `@repr(c)` struct",
    # Phase 6a (spec 7.2; decisions D-330, D-331, D-335): FFI.
    "T050": "misplaced or malformed `@repr` / `@export`",
    "T051": "a reference to a field of a `@repr(c, packed)` struct",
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
    "L012": "`errdefer` names a value consumed on only some paths to this error exit",
    # Borrows
    "B001": "use while mutably borrowed",
    "B002": "move, assignment, or mutable borrow while borrowed",
    "B003": "borrow outlives the borrowed value",
    "B004": "returned reference not derived from a parameter",
    # Comptime / macros (later phases)
    "C001": "comptime code performs I/O, calls extern, or creates linear values or unions",
    "C002": "comptime evaluation quota exceeded",
    "C003": "generic linear pre-check failed",
    # Phase 4d (docs/checklists/phase4d-embed-file.md, decisions D-163,
    # D-164): `@embed_file` with a path that is not a string literal, is
    # malformed, leaves the source root, or names no readable regular file.
    "C004": "`@embed_file` path is not a literal, leaves its package, or cannot be read",
    # Phase 4g (spec 3.5, 6.2; decisions D-191..D-198): interfaces; phase
    # 4h (decisions D-201): C007, a member not usable through a `dyn` view.
    "C005": "type does not satisfy an interface, or an interface declares conflicting members",
    "C006": "constrained generic body uses a member its interface does not declare",
    # 5c (decisions D-235, D-238): also a `linear dyn` of an interface with
    # no consuming member, and a member mentioning `Self` through one.
    "C007": "member cannot be used through a `dyn` view or `linear dyn`",
    # Phase 4 (docs/checklists/phase4a-comptime-eval.md): C008 / C009 are
    # 4a's (decisions D-139), C010 4b's `assert_free` (D-149), C011 4c's
    # `@compile_error`.
    "C008": "not evaluable at compile time",
    "C009": "comptime evaluation failed",
    "C010": "type argument must be free",
    "C011": "`@compile_error` evaluated",
    "M001": "macro argument parse error",
    "M002": "unterminated brace group",
    "M003": "macro expansion depth limit exceeded",
    # Phase 4e (decisions D-172): a `$x` splice of a value that is not code
    # (an integer, a type, a struct, a slice outside `$( ... )*`), a
    # repetition naming no slice or over slices of different lengths, and
    # `std.meta.lit` of a value with no literal.
    "M004": "invalid `quote` splice",
    "M005": "a macro call with a brace argument used as a value in comptime code (it is not expanded there)",
    "M006": "invalid variadic macro parameter or call",
    # Driver
    "D001": "cannot read input file",
    "D002": "linker or LLVM failure",
    "D003": "program exceeds a compiler implementation limit (nesting too deep, value too large to track)",
    "D004": "invalid `charmi.toml`",
    "D005": "the standard library does not support this target",
    # `charmi0 bindgen` (phase 6b, decisions D-340): no loadable libclang
    # (the message names the four ways to provide one), and a C header with
    # errors (nothing is written).
    "D006": "libclang is not available for `charmi0 bindgen`",
    "D007": "the C header does not parse",
    # Packages (phase 7a, decisions D-424): a dependency that cannot be
    # resolved (no name or version, two sources for one name, a cycle, a
    # name that equals a module of another root, overlapping roots) and a
    # lockfile or package-cache problem (stale or missing lock, not cached,
    # hash mismatch, git failure).
    "D008": "dependency resolution failed",
    "D009": "lockfile or package cache problem",
    # `charmi0 audit` (phase 7b, decisions D-433): an `unsafe` site outside
    # `[audit] allow_unsafe` under `--deny-unsafe`, and an `unsafe` site
    # without a `// SAFETY:` comment under `--require-safety`.
    "D010": "`unsafe` outside the allowed packages and modules",
    "D011": "`unsafe` without a `// SAFETY:` comment",
    # `--static` (phase 7d, decisions D-447, D-450): no LLVM-libc for the
    # target, a target without static executables, a C compiler that is not
    # clang, no OpenSSL entry for a program that links libcrypto (phase 7e,
    # D-459), or a function or library that static builds lack.
    "D012": "static executables are not available",
    # The facts of the target's C headers (decisions D-457, D-458): the
    # headers could not be read, or say something std cannot use.
    "D013": "a fact of the target's C headers (`errno`, the `addchdir` file action, `struct stat`) cannot be determined",
    # `--c-malloc=charmi` (phase 7g, decisions D-508, D-512) in a dynamic
    # build, and `--leak-check=all` without it.
    "D014": "the Charmi allocator for C code (`--c-malloc=charmi`) is not available",
    "W001": "an `E!T` value in statement position is never used",
    "I001": "internal compiler error",
}

# Codes reported as warnings (``Diagnostics.warning``); every other code is
# an error.  Warnings never fail a build and do not count towards MAX_ERRORS
# (decisions D-106).
WARNING_CODES: set[str] = {"N013", "M005", "W001"}

MAX_ERRORS = 50


class TooManyErrors(Exception):
    """Raised by Diagnostics.error once MAX_ERRORS errors have been reported."""


class Diagnostics:
    """Error sink shared by all stages.  ``limit_suspended``: while it is
    positive, reaching MAX_ERRORS does not abort (the generic pre-check
    drops most of what it reports, decisions D-148; ``resume_limit``
    raises then).  ``instance_seen`` holds the errors reported in
    instances, by (code, file, span, message), for ``note_instance_errors``
    (decisions D-150).  ``precheck_depth``: while it is positive, what is
    reported belongs to the generic pre-check (``Diagnostic.precheck``);
    ``artefact_depth``: while it is positive, it is an artefact of a value
    the pre-check does not know (``Diagnostic.artefact``, phase 4g)."""

    def __init__(self) -> None:
        self.items: list[Diagnostic] = []
        self.limit_suspended = 0
        self.instance_seen: dict[tuple, list] = {}
        self.precheck_depth = 0
        self.artefact_depth = 0
        # The build cache's ``check`` namespace (phase 7c, D-446): while a
        # list, every ``error`` / ``warning`` / ``note`` call is appended
        # to it as made (``checkcache.replay`` makes them again on a hit).
        self.recording: list | None = None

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
        if self.recording is not None:
            self.recording.append(("error", code, message, span, label, list(secondary or []), list(notes or []),
                                   help))
        d = Diagnostic(
            code=code,
            message=message,
            span=span,
            label=label,
            secondary=list(secondary or []),
            notes=list(notes or []),
            help=help,
        )
        d.precheck = self.precheck_depth > 0
        d.artefact = d.precheck and self.artefact_depth > 0
        d.stage = phases.current()
        link_expansion(d)
        self.items.append(d)
        if self.limit_suspended == 0 and self.error_count() >= MAX_ERRORS:
            raise TooManyErrors()
        return d

    def resume_limit(self) -> None:
        """End one ``limit_suspended`` region; raise ``TooManyErrors`` if the
        errors that stayed reached MAX_ERRORS."""
        self.limit_suspended -= 1
        if self.limit_suspended == 0 and self.error_count() >= MAX_ERRORS:
            raise TooManyErrors()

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
        if self.recording is not None:
            self.recording.append(("warning", code, message, span, label, list(secondary or []),
                                   list(notes or []), help))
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
        d.precheck = self.precheck_depth > 0
        d.stage = phases.current()
        link_expansion(d)
        self.items.append(d)
        return d

    def note(self, message: str, span: Span | None, help: str | None = None) -> Diagnostic:
        """An informational note without a code (``note: ...``), e.g. an
        ignored ``charmi.toml`` key (decisions D-101)."""
        if self.recording is not None:
            self.recording.append(("note", "", message, span, "", [], [], help))
        d = Diagnostic(code="", message=message, span=span, help=help, severity="note")
        d.stage = phases.current()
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
        ordered = self.sorted()
        phases.note_codes(ordered)
        for d in ordered:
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


def link_expansion(d: Diagnostic) -> None:
    """A diagnostic at code a macro made (its primary span has an
    ``ExpansionLink``, phase 4f, decisions D-184): a secondary label at the
    token's origin and the note naming the macro, once."""
    if d.span is None or d.span.expansion is None:
        return
    link = d.span.expansion
    note = f"in this expansion of `{link.macro}`"
    for n in d.notes:
        if n == note:
            return
    d.secondary.append(Label(link.origin, f"`{link.macro}` made this code"))
    d.notes.append(note)


# Phase 4b (decisions D-148, D-150): the instance notes and the generic
# pre-check's C003.

# An error reported in nested instances names at most this many of them.
MAX_INSTANCE_NOTES = 8
INSTANCE_NOTE_PREFIX = "in the instance `"
MORE_INSTANCES_PREFIX = "also reported for "

# The codes the generic pre-check turns into C003 (spec 6.2): every
# linearity rule, from sema (L007, L009, L010, L011) and from the CIR
# checkers (L001-L008, L009, L012).
LINEARITY_CODES = ("L001", "L002", "L003", "L004", "L005", "L006", "L007", "L008", "L009", "L010", "L011", "L012")


def instance_note_count(d: Diagnostic) -> int:
    n = 0
    for note in d.notes:
        if note.startswith(INSTANCE_NOTE_PREFIX) or note.startswith("... in "):
            n += 1
    return n


def instance_key(d: Diagnostic) -> tuple:
    """What makes two errors of different instances the same error."""
    if d.span is None:
        return ("", -1, -1, d.code, d.message)
    return (d.span.file.path, d.span.start, d.span.end, d.code, d.message)


def note_instance_errors(diags: Diagnostics, first: int, notes: list[str]) -> None:
    """The errors reported since ``diags.items[first]`` were found in an
    instance (decisions D-150): each gets ``notes`` -- "in the instance
    `max(T = i32)`, first instantiated at ...", innermost first, at most
    MAX_INSTANCE_NOTES in all -- and one with the same code, span and message
    as an error of another instance is dropped, counted in a note of the
    first ("also reported for N more instances")."""
    i = first
    while i < len(diags.items):
        d = diags.items[i]
        if d.severity != "error":
            i += 1
            continue
        if d.code != "C003":
            for note in notes:
                if instance_note_count(d) < MAX_INSTANCE_NOTES:
                    d.notes.append(note)
                elif instance_note_count(d) == MAX_INSTANCE_NOTES:
                    d.notes.append("... in more instances")
        key = instance_key(d)
        found = diags.instance_seen.get(key)
        if found is not None and found[0] is not d:
            found[1] += 1
            first_d = found[0]
            j = 0
            while j < len(first_d.notes):
                if first_d.notes[j].startswith(MORE_INSTANCES_PREFIX):
                    del first_d.notes[j]
                    continue
                j += 1
            plural = "" if found[1] == 1 else "s"
            first_d.notes.append(f"{MORE_INSTANCES_PREFIX}{found[1]} more instance{plural}")
            del diags.items[i]
            continue
        if found is None:
            diags.instance_seen[key] = [d, 0]
        i += 1


def precheck_errors(diags: Diagnostics, first: int, fn_name: str, name_span: Span | None,
                    params: list[str], full: bool = False) -> bool:
    """The diagnostics reported since ``diags.items[first]`` while
    pre-checking the generic ``fn_name`` (spec 6.2, decisions D-148): each
    linearity error (LINEARITY_CODES) becomes one C003 at its span naming
    the rule and the type parameters, with a label at the function's name
    and a help naming ``comptime assert_free(T)``; every other one is
    dropped.  True if anything was reported or dropped: then sema's
    pre-check function is not checked on CIR (the pre-check could not type
    the body, or sema already found its linearity error).
    Only the diagnostics marked ``precheck`` are the pre-check's: the others
    come from real work it caused (a real instance -- even of this generic
    --, a constant, a real type constructor's evaluation) and stay as they
    are.
    ``full``: a full definition check of a constrained generic (phase 4g,
    decisions D-196): its other errors are real (kept, no longer marked),
    except the artefacts of values it does not know (``Diagnostic.
    artefact``), which are dropped."""
    kept: list[Diagnostic] = []
    dropped = False
    names = ", ".join("`" + p + "`" for p in params)
    first_param = "T"
    if len(params) > 0:
        first_param = params[0]
    i = first
    while i < len(diags.items):
        d = diags.items[i]
        if d.severity != "error" or not d.precheck:
            kept.append(d)
        elif d.code in LINEARITY_CODES:
            sec: list[Label] = []
            for lab in d.secondary:
                sec.append(lab)
            if name_span is not None:
                sec.append(Label(name_span, f"pre-checked with {names} linear"))
            msg = d.message
            if len(msg) > 0:
                msg = msg[0].lower() + msg[1:]
            c = Diagnostic(
                code="C003",
                message=f"`{fn_name}` fails the linear pre-check ({d.code}): {msg}",
                span=d.span,
                label=d.label,
                secondary=sec,
                notes=[f"a `pub` or constrained generic is checked once with {names} treated as an unknown linear type, "
                       f"so that it works for every type argument (the rule broken is {d.code})"],
                help=f"consume the value on every path, or begin the body with `comptime assert_free("
                     f"{first_param})` if the function only works for free types (spec 6.2, decisions D-148)",
            )
            c.stage = d.stage
            kept.append(c)
            dropped = True
        elif full and not d.artefact:
            d.precheck = False
            kept.append(d)
            dropped = True
        else:
            dropped = True
        i += 1
    i = first
    while i < len(diags.items):
        # A dropped (or replaced) error must not swallow a later error of a
        # real instance (``note_instance_errors``).
        d = diags.items[i]
        if d.severity == "error" and d.precheck:
            found = diags.instance_seen.get(instance_key(d))
            if found is not None and found[0] is d:
                del diags.instance_seen[instance_key(d)]
        i += 1
    del diags.items[first:]
    for d in kept:
        diags.items.append(d)
    return dropped


def iteration_notes(seen: set, iterations: list[str], code: str, span: Span | None,
                    message: str) -> list[str] | None:
    """An error a CIR checker found in a block of unrolled `comptime for`
    iterations (``cir.BasicBlock.iterations``, innermost label first;
    decisions D-156, D-161): None if the same (code, span, message) was
    already reported for this function (``seen``, one set per checked
    function: drop it), else its notes -- "in the `comptime for` iteration
    `f = x`", one per label.  Outside unrolled bodies: no notes."""
    if len(iterations) == 0:
        return []
    key: tuple = (code, "", -1, -1, message)
    if span is not None:
        key = (code, span.file.path, span.start, span.end, message)
    if key in seen:
        return None
    seen.add(key)
    out: list[str] = []
    for label in iterations:
        out.append(f"in the `comptime for` iteration `{label}`")
    return out


def drop_precheck_errors(diags: Diagnostics, first: int) -> None:
    """Drop the errors reported since ``diags.items[first]`` while the
    generic pre-check ran (``Diagnostic.precheck``); the others -- real work
    the pre-check caused -- stay (decisions D-153, D-161)."""
    i = first
    while i < len(diags.items):
        d = diags.items[i]
        if d.precheck and d.severity == "error":
            found = diags.instance_seen.get(instance_key(d))
            if found is not None and found[0] is d:
                del diags.instance_seen[instance_key(d)]
            del diags.items[i]
            continue
        i += 1


def drop_errors_since(diags: Diagnostics, first: int) -> None:
    """Drop every error reported since ``diags.items[first]`` (an
    evaluation whose failure the caller reports its own way, such as an
    interface member's signature evaluated for a satisfying type: phase 4g,
    decisions D-193)."""
    i = first
    while i < len(diags.items):
        d = diags.items[i]
        if d.severity == "error":
            found = diags.instance_seen.get(instance_key(d))
            if found is not None and found[0] is d:
                del diags.instance_seen[instance_key(d)]
            del diags.items[i]
            continue
        i += 1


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

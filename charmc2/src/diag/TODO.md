# diag/: diagnostics as values

Layer 1.  Depends on: `base`, `source`.  Milestone 0.

A diagnostic is data: it is built where the problem is found, kept in the buffer of the job that found it, merged
into the session in a fixed order, and rendered at the end.  Nothing prints as it goes.

## Surface

- `Code`: an enum generated from `charmc2/data/codes.tsv` (one variant per code); `code.text()` (`T0001`),
  `code.name()`, `code.family()`, `code.default_severity()`.  `explain(Code) []u8` returns the embedded text from
  `charmc2/explain/`.
- `Severity = enum { Error, Warning }`.  Lint levels (`allow`, `warn`, `forbid`) from the project's settings are
  applied when a buffer is merged, not where the diagnostic is built.
- `Diagnostic`: `code`, `message`, a primary `Label` (span and text), secondary labels, notes, an optional help
  line, and optional `Fix`es (a title and a list of `Edit { span, replacement }`), which `charmi code fix` and the
  language server apply.  Messages are built with the language's formatting into the job's memory.
- Positions inside a declaration are stored **relative to the declaration** (`DeclSpan`: the declaration's
  identity and offsets from its first byte) and become absolute when the buffer is merged.  A cached diagnostic of
  an unchanged function therefore stays valid when lines are added above it.
- `Buf`: one job's diagnostics.  Linear: it must be handed to the session (`Sink.merge`) or explicitly dropped
  with its job.  `report(Diagnostic)`, `error_count()`.
- `Sink`: the session's collection; `merge` may be called from any worker.  `finish()` returns the diagnostics in
  the **reporting order**: by file (in module-graph order), then start offset, then code, then message; exact
  duplicates are reported once.  The error limit of the specification is applied here.
- Renderers, each a pure function of the finished list and `source.Files`: the human form (header line, source
  excerpt with carets, notes, help), the short form (one line per diagnostic), and JSON.  A summary line and the
  exit status rule live here too.

## Invariants

- The finished list and every rendering are identical for any thread count and any scheduling of jobs.
- A diagnostic never holds a pool id or a pointer into job memory after `merge` (the sink copies what it keeps).
- Building a diagnostic never fails the compile: out of memory while formatting a message yields the diagnostic
  with a shortened message.

## What to take from where

- The exact renderings, the summary line, the exit statuses and the JSON schema are observable behaviour: take
  them from `docs/tooling.md`, from the expectations under `tests/`, and from the installed compiler's output on
  the reject corpus.  Where two of these disagree, ask.
- Message texts belong to the directory that reports them; this directory owns only structure and rendering.

## Acceptance

- Golden renderings (human, short, JSON) of a fixture list that covers: a span at the start and end of a file, a
  multi-line span, two labels on one line, tabs, a multi-byte character under a caret, a note and a help line, a
  warning, a fix.
- A determinism test: the same diagnostics merged from 1 and from 8 workers in shuffled order render the same
  bytes.
- A relocation test: a buffer made for a declaration, merged after the declaration moved down by ten lines,
  points at the moved text.

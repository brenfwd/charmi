# Fixes and `charmi code fix`

Code: `charmc/src/lsp/actions.charmi` (compiler fixes), `charmc/src/tools/fix/typed.charmi` (typed rewrites of fmt
plugin rules), `charmc/src/build/events.charmi` (`--error-format=json`).

## The rule

- **A fix is the help made executable.**  A `Fix { title, edits, safety }` belongs to one diagnostic and says in code
  what
  its `help` says in words; the help text stays.  `safety` is one of:
  - `MachineApplicable`: the edit alone makes the error go away and changes no behavior except the fix; `charmi code
    fix` may
    apply it unasked.
  - `MaybeIncorrect`: an editor offers it, a batch tool does not (a choice between release methods, a borrow instead of
    a move).
  - `HasPlaceholders`: the user must fill a hole (a generated stub).
- A help carries a machine-applicable fix only if the fix is the single obvious one and the re-check passes.
- **One definition of machine-applicable** (`machine_applicable_fix`): no placeholder, not maybe-incorrect, and the only
  fix of its diagnostic that passes the message-aware check.  It is the rule behind the language server's
  `isPreferred`, the `MachineApplicable` of `--error-format=json` and `charmi code fix`.
- **Computed on request, not stored.**  A fix is built from the diagnostic and the analysed document's index when an
  editor or `charmi code fix` asks, never when the diagnostic is reported.
- **Every action is checked before it is offered.**
- `textDocument/codeAction` returns quick fixes for the diagnostics under the range (`isPreferred` when it is the only
  checked fix) and the generators that apply at the cursor (`refactor.rewrite`).  The server reads its own
  diagnostics, not the client's copy.
- `--error-format=json` adds a `fixes` array to each diagnostic (`title`, `safety`, `edits` of file, start, end, text).
  `charmi code fix` accepts files, directories and a package or workspace, applies one fix at a time
  re-analysing after each, and with `--dry-run` prints the diff.  It keeps a BOM, CRLF and tabs.
- **Typed rewrites.**  `charmi code fix` also runs the `.Rewrite` rules of fmt plugins (and a built-in rule only when
  named
  by `--rule builtin:NAME`) with sema's facts, through the same matchers as `charmi fmt`, `charmi check` and the
  editor.  It analyses one root per package entry module and takes sites only from the root package, never std or
  dependencies.  A root with errors is matched file-local with a note; with `--typed` it stops with exit 1 and writes
  nothing.
- **Verify and roll back.**  Starting from no site applied, sites are added a run at a time; a run that adds an error is
  split in halves, and a single site that adds an error is rolled back with the compiler's first message (`skipped K of
  N: would not type-check`).  The outer finding wins over an overlapping inner one.
- **Code patterns** are written as code with holes (`$x`, `$x: T`, `$..xs`), parsed into the arena of the file they
  match against, and matched by the formatter's equivalence walk in a pattern mode.  One run per list, each run name
  once;
  a statement sequence is matched shortest first, and the engine refuses a gap that assigns or re-declares a name bound
  by another hole.

## Why

- **Safety levels** keep batch tools to the cases with one obvious answer.  Compared: rustc's `Applicability` (the same
  three levels, names kept so `cargo fix` users read them at once) and rust-analyzer assists are the model; rustc's
  machine-applicable suggestions are trusted, not re-checked, and a wrong one breaks a `cargo fix` run.
- **Computed on request** so a compile pays nothing, the check cache's format is unchanged, and the fix sees the same
  facts the help was written from.
- **One definition** because counting every fix of a diagnostic, or checking without the fixed message, would let a
  wrong fix pass.
- **One matcher for fmt, check, the editor and `charmi code fix`**: no fork of the rule language, and sema's facts
  supply exact types.
- **Bisection** keeps cost at one analysis per root when all sites check and about 2 log2(N)
  more per culprit.
- **A pattern is a parsed tree compared by `equiv`**, not a second comparison, so names compare by symbol and a
  repeated hole compares its two codes by the same walk.

## Alternatives rejected

- Storing fixes with the diagnostics (a compile would pay, and the cache format would change).

## What would change the answer

- Speculative: batching the bisections of independent files into one analysis if the cost per culprit matters.

See also: `lints.md`, `diagnostics.md`, `language-server.md`.

# api/: the compiler as a service

Layer 9.  Depends on: `driver/session` and below.  Milestone 6.

The one interface through which tools ask about a program.  The language server, `charmi code`, the MCP server,
the documentation generator and the lints are clients of it.  It returns **typed records**, never text or JSON;
each front end renders records in its own protocol.

## Surface (each call takes a session revision and a cancellation token)

- **Positions to meaning**: `definition(file, offset)`, `type_at`, `hover` (signature, doc, value of a
  constant), `references(declaration)`, `implementations(interface or method)`, `callers` / `callees`,
  `expansion_at` (what a macro call expands to), `instances_of(generic)`.
- **Names to declarations**: `find(query)` (by name or path, with kinds and filters), `symbols(module)`,
  `outline(file)`, `members(type)` (through the same member lookup the compiler uses), `doc(declaration)`.
- **Diagnostics**: for a file, a package or the workspace, with fixes.
- **Completion and signature help** at a position, for incomplete code.
- **Edits**: `rename`, `move` (a declaration to another module), `organize imports`, `apply fix`: each returns
  a `WorkspaceEdit` (a list of text edits per file) and never writes; a transaction in the client applies it.
- **Semantic tokens, folding, inlay hints** and the other editor features `docs/lsp.md` lists.

Records: `Location { file, range }`, `Symbol { path, kind, signature, doc, location, visibility }`,
`Diagnostic` (from `diag/`), `Edit`, `Completion`, ...  Positions are byte offsets here; each front end converts
to its own units through `source/`.

## Rules

- Every answer comes from queries on the session's revision: no second analysis, no private index that can
  disagree with the compiler.  Whole-workspace answers (references, find) are computed as queries too, so they
  are incremental.
- Works on programs with errors: an answer is the best available and says when it is partial.
- Every call is cancellable and has a deterministic result ordering (by declaration path, then position).
- An answer never exposes an id, an internal type or a pointer into session memory.

## Acceptance

- A fixture workspace with a query script: each call above with expected records, including on broken code.
- Consistency tests: `definition` and `references` are inverse on the fixture; `members` equals what the
  compiler accepts; `rename` followed by a check has no new diagnostics.
- Latency on the compiler's own sources in a warm session: position queries under 20 ms, `references` under
  200 ms, the first answer after a one-file edit under 1 s.

# code/: `charmi code`, MCP and the daemon

Layer 10.  Depends on: `api`, `driver/session`, `lint`, `fmt`.  Milestone 7.
Behaviour: the `charmi code` section of `docs/tooling.md` (verbs, flags, output forms), the MCP section, the
daemon section, and the command-line suites for them.

Three front ends over one thing.  `api/` answers; this directory decides how questions arrive and how answers
leave.

## One verb table

Each verb (`find`, `uses`, `members`, `doc`, `outline`, `symbols`, `diag`, `refs`, `hover`, `fix`, `rename`,
`move`, `imports`, `undo`, `status`, ...) is one entry: name, summary, parameters (name, type, required, help),
whether it edits files, the `api/` call it makes, and how its records render.  From the table come:
the command line's parsing and help, the MCP tool list and schemas, the batch script form, and the table in the
documentation (a test compares them).

## Front ends

- **CLI**: `charmi code VERB ...`; text output for people, `--json` for records, one record per line; exit
  statuses as documented; unknown flags are errors.
- **MCP**: `charmi code mcp`, a Model Context Protocol server on standard input and output: every verb is a
  tool; text and structured results; write verbs support a dry run.  The protocol revision implemented, and the
  older revisions answered, are those the documentation names; the protocol is read from its specification, not
  from memory.
- **Daemon**: `charmi daemon start|stop|status`: a process per user and compiler build that keeps sessions
  warm; the CLI, the MCP server and the language server forward to it when it is enabled, and give the same
  bytes whether or not it is running.  It holds one `driver.Session` per workspace, updates it per changed file
  (never discards a workspace's state for an edit), enforces a memory budget across sessions, exits when idle.

## Write verbs

A write verb gets a `WorkspaceEdit` from `api/`, applies it as one transaction (all files or none, verified by
re-parsing), records it for `undo`, and reports what changed.  Nothing else in the compiler writes source files.

## Invariants

- The three front ends cannot disagree: they call the same function with the same arguments.
- A verb's output is a deterministic function of the workspace's contents.

## Acceptance

- The `charmi code`, MCP and daemon suites of the test inventory with the new binary.
- A matrix test: every read verb, in process, through the daemon, and through MCP, gives identical records.
- Daemon tests: start, stop, a crash and restart, two clients, an edit between queries, the memory budget, idle
  exit.
- Latencies of `api/`'s acceptance, measured through the daemon.

## State and order (see `compiler/ROADMAP.md` area 6)

Done: the verb table (`verbs`), `run.execute` shared by every front end, the CLI (`cli/code`), `outline`,
`symbols`, `status`, `verbs`, `fix --rule FILE|-` and `-e` (syntactic `.Code` rules, `lint/plugin` and
`lint/rewrite`), the transactions and `undo` (`txn`), the MCP server (`mcp`, initialize-based revisions), the
matrix test for in process against MCP.  `find`, `hover`, `doc`, `refs`, `members`, `diag` and `actions` over `api/` (`reads`); `rename`, `move`,
`imports` and the compiler's fixes of `fix` (`edits`: one transaction, checked after the commit and undone when
it adds errors); `q` and `apply` (`script`).  Left: `move --batch` and `--keep-forwarders`, a module file move,
`apply` planned as one transaction, typed holes and the per-site typed rollback of `fix`, built-in lint fixes,
the 2026-07-28 MCP revision, the daemon (and the matrix test through it).  Order: `api/` queries, `fmt` and `lint` (the fix engine), the verb table with `fix` first
(downstream migrations at the cutover are inline `charmi code fix` rules), `doc`, the daemon, MCP, then `lsp/`.
Precedent: rust-analyzer, `cargo fix`, gopls.  First step: the verb table with `find` over a session, then `fix`
applying one lint's edits as a transaction with `undo`.

## Tools order (`compiler/ROADMAP.md` area 9)

`charmi code` first, then the daemon (opt-in; output exactly equal to a one-shot run, checked in CI), then the
language server and an MCP server in parallel; MCP is a thin adapter over the verb table.

## Requested by code/lsp (calls `api/` should offer)

- `diagnostics(files | package)` as records with fixes: `diag`, `fix`'s compiler fixes, the language server's
  semantic diagnostics.
- `definition`, `hover`, `references`, `find`, `members`, `doc`, `completion`, `actions` at a byte offset or a
  dotted path: the read verbs and the language server's methods.
- `rename`, `move`, `organize imports`, `apply fix` returning a `WorkspaceEdit`: the write verbs (`code.txn`
  applies it).
- A workspace session `code/` and `lsp/` can open without `sema.wire` (they may not import it) over an overlay
  loader (unsaved editor text), updated per changed file.
- A syntax check of one text (`parses(path, text)` and its problems as records): `code/` and `lsp/` get it from
  `cli/` through a function today because they may not import `syntax/`.

## Gaps tests/unit skips

What tests/unit tests and this directory does not do yet: each row is skipped by `@gap` on the tests
that need it (tests/unit/gaps.py).  A row goes, with its decorators, when the work lands.
- gap: `charmi code diag` of an injected error

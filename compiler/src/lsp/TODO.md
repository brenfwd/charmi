# lsp/: the language server

Layer 10.  Depends on: `api`, `driver/session`, `code` (the daemon and the transaction code), `fmt`, `lint`.
Milestone 7.  Behaviour: `docs/lsp.md` (the methods and features supported) and the language-server suites.

A protocol adapter.  It holds no analysis of its own: every answer is an `api/` call on the workspace's
session, converted to the protocol's shapes.

## Contents

- **Transport**: JSON-RPC over standard input and output; the message loop; request cancellation mapped to
  session cancellation; ordering guarantees (a request sees the document versions that preceded it).
- **Documents**: open, change (incremental edits), close; unsaved text goes into the session through
  `source`'s overlay loader, so the compiler sees what the editor shows.  The loader a session over the file
  system opens with is wrapped in `driver.session.served.Served` (it declares `std.target`'s and `std.meta`'s
  compiler-provided types), as `charmi check` does.
- **Features**: each method in `docs/lsp.md` is a small function: convert positions (UTF-16 columns, through
  `source/`), call `api/`, convert the records.  A table lists method, `api/` call and the capability
  advertised; `initialize` is generated from it.
- **Diagnostics**: pushed after each change, debounced; first the syntactic ones (immediately), then the
  semantic ones as their jobs finish; stale results for an old version are never published.
- **The WebAssembly build** used by the editor extension: the server runs single-threaded there, with the
  file system the host gives it; nothing in this directory assumes threads or processes.
- When the daemon is enabled, the server is a thin proxy to the daemon's session for the workspace, so the
  editor and command-line tools share one warm state.

## Invariants

- No feature is implemented twice (once for the editor, once for the CLI): if the language server needs
  something, `api/` provides it and `charmi code` can use it too.
- The server never blocks the message loop on analysis: every request is a job; the loop only reads, dispatches
  and writes.

## Acceptance

- The language-server suites of the test inventory (they speak the protocol to the binary).
- The editor extension's test suite with the WebAssembly build.
- A latency test on the compiler's own sources: completion and hover under 50 ms warm; diagnostics for a
  one-line edit under 1 s.

## State (see `compiler/ROADMAP.md` area 6)

Done (`server`, `text`, `cli/lsp`): the message loop, `initialize` from the method table, open/change
(incremental, UTF-16)/close, syntax diagnostics after each change, `documentSymbol` (`code.outline`),
`formatting`.  The VS Code extension spawns `charmi lsp` and its unit, grammar and snapshot tests pass.
Left: every method that needs `api/` (hover, definition, completion, references, semantic diagnostics and
tokens, code actions, rename), cancellation, debouncing, jobs off the message loop, the daemon proxy, the
WebAssembly build and the latency acceptance.  First step: transport, document
overlay and `initialize` generated from the method table, with diagnostics as the first feature.

## Definition of done (`compiler/ROADMAP.md` area 10)

The language server is done only when the VS Code extension in `editors/vscode/` uses it and its tests pass: binary
name `charmi`, the features, settings, spawn path, snapshot and regen tests, the vsix build.  Same landing or the next lane.
It follows the error-tolerant analysis of `ROADMAP.md` area 8 and the `charmi code` and daemon work (`code/TODO.md`).
Dummy-identifier completion on broken code (IntelliJ, rust-analyzer) is its first completion feature.

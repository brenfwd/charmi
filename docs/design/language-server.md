# Language server and editor integration

Docs: `docs/lsp.md`, `editors/vscode/README.md`.  Code: `charmc/src/lsp/` (`server`, `analysis`, `features`,
`refindex`, `index`, `actions`, `formatting`), `editors/vscode/src/`.  The spec mentions it in 8.1 (layout) and the
roadmap (phases 5, 7, 11aa, 12g).

## The rule

The language server is a subcommand of the compiler: `charmc lsp [--stdio] [--log-file PATH] [--version]`, LSP 3.17
over stdio, `serverInfo` `charmc-lsp`.  It has no analyzer of its own.  It runs charmc's front end (project, parse,
resolve, sema) and the CIR checkers (lowering, linearity, borrow, ranges, call graph) on the text in the editor,
with open documents as overlays on the files, so its diagnostics are `charmc check`'s: same codes, same lints, same
fmt plugins and config (`"source": "charmc"`).  A document's `main` is checked only in its package's entry module.

Features, from `put_capabilities`: diagnostics (with `relatedInformation` for instance notes and macro errors),
hover (types from sema's checked program, `///` docs, borrow escape summaries), definition and declaration,
references (package-wide), document highlight, document symbols, completion (triggered by `.`; module paths after
`import`, members after a type or module, method families), signature help, rename with prepare, semantic tokens
(full), code lenses (Run test), formatting and range formatting (same engine as `charmc fmt`), and code actions
(`quickfix`, `refactor.rewrite`: the structured fixes `charmc fix` applies, generators, idiom refactors).

Analysis is **staged and cancellable**.  An analysis is a list of steps (project, parse, resolve, sema, symbol
index, then the back stages).  The index is built right after sema.  A feature request on a stale document waits
for the front only; the back continues when the server is idle, and diagnostics are published only once the back
has run.  Code actions wait for the full analysis.  A request's analysis stops when that request is cancelled
(`$/cancelRequest`); a background analysis stops in its front when a `didChange` or `didClose` of its document
waits, and is put aside after its front for any waiting message.  Settings: `diagnosticsDelayMs` / `debounceMs`
and `target`.

The server is **one thread**.  It reads with `poll(2)` using the next debounce deadline as the timeout, frames whole
messages into a queue, and records cancellations as they arrive; there is no reader thread.

Package-wide references use a text prefilter (a file is a candidate only if it spells the name as a whole
identifier) and a per-file reference index kept on the server across requests.  Any open, change, close, save or
watched-file notification clears the kept indexes.  Rename, prepare-rename and highlight read the document's own
index, built once per analysis.

The VS Code extension (`editors/vscode`) starts the server and adds the TextMate grammar, snippets, language
configuration and commands (test, audit).  It resolves the server in order: an explicit `charmi.server.command`
used as written; `charmc` on `PATH`, then `~/.local/bin`, then the newest build of the checkout around the
workspace; then the **bundled** server, charmc built for wasm32-wasi (`dist/server/charmc.wasm` with its own `std`),
run by VS Code's own Node under `node:wasi` in a child process, spawned like a native server.  `charmi.server.bundled`
is `fallback` (default), `always` or `never`; custom `charmi.server.args` disable the fallback.  The .vsix builds
the bundled module from its own tree, so its diagnostics are those of the commit it names; `web.ts` is the
vscode.dev / github.dev entry.

## Why

- **One analyzer.**  An editor that disagrees with the compiler is worse than a slow one.  Running the real front
  end and checkers on the buffer makes the editor's diagnostics equal to `charmc check`'s by construction, and a
  new language feature or diagnostic reaches the editor without a second implementation.  Tests compare the two
  (`tests/lsp`); the lints are held to the same parity.
- **In the compiler, in Charmi.**  The server was first a Python server beside the bootstrap compiler; it was ported
  into charmc with the other tools (running `charmc check` as a subprocess was considered and deferred).  As a
  result the compiler's own data (HIR, the symbol index, escape summaries) answers hover and references, and the
  server is built and shipped with every charmc.
- **Front first.**  Whole-program analysis of a large package is seconds to tens of seconds; most requests (hover,
  completion, definition) only need the front.  Answering after the front and finishing the back in idle time
  roughly halved the wait of a hover right after an edit on `examples/minecraft` (about 11-14 s to 6-9 s on
  unoptimized builds, recorded, not asserted), while the diagnostics stay `charmc check`'s.
- **Single thread.**  Cancellation and debounce need only "has input arrived?" between steps; a reader thread would
  add shared state to a server whose analysis state is already large.
- **Bundled wasm fallback.**  The extension should work with no charmi installed and without a download or release
  channel.  Measured against native -O2 on `charmc/src` and `examples/minecraft`, the wasm server is 1.2-1.45x
  slower and uses about the same memory; it starts in about 40 ms.  Under wasm32 the server frees a document's old
  analysis before building the new one, because the largest program otherwise exhausts the 4 GiB address space.
- **Explicit setting wins.**  A broken `charmi.server.command` is reported, not replaced, so a typo is not hidden
  behind a slower server with different diagnostics.

## Alternatives rejected

- **A separate analyzer for the editor** (a lighter parser or a cached partial checker): two behaviours to keep
  equal, and each language feature would need two implementations.
- **A reader thread**, as the Python server had: not needed once `poll` carries the debounce deadline.
- **`ContentModified` for a request whose document changes while it runs**: the request belongs to the old version,
  and VS Code cancels the requests it no longer wants.
- **Stopping the front for any waiting message**: a request usually needs that front.
- **Running the wasm module in the extension host** (a worker): a trap or a 4 GiB heap would take the extension
  host down and fork the lifecycle code.  `@vscode/wasm-wasi` now: it needs another extension and a pre-1.0 API; it
  is the route for vscode.dev, handled separately.  wasmtime: a second native binary per platform.
- **A second `charmi.path` setting**: `charmi.server.command` already is that setting.
- **Downloading the wasm module at activation**: needs a release channel and a version check.
- **Falling back when an explicit command is missing**: hides the mistake.

## Consequences

- Latency is a whole-document re-analysis.  There is **no incremental sema**: the server keeps one analysis per open
  document (plus kept reference indexes) and rebuilds it on change.  Large packages are the cost
  (`charmc/src`, native -O2, debounce included: about 11 s from open to first diagnostics, 2.6 s after an
  edit that adds an error, 11 s after reverting it).
- Cancellation granularity is a step: sema of a large program runs to its end before a cancel is seen.  Finer
  cancellation needs a hook inside the compiler.
- Unsaved edits are visible to analysis as overlays; a file changed on disk with no notification is not seen until
  the next notification clears the caches.
- The server never uses the network and never writes the lock; it reads the lock and the package cache read-only,
  so locked and vendored dependencies are navigable.  It reads and writes no build cache entry (`obj`, `build`);
  serving `check` results from the build cache is planned.  Its only caches are its own, in memory.
- Every user-facing language feature, diagnostic or std API must say what the server does with it (completion,
  hover, fix), and the VS Code grammar and formatter move with the syntax (`charmi-language-feature`).
- The server's analysis code is part of charmc, so it stays in the language the wasm seed accepts.
- Test hooks (`CHARMI_TEST_HOOKS=lsp-pause=...`, `CHARMI_LSP_SERVER`, the analysis trace line) keep tests event-ordered,
  not timed.

## What would change the answer

- A compiler with per-module incremental sema and cached checked modules: the server could stop re-analyzing whole
  documents, and the staged design would shrink to "invalidate the changed module's dependents".
- A cancellation hook inside sema, or a worker thread in charmc: cancellation could be finer than a step and the
  single-thread rule would be revisited.
- A release channel for native binaries: the bundled fallback could become a download, or be dropped.
- Measurements showing the wasm server slower than about 2x native or beyond wasm32's memory on real packages.
- A client that is not VS Code needing server features the extension supplies today (grammar, commands).

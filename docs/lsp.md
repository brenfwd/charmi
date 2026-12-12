# Charmi language server

`charmi lsp` (also `charmc lsp`) is the language server for Charmi: LSP 3.17 over stdio, part of the compiler
(`charmc/src/lsp/`).  It runs the compiler's front end and checkers on the text in the editor, so its diagnostics are
those of `charmc check`.  The VS Code extension in `editors/vscode/` starts it; `editors/vscode/README.md` covers
installing the extension and its settings.  `tests/lsp/` (run by `tests/run_lsp.py`) drives the server as a process.

## Running it

```
charmi lsp            # from any directory
charmi lsp --stdio    # same; --stdio is accepted and ignored
```

The server talks over stdin/stdout on one thread: it frames what has arrived with `poll(2)`, so a cancellation that
arrives while a message is handled is seen before the next request.  Protocol output goes to stdout only; the log goes
to stderr.

| Option | Meaning |
| --- | --- |
| `--stdio` | accepted for `vscode-languageclient`; stdio is the only transport |
| `--log-file PATH` | append the server log to `PATH` (it also goes to stderr, and errors to `window/logMessage`) |
| `--version` | print `charmc-lsp <version>` and exit |

`initializationOptions` (all optional):

| Key | Default | Meaning |
| --- | --- | --- |
| `diagnosticsDelayMs` | `200` | debounce: diagnostics are published this long after the last edit (clamped to 0-60000; negative, non-numeric and non-finite values are ignored; `debounceMs` is accepted as a second name) |
| `target` | the host's triple | the triple documents are checked for, as `charmc check --target`: `target.os`, `target.arch`, `match` and `comptime if` on them follow it (`aarch64-apple-darwin` checks the macOS branches); an empty or over-long value is ignored |
| `maxReferenceFiles` | `32` | the most other package files one `textDocument/references` request analyzes (a non-negative integer; other values are ignored); past it the answer is partial and the server logs a warning |
| `fmtPlugins` | `true` | `false` publishes none of the findings of the package's fmt plugins (`docs/tooling.md`, "fmt plugins") |

`initialize` returns `serverInfo` `{ "name": "charmc-lsp", "version": "0.1.0" }` (the compiler's version) and these
capabilities:

| Capability | Value |
| --- | --- |
| `positionEncoding` | `utf-16` (the only encoding; positions are UTF-16 code units) |
| `textDocumentSync` | open/close, incremental changes (`change: 2`; full-text changes are accepted too), `save` without text |
| `hoverProvider`, `definitionProvider`, `declarationProvider`, `referencesProvider`, `documentHighlightProvider`, `documentSymbolProvider` | `true` |
| `completionProvider` | trigger characters `.` and `$`, no `resolveProvider` |
| `signatureHelpProvider` | trigger characters `(` and `,`, retrigger `)` |
| `renameProvider` | with `prepareProvider` |
| `codeLensProvider` | no `resolveProvider` |
| `semanticTokensProvider` | whole documents (`full`), no `range`; the legend is below |
| `documentFormattingProvider`, `documentRangeFormattingProvider` | `true` |
| `codeActionProvider` | kinds `quickfix` and `refactor.rewrite` |

Not implemented, so each answers `MethodNotFound`: `textDocument/inlayHint`, `workspace/executeCommand`,
`textDocument/semanticTokens/range`, on-type formatting, call and type hierarchy, workspace symbols.  Code lenses carry
client-side commands (below), so a client that wants them handles those commands itself.

Besides the requests above and `initialize` / `shutdown`, the server handles the notifications `initialized`,
`textDocument/didOpen`, `didChange`, `didClose`, `didSave`, `workspace/didChangeWatchedFiles`, `$/setTrace` and `exit`,
and `$/cancelRequest` (a request still queued is answered with `RequestCancelled`, -32800).  It sends
`textDocument/publishDiagnostics`, `window/logMessage` and, to a client that supports dynamic registration,
`client/registerCapability` (below).  `exit` ends the process with status 0 after `shutdown` and 1 without it (or on
stdin EOF).

Unknown requests get `MethodNotFound` (-32601); unknown notifications are ignored; requests before `initialize` get
`ServerNotInitialized` (-32002), and after `shutdown` `InvalidRequest`; after `shutdown` the server also stops
analyzing and sends nothing but responses.

Bad input never stops the server or desynchronizes the stream:

* a malformed header block (a line without `:`, more than 64 header lines, an over-long line, a bad `Content-Length`)
  is consumed together with its body and logged, and the next frame is read normally;
* a body that is not JSON, or JSON nested too deeply for the decoder, gets a `ParseError` (-32700) response; a body
  that is JSON `null` or another non-object, a nested batch, or an empty batch gets `InvalidRequest` (-32600);
* malformed parameters (a position that is not `{line, character}` with non-negative integers, a non-string
  `newName`, a `textDocument` that is not an object) get `InvalidParams` (-32602); a notification with malformed
  parameters (a `didChange` range, say) is ignored with a warning in the log.

## Diagnostics

Every document is analyzed within its package: the `charmi.toml` above it gives the source roots its imports resolve
in, and a module that is not the package's entry module is checked as a library module (its `main` is not the
program's).  The stages are those of `charmc check`: lexer, parser, resolve, sema, then, when sema succeeded, lowering,
linearity, borrow, range analysis and the recursion check (P0201).  The stack bound P0202 needs code generation and is
not published.  `test` blocks are checked, so diagnostics inside test bodies are published.  Diagnostics are debounced
(`diagnosticsDelayMs`) and limited to 50 errors like the command line.

Each diagnostic has its `code` and `source: "charmc"`, the message with its label, notes and help, a range, and a
severity: errors, and warnings (N0205, T0905, ...) as Warning, notes about ignored `charmi.toml` keys as Information.
Secondary labels, and notes that name a location (the instantiation chain of a C0005, the "created here" of an L0001),
are `relatedInformation`.  A diagnostic whose primary span lies in another file (an imported module's syntax error) is
shown at the top of the document, the real location in `relatedInformation`.  The findings of a package's fmt plugins
come with `source: "charmi-fmt"`.

For the editor features, resolve and sema run after a syntax error too, on the parser's recovered tree; their errors
are not published (they would be cascades).  A compiler fault inside a stage becomes an `I0001` diagnostic plus a log
entry (a stack overflow in the compiler `I0102`), never a dead server.

`@embed_file` reads files from disk, never from the open-document overlay, so the editor shows what `charmc check`
reports after a save; a FIFO, directory, unreadable or oversized file is a C0201 and neither blocks nor crashes the
server, and an `untitled:` document (no directory) has none to resolve against.

## Packages and watching files

A document is analyzed with its package's `[dependencies]`, read from `charmi.lock` and the package cache offline and
read-only: the server never fetches, writes the lock or uses the network.  K0101 (resolution) and K0201 (stale or
missing lock, not cached) are published on the document like other resolve errors.  A document of a path dependency
of an enclosing package is analyzed in that package's graph, in the dependency's own view; a document of a package in
the cache is analyzed alone.  Import completion offers the dependency names at the top of an import path and their
modules below.

The other open documents' unsaved texts are what imports read, so an edit re-checks, debounced, the open documents
whose last analysis loaded the edited one.  A client that supports dynamic registration
(`workspace.didChangeWatchedFiles.dynamicRegistration`) is asked with `client/registerCapability` to watch the files
the analysis read beyond the `.charmi` sources: the `@embed_file` files, the manifests, `charmi.lock` and the
dependencies' modules (a `RelativePattern` per file when the client has `relativePatternSupport`, else its absolute
path; a file name that LSP globs cannot spell is watched through `*` in its directory).  A
`workspace/didChangeWatchedFiles` change re-checks exactly the open documents that read the changed file, including one
that failed to read it, so creating a missing embedded file re-checks.

## Features

### Navigation

* **Hover** (`textDocument/hover`): a Markdown block with the declaration under the cursor and its `///` docs.  A
  function shows its signature (`pub fn sum(p: &Point) i32`), a struct or enum its definition and its **kind** (free or
  linear), a local or parameter its type (and "linear value: must be consumed exactly once" when it is), a constant its
  value.  It works for items of other modules and for modules.  Further hovers explain the operators `??` and `|>` (and
  a pipeline's `_`) with their operand and result types, generic instances, reflection members and `@This()`, interface
  members and `dyn` views, `@embed_file`, macro calls with their expansion, `test` blocks with their error set, the C
  layout of `@repr(c)` structs, and the vector built-ins.  A `std` item shows its docs.
* **Definition** and **declaration**: locals and parameters, functions, methods, types, fields, variants, constants,
  across modules (also the segments of an `import`), the path literal of `@embed_file`, and interface members from a
  call through a constrained parameter or a `dyn` view.  On a pipeline's `_`, its left operand.
* **References** and **document highlight**: every occurrence of the symbol in the file, the other modules of the
  document's analysis and the other files of its package's source roots.  Only files whose text spells the name as a
  whole identifier are analyzed, an open document is answered from its own analysis, and at most `maxReferenceFiles`
  others are analyzed (the rest left out with a logged warning).  Highlights mark writes.
* **Document symbols**: hierarchical (types with fields and variants, methods, interfaces, `extern "c"` blocks,
  imports, tests named as written) or flat `SymbolInformation` for a client without
  `hierarchicalDocumentSymbolSupport`.
* **Signature help**: the signature of the function called by the innermost open `(` before the cursor and the active
  argument: declared functions, methods (without `self` for `x.m(..)`), externs (a variadic `...` stays active) and
  values of function type.  Nothing in a comment or a string.

### Completion

Keywords, primitive types, locals in scope, `Self` and top-level items; after `.` the fields and methods of a value,
the associated functions, constants and variants of a type, and its reflection members (`size`, `fields`, ...); after a
module name the module's `pub` items with their docs; after `@` the builtins and attributes; after `import` the
packages and modules on the search path below the path typed so far, then the importable items; inside a constrained
body, the members of the interface; after a `dyn` value the members it can use; for macro code, the API of `Tokens`
and `Ast(K)`.  Nothing is offered inside comments and strings.  Items that are not visible from the document
(`pub(package)` ones from outside their package, private ones) are not offered.

### Rename

`textDocument/prepareRename` and `rename` handle locals, parameters (not `self`), items, fields, methods and variants.
Renaming an item edits its definition and every use in the package's files, open or not.  Renaming from a use in
another module is refused (`RequestFailed`: rename it in the file that defines it).  Shorthand `P { x }` is expanded
(`P { y: x }`).  A rename that would change what a name refers to is refused with the reason: the new name is another
member of the same type, a later binding would hide the renamed symbol at one of its uses, or the renamed symbol would
hide another one.  Keywords, built-in type names, `self`, `Self`, `_`, extern functions (their name is the C symbol),
`main`, and any rename to `main` are refused, as is a name inside a raw `Tokens` macro argument.

### Semantic tokens

The legend is, in order, the types `namespace`, `type`, `struct`, `enum`, `parameter`, `variable`, `property`,
`enumMember`, `function`, `method`, `operator`, `typeParameter`, `interface`, `keyword`, and the modifiers
`declaration`, `readonly`, `linear`, `mutable`.  `linear` is a Charmi-specific modifier for linear types and values of
linear type.  The server marks `??` (the option default, which a grammar cannot tell from the two option prefixes of a
type `??T`) and `|>` as `operator`, a pipeline's topic `_` as a `readonly` `variable`, `comptime T: type` parameters as
`typeParameter`, reflection members as `readonly` `property`, and the contextual keyword `is` as `keyword` only where it
is the operator.

### Code lenses

* "Run test" on each `test` block (command `charmi.runTest`, arguments the file and the test's name) and "Run all
  tests" on the file's first test (`charmi.runTests`, the file); a `bench` block gets "Run bench"
  (`charmi.runBench`).
* "N unsafe (M macro-made)" on the file's first line when it contains `unsafe` (command `charmi.audit`, the file): the
  sites are those `charmc audit` lists.

The commands are client-side; the VS Code extension runs them in a terminal (`editors/vscode/README.md`).

### Formatting

`textDocument/formatting` formats the document's current text (never the file on disk) in the one style of `charmc
fmt`, without waiting for an analysis.  The edits are minimal whole-line `TextEdit`s, a CRLF document keeps its line
endings, and `FormattingOptions` are ignored.  The result is `[]` for a document that is already formatted or has `//
fmt: ignore-file`, and `null` (with one `window/logMessage`, never an error response) for a document with syntax
errors, so format on save stays silent.  `textDocument/rangeFormatting` formats the top-level items the range touches
(grown to whole items, to the whole import run for an import), and answers `null` when the result would not parse
equivalent to the document, `[]` when the range touches no item.  There is no on-type formatting.

### Code actions

Quick fixes for the diagnostics under the range, and rewrites at the cursor (kinds `quickfix` and `refactor.rewrite`).
Each action is checked by re-analyzing the edited document: an action whose result would not compile is not offered.
At most 4 actions are checked per request, and `context.only` skips other kinds before any check.  They include:

* **L0001** (a linear value not released on some path): "Add `defer x.deinit()`" right after the binding (the release
  method is chosen from the type), "Release `x` before this `return`", and for a linear struct without a release
  method "Generate `deinit` for `T` and add `defer x.deinit()`".  On a linear struct declaration: "Generate `deinit`
  for `T`".
* **T0404** (a struct literal missing fields): "Add the missing `a: 0`, `b: None`".
* **T0202** (a `match` missing patterns): "Add the arm `P => {}`" and "Add all missing arms".
* **N0001** (an unknown name): "Import `m.X`" when exactly one loaded or `std` module declares a `pub` `X`.
* **T0301** (a type that declares `@satisfies(I)` but lacks members): "Add the missing members of `I`".
* **T0001** and **L0101** (a move where a borrow is wanted): "Borrow instead of move" and "Clone value".
* Skeletons and rewrites: `format`, `eq`, `hash` and `wire` implementations for the protocol the file imports,
  `match` of two arms to `if .. is`, and a `match` on a result with `Err(e) => return Err(e)` to `?`.

Fixes that carry placeholders are left to the user by the command line; the others are what `charmi code fix`
applies (`docs/tooling.md`).

## From the command line

`charmi code VERB TARGET...` answers the same questions from the same engine without an editor: `find`, `refs`,
`hover`, `doc`, `members`, `outline`, `symbols`, `diag`, `actions`, `status`, `q` (one verb per stdin line, one
session), and the write verbs `fix`, `imports`, `rename`, `move`, `apply` and `undo`.  `charmi code --help` lists them
and the target forms; `docs/tooling.md` ("`charmi code`: semantic queries") has the details.

## Limitations

* Positions: charmc's spans are byte offsets; the server converts them to UTF-16 positions per line.
* References and rename reach the package's own source roots, not `[source] path` or `-I` roots.  References outside
  the open document's analysis analyze each such file separately, which is why they are bounded.
* Member completion and AST-level resolution know the types of annotated bindings, struct literals and calls with
  declared return types; anything else needs sema's result, which exists whenever sema did not crash.
* The compiler runs in the server process, so a compiler bug that loops forever hangs the server (restart it with
  *Charmi: Restart Language Server* in VS Code).
* Macros: code a macro's `quote` made has no occurrences, hover types or rename edits; hover on the macro's callee
  shows its signature and the expansion's text instead.  Names in a raw `Tokens` argument are not references.  An item
  generated under a macro-made name is a document symbol at the call and cannot be renamed.
* Formatting: range formatting works on whole top-level items, so formatting a selection inside a function formats the
  whole function.

## VS Code extension

`editors/vscode/` is the VS Code client: a TextMate grammar, snippets, a language configuration and a
`vscode-languageclient` stdio client.  `editors/vscode/README.md` has the install steps, settings and commands; without
a native `charmi` it runs a bundled WebAssembly build of this server (check only).

## For work on the server itself

The rest is for contributors to `charmc/src/lsp/`.

```
charmc/src/lsp/
  server.charmi, server_init, server_analysis, server_watch   dispatch, lifecycle, debounce, staged analysis, watchers
  jsonrpc.charmi, io.charmi       Content-Length framing and JSON-RPC errors; stdio with poll(2), client-process check
  documents.charmi                open documents, UTF-16 <-> byte offsets (LineIndex)
  analysis.charmi                 runs the compiler stages on in-memory text
  index*.charmi, refindex.charmi  symbol index: definitions, occurrences, scopes, expression types
  features*.charmi                hover, definition, references, symbols, completion, signature help, semantic tokens
  rename.charmi, features_rename  rename; formatting.charmi: formatting and range formatting
  actions*.charmi, refactor.charmi  code actions and the refactoring engine behind charmi code
  fixcmd.charmi, fmtlint.charmi   `charmi code fix` and the fmt-plugin findings
```

* **Staged, cancellable analysis.**  An analysis is a sequence of steps: the front (project, parse, resolve, sema, the
  symbol index) and the back (lowering, linearity, borrow, ranges, call graph).  A request on a stale document waits for
  the front only (`Goal.Front`) and is answered from it; code actions need the whole pipeline (`Goal.Done`).  Between
  two steps the server reads what stdin has: a request's analysis stops when the request is cancelled, a background
  analysis stops when a `didChange` or `didClose` of its document waits.
* **No build cache.**  Every analysis runs the whole front end on the program, `std` included, and reads and writes no
  build-cache entry.
* **Index.**  An AST pass declares every item and walks bodies with lexical scopes; a second pass links sema's results
  to those definitions and records the type of each expression.  The AST pass works whenever the parser produced a
  module, so definition, symbols and completion keep working when sema fails.  Position conversion is O(log n) per
  lookup however long a line is.
* **Test hooks.**  `CHARMI_TEST_HOOKS` is a comma-separated list; `lsp-fault=STAGE` makes a stage fail (the server must
  answer `I0001`), and `lsp-pause=STAGE` pauses the first analysis before a stage until input arrives, so tests order
  events, not time.

### Tests

```
./x run -- uv run python tests/run_lsp.py      # each module in parallel
./x run -- uv run python -m unittest discover -s tests/lsp -t .   # the same tests in one process
```

`tests/lsp/lsp_client.py` is the small client the tests use; it is also a way to poke the server by hand.  The tests
are grouped by area: `test_protocol.py` (framing, cancellation, shutdown), `test_robustness.py` (hostile input),
`test_features.py` (diagnostics and the editor features end to end), `test_packages.py` (packages, embedded files),
`test_formatting.py`, `test_code_actions*.py`, `test_staged.py`, and one file per language area (`test_macros.py`,
`test_comptime.py`, `test_simd.py`, `test_targets.py`, ...).  `test_units.py` also checks that the published
diagnostics equal `charmc check`'s for the test corpus.

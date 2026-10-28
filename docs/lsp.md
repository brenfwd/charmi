# Charmi language server

`python -m charmi0.lsp` is a language server for Charmi: LSP 3.17 over stdio,
written in Python with only the standard library (hand-written JSON-RPC, no
pygls). It runs the real `charmi0` front end and CIR checkers on the text in the
editor, so its diagnostics are exactly those of `charmi0 check`. The VS Code
extension in `editors/vscode/` launches it; see `editors/vscode/README.md` for
how to install the extension (from a `.vsix`) and for its settings.

## Running it

```
uv run --project <repo> python -m charmi0.lsp            # from the repo root
uv run --project <repo> python -m charmi0.lsp --stdio    # same; --stdio is accepted and ignored
uv run --project <repo> python <repo>/charmi0/lsp/launch.py --stdio   # from any directory
```

The server always talks over stdin/stdout. `python -m charmi0.lsp` has to be
started **with the repository root as the working directory**: `charmi0` is not
installed into the venv (the project has no build system), so `-m` only finds it
through the current directory. `charmi0/lsp/launch.py` puts the root on
`sys.path` itself and works from anywhere (alternatively set `PYTHONPATH=<repo>`).

Options:

| Option | Meaning |
| --- | --- |
| `--stdio` | accepted for `vscode-languageclient`; stdio is the only transport |
| `--log-file PATH` | append the server log to `PATH` (it also goes to stderr, and errors to `window/logMessage`) |
| `--version` | print `charmi0-lsp <version>` and exit |

`initializationOptions` (all optional):

| Key | Default | Meaning |
| --- | --- | --- |
| `diagnosticsDelayMs` | `200` | debounce: diagnostics are published this long after the last edit (clamped to 0–60000; non-numbers and non-finite values are ignored) |

## Features

| Request / notification | What it does |
| --- | --- |
| `textDocument/didOpen` / `didChange` / `didClose` / `didSave` | document store; incremental (`change: 2`) and full-text changes; positions in UTF-16 code units (`positionEncoding: "utf-16"`); a save re-analyzes the saved document only if its text changed since the last analysis |
| `workspace/didChangeWatchedFiles` | changes to files that are not open (and saves, via `didSave`) re-check only the other open documents that may read files (they contain `import`); the compiler analyzes one file at a time, so nothing else can be affected |
| `textDocument/publishDiagnostics` | lexer → parser → resolve → sema, then lowering + linearity + borrow when sema succeeded (only P001–P004 obligations: decisions D-044); code, message (with label, notes and help), range, severity, `relatedInformation` for secondary labels (e.g. L001's "created here"); debounced, at most 50 errors like the driver |
| `textDocument/hover` | the definition under the cursor: function signatures (HIR types, e.g. `fn sum(self: &Point) i32`), struct/enum definitions with their **kind** (free / linear, computed as in spec 3), fields, consts with their value, locals and parameters with their HIR type (and "linear value" when it must be consumed); `///` doc comments; otherwise the type of the innermost HIR expression (`HExpr.ty`), or a primitive type's range |
| `textDocument/definition` (and `declaration`) | locals and parameters (`HLocal.span`), functions, methods and associated fns, structs/enums (also through `Self`), fields (field access, struct literal and struct pattern fields), enum variants, consts, extern fns, imports |
| `textDocument/references`, `documentHighlight` | every occurrence of the symbol in the file (highlight marks writes) |
| `textDocument/prepareRename`, `rename` | locals, parameters (not `self`), top-level items, fields, methods, variants, within the file; `Self` is left alone; shorthand `P { x }` / `let P { x } = p` is expanded (`P { y: x }` or `P { x: y }`); keywords, built-in type names, `self`/`Self`/`_` and invalid identifiers are refused. A rename that would change what a name refers to is refused (`RequestFailed` with the reason): the new name is another item or member of the same type, a parameter declared together with it, a later binding that would hide the renamed symbol at one of its uses (`let a`/`let b`/`a + b`, `a` -> `b`), or the renamed symbol would hide another one where that is used (`x` -> `helper` in a fn calling `helper()`). Extern functions (their name is the C symbol they link against) and `main` (the entry point) cannot be renamed, and nothing can be renamed to `main` |
| `textDocument/documentSymbol` | hierarchical (structs/enums/unions with fields, variants, methods, associated fns and consts; fns; consts; `extern "c"` blocks with their fns; imports; tests), or flat `SymbolInformation` for clients without hierarchical support |
| `textDocument/completion` | keywords, primitive types, locals in scope at the cursor, `Self`, top-level items; after `.`: fields and methods of a value (`p.`, `self.`, `a.b().`), associated fns / consts / variants of a type (`Point.`); nothing inside comments and strings |
| `textDocument/semanticTokens/full` | structs, enums, fields, variants, functions, methods, parameters, variables, namespaces; modifiers `declaration`, `readonly` (`let`, params, consts), `mutable` (`var`), and the Charmi-specific `linear` (linear types and values of linear type) |
| `$/cancelRequest` | a request that is still queued is answered with `RequestCancelled` (-32800) |
| `shutdown` / `exit` | exit status 0 after `shutdown`, 1 without it (or on stdin EOF) |

Unknown requests get `MethodNotFound` (-32601); unknown notifications are
ignored; requests before `initialize` get `ServerNotInitialized` (-32002) and
after `shutdown` `InvalidRequest`; after `shutdown` the server also stops
analyzing (pending debounced diagnostics are dropped) and sends nothing but
responses.

Bad input never stops the server or desynchronizes the stream:

* a malformed header block (a line without `:`, more than 64 header lines, an
  over-long line, a bad `Content-Length`) is consumed together with its body
  and logged, and the next frame is read normally; bytes in front of a
  `Content-Length:` header on the same line (the rest of a body whose
  `Content-Length` was too small) are dropped and the header starts the next
  frame;
* a body that is not JSON, or JSON nested too deeply for the decoder, gets a
  `ParseError` (-32700) response; a body that is JSON `null` or another
  non-object, a nested batch, or an empty batch gets `InvalidRequest`
  (-32600);
* malformed parameters (a position that is not `{line, character}` with
  non-negative integers, a non-string `newName`, a `textDocument` that is not
  an object) get `InvalidParams` (-32602) instead of an internal error; a
  notification with malformed parameters (e.g. a `didChange` range) is ignored
  with a warning in the log.

## How it works

```
charmi0/lsp/
  __main__.py   python -m charmi0.lsp
  launch.py     the same, usable from any working directory
  server.py     dispatch, lifecycle, debounced diagnostics, capabilities
  jsonrpc.py    Content-Length framing, JSON-RPC messages and error codes
  documents.py  open documents, UTF-16 position <-> code point offset (LineIndex)
  analysis.py   runs the compiler stages on in-memory text
  index.py      symbol index: definitions, occurrences, scopes, expression types
  features.py   hover, definition, references, rename, symbols, completion, semantic tokens
```

* **Threads.** A reader thread decodes frames from stdin into a queue (and
  records `$/cancelRequest` ids at once); the main thread handles messages in
  order and runs analyses. Only the main thread runs the compiler. Protocol
  output goes to a private duplicate of fd 1, and fd 1 / `sys.stdout` are
  redirected to stderr, so a stray `print` in the compiler cannot corrupt the
  stream.
* **Analysis** (`analysis.py`) calls the stage APIs of `docs/internals.md`
  (`parser.parse`, `resolve.resolve`, `sema.check`, `lower.lower_program`,
  `linearity.check_program`, `borrow.check_program`) on a `SourceFile` built
  from the editor text (its path is the document's path, so later
  module-relative imports resolve). The stop rules mirror
  `driver.compile_file_stages`; `tests/lsp/test_units.py` checks that the
  published diagnostics equal `charmi0 check`'s for every file in
  `tests/run` and `tests/reject`. For the editor features, resolve + sema
  still run after a syntax error, on the parser's recovered AST, into a scratch
  sink whose errors are not published (they would be cascades). Any Python
  exception in a stage (or a compiler module that fails to import because it is
  being edited) becomes an `I001` diagnostic plus a log entry (with the
  innermost 100 frames of the traceback); a `RecursionError` is `D003` with
  the innermost 25 frames, like the driver (decisions D-045), so a
  100000-frame traceback is never formatted or sent. The server never dies
  because of the compiler. Log messages longer than 20000 characters are
  shortened in the middle.
* **Index** (`index.py`): an AST pass declares every item and walks bodies with
  lexical scopes, resolving names and (with a small AST-level type inference
  from annotations, struct literals and declared return types) member names; it
  works whenever the parser produced a module, so definition, symbols and
  completion keep working when sema fails. An HIR pass then links resolve/sema
  symbols to those definitions, attaches HIR types (`HLocal.ty`, function
  signatures, struct field types), records `(span, HExpr.ty)` for every HIR
  expression, and replaces AST-level resolutions by the exact ones from HIR
  (`HLocalRef.local`, `HCall.func`, `HField`, struct literals/patterns). Both
  passes walk nodes generically (`dataclasses.fields`), so node classes added by
  later phases are traversed without code changes and never crash the index.
  The AST pass recurses over the program's nesting, so it runs under the
  compiler's raised recursion limit (`analysis.deep_recursion`, 100000):
  operator chains and nesting the compiler accepts are indexed completely.
* **Scaling.** Position conversion (`LineIndex`) keeps the line starts and the
  offsets of code points above U+FFFF, so a conversion is O(log n) however
  long the line (a whole program on one line is fine); occurrence lookups by
  offset are binary searches, and occurrences sharing a span are found
  through a map, so references, highlights, rename, symbols and semantic
  tokens are O(n log n) in the number of occurrences.

## Tests

```
uv run python -m unittest discover -s tests/lsp -t .
```

* `tests/lsp/test_protocol.py` — base protocol against the server as a
  subprocess: capabilities, framing with partial reads and several messages per
  write, byte-counted `Content-Length` with multi-byte text, invalid JSON,
  unknown methods/notifications, cancellation, shutdown/exit statuses, stdin EOF,
  `launch.py` from another directory, `--version`.
* `tests/lsp/test_features.py` — features end to end over JSON-RPC:
  diagnostics with codes, ranges and related information (L001, S001, N001),
  UTF-16 positions after an emoji, incremental edits, debounce coalescing,
  hover, definition, references, highlights, rename (applied and re-checked),
  symbols (hierarchical and flat, every item kind), completion (scope and after
  `.`), semantic tokens, partially broken files, a typing simulation, and an
  injected compiler crash (`CHARMI_LSP_INJECT_FAULT=<stage>`) that must yield
  `I001` while definition/hover/completion keep answering from the AST.
* `tests/lsp/test_units.py` — in-process: `LineIndex` (surrogate pairs, `\r\n`,
  clamping), framing over a trickling stream, same diagnostics as `charmi0
  check` over the whole corpus, index sanity over the corpus, unknown AST/HIR
  node classes.
* `tests/lsp/test_robustness.py` — hostile input and scale: malformed header
  blocks, too many/over-long header lines and too-short `Content-Length`
  (resynchronization), a `null` body, deeply nested JSON, malformed positions
  and content changes (`InvalidParams`, no tracebacks), absurd and non-finite
  `diagnosticsDelayMs`, no work after `shutdown`, which documents a save
  re-analyzes, a 134 KB one-line program (symbols, semantic tokens,
  highlights, references and rename in well under a second each), rename
  with 12000 occurrences, a 2000-term operator chain in the index, D003 from a
  real 100000-frame `RecursionError` (`CHARMI_LSP_INJECT_FAULT=<stage>:recursion`)
  with short notes and logs, rename conflicts and meaning-preserving renames,
  and the refusal to rename extern functions and `main`.

`tests/lsp/lsp_client.py` is the small LSP client the tests use; it is also a
handy way to poke the server by hand.

## Limitations

* One file at a time: references and rename stay within the current document
  (renaming a `pub` item does not update other files that use it, and the
  rename conflict check only sees this file); diagnostics whose primary span
  lies in another file (imports, once modules exist) are shown at the top of
  the document with the real location in `relatedInformation`.
* Member completion and AST-level member resolution know the types of
  annotated bindings, struct literals and call results with declared return
  types; anything else needs sema's HIR (available whenever sema did not crash).
* The compiler runs in the server process; a compiler bug that loops forever
  would hang the server (restart it with *Charmi: Restart Language Server*).

## VS Code extension

`editors/vscode/` is the VS Code client (TextMate grammar, snippets, language
configuration, and a `vscode-languageclient` stdio client bundled with Bun);
`editors/vscode/README.md` has the details. In short:

```
cd editors/vscode && bun install && bun run package     # -> charmi-0.1.0.vsix
code --install-extension charmi-0.1.0.vsix
```

`bun run package` is the supported packaging command: it builds
`dist/extension.js` (not committed) and runs `vsce package --no-dependencies
--skip-license --allow-missing-repository`; a bare `bunx @vscode/vsce package`
only works after `bun run build` and with those flags (there is no
`vscode:prepublish` hook, because vsce would run it with npm).

Open the repository (or a folder inside it) as the workspace. The server is
started as `uv run --project ${workspaceFolder} python -m charmi0.lsp` with the
checkout root as `${workspaceFolder}` and working directory; override with
`charmi.server.command` / `charmi.server.args` / `charmi.server.cwd` /
`charmi.server.env`, disable with `charmi.server.enable`, and trace the
JSON-RPC traffic with `charmi.trace.server` (`off` / `messages` / `verbose`).
*Charmi: Restart Language Server* restarts it (so does changing a
`charmi.server.*` setting). With the default `charmi.server.args` the
extension launches nothing unless a workspace folder or the active file is
inside a charmi checkout (it reports how to configure the server instead of
letting `uv run --project` create a `.venv` in an unrelated project). The
extension spawns the server process itself and does not wait for its
handshake: a server that never answers `initialize` is killed after 2 seconds
when the server is restarted, its settings change, or the window closes.

Extension tests (Bun): `cd editors/vscode && bun run test` runs the grammar
scope assertions (`vscode-tmgrammar-test`), the spec-example snapshots, a
cross-check of the grammar against `charmi0.lexer`, the TypeScript type check,
the bundle, and `bun test` over the client (including an end-to-end run against
this server with the default settings).

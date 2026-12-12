# Charmi for Visual Studio Code

Language support for Charmi (`docs/spec/index.md`), the linear-typed systems
language of this repository.  Features:

* **Syntax highlighting** (TextMate grammar `syntaxes/charmi.tmLanguage.json`)
  for every token class of spec §2: `//` and `///` doc comments, all keywords
  (plus `quote`, and the contextual `test`, `inline`, `pub destructure`),
  `@builtins` and attributes (`@link`, `@repr`, `@export`, `@recursive`,
  `@not_send`), integer literals in every base with type suffixes (`0x7fu8`),
  floats, strings with escapes, multiline raw `\\` strings, char and byte
  literals, all operators including wrapping `+% -% *%` and the option
  default `??` (scoped `keyword.operator.coalesce`, while `??T` in a type is
  two option prefixes) and the pipeline `|>` (`keyword.operator.pipeline`,
  one token; its topic `_` is `variable.language.wildcard`), primitive and
  PascalCase types, function declarations, parameters and calls, closures with
  capture lists, `linear struct`/`enum`/`union`, `interface`
  (`storage.type.interface`), `dyn` views (`storage.modifier.dyn`,
  `dyn Writer`, `dyn &Shape` with the `&` as the borrow operator,
  `dyn Writer(&mut f)`, `linear dyn I`, also in every type
  position, `t: linear dyn Task`, `[2]linear dyn Task`, `?linear dyn Task`,
  a result type), `comptime`, `unsafe`,
  `quote` splices (spec §6.4: `$x` and path splices `$f.name` / `$p.0`
  scoped `keyword.operator.splice` + `variable.other.splice`, a repetition's
  `$(` and closing `)*` both `keyword.operator.splice`, `$$` an escape;
  nothing inside strings or comments), the built-in types of macros
  `Tokens`, `Ast`, `AstKind` (`support.type.builtin`), raw brace groups
  (see below), and packages (spec §7.6): the
  `package net.http` line, dotted import paths as namespaces (`import
  net.http.client as hc`, `.*` on-demand imports) and `pub(package)` (also
  `pub(package) destructure`). Tokens the compiler's lexer rejects (bad
  escapes, digits outside the base, stray characters) are marked invalid.
* **Raw brace groups** (spec §6.4): a `{ ... }` macro argument the compiler's lexer reads as a raw
  token tree is a `meta.group.raw.charmi` region -- after `(` or `,`, and on
  the same line after a call's `)` (`ensure({ x }, { y })`, `html() {
  <div>@#</div> }`, `List(u8) { len: 0 }`).  A `{` after a name is
  ordinary code, as in the lexer: a struct literal, or the paren-less macro
  call `packet { a: B }`.  `fn` signatures, closures, `if` / `while` /
  `match` / `for` heads and `enum(T)` consume their body `{`, so it never
  opens a group.  Inside: nested balanced `{}`, strings, chars and comments
  as usual, `\{` `\}` `constant.character.escape.brace`, a mid-line `\\`
  `constant.character.escape.backslash`, and `#`, a lone `@` or `\` and
  non-ASCII characters `punctuation.other.raw.charmi` instead of invalid; a
  malformed number (`5px`) or escape (`"\q"`) is no invalid scope there
  either (`constant.numeric.integer.other.raw`,
  `constant.character.escape.other.raw`): the lexer reports it only when
  the group is read as code.
  What a line-based grammar cannot see: a `(` on an earlier line (`f(` then
  `{ ... }` on the next line is a raw group to the compiler, not to the
  grammar), whether a `)` closed a call (`enum(T)` and heads are handled;
  other non-call `) {` would open a region), and a head whose first `{` is a
  block inside the head (`if { a } == b {`).
* **Language server** client for `charmc lsp` (see `docs/lsp.md`):
  diagnostics exactly as `charmc check`
  reports them (with error codes and related locations), hover with types and
  linear/free kinds, go to definition, references, rename, document symbols,
  completion (including members after `.`, and module paths and item names
  after `import`), and semantic highlighting (with a `linear` modifier for
  linear types and values, the `??` operator told apart from `??T`
  exactly, and a pipeline's topic `_` marked as a read-only variable); hover
  on `??` shows its operand and result types, hover on `|>` the topic and
  result types (`u32 |> bool`), hover on `_` the topic's type, definition on
  `_` goes to the piped value, and highlights / references list the `_`s of
  one pipeline; definition, hover and references work across the
  modules of a package, and every module is analyzed within its package.
  In a `quote`, splice names (`$cond`, `$fields.name`) are references of
  their bindings (renaming `cond` renames `$cond`), the literal tokens are
  not; `Tokens`, `Ast(K)` and the other built-in types of macros hover with
  their fields and methods, `.` after a code value completes its API, and
  `Ast(.` / `.parse(.` complete the `AstKind`s.  `test` blocks
  are checked like `charmc check` checks them; hover on a test shows its
  error set and docs, `testing.` completes std.testing's API, `u32.` / `T.`
  complete `MIN`, `MAX`, `BITS`, `signed` and `child`, and each test gets a
  **Run test** code lens (the first one also **Run all tests**), which runs
  `charmc test FILE --filter NAME --exact` in a *Charmi Tests* terminal.
* **Unsafe code lens**: a file with `unsafe` blocks, `unsafe fn`s
  or macros whose expansion makes `unsafe` gets an *N unsafe (M macro-made)*
  lens on its first line (the sites `charmc audit` lists), which runs
  `charmc audit FILE` in a *Charmi Audit* terminal; hover on such a macro
  call names the macro and its definition.
* **Formatting**: *Format Document*, *Format Selection* and
  format on save (on by default) through the language server, in
  `charmc fmt`'s style -- see *Formatting* below.
* **Editing support**: comment toggling, bracket matching and auto-closing,
  indentation rules, `///` continuation on Enter, word selection that keeps
  `@builtin` names and suffixed literals whole.
* **Snippets**: `fn`, `pubfn`, `method`, `linear struct`, `struct`, `enum`,
  `extern "c"`, `main`, `hello`, `if`, `ifelse`, `while`, `for`, `loop`,
  `match`, `unsafe`, `comptime`, `comptimeif`, `comptimefor`, `quote` (a
  macro function: code in, code out), `defer`, `test`, `interface`, `fmt`, `expecteq`
  (`testing.expect_eq(u32, expected, actual)?`).

## Install

There is no Marketplace release yet: install a `.vsix` built from this
repository (with the bundled WebAssembly language server included, so it works
on a machine with no `charmi` installed; see "To build and install a `.vsix`"
below), with `code --install-extension charmi-0.1.0.vsix` or *Extensions:
Install from VSIX...* in the command palette. Building one needs this
repository, Bun, uv and the vendored libraries for `wasm32-wasi` that `make vscode` builds.

The server is chosen in this order:

1. `charmi.server.command`, when you set it to anything but `charmi`: used as written, never replaced;
2. `charmi` (or `charmc`) on `PATH`, then in `~/.local/bin`;
3. the newest build of the charmi checkout around the workspace (`build/bin/charmi`, `build/dev/charmc`,
   `build/charmc/<hash>/charmc`, `build/chain/head/<hash>/charmc`);
4. the bundled WebAssembly server, unless `charmi.server.bundled` is `never` or `charmi.server.args` is not the
   default `["lsp"]` (custom args are meant for a native server).

To build and install a `.vsix`, from the repository root, `make vscode` builds the vendored `wasm32-wasi`
libraries and then runs the steps below, and `make install-vscode` also runs `code --install-extension` on the result
(it only prints a note when `code` is not on `PATH`).  Packaging needs [Bun](https://bun.sh) (there is no Node.js
requirement); by hand:

```sh
cd editors/vscode
bun install
bun run package                         # builds dist/, the bundled server, writes charmi-0.1.0.vsix
code --install-extension charmi-0.1.0.vsix
```

(or *Extensions: Install from VSIX...* in the command palette). The language
server is `charmi lsp`: put `charmi` on `PATH` (or in `~/.local/bin`), or open
a charmi checkout in which charmc is built. **Without a native charmi** the
extension still works: it runs the bundled server (below).

`bun run package` builds the bundled server with `bun run bundle-server`
(`scripts/bundle_server.py`: charmc compiled for WebAssembly from this checkout,
exactly as `tools/wasm_seed.py` builds the wasm seed, plus a copy of `std/`;
it needs this checkout's charmc and the vendored `wasm32-wasi` libraries). For a quick package that reuses the wasm
seed (the release asset named by `third_party/deps.toml`) instead:
`cd ../.. && uv run python editors/vscode/scripts/bundle_server.py --from-seed`
(or `bun run bundle-server:seed`), then `bun run build && bunx @vscode/vsce package --no-dependencies --skip-license --allow-missing-repository`.
(The script warns when the seed is older than the tree.)

### Without a native charmi: the bundled server

When `charmi.server.command` is the default and no `charmi` is found (not on
`PATH`, not in `~/.local/bin`, not built in the checkout), the extension runs
its bundled server: charmc built for WebAssembly (`dist/server/charmc.wasm`,
with its own copy of `std`), started by VS Code's own Node through Node's WASI
support (`dist/wasm-host.js`); nothing else is installed. On `vscode.dev` /
`github.dev`, the browser entrypoint (`dist/web.js`) runs the same
`dist/server/charmc.wasm` through `@vscode/wasm-wasi` (requires the
*WebAssembly Execution Engine* extension, `ms-vscode.wasm-wasi-core`) with
the workspace mounted at `/workspace` (or `/workspaces/<name>`) and the
bundled `std` at `/std`. The status item reads
*Charmi (bundled, check only)* and its detail says "using bundled charmi X;
install charmi for full speed and matching diagnostics"; a notification says so
once.

The bundled server is check only (no LLVM in WebAssembly): diagnostics, hover,
go to definition, completion, symbols, rename and formatting all work, but it is
about 1.2-1.45x slower than a native `-O2` charmi, its
diagnostics are those of the charmc the `.vsix` was built from (not of the
compiler you build with), and the *Run test* / *Run bench* / audit lenses are
labelled `(needs a native charmi)` because running tests and audits needs a
native `charmi` in a terminal. Set
`charmi.server.bundled` to `never` to turn it off (a missing charmi is then
reported), or `always` to use it even when a native charmi is found. The
version in the status item's detail is the commit the `.vsix` was built from;
compare it with `charmi --version` when diagnostics differ. On POSIX the host
preopens `/`; on Windows it preopens every available drive (`C:\` at `/c`,
`D:\` at `/d`, ...) and maps `file:///c%3A/...` / `file:///c:/...` URIs to and
from `/c/...` (the server reads files as you can, like a native one).

`bun run package` is the supported way to package: it builds
`dist/extension.js` first and then runs `vsce package --no-dependencies
--skip-license --allow-missing-repository`. Running `bunx @vscode/vsce package`
yourself works only after `bun run build` and with those three flags: `dist/`
is a build output (not committed), there is deliberately no
`vscode:prepublish` hook (vsce would run it with npm, which this setup does
not need), and without `--no-dependencies` vsce calls npm to list
dependencies (vscode-languageclient is bundled, so there are none to ship).

Then open a `.charmi` file. The extension starts `charmi lsp` in
`${workspaceFolder}`, found in the order listed under *Install*; with
`charmi.server.bundled: "never"` (or a `.vsix` built without a bundled server)
and no charmi found, you get a notification and nothing is launched.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `charmi.server.enable` | `true` | start the language server (highlighting and snippets work without it) |
| `charmi.server.command` | `"charmi"` | executable; a bare name is looked up on `PATH`, and for `charmi` (or `charmc`, the same program) also in `~/.local/bin` and the checkout's builds (`build/bin/charmi`, ...) |
| `charmi.server.bundled` | `"fallback"` | when the bundled WebAssembly server runs: `fallback` (only when no native charmi is found), `always`, `never` |
| `charmi.server.args` | `["lsp"]` | its arguments |
| `charmi.server.cwd` | `"${workspaceFolder}"` | its working directory |
| `charmi.server.env` | `{}` | extra environment variables |
| `charmi.trace.server` | `"off"` | `messages` / `verbose` log the JSON-RPC traffic to the *Charmi Language Server Trace* output |
| `charmi.target` | `""` | target triple (or an alias such as `aarch64-linux` or `wasm32-wasi`) the server checks for, passed as `initializationOptions.target`; empty means the host |
| `charmi.audit.command` | `"charmc audit"` | the command line the *N unsafe* code lens types into the *Charmi Audit* terminal, followed by the file (same `${...}` variables) |
| `charmi.fmtPlugins.enable` | `true` | show the findings of the package's fmt plugins (`[fmt] plugins` in charmi.toml) as diagnostics with quick fixes (docs/tooling.md "fmt plugins"); off: the server is started with `fmtPlugins: false` |
| `charmi.test.command` | `"charmc test"` | the command line the test code lenses type into the *Charmi Tests* terminal, followed by the file and, for one test, `--filter NAME --exact` (same `${...}` variables) |

`command`, `args`, `cwd` and `env` values may use `${workspaceFolder}`,
`${workspaceFolderBasename}`, `${userHome}`, `${pathSeparator}` and
`${env:NAME}`. Changing any `charmi.server.*`, `charmi.target` or `charmi.fmtPlugins.*` setting restarts the server.

Examples:

```jsonc
// a specific charmc, with a server log
"charmi.server.command": "/path/to/charmi/build/dev/charmc",
"charmi.server.args": ["lsp", "--log-file", "/tmp/charmc-lsp.log"],

// underline everything the server marks linear
"editor.semanticTokenColorCustomizations": {
  "rules": { "*.linear:charmi": { "underline": true } }
}
```

## Formatting

The language server formats Charmi in the one canonical style of
`charmc fmt` (docs/style.md): VS Code's own **Format Document**
and **Format Selection** (which formats the whole top-level items the
selection touches) use it, and the extension turns **format on save** on
for Charmi files by default, together with 4-space indentation:

```json
"[charmi]": {
  "editor.defaultFormatter": "charmi.charmi",
  "editor.formatOnSave": true,
  "editor.tabSize": 4,
  "editor.insertSpaces": true
}
```

To turn format on save off, set `"[charmi]": { "editor.formatOnSave": false }`
in your settings. There are no style options (the formatter has none, and the
editor's tab size and spaces settings are ignored by it). A file with syntax
errors is not formatted (its diagnostics already show why), and a file with
`// fmt: ignore-file` as its first or last line is left alone.

## Commands

* **Charmi: Restart Language Server** (`charmi.restartServer`) — also
  available from the `{}` language status item in the status bar.
* **Charmi: Show Language Server Output** (`charmi.showServerOutput`) — the
  *Charmi Language Server* output channel: the exact launch command line, the
  server's stderr log, and client errors.
* **Charmi: Run Test** (`charmi.runTest`, arguments: the file and the test's
  name) and **Charmi: Run All Tests in File** (`charmi.runTests`, the file;
  without arguments the active file) — what the code lenses on `test`
  blocks run, through `charmi.test.command`.
* **Charmi: Run Benchmark** (`charmi.runBench`, arguments: the file and the
  benchmark's name) — what the "Run bench" code lens on a `bench` block runs:
  `charmc bench FILE --filter NAME --exact`.
* **Charmi: Audit unsafe and FFI in File** (`charmi.audit`, the file; without
  an argument the active file) — what the unsafe code lens runs, through
  `charmi.audit.command`.

If the server cannot be started (no charmi found for the default settings,
missing working directory, unresolved `${workspaceFolder}`), a
notification says why and offers to open the settings; nothing is spawned. A
server that exits during startup is not restarted (fix the problem, then run
*Restart Language Server*); one that crashes later is restarted up to 4 times
within 3 minutes. Activation does not wait for the server's handshake, and a
server that never answers `initialize` does not block anything: *Restart Language Server*, a settings change or
closing the window wait 2 seconds for it, then kill it.

## Development

```sh
cd editors/vscode
bun install
bun run test            # everything below
bun run test:grammar    # vscode-tmgrammar-test: scope assertions in test/grammar/*.charmi
bun run test:snap       # vscode-tmgrammar-snap: test/grammar/spec/*.charmi against reviewed .snap files
bun run test:crosscheck # grammar vs. the real charmc lexer on the spec examples, tests/ and test/grammar
bun run typecheck       # tsc --noEmit over src/
bun run build           # bun build -> dist/extension.js (vscode-languageclient bundled)
bun run test:unit       # bun test test/unit: launch settings (config.test.ts); the bundle against a
                        # mocked vscode API with a fake server and with the real charmc lsp
                        # (bundle.test.ts); snippets expanded and compiled by charmc check
                        # (snippets.test.ts); manifest + language configuration (manifest.test.ts);
                        # every lexer/spec keyword highlighted (grammar-keywords.test.ts)
bun test/tokenize.ts FILE.charmi    # print each token with its TextMate scopes
```

* `test/grammar/*.charmi` are unit tests with `// ^^^ scope` assertions, one
  file per token class (comments, keywords, numbers, strings, operators,
  types, functions, builtins, comptime/unsafe/quote, raw brace groups
  (`macros.charmi`), packages and imports, interfaces (`interfaces.charmi`),
  `dyn` views (`dyn.charmi`), `linear dyn` types (`linear-dyn.charmi`),
  invalid tokens).
* `test/grammar/spec/` holds every Charmi code block of `docs/spec/index.md`
  (extracted by `bun run spec-examples`; the EBNF, CIR sketch and directory
  tree blocks are not Charmi and are skipped) with a snapshot of its scopes.
  After changing the grammar, review the diff and accept it with
  `bunx vscode-tmgrammar-snap -g syntaxes/charmi.tmLanguage.json -u "test/grammar/spec/*.charmi"`.
* `test/crosscheck.ts` lexes files with charmc's lexer (through
  `test/lex_json.py`, run with uv from the repository root) and checks that
  every lexer token gets a scope of its class (keyword, identifier, number,
  string, char, builtin, punctuation; inside a raw group a rule-6 `Punct`
  is `punctuation.other.raw` -- `lex_json.py` flattens `group` tokens), that
  text between tokens is a comment
  (`///` a doc comment), and that nothing valid is marked invalid. It covers
  the spec examples and every `.charmi` file under `tests/`, so new compiler
  tests exercise the grammar automatically.
* The language server's own tests: `uv run python tests/run_lsp.py` (CHARMI_LSP_SERVER selects the server command)
  from the repository root (see `docs/lsp.md`).
* `CHARMI_VSCODE_SKIP_REAL_SERVER=1 bun run test:unit` skips the end-to-end
  test against the real server.
* To try changes interactively, open `editors/vscode` in VS Code and press
  F5 (*Run Charmi extension*, `.vscode/launch.json`): it builds the bundle and
  opens the repository in an Extension Development Host.

The snippet and end-to-end tests need a charmc built in this repository
(`build/dev/charmc` or `build/charmc/<hash>/charmc`, or `CHARMC`); the grammar
cross-check lexes with charmc (`test/lex_json.py`); the grammar unit and
snapshot tests need only Bun.

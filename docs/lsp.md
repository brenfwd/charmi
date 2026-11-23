# Charmi language server

`charmc lsp` is the language server for Charmi: LSP 3.17 over stdio, part of
charmc, the self-hosted compiler (charmc/src/lsp/; ported from charmi0's Python
server, decisions D-1450..). It runs charmc's front end and CIR checkers on the
text in the editor, so its diagnostics are exactly those of `charmc check`. The VS
Code extension in `editors/vscode/` launches it; see `editors/vscode/README.md` for
how to install the extension (from a `.vsix`) and for its settings.

Status (2026-11-09, checklist docs/checklists/tooling-port-lsp.md): `charmc lsp` is at parity with the
Python server it replaced: every request, notification and capability, the diagnostics of `charmc check`, the index
and all features (hover from sema's checked program, definition, references across the package's files, highlights,
symbols, completion including import paths and the items of modules no import loaded, signature help, rename,
semantic tokens, run-test and unsafe lenses, formatting through `charmc fmt`), the open-document overlay and the
embed / package watchers.  tests/lsp (run by `tests/run_lsp.py`) drives it as a process; the VS Code extension
starts it.  charmi0's server is deleted with charmi0.

## Running it

```
charmc lsp            # from any directory
charmc lsp --stdio    # same; --stdio is accepted and ignored
```

The server always talks over stdin/stdout, on one thread: it frames what has
arrived with `poll(2)`, so cancellations that arrive while a message is handled
are seen before the next request (D-1451).

Options:

| Option | Meaning |
| --- | --- |
| `--stdio` | accepted for `vscode-languageclient`; stdio is the only transport |
| `--log-file PATH` | append the server log to `PATH` (it also goes to stderr, and errors to `window/logMessage`) |
| `--version` | print `charmc-lsp <version>` and exit |

`initializationOptions` (all optional):

| Key | Default | Meaning |
| --- | --- | --- |
| `diagnosticsDelayMs` | `200` | debounce: diagnostics are published this long after the last edit (clamped to 0–60000; non-numbers and non-finite values are ignored) |
| `target` | the host's triple | phase 6h (decisions D-389): the triple documents are checked for, as `charmc check --target`: `target.os` / `target.arch` / `match` / `comptime if` on them follow it (`aarch64-apple-darwin` checks the macOS branches); a triple with an unknown architecture or OS is ignored |
| `maxReferenceFiles` | `32` | D-2581: the most other package files one `textDocument/references` request analyzes (a non-negative integer; other values are ignored); past it the answer is partial and the server logs a warning |

## Features

| Request / notification | What it does |
| --- | --- |
| `textDocument/didOpen` / `didChange` / `didClose` / `didSave` | document store; incremental (`change: 2`) and full-text changes; positions in UTF-16 code units (`positionEncoding: "utf-16"`); a save re-analyzes the saved document only if its text changed since the last analysis |
| `workspace/didChangeWatchedFiles` | changes to files that are not open (and saves, via `didSave`) re-check only the other open documents that may read files (they contain `import`); an edit (`didChange`) also re-checks, debounced, the open documents whose last analysis loaded the edited one, since imports read the other open documents' unsaved texts; a file `@embed_file` read (phase 4d, decisions D-167) re-checks exactly the open documents whose last analysis embedded it (also one that failed to embed it, so creating a missing file re-checks), and the server asks a client that supports dynamic registration (`workspace.didChangeWatchedFiles.dynamicRegistration`) to watch those files with `client/registerCapability` (a `RelativePattern` per file when the client has `relativePatternSupport`, else its absolute path; LSP globs have no escape, so a file name with `*`, `?`, `[`, `]`, `{`, `}` or `\` is watched through `*` in its directory, or `DIR/**` for the nearest directory a glob can spell, and the server ignores the other non-module files those patterns report, decisions D-169), since the VS Code watcher covers only `**/*.charmi` |
| Packages with dependencies (phase 7a, decisions D-424..D-428) | a document is analyzed with its package's `[dependencies]`, read from `charmi.lock` and the package cache offline and read-only (`analysis.analysis_search_path`; the server never fetches, writes the lock or uses the network): K0101 (resolution) and K0201 (stale or missing lock, not cached) are published on the document like other resolve errors, and a dependency whose entry failed does not also produce an N0201 per import. A document of a path dependency of an enclosing package (the workspace's app above `deps/util/`) is analyzed in that package's graph, in the dependency's own view (its modules unprefixed, its direct dependencies by name) and as a library module; a document of a package in the cache (a directory with `.charmi-pkg`) is analyzed alone with K0201 suppressed (its git dependencies have no lock of their own, so imports of them are N0201). `Analysis.package_files` -- the manifests, `charmi.lock` and the dependencies' modules -- are watched through `client/registerCapability` like embedded files (the VS Code watcher covers only `**/*.charmi`), and a change re-checks the open documents that loaded them. Import completion offers the dependency names at the top of an import path and their modules below; not yet: definition into cache files of other documents' dependencies, completion inside an unresolved dependency |
| `textDocument/publishDiagnostics` | lexer → parser → resolve → sema, then lowering + linearity + borrow + range analysis + the recursion check (P0201, over the functions reachable from the run-time roots that `callgraph.run_time_roots` computes for `charmc check` too -- `main`, `@export` functions, or every `pub` function of a library module without `main`; phase 4i, decisions D-207) when sema succeeded (only P0101–P0001 obligations, and a lowerable HIR: decisions D-044, D-114, D-119; the stack bound P0202 needs code generation and is not published, as with `charmc check`, D-130); code, message (with label, notes and help), range, severity (warnings such as N0205 and T0905 -- a bare `xs.push(1)`, phase 5.1b, decisions D-291 -- as Warning, notes about ignored `charmi.toml` keys as Information), `relatedInformation` for secondary labels (e.g. L0001's "created here") and for the notes that name a location ("in the instance \`max(T = Point)\`, first instantiated at FILE:LINE:COL", "first used at ...": the instantiation chain of a C0005, phase 4c; a `std.str.fmt` misuse is its C0005 at the caller's call with the label "\`std.str.fmt\` made this code" as related information, the same code, message and span as `charmc check`, phase 5e, decisions D-252); debounced, at most 50 errors like the driver. Every document is analyzed within its package (spec 7.6): the `charmi.toml` above it gives the source roots its imports resolve in, and a module that is not the package's entry module is checked as a library module (its `main` is not the program's, decisions D-107); C0201 / I0102 of `@embed_file` at the path literal in package and single-file mode (phase 4d): embedded files are read from disk, never from the open-document overlay, so the editor shows what `charmc check` reports after a save, and a FIFO, directory, unreadable or oversized file neither blocks nor crashes the server (the compiler `stat`s before it opens); embedded bytes are cached by (real path, device, inode, `st_mtime_ns`, `st_ctime_ns`, `st_size` of the opened file) across analyses (`embed.FileCache`), so typing does not re-read a large file -- the file is still opened every time, so one made unreadable is C0201 as with `charmc check`; an `untitled:` document has no directory, so its `@embed_file` calls are C0201, never resolved against the server's working directory (decisions D-169) |
| `textDocument/hover` | the definition under the cursor: function signatures (HIR types, e.g. `fn sum(self: &Point) i32`), struct/enum definitions with their **kind** (free / linear, computed as in spec 3), fields, consts with their value, locals and parameters with their HIR type (and "linear value" when it must be consumed); `///` doc comments; also for items of other modules (with the file they are defined in) and modules (`module net.http.client`); on a `??` operator, what it does and its operand and result types (`?u32 ?? never`, result `u32`; phase 2.2, decisions D-111); an inferred error set shows its variants (`fn parse(s: []u8) parse.Error { BadDigit, Empty }!u32`, the compiler's own type text; phase 3c, decisions D-124); on a `|>` operator, what a pipeline does, the topic and result types (`Ticket |> u32`) and how many `_`s use the topic, and on a pipeline's `_` the topic's type and the pipeline it belongs to (`_: u32 = 4` for a constant topic such as `C |> ...`, `_ = 4` for an untyped one; phase 2.3, decisions D-133, D-134); generics (phase 4b, decisions D-152): a generic fn shows its declared signature with its `comptime` parameters and up to 8 instances (`instances: \`max(i32)\`, \`max(u8)\``), a call of one the instance it calls, a type-constructor call (`Pair(i32, u8)` in a type position or literal) or an alias of one (`const P = Pair(i32, Ticket)`) the type it made with its fields at concrete types and its computed kind, a `comptime T: type` parameter as a type parameter; in a generic's body, the types of its pre-check function (`T` itself) or, without one, of its first instance with "in instance \`max(i32)\`"; reflection (phase 4c, decisions D-154..D-160): a reflection member shows its type and value (`Point.size`: `usize = 8`; `T.fields`: `[]Field`, "comptime-only, 3 entries"; one line per instance or iteration when it was answered several times), `@This()` the type it names with its kind (`struct Point`, `TypeKind.Struct`), `@compile_error(msg)` its message and whether it was evaluated (C0005) here, and an expression inside an unrolled `comptime for` the distinct types of its iterations (`u8 / u16 / u32`, at most 8), also a local declared there, at its declaration and its uses (`let v: u8 / u16 / u32`), and the loop pattern's name its element type and the iterations (`let f: Field`, "\`f = a\`, \`f = b\`"; decisions D-161); an untaken `comptime if` branch has no HIR, but sema resolves its names (phase 4i, decisions D-208): a name there shows the declaration of what it names with "untaken \`comptime if\` branch: not type-checked" in place of a type (an unknown one has no hover and is the N0001 `charmc check` reports), unless another instance takes the branch and checks it (decisions D-209); otherwise the type of the innermost HIR expression (`HExpr.ty`), or a primitive type's range; `@embed_file("path")` (phase 4d): its type `&[N]u8`, the file it embedded and its size ("not embedded here" after a C0201); `quote` (phase 4e, decisions D-178): a splice name (`$cond`, `$fields.name`) like the binding it names, the built-in types of macros (`Tokens`, `Ast`, `AstKind`, `Token`, `Group`, `TokenTree`, `Span`, `CallNode`, ... where no declaration of that name exists) with what they are and their fields and methods (`features.META_DOCS`), a `test` block (phase 5a, decisions D-218) on `test` or its name: `test "adds"`, its `///` docs, that `charmc test` runs it and its result with the inferred error set (`test "adds".Error { TestFailed, BadDigit }!void`); `std.meta.lit` from its `///` docs in std/meta.charmi (reached through `std.meta.lit` by its full module path), and the locals and expressions of comptime-only functions (macro functions) at their HIR types (`HProgram.comptime_fns`); a macro call (phase 4f, decisions D-189): on its callee, the macro's signature and the code its expansion spliced there (pretty-printed tokens, cut), and the caller's tokens inside its `Ast(K)` and block arguments like any code; interfaces (phase 4g, decisions D-194): an interface shows its embedded interfaces and its members' signatures (written with `Self`), defaults marked `// default`, and how many members it has; a constrained parameter (`comptime W: Writer`) is a "type parameter satisfying `Writer`"; a member called in a constrained body (`w.write(..)`, `W.BUFFERED`, `Writer.write_all(..)`) shows the interface member's signature and whether it is required or a default; `dyn` views (phase 4h, decisions D-204): on the `dyn` of a conversion, the view type (`dyn Writer` / `dyn &Writer`), the erased concrete type and what it borrows (`borrows \`f\` mutably while the view lives`; an upcast says which view it reuses) and whether the view is mutable (affine like `&mut T`) or shared (free and copyable like `&T`), and on a member used through a view (`w.write_all(..)`, `w.BUFFERED`, also through an indexed or otherwise computed view, `arr[0].get()`, linked from `HProgram.view_uses`; phase 4h review, decisions D-205) the interface member's signature with "dynamic call through the function table of \`dyn Writer\`" (a constant: "read from the function table"); `linear dyn` (phase 5c, decisions D-238): on the `linear` of a conversion, the type (`linear dyn Task`), the erased `Box(T)` it owns and the members that consume it, and on a consuming call (`t.close()`) "consumes \`t\`: unboxes through the function table"; a member of another module's interface used through a view (`w.write_all(..)` for `w: dyn io.Writer`) shows its declaration and `///` docs (linked from `HProgram.iface_uses`); iterator `for` loops (phase 5d, decisions D-244): the loop variable of an `"iter"` / `"drain"` `for` shows the element type `next()` yields and a drain `for`'s binding its `Done` type (the `HFor.step` match is linked like any code; tests/lsp/test_iterators.py), and `T.` completion lists the reflection member `copyable`; phase 5e (decisions D-249, D-252): `@type_of(e)` the type it names (`type i32`), and a `std.str.fmt(..)` call, next to the macro's signature and expansion, each placeholder with its argument's type (`placeholder 2 \`{:>5}\`: \`bool\``, from the call's `@type_of(args)`), and each of its (variadic, phase 5.1c) arguments like any code; std.str's items show their `///` docs (every `pub` item of std/str has one, unit-tested); phase 5.1c (decisions D-292..D-294): a struct or enum lists the interfaces it declares with `@satisfies` ("satisfies (declared): \`Writer\`"), and a macro's variadic parameter is shown as written (`comptime args: ..Ast(.Expr)`); 5e's anonymous-tuple hover went with `.{..}` (D-293) |
| `textDocument/definition` (and `declaration`) | a pipeline's `_`: its left operand (D-133); locals and parameters (`HLocal.span`), functions, methods and associated fns, structs/enums (also through `Self`), fields (field access, struct literal and struct pattern fields), enum variants, consts, extern fns; across modules: `util.helper`, single-item and on-demand imports, fields and methods of another module's types, and the segments of an `import` (a module goes to the start of its file, an alias to what it names); the path literal of `@embed_file("path")`: the start of the embedded file (phase 4d); interfaces (phase 4g): from `w.write(..)`, `W.BUFFERED` and `Writer.write_all(..)` to the interface member (also one an embedded interface declares), and from an embedded `Reader` to its interface; a member used through a `dyn` view (`w.write_all(..)`, phase 4h) goes to the interface member (the default method), also into another module (`std/io.charmi`, phase 5c) |
| `textDocument/references` | every occurrence of the symbol in the file, in the other modules of the document's analysis, and in the other files of its package's source roots: only files whose text spells the symbol's name as a whole identifier, an open document answered from its own analysis, at most `maxReferenceFiles` (32) others analyzed, the rest left out with a warning (D-2580..D-2582) |
| `documentHighlight` | every occurrence of the symbol in the file (highlight marks writes); on a pipeline's `_`, the `_`s of that pipeline (references likewise; D-133) |
| `textDocument/prepareRename`, `rename` | locals, parameters (not `self`), top-level items, fields, methods, variants, within the file (an item of another module is refused: rename it in its own file); `Self` is left alone; shorthand `P { x }` / `let P { x } = p` is expanded (`P { y: x }` or `P { x: y }`); keywords, built-in type names, `self`/`Self`/`_` and invalid identifiers are refused. A rename that would change what a name refers to is refused (`RequestFailed` with the reason): the new name is another item or member of the same type, a parameter declared together with it, a later binding that would hide the renamed symbol at one of its uses (`let a`/`let b`/`a + b`, `a` -> `b`), or the renamed symbol would hide another one where that is used (`x` -> `helper` in a fn calling `helper()`). Extern functions (their name is the C symbol they link against) and `main` (the entry point) cannot be renamed, and nothing can be renamed to `main` |
| `textDocument/documentSymbol` | hierarchical (structs/enums/unions with fields, variants, methods, associated fns and consts; interfaces as `SymbolKind.Interface` (11) with their constants, methods and default methods, phase 4g; fns; consts; `extern "c"` blocks with their fns; imports; tests, named `test "adds"` as written), or flat `SymbolInformation` for clients without hierarchical support |
| `textDocument/codeLens` | phase 5a (decisions D-218): a "Run test" lens on each `test` block (command `charmi.runTest`, arguments the file and the test's name) and a "Run all tests" lens on the file's first test (`charmi.runTests`, the file); the VS Code extension runs them as `charmc test FILE [--filter NAME --exact]` in a terminal (`charmi.test.command`); phase 7b (decisions D-437): a lens "N unsafe (M macro-made)" on the file's first line when the HIR saw any `unsafe` in the file (command `charmi.audit` with the file; the VS Code extension runs `charmc audit FILE` in a terminal, `charmi.audit.command`) -- the sites are `hir.unsafe_sites(hprog)`, the list `charmc audit` prints (a macro-made `unsafe` counts in the file of the macro's call), with no walk of its own; the hover on a macro call whose expansion made an `unsafe` names the macro and its definition ("This call makes an `unsafe` block, attributed to the macro `shout` (defined at FILE:LINE); `charmc audit` lists it here"). The missing-SAFETY rule `F0003` is a command-line policy, not an editor diagnostic |
| `textDocument/completion` | keywords, primitive types, locals in scope at the cursor, `Self`, top-level items; after `.`: fields and methods of a value (`p.`, `self.`, `a.b().`), associated fns / consts / variants of a type (`Point.`), then its reflection members (`size`, `fields`, `has`, ...; also after a primitive type, `u8.`, and a `comptime T: type` parameter, `T.`), leaving out a member an associated item of that name hides (phase 4c, decisions D-154) -- phase 5a's `MIN` / `MAX` / `BITS` / `signed` after an integer type (`u32.`), all of `child`, `MIN`, `MAX`, `BITS`, `signed` after a type parameter, none of them after a struct or enum (decisions D-214), and after a constant naming a type with no declaration of its own (`const R = Range(u8, 3, 10)`, `const A = [4]u16`) spec 3.2's members plus those of phase 5a that apply to it (`R.MAX`, `A.child`; `reflect.applies`, D-219), each with a line of documentation; after a module name (`testing.`, phase 5a): the module's `pub` items with their `///` docs; after `@`: the builtins (`bit_cast`, `This`, `compile_error`, `embed_file`, `set_eval_quota`, the comptime allocator, phase 5e's `type_of`, decisions D-249); after `.` on a value of a code type (phase 4e): its API (`Tokens`: `len`, `get`, `slice`, `concat`, `push`, `span`, `parse`, `to_text`; `Ast(K)`: `kind_of`, `children`, `span`, `as_call`, ...); after `Ast(.` and `.parse(.`: the `AstKind`s `Expr`, `Stmt`, `Block`, `Item`, `Type`, `Pattern`; in a constrained body (phase 4g) the interface's members (embedded ones too) after `w.` (methods) and `W.` (methods, constants, then the reflection members), and an interface's methods after `Writer.` (for `Writer.write_all(&mut f, ..)`; v1 has no `I.CONST`); after `w.` for a `dyn I` view (phase 4h) the constants and methods it can use -- no `self: Self` method, nothing mentioning `Self` outside its receiver, and for a `dyn &I` no `&mut Self` method, also after a field or a call result holding a view (`s.v.`, `pick(&s).`; decisions D-205); after `t.` for a `linear dyn I` (phase 5c) every member of `I`, the consuming ones marked "(consumes the linear dyn)"; `dyn` is a keyword (completed, never renamed); after `import` (also `pub import`): the packages and modules of the search path below the path typed so far (`import net.` → `http`), the items of the module it names that the document can see (`import util.` → `helper`, `Point`; `pub(package)` items only from inside their package, also when the module is not loaded in the analysis) and `*`; directories and files named like keywords are no packages or modules and are not offered (decisions D-109); nothing inside comments and strings |
| `textDocument/signatureHelp` | phase 6a: the signature of the function or function value called by the innermost open `(` before the cursor and the active argument (`features.signature_help`; trigger characters `(` and `,`, retrigger `)`): declared functions, methods (without `self` when called as `x.m(..)`), externs and item-level `extern "c" fn` callbacks with their `extern "c"` prefix, a variadic extern's `...` staying active for the extra arguments, and values of `extern "c" fn` / `fn` type shown as their type; nothing in a comment, a string, or directly inside a struct literal or array argument |
| `textDocument/semanticTokens/full` | structs, enums, fields, variants, functions, methods, parameters, variables, namespaces; `operator` for every binary `??` (the option default, phase 2.2: the TextMate grammar can only guess which `??` is the operator and which are the two option prefixes of a type `??T`; the server knows from the parse, decisions D-111) and every `|>`; a pipeline's topic `_` as a `readonly` `variable` (`linear` when it is; the grammar cannot tell it from a wildcard, phase 2.3, decisions D-133); `typeParameter` (appended to the legend, so the older indices are unchanged) for a `comptime T: type` parameter and its uses (phase 4b; the grammar cannot tell a lowercase type parameter from a variable), also a constrained `comptime W: Writer` one (phase 4g); `interface` (appended after `typeParameter`) for an interface's name and its uses; a reflection member sema answered (`size` in `Point.size`) as a `readonly` `property` (phase 4c); modifiers `declaration`, `readonly` (`let`, params, consts), `mutable` (`var`), and the Charmi-specific `linear` (linear types and values of linear type) |
| Phase 5f (`Env`, decisions D-255, D-262) | `Env` resolves to std.env's `Env` like the other soft built-in names (hover shows the linear struct with its doc comment, definition jumps into std/env.charmi); `pub fn main(env: Env) !void` and `test "x" (env: Env)` / `test "y" (alloc: Allocator)` report no error; a test's parameters are locals of its body (hover, definition, rename); completion after a value whose type another module declares lists that type's visible fields and associated items from its HIR type (`env.` → `stdout`, `fs`, `allocator`, `caps`, `finish`, ...; `caps.` → the `Caps` fields; `features.foreign_member_items`), also for a parameter of a function whose body failed to check |
| Phase 5g (`std.math`, `std.hash`, decisions D-267..D-269, D-273) | completion after `f32.` / `f64.` lists `INF`, `NAN`, `EPSILON`, `MAX`, `MIN_POSITIVE` (typed as the receiver, not `MIN` / `BITS` / `signed`) and the associated functions `try_from(x)` and `round_from(x)`; after an integer type `try_from(x)` (and the 5a members); after a value of integer or float type (`x.`, a local or parameter) the built-in methods with their signatures (`bit_cast(U) U`, and for integers `truncate`, `checked_*`, `saturating_*`, `shl_wrapping`, `shr_wrapping`, `min`, `max`, `clamp`); hover on a float member shows its type and value (`f64.EPSILON`, `f64 = 2.220446049250313e-16`) as a `readonly` `property` semantic token, and hover on `bit_cast`, `truncate`, `checked_*`, `try_from`, `round_from` after a `.` shows the signature and a line of documentation (`features.NUMERIC_METHODS`, `NUMERIC_STATICS`); std.math and std.hash items show their `///` docs (`math.isqrt`, `float.sqrt`, `sha256.Sha256.update`), definition opens std/math.charmi and std/hash/crc32.charmi, completion after `import std.` lists `math` and `hash` and after `import std.hash.` its seven modules (`hasher` since 5.1c), and opening any std/math or std/hash file publishes no diagnostics (tests/lsp/test_math_hash.py) |
| Phase 6e (`std.compress`, decisions D-361..D-366) | no new syntax and no new server feature: std.compress items show their `///` docs on hover (`zlib.decompress`), definition opens std/compress/zlib.charmi, completion after `import std.compress.` lists its five modules (`adler32`, `deflate`, `gzip`, `inflate`, `zlib`), and opening any std/compress file (std/compress.charmi included, whose `test ".." (alloc: Allocator)` needed `Sema.std_scope`, D-366) publishes no diagnostics (tests/lsp/test_packages.py `CompressFeatureTest`) |
| Phase 6f (`std.crypto`, decisions D-368..D-374) | no new syntax: hover shows `env.random()`, `crypto.ct.eq`, `Aes128Cfb8.update` and `Aes256Gcm.open` with their `///` docs; completion after `env.` offers `random`, after `import std.crypto.` the modules `aes`, `ct`, `random`, `rsa`, after `crypto.` its aliases and -- new -- the modules it `pub import`s ("module (re-exported)", `module_member_items`), so `crypto.ct.eq` completes; `ct.` does not offer the private `secure_zero` intrinsic declaration, nor `random.` the package-private token maker; opening any std/crypto file publishes nothing (tests/lsp/test_features.py `CryptoFeatureTest`) |
| Phase 6g (`std.json`, decisions D-376..D-381) | no new syntax and no grammar fixture: hover on `json.encode` and `JsonRef.get` shows their `///` docs, completion after `import std.json.` lists `write` and `derive` and after `json.` the facade's items, a C0005 raised by std.json's derive (a pointer field, a recursive type, a non-disposable component) carries its text -- which names the type and the field path (`Job.next`) -- also as a `relatedInformation` entry at the std location (`to_lsp_diagnostic`), beside the instance notes, and opening any std/json file publishes nothing (tests/lsp/test_features.py `JsonFeatureTest`) |
| Phase 6i (`std.fiber`, decisions D-391..D-400) | no new syntax: `s.spawn(N, fn || () u32 { .. })` hovers as `Scheduler.spawn`'s instance with its `///` text (the closure type left out, D-351), `fiber.yield_now` and `Scheduler.init` with theirs; completion after `fiber.` lists `Scheduler`, `JoinHandle`, `Conn`, `Listener`, `Inbox`, `InboxSender`, `InboxReceiver`, `SpawnError`, `InitError`, `spawn`, `yield_now`, `sleep`, `wait_readable`, `wait_writable`, `connect`, `send`, `lock` (not the switch intrinsics, the context or the loop), and after a `Scheduler`'s `.` its methods; the grammar fixture builtins.charmi covers `fiber.Scheduler.init`, `s.spawn` and `fiber.Inbox(u32)` (tests/lsp/test_features.py `FiberFeatureTest`) |
| Phase 6.1a (examples/minecraft, decisions D-401..D-409) | no new syntax and no new server feature: opening any module of the example server package (its comptime codec, macro-made `decode` / `dispatch`, fibers and `test` blocks) publishes no diagnostics, and hover on `codec.encode_packet` shows its `///` docs (tests/lsp/test_minecraft.py) |
| Phase 6h (targets, decisions D-383..D-389) | the server checks for the host's triple unless `initializationOptions.target` names another (above); hover on `target.os` / `target.arch` / `target.macos_min` shows that target's value (`pub const os: TargetOs = Macos`), completion after `target.` lists std.target's items with 6h's `is_linux`, `is_macos`, `is_windows` and `macos_min`, per-OS linearity is reported for the configured target only (a leak on a macOS-only path is L0001 with `target: "aarch64-apple-darwin"`), and opening std/sys/linux.charmi or std/sys/macos.charmi publishes nothing; the grammar fixture builtins.charmi covers `target.is_macos()`, `TargetOs` and `target.macos_min` (tests/lsp/test_targets.py) |
| Phase 5.1 (`errdefer`, decisions D-290) | `errdefer` is a keyword completion (from `lexer.KEYWORDS`; `features.FALLBACK_KEYWORDS` too) with no semantic token of its own (keywords are the grammar's); its call is indexed like any code (`A.ErrDefer` in the statement walk: hover, definition, references inside it); hover on the keyword says when it runs (the error exits of its block after it, with the `defer`s, innermost first; skipped by the normal end, `break` and `continue`) and names the linear values its call names (`Index.errdefers`, from `HErrDefer.named`), or that it names none and runs at every error exit; `HErrDefer` is in `BLOCK_LIKE`, so its type is no hover noise (tests/lsp/test_errdefer.py) |
| Phase 5.3 (`Vector(N, T)`, decisions D-319, D-324) | the server checks for the build default (the host triple, the generic CPU: no `--cpu` / `--target-features`), so `target.has_feature("avx2")` is what a plain `charmc build` sees and a `@target_features` function of another architecture is checked but never emitted; hover on `Vector` (where no declaration of that name exists; a user `Vector` shadows it) shows the built-in constructor `fn Vector(comptime N: usize, comptime T: type) type` with its shape rules; a vector local or expression hovers as `Vector(4, f32)`; hover on a vector member after a `.` -- a value method whose receiver is a vector (`v.reduce_add()`, `m.any()`) or an associated function whose call makes one (`V.splat(x)`, `V.load(xs, at)`) -- shows its signature, a line of documentation and the vector type (`features.VECTOR_MEMBER_DOCS`); `T.lanes` hovers as the reflection member (`usize = 4`); completion after a vector value lists exactly the methods of its lane type (`reflect.vector_value_members`: no `reduce_add_wrapping` on a float vector); std/simd.charmi opens with no diagnostics (tests/lsp/test_simd.py) |
| Phase 6a (FFI, decisions D-330..D-338) | hover over a `@repr(c)` struct, a `@repr(c, packed)` struct or a `union` adds its C layout -- size, alignment and each field's offset (`features.c_layout_note`, from `types.struct_layout_info`, at most 16 offsets) -- so `const Point = @repr(c) struct { x: i32, y: f64 }` reads "C layout (`@repr(c)`): size 16, align 8; offsets `x` @0, `y` @8"; attributes are indexed (`Index.ast_attrs`, `attr_at`: item, type-expression, extern-block and module attributes) and hover over `@repr`, `@export`, `@link`, `@recursive`, `@stack_hint`, `@satisfies`, `@not_send` and `@target_features` shows the form and a line of documentation (`features.ATTRIBUTES`); completion after `@` offers the attributes after the builtins, and inside `@repr(` its arguments `c` and `packed`; an item-level `extern "c" fn cb(..) R { .. }` hovers with its `extern "c"` prefix and is a `function` semantic token like any function, and a value of C function pointer type hovers as `extern "c" fn(*u8, *u8) i32` (the type's own spelling). `textDocument/signatureHelp` (new in 6a, triggered by `(` and `,`, `features.signature_help`): inside the innermost open call parenthesis (found by a forward bracket scan that skips strings, character literals and comments; none inside a struct literal or array argument) it shows the callee's declared signature with the active argument -- an extern or item-level C function with its `extern "c"` prefix, a variadic extern with a trailing `...` that stays active for every extra argument, a method called as `x.m(..)` without its `self` -- or, for a value of `extern "c" fn` / `fn` type (a local, field or `const` alias), the type itself (`extern "c" fn(*u8, *u8) i32`, one parameter per argument type); while the call does not parse yet, a unique function of that name in the file; a `const` naming a type that has no declaration kind of its own (`const Cmp = extern "c" fn(*u8, *u8) i32`, `const B = [4]u8`) is a `type` semantic token at its declaration and uses (tests/lsp/test_features.py `FfiFeatureTest`; grammar fixture editors/vscode/test/grammar/ffi.charmi) |
| Phase 6c (`std.net`, `std.event`, decisions D-343, D-347) | no compiler change was needed in the server: `env.net()` hovers as `pub fn net(self: &std.env.Env) &std.netcap.Net` with its `///` text and `let n = env.net()` as `&std.netcap.Net`; std.net's and std.event's items show their `///` docs and signatures (`TcpListener.bind`, `SocketAddr.parse`, a generic call such as `p.register(TcpListener, ..)` as its instance with `comptime S: type = std.net.TcpListener`); a handle local hovers as linear; completion after `env.` lists `net`, after `net.` the `pub` items (`TcpListener`, `TcpStream`, `UdpSocket`, `SocketAddr`, `resolve`, `LOCALHOST_V4`, ..., never the `pub(package)` `make_net`, which lives in std.netcap, D-349) and after `event.` `Poller`, `Events`, `Interest`, `Waker`, `Source` (not the private backend); tests/lsp/test_features.py `NetEventFeatureTest` |
| Phase 6d (`std.thread`, `std.sync`, `Send` / `Sync`, decisions D-350..D-358) | the reflection members `send`, `sync` (every type) and `result` (closures and `fn` types) complete after a type's `.` with their docs (`reflect.MEMBER_DOCS`) and hover with their values (`Raw.send` as `bool = false`, `@type_of(f).result` as `type = u8`), and are read-only `property` semantic tokens like the other members (sema's `reflect_uses`); `thread.spawn(alloc, N, fn |k| () u32 { .. })` hovers as its instance with `comptime F: type = {closure@..}` (the closure type left out of the call, D-351) and its `///` text; completion after `thread.` lists `spawn`, `Scope`, `JoinHandle`, `ScopedHandle`, `SpawnError`, `available_parallelism`, `yield_now` (not the private trampoline) and after `sync.` `Mutex`, `RwLock`, `Atomic`, `Channel`, `Ordering`, `fence`; tests/lsp/test_features.py `ThreadSyncFeatureTest` |
| Phase 11d (`is` pattern tests, D-1630) | the names an `e is PAT` conjunct of an `if` / `while` condition binds are indexed from the pattern to the end of the branch (hover, definition, references; `Index.walk_cond`); the contextual `is` is a `keyword` semantic token (legend index 13, `Index.is_ops`) only where it is the operator, so `fn is()` and `x.is(..)` get none; the boolean form indexes the pattern's names with an empty scope (tests/lsp/test_features.py `IsTestFeatureTest`) |
| Lane docattr (`@doc`, D-2610) | `///` lines are sugar for `@doc("text")`: hover, completion documentation and the index read the one doc text of a declaration (its `///` runs and `@doc` arguments joined in source order), for items, fields, enum variants, interface members and declarations a macro emitted with `@doc`; completion after `@` offers `doc` (tests/lsp/test_doc_attribute.py) |
| `textDocument/formatting` | phase 5.2 (decisions D-313): the document's *current* text (never the file on disk) formatted by `fmt.format_source` -- the one style of `charmc fmt`, so `FormattingOptions` (`tabSize`, `insertSpaces`) are ignored -- without running or waiting for an analysis; minimal whole-line `TextEdit`s (difflib's hunks, in document order, UTF-16 positions through `LineIndex`), lines split like the server's positions (`documents._NEWLINE`), and a line that differs only in its line ending is unchanged, so a CRLF document keeps its line endings (`[]` when only they differ); `[]` for an unchanged document or one with `// fmt: ignore-file`; `null` (and one `window/logMessage`, never an error response) for a document with syntax errors, a lone `\r` or an I0001, so format on save stays silent |
| `textDocument/rangeFormatting` | the top-level items the range touches (grown to whole items, and to the whole import run when it touches one, with the comments directly above the first) replaced by their formatted text; the result must parse equivalent to the document with the same comments, else `null`; `[]` when the range touches no item |
| `textDocument/codeAction` | phase 11aa (decisions D-1860..D-1865, D-2360..D-2364): quick fixes for the diagnostics under the range and generators at the cursor, each checked by re-analysing the edited document (an action whose result would not compile is not offered; when the pre-edit check stopped before `linearity`, newly unmasked pre-existing `L0001`s outside the edited span do not block an action that lowers earlier errors, D-2364).  **L0001** (a linear value not released on some path): "Add `defer x.deinit()`" on its own line right after the `let` / `var` (the release method chosen from the type: a `fn m(self: Self) void`, `deinit` first, one action per method, `isPreferred` when there is one); for a value of a linear struct of the document that has no release method, "Generate `deinit` for `T` and add `defer x.deinit()`".  On a linear struct declaration (multi-line or one-line, expanding comma-separated fields to match `fmt`, D-2360) without a release method: "Generate `deinit` for `T`" (one destructuring of `self`, free and `&` fields bound to `_`, the linear fields released in reverse declaration order, `?T` when present, `[N]T` element by element, a `List` of non-disposable values with `drain_each(T.deinit).free_empty()`; an enum gets a `match self` with one arm per variant; the linear types it holds that have no release get one too, in the same action, plus `pub const DISPOSABLE = true` when the type is an element of a container in the document, D-2286).  A type whose only release is fallible (`close() !void`) gets neither.  **T0404** (a struct literal missing fields): "Add the missing `a: 0`, `b: None`" (each field's zero: `0`, `0.0`, `false`, `None`, `""`; no action when a field's type has none).  **T0202** (a `match` missing a pattern): "Add the arm `P => {}`" for the pattern named, and "Add all missing arms" when more than one pattern is missing (enum variants and `bool`), in a `match` used as a statement (D-2362).  Both follow the list's layout (one element per line or on one line) and hold placeholders, so `charmc fix` leaves them to the user (D-1864).  **N0001** (an unknown name): "Import `m.X`" when exactly one loaded module or one `std` module (`std.<sub>.X` excluding `std.sys.*`, with `std.<name>` fallback) declares a `pub` `X`, the import in sorted place (D-1865, D-2362; `charmc fix` applies it).  At most 4 actions are checked per request; each verdict is remembered for the edited text and the other open documents (D-1863), so a repeated request (a cursor move) analyses nothing, and `context.only` skips other kinds before any check.  The same fixes from the command line: `charmc fix FILE... [--dry-run]` applies each one that is its diagnostic's only fix.  **Refactor** (D-1866): at the head of a user-written `match` of two arms whose second is an empty block, "Replace `match` with `if .. is`" (not offered over comments).  **T0301** (a type that declares `@satisfies(I)` but lacks members): "Add the missing members of `I` (placeholder bodies)" writes each missing method with the signature as the interface declares it (`{ Ok() }` for `!void`, `loop {}` for other non-zero returns, else the zero of its return type) and each missing constant with a zero (`""` for `Str`), handling both multi-line and one-line bodies (D-2275, D-2360; placeholders, so `charmc fix` leaves it).  **C0005 & protocol skeletons** (D-2363): quick fixes on `C0005` diagnostics (matched at their own span or first label in the document) and declaration-header `refactor.rewrite` generators when `std.str`, `std.testing`, `std.collections.Hashable`, or `std.wire` is imported insert placeholder skeletons for `format`, `eq`, `hash`+`eql`, and `wire_decode`+`wire_encode` (`charmc fix` skips them).  A `Map` of linear values in a generated `deinit` is drained: `for (_, v) in m.drain() { v.deinit() } |> _.free_empty()` (D-2276).  **Refactor** (D-2278, D-2361): `match r { Ok(v) => v, Err(e) => return Err(.V(e)) }` (or direct `Err(e) => return Err(e)`, unambiguous `@from`, tail `Ok(v) => Ok(v)` as `Ok(r?)`, statement `Ok(_) => {}` as `r?`) becomes `?`.  Kinds `quickfix` and `refactor.rewrite`; VS Code shows the lightbulb. |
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
charmc/src/lsp/   (one .charmi module of each name; `charmc lsp` starts the server)
  server.py     dispatch, lifecycle, debounced diagnostics, capabilities
  jsonrpc.py    Content-Length framing, JSON-RPC messages and error codes
  documents.py  open documents, UTF-16 position <-> code point offset (LineIndex)
  analysis.py   runs the compiler stages on in-memory text
  index.py      symbol index: definitions, occurrences, scopes, expression types
  features.py   hover, definition, references, rename, symbols, completion, semantic tokens,
                formatting (format_document, format_range, line_edits)
```

* **Formatting (phase 5.2, decisions D-313).** `on_formatting` /
  `on_range_formatting` read the open document's text from the document
  store and call `features.format_document` / `format_range`, which run
  `fmt.format_source` (syntax only: lexer and parser, never resolve or
  sema) -- they never call `refresh`, so no analysis runs or is waited for
  (`Server.analysis_runs` counts the analyses, a test hook).  The edits are
  `difflib.SequenceMatcher` hunks over the lines of the document and of the
  output, each line a (content, ends with a line break) pair split with
  `documents._NEWLINE`; a hunk replaces whole lines, so a cursor or marker
  outside it survives, and VS Code gives the inserted `\n`s the document's
  own line endings.  Range formatting formats the whole document, finds
  where the touched items' tokens and comments went through
  `FormatResult.offset_map`, splices those whole lines into the document,
  and checks that the result parses `equiv.equivalent` with the same
  comments -- a subset of difflib's hunks over the whole file is not safe
  (it can match identical lines such as `}` or a sorted import that are
  different tokens).

* **Build cache.** charmc's server uses none today (12b's measurements,
  D-2010): every analysis (charmc/src/lsp/analysis.charmi, after the
  debounce, and before a request on a stale document) runs the whole front
  end -- parse, resolve, sema, lowering, the three CIR checkers and the call
  graph, with the test blocks, in stages (below) -- on the program, std included; it reads and
  writes no `obj` or `build` entry.  The text this section had (an `ast`
  namespace, `checkcache.lsp_session`, unpickled entries) described charmi0's
  Python server.  12b's `check` namespace (part C) and `ast` (part B) are to
  be read and written by the server too; an unsaved buffer's functions are
  checked and never stored.
* **Staged, cancellable analysis** (BC6, D-2970..D-2974).  An analysis is a sequence of steps
  (`analysis.Step`): the *front* (project, parse, resolve, sema, then the symbol index) and the *back*
  (lower, linearity, borrow, ranges, callgraph; or the range checks after sema errors).  A request on a stale
  document waits for the front only (`Goal.Front`) and is answered from it; the front-complete analysis is
  stored and the back continues from it as soon as the server is idle (its text is analyzed already); the
  diagnostics are published when the back has run.  Code actions need the whole pipeline (`Goal.Done`), and
  so does the escape summary in hover (D-1720), which appears once the back has run.  Between two steps
  `server.checkpoint` reads what stdin has: a request's analysis stops when the request is cancelled
  (`RequestCancelled`); a background analysis stops in its front when a `didChange` / `didClose` of
  its document waits, and after its front it is put aside for any waiting message (it continues later; no
  step is run twice).  A references search analyzes the other package files' fronts only.  With tracing on,
  each run logs `analysis: URI: STAGES -> OUTCOME` (`front`, `published`, `yielded`, `stopped: newer
  edit`, `stopped: request cancelled`); `CHARMI_LSP_PAUSE_BEFORE=STAGE` (`STAGE@request`) pauses the first
  such analysis before STAGE until input arrives, so tests/lsp/test_staged.py orders events, not time.
* **Threads.** A reader thread decodes frames from stdin into a queue (and
  records `$/cancelRequest` ids at once); the main thread handles messages in
  order and runs analyses. Only the main thread runs the compiler. Protocol
  output goes to a private duplicate of fd 1, and fd 1 / `sys.stdout` are
  redirected to stderr, so a stray `print` in the compiler cannot corrupt the
  stream.
* **Analysis** (`analysis.py`) calls the stage APIs of `docs/internals/index.md`
  (`parser.parse`, `resolve.resolve`, `sema.check`, `lower.lower_program`,
  `linearity.check_program`, `borrow.check_program`, `ranges.check_program`,
  `callgraph.check_program` -- P0201, phase 3d; its run-time roots and
  reachability, phase 4i, D-207, are the compiler's own, so the editor and
  `charmc check` report the same P0201 for the same entry)
  on a `SourceFile` built
  from the editor text (its path is the document's path, so its package's
  `charmi.toml` and source roots are found from it). The document is the
  root of the analysis; `is_entry_module` decides `resolve`'s `entry_main`
  (the package's entry module, or a file in no package), and the other open
  documents' texts are passed as `overlay`. The stop rules mirror
  `driver.compile_file_stages`; `tests/lsp/test_units.py` checks that the
  published diagnostics equal `charmc check`'s for every file in
  `tests/run`, `tests/reject` and `tests/test` (with `driver.Options.entry_main` as the
  server decides it).  Like `charmc check FILE`, the analysis checks the
  document's `test` blocks (`sema.TestMode([scope], False)`; phase 5a,
  decisions D-211), so diagnostics inside test bodies are published. For the editor features, resolve + sema
  still run after a syntax error, on the parser's recovered AST, into a scratch
  sink whose errors are not published (they would be cascades). Any Python
  exception in a stage (or a compiler module that fails to import because it is
  being edited) becomes an `I0001` diagnostic plus a log entry (with the
  innermost 100 frames of the traceback); a `RecursionError` is `I0102` with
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
  (`HLocalRef.local`, `HCall.func`, `HField`, struct literals/patterns).
  The `??` operators are recorded by the AST pass (`Index.coalesce_ops`,
  the token of each binary `??`) and typed by the HIR pass from the `HMatch`
  sema desugars them into, whose `match_span` is that token
  (`Index.coalesce_types`; phase 2.2, decisions D-111).  Pipelines (phase
  2.3, decisions D-133): the AST pass records every binary `|>`
  (`Index.pipe_ops`, with its operand spans in `pipe_parts`, `pipe_literal`
  for a literal left operand) and resolves each `_` of a right-hand side to
  its nearest pipeline (`Index.topic_refs`; a stack of open pipelines,
  emptied inside closure bodies and functions, and never the `_ = e`
  discard, a wildcard pattern or an unnamed parameter); the HIR pass types
  them from the `HBlock` sema desugars a pipeline into, whose `end_span`
  is the `|>` and whose first `let` binds the hidden `HLocal` with `topic`
  (`Index.pipe_types`), which has no def of its own, and a constant topic
  (a literal, or a constant such as `C` or `(1 + 2)` that sema folds to
  one) from `HProgram.literal_topics` (`Index.pipe_constants`: its type and
  value, since such a pipeline leaves no block and its `_`s are often
  folded away; decisions D-134).
  Generics (phase 4b, decisions D-147, D-152): a generic has one HIR
  function per instance (and a pre-check function when it is `pub`); the
  linker links one body per declaration -- the pre-check function when
  there is one, else the first instance (`Index.body_instance`, for the
  "in instance" note) -- so `expr_types` holds one entry per span; the
  instances of each declaration (`Index.instances_of`) and the types made
  by type-constructor calls (`HProgram.type_calls`, `Index.type_calls`)
  feed the hovers.  A `struct` / `enum` expression in a body (a type
  constructor's result) is an anonymous type def named after the
  constructor whose fields and fns are members (`AstIndexer.anon_type_def`,
  `member_fn_def`), so `List(u8).push(..)` and `self.len` resolve to the
  constructor's body, and its fns see the constructor's parameters; its
  associated constants are members too, linked to their uses by
  `HProgram.member_uses` (`Box(u8).K`: hover and definition; decisions
  D-153).  One def serves every type a `struct` expression made: its field
  types are those of the type whose member body is linked there (that type
  is linked first), and a member body of a constructed type says "in
  instance `Box(u8).get`".  L0006,
  T0304 and the instance notes need no stage of their own: the pre-check
  rides on sema, lowering and the two CIR checkers, which the analysis
  already runs (`driver.OBLIGATION_CODES` includes L0006).
  Reflection and the comptime constructs (phase 4c, decisions D-154..D-160):
  the AST pass records every `@name(...)` call (`Index.ast_builtins`);
  the HIR pass copies `HProgram.reflect_uses` (`Index.reflect_members`:
  each member name -> the type, member and value text sema found),
  `this_uses` (`Index.this_types`) and `compile_errors`
  (`Index.compile_errors`).  An unrolled `comptime for` (`hir.HUnrolled`)
  holds one copy of its body per iteration: every copy is walked (so
  `expr_types` has one entry per iteration for a span) and
  `HirLinker.visit_unrolled` keeps the distinct types per span in
  iteration order (`Index.unrolled_types`); a local's def collects the
  types of its per-iteration `HLocal`s (`Def.hir_types`), and the loop
  pattern's names get their element type and the iteration labels from
  `HUnrolled.bindings` / `labels` (`Def.unroll_labels`, D-161).  An untaken `comptime if`
  branch has no HIR (phase 4i, decisions D-208; amends D-160): the AST pass
  indexes its names and declares its locals, and sema resolves them and
  lists each use in `HProgram.untaken_uses` (the span, the symbol or local
  it names, its definition's span); `HirLinker.link_untaken` links each to
  its def -- an item through `AstIndexer.symbol_def` (another module's: an
  external def), a local by its declaration's span -- as an authoritative
  occurrence and records the span in `Index.untaken_spans`, so definition,
  references, highlight, rename (a local or item used only there, a local
  declared there) and semantic tokens include them, and hover says "not
  type-checked".  A use another instance type-checks (it takes the
  branch: `HProgram.untaken_checked`, D-209) is linked the same way but
  not put in `untaken_spans`, and a span HIR already linked keeps that
  occurrence, so its hover shows checked code whichever instance's body
  the index linked.  Names after a member of a value or type have no type
  there and stay unlinked by sema.  The N0001 / N0101 / N0204 resolution
  finds there are published like every diagnostic, with the same (code,
  span) as `charmc check`.
  `@embed_file` (phase 4d, decisions D-167): `analysis.analyze` passes
  sema an `embed.EmbedSession` over the server's `embed.FileCache`
  (`analysis.new_file_cache`) and keeps the real paths it asked for in
  `Analysis.embedded`, which `DocState.loaded` / `DocState.embeds` and
  `Server.watch_embedded` use; the HIR pass copies `HProgram.embed_uses`
  (`Index.embed_uses`: the call -> its type, printed and real path), and
  `Index.embed_path_at` finds the path literal under the cursor.  A
  document whose URI is not a `file:` URI (`documents.is_unsaved_path`)
  goes in `EmbedSession.unsaved`; `Server.watch_pattern` /
  `broadly_watched` handle names a glob cannot spell (D-169).  Since phase
  4i (D-206) a path is confined to the package directory, so an embedded
  file may lie outside every source root (`data/` beside `src/`, or
  `charmi.toml` itself): `Server.watch_embedded` registers it like any
  other, a `RelativePattern` whose base is the file's own directory, and
  `DocState.loaded` / `Server.on_watched_files` re-check the documents
  that embed it.
  Interfaces (phase 4g, decisions D-194): `AstIndexer.declare_const`
  makes an interface a def of kind "interface" whose member defs are its
  methods, default methods and constants (a required constant's
  `ConstDecl.value` is None); the "type" job walks its embedding list (so
  `Reader` there is a reference) and records the embedded interfaces'
  defs (`Def.embed_defs`), whose members `Index.member_lookup` and
  `all_members` (table order) treat as its own; a `comptime W: Writer`
  parameter's def gets `constraint`, which `as_type_def` returns for `W`,
  so `w.write` and `W.BUFFERED` resolve to the interface member.  The HIR
  linker reaches the member def from the stubs a definition check calls
  and from default-method instances, whose `HFunction.span` is the
  member's declaration.
  `quote` (phase 4e, decisions D-178): the AST pass walks a splice's path
  (`ast.QuoteSplice.expr`, ordinary AST) like any expression, so `$cond`
  is an occurrence of `cond` (definition, hover, references, highlight,
  semantic tokens, and renaming `cond` renames `$cond`), while a literal
  quote token (`ast.QuoteTok.tok`, a lexer token, not an AST node) gets
  neither occurrences nor semantic tokens; 4f keeps expansion-created spans
  out of the index.  The HIR pass also walks `HProgram.comptime_fns`
  (comptime-only functions and the instances of comptime-only templates,
  decisions D-179), so a field used in such a body -- `$fs.name` in a
  repetition, `f.name` in a `for` over a comptime slice -- is a reference
  of the field (rename, go to definition).
  `AstIndexer.module_of_expr` applies the full-module-path rule
  (`std.meta.lit` after `import std.meta`, `resolve.import_by_path`).
  M0004 and the errors found when comptime code runs (a repetition over
  slices of different lengths) are published like every diagnostic, at
  their ranges inside the quote.
  Across modules (phase 2.1): each index belongs to one module (`Index.path`,
  `Index.scope`); a name that resolves -- through the resolve scope's
  imports (`resolve.lookup_unqualified`, `m.x`) or the HIR (calls and fields
  of another module) -- to another module's item gets an *external* `Def`
  (`Def.path` is that file, keyed by its name range there); an `import`
  def's `target` is the module or item it names, and the uses of an
  import without alias are occurrences of the target itself, so references
  find them in every module. `ProgramIndex` builds the index of every other
  module of the same analysis on demand (`index_for`), for hover and
  definition of external defs and for references (`def_key` = file + name
  range + name identifies a def across indexes; the name tells apart the
  items one module-level macro call generates, which share its range,
  decisions D-190). Both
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
uv run python tests/run_lsp.py      # each module in parallel (CHARMI_LSP_JOBS); what ./ci.sh runs
uv run python -m unittest discover -s tests/lsp -t .   # the same tests in one process
```

* `tests/lsp/test_features.py` `StdHeapTest` (phase 5b): hover shows
  `[]mut u8` and std.heap's / std.mem's signatures with their `///` docs,
  definition jumps into `std/heap.charmi` (`heap.page`, `Arena.init`).
  Completion after `mem.` / `heap.` lists only `pub` items (`test_completion_after_mem_and_heap`).
* `StdDocsHoverTest` (phase 5h): hover and definition on `mem.Deinit` (at
  `T.satisfies(mem.Deinit)` in a user generic, and at `Deinit` after
  `import std.mem.Deinit`) show `fn deinit(self: Self) void` with the `///`
  text; on `Allocator.alloc` (`a.alloc(u32, 4)` on a local `a: mem.Allocator`
  and `mem.Allocator.alloc`) they show the signature with `comptime T: type`
  and the `///` text.  Definition lands on the declaration's line in
  `std/mem.charmi` (found by searching the file).

* `NetEventFeatureTest` (phase 6c): a program over std.net and std.event
  opens with no diagnostics; hover of `env.net()`, `TcpListener.bind`,
  `SocketAddr.parse`, `p.register(..)`, `p.poll(..)` and the locals;
  completion after `env.`, `net.` and `event.` (only `pub` items).

* `ThreadSyncFeatureTest` (phase 6d): a program over std.thread and std.sync
  opens with no diagnostics; hover of `Raw.send`, `u32.sync`, `F.result`,
  `thread.spawn` (its instance) and `sync.fence`; completion after
  `thread.`, `sync.` and a type's `.`; `send` / `sync` / `result` are
  property tokens.

* `tests/lsp/test_env.py` (phase 5f): no diagnostics for `pub fn main(env:
  Env) !void` and Env / Allocator tests; hover and definition of `Env`
  (std/env.charmi); a test parameter's hover and definition; completion
  after `env.` and `caps.`.
* `tests/lsp/test_protocol.py` — base protocol against the server as a
  subprocess: capabilities, framing with partial reads and several messages per
  write, byte-counted `Content-Length` with multi-byte text, invalid JSON,
  unknown methods/notifications, cancellation, shutdown/exit statuses, stdin EOF,
  `launch.py` from another directory, `--version`.
* `tests/lsp/test_features.py` — features end to end over JSON-RPC:
  diagnostics with codes, ranges and related information (L0001, S0001, N0001),
  UTF-16 positions after an emoji, incremental edits, debounce coalescing,
  hover, definition, references, highlights, rename (applied and re-checked),
  symbols (hierarchical and flat, every item kind), completion (scope and after
  `.`), semantic tokens, partially broken files, a typing simulation, and an
  injected compiler crash (`CHARMI_LSP_INJECT_FAULT=<stage>`) that must yield
  `I0001` while definition/hover/completion keep answering from the AST.
* `tests/lsp/test_packages.py` — a package on disk (`charmi.toml` + `src/`):
  definition, hover and references across modules (also into a module the
  document does not import), the refused rename of another module's item,
  completion after `import` (packages, modules, items, `*`; only the items
  visible to the document, D-109), no T0501 for a
  non-entry module's `main`, N0202 for a wrong `package` line, and an
  unsaved edit of an open imported module re-checking (and being seen by)
  the importer; `EmbedPackageTest` (phase 4d; phase 4i, D-206): C0201 for
  a path leaving the package in a library module (the same (code, span) as
  `charmc check`), the `client/registerCapability` of the embedded files,
  a change on disk re-checking exactly the document that embeds the file
  (read from disk even while the file is open with other text), and
  `data/` beside `src/` (`test_data_beside_src`: no C0201, its watcher based
  at `data/`, hover and definition of the file, a change on disk
  re-checking); `EmbedGlobTest` (D-169): a file named `t[1].txt` is watched
  through `*` (or `DIR/**`), a change of it re-checks, one of `t1.txt` does
  not.
* `tests/lsp/test_units.py` — in-process: `LineIndex` (surrogate pairs, `\r\n`,
  clamping), framing over a trickling stream, same diagnostics as `charmc
  check` over the whole corpus, index sanity over the corpus, unknown AST/HIR
  node classes, and the `??` / `|>` / topic `_` hovers, definitions,
  highlights and semantic tokens (`CoalesceTest`, `PipeOperatorTest`);
  generics (`GenericsTest`, phase 4b): one expression type per span in a
  generic's body, the generic, instance, pre-check and constructed-type
  hovers, definitions of members of constructed types, `typeParameter`
  tokens, and L0006 published like `charmc check`; fields and associated
  constants of constructed types (`ConstructedMemberTest`, D-153).
  Phase 4c's features over JSON-RPC are `ReflectionFeatureTest` in
  `test_features.py`: reflection-member, `@This()`, `@compile_error` and
  unrolled-body hovers, completion of reflection members (hidden ones left
  out) and of the new builtins, their semantic tokens, C0005's instance note
  as related information (and the N0001 of its untaken branch), and an
  untaken `comptime if` branch (phase 4i, D-208: definition, references,
  highlight and rename across a taken and an untaken branch, a local
  declared there renamed within it, an item used only there, semantic
  tokens, the "not type-checked" hover); `UntakenComptimeTest` in
  `test_comptime.py`: a branch inside an unrolled `comptime for` and a `pub`
  generic's untaken `else` (each N0001 once, without notes; names linked);
  `CheckedElsewhereTest` there: a branch one instance takes and another
  does not hovers without the untaken note in either instance order, and
  references and rename edit each name once (D-209);
  `UntakenTypingTest` in `test_robustness.py`: every prefix of an untaken
  branch being typed analyzes without I0001 or a hang;
  `EmbedFeatureTest` (phase 4d): C0201 at the literal, the `@embed_file`
  hover (`&[8]u8`, the file), definition on the path literal, completion.
  Phase 4e: `QuoteIndexTest` in `test_units.py` (splices as references,
  rename through `$cond` and a repetition's root, no index entries or
  semantic tokens for literal quote tokens, hovers of the built-in types
  and of `std.meta.lit`, types inside macro functions, completion on
  `Tokens` and of `AstKind`s) and `QuoteFeatureTest` in `test_features.py`
  (M0004 found when checking and when evaluating, published inside the
  quote; definition on a splice).
  Phase 4f (decisions D-189): `tests/lsp/test_macros.py` -- M0001 and an
  error inside an expansion published at the call with the expansion label
  as related information; hover, definition and references on the caller's
  tokens inside `Ast(K)` arguments, none on tokens a `quote` made; hover on
  a macro call (signature and expansion); generated items as document
  symbols at the call; rename refused for a name in a raw `Tokens`
  argument; the same diagnostics as `charmc check` on every macro corpus
  file; and the index over randomly mutated macro files without errors.
  Phase 4h (decisions D-204): `DynViewTest` in `test_units.py` (names in
  `dyn I` / `dyn I(e)` are references, members through a view, which
  bindings are mutable or shared views, the conversions and member uses
  linked from `HProgram.view_uses`) and `DynViewFeatureTest` /
  `DynViewDiagnosticsTest` in `test_features.py` (hovers on a conversion and
  on a call through a view, definition of a default method called through
  one, completion of what a `dyn I` / `dyn &I` can use, `dyn` completed as a
  keyword and never renamed, a published T0303 with its receiver label);
  `DynViewReviewTest` in `test_units.py` (decisions D-205: completion
  through a view field or call result, hover on a call through an indexed
  view, mutable vs shared views in the conversion hover).
  Phase 5c (decisions D-235..D-238): `LinearDynTest` in `test_units.py`
  (names inside `linear dyn` types and conversions, the recorded
  conversions and consuming calls, `view_of` is "linear");
  `LinearDynFeatureTest` / `LinearDynDiagnosticsTest` in
  `test_features.py` (hover on a conversion and a consuming call,
  completion of every member with the consuming ones marked, std.io's docs
  and definition into std/io.charmi, a published T0303 and L0001).
  Phase 5e (decisions D-248, D-249, D-252): `StrFmtFeatureTest` in
  `test_features.py` (hover on `@type_of(e)` and on a `fmt`
  call with its placeholders and argument types; fmt's C0005 published at
  the call with the expansion label as related information) and the
  `type_of` completion in `test_features.py`; `StrFmtHelperTest` in
  `test_units.py` (the placeholder reading and string unescaping).
* `tests/lsp/test_satisfies.py` — phase 5.1c (decisions D-292..D-294) over
  JSON-RPC: a failed `@satisfies` published as T0301 at the attribute's
  argument; hover on a type lists "satisfies (declared): `Writer`";
  definition, references, rename and the semantic token reach the
  attribute's argument; a macro's variadic parameter hovers as
  `comptime xs: ..Ast(.Expr)`; a variadic `fmt` call shows its
  placeholders' argument types and its arguments hover with their types.
* `tests/lsp/test_packages.py` `CompressFeatureTest` — phase 6e (decisions
  D-361..D-366): hover on `zlib.decompress` shows its `///` docs and definition
  opens std/compress/zlib.charmi, completion after `import std.compress.` lists
  the five modules, and opening each std/compress file publishes nothing.
* `tests/lsp/test_features.py` `CryptoFeatureTest` — phase 6f (decisions
  D-368..D-374): hover on `env.random()`, `crypto.ct.eq`, `c.update(` and
  `g.open(`; completion after `env.`, `import std.crypto.`, `crypto.`
  (re-exported modules), `ct.` (no `secure_zero`) and `random.` (no
  `make_random`); opening each std/crypto file publishes nothing.
* `tests/lsp/test_features.py` `JsonFeatureTest` — phase 6g (decisions
  D-376..D-381): the C0005 of an unencodable field with the field path in its
  related information; hover on `json.encode` and `.get(`; completion after
  `import std.json.` and `json.`; opening each std/json file publishes nothing.
* `tests/lsp/test_features.py` `FiberFeatureTest` — phase 6i (decisions
  D-391..D-400): a program running a fiber has no diagnostics; hover on
  `s.spawn(`, `fiber.yield_now` and `Scheduler.init`; completion after
  `fiber.` (no `switch`, `tls_slot`, `Context`, `State`, `drive`, `park`)
  and after a scheduler value.
* `tests/lsp/test_math_hash.py` — phase 5g (decisions D-267..D-269, D-273)
  over JSON-RPC: hover on `math.isqrt`, `float.sqrt` and a hasher's `update`
  shows the `///` docs, definition opens std/math.charmi and
  std/hash/crc32.charmi, completion after `import std.` (`math`, `hash`) and
  `import std.hash.` (the four modules), after `f64.` (the five float
  constants and `try_from` / `round_from`, not `MIN` / `BITS`), after `u32.`
  and after numeric values (`bit_cast`, `truncate`, `checked_add`, ...), hover
  on a float member and on `bit_cast` / `try_from`, and no diagnostics for
  any std/math or std/hash file.
* `tests/lsp/test_targets.py` — phase 6h (decisions D-389) over JSON-RPC: the host default and a configured
  `aarch64-apple-darwin` target (hover values, per-OS L0001), a bad triple ignored, completion after `target.`, the
  per-OS std.sys modules open clean.
* `tests/lsp/test_simd.py` — phase 5.3 (decisions D-319, D-324) over JSON-RPC:
  no diagnostics for a program using vectors, std.simd, std.arch and std.target;
  hover on `Vector` (and not on a user's `Vector`), a vector local, a method
  (`reduce_add`), an associated function (`splat`) and `T.lanes`; completion
  after a float vector; std/simd.charmi opens clean.
* `tests/lsp/test_errdefer.py` — phase 5.1 (decisions D-290) over JSON-RPC:
  no diagnostics for a program with errdefers, hover on the `errdefer`
  keyword (when it runs, the values it names or "names no linear value"),
  hover and definition inside its call, `errdefer` as a keyword completion,
  and no semantic token on the keyword.
* `tests/lsp/test_testing.py` — phase 5a (decisions D-218) over JSON-RPC:
  diagnostics inside test bodies (L0001 at a `?` with a live linear local),
  hover on a test (name, error set, docs) and inside one, definition into
  std/testing.charmi, completion after `testing.` (the API with its docs,
  no private runner function) and of the new reflection members after
  `u32.` / `T.`, the `codeLensProvider` capability and the "Run all tests"
  / "Run test" lenses, document symbols of tests.
* `tests/lsp/test_robustness.py` — hostile input and scale: malformed header
  blocks, too many/over-long header lines and too-short `Content-Length`
  (resynchronization), a `null` body, deeply nested JSON, malformed positions
  and content changes (`InvalidParams`, no tracebacks), absurd and non-finite
  `diagnosticsDelayMs`, no work after `shutdown`, which documents a save
  re-analyzes, a 134 KB one-line program (symbols, semantic tokens,
  highlights, references and rename in well under a second each), rename
  with 12000 occurrences, a 2000-term operator chain in the index, I0102 from a
  real 100000-frame `RecursionError` (`CHARMI_LSP_INJECT_FAULT=<stage>:recursion`)
  with short notes and logs, rename conflicts and meaning-preserving renames,
  and the refusal to rename extern functions and `main`; `@embed_file` of a
  FIFO, a directory, an unreadable file and a 16 MiB + 1 byte file
  (`EmbedRobustnessTest`: C0201 / I0102, no hang, no crash), and a 4 MiB
  embedded file read once over five analyses, a cached file made
  unreadable (C0201, as `charmc check`) and an `untitled:` document
  (C0201, not the server's working directory; `EmbedCacheTest`, D-169).

* `tests/lsp/test_formatting.py` (phase 5.2): the formatting capabilities
  are advertised (no on-type formatting); applying the edits gives exactly
  `charmc fmt`'s output for every `examples/` file; edits are minimal (a
  one-line change in a 40-function file is one edit on that line) and
  ordered; a CRLF document (`[]` when only line endings differ), astral
  characters above an edit, range formatting that touches nothing outside
  its grown range and keeps every import of a run exactly once, `null` with
  a log line for syntax errors and a lone `\r`, a `didChange` then
  `formatting` (the new text), cancellation, ignored `FormattingOptions`, and
  `Server.analysis_runs` unchanged by formatting (the request never analyzes).

`tests/lsp/lsp_client.py` is the small LSP client the tests use; it is also a
handy way to poke the server by hand.

## Limitations

* **Positions.** charmc's spans are byte offsets; the server converts them to UTF-16 positions per line
  (D-1452).  Diagnostics carry `"source": "charmc"`, and `serverInfo` is `charmc-lsp` with charmc's version.
* Rename stays within the current document (renaming a `pub` item does not
  update other files that use it, an item of another module is refused, and
  the rename conflict check only sees this file); diagnostics whose primary
  span lies in another file (an imported module's syntax error, an N0205) are
  shown at the top of the document with the real location in
  `relatedInformation`. References outside the analysis cover the package's
  own source roots, not `[source] path` or `-I` roots.  Each such file is a
  separate analysis (with its imports), so the request is bounded (D-2580..
  D-2582): a file whose text never spells the name as a whole identifier is
  not analyzed (a def whose name is not a plain identifier, such as a module,
  disables this prefilter), an open document whose analysis is current
  (re-analyzed since its last edit) reuses it, and at most
  `maxReferenceFiles` (default 32) files are analyzed; the files over the
  bound are left out and a warning (`references: partial result: N files
  that mention ...`) is logged.  Each analyzed file's reference index is kept
  across requests (LR1, D-2960..D-2962): a second request while the package is
  unchanged analyzes nothing.  The kept indexes are dropped when a document is
  opened, edited, saved or closed, on `workspace/didChangeWatchedFiles`, and
  when a request finds any of the package's files (paths or texts) changed.
  With tracing on, every request logs `references: \`name\`: F other package
  files, C mention it, A analyzed, R reused, S skipped, K cached`
  (tests/lsp/test_references_bound.py counts these).
* Member completion and AST-level member resolution know the types of
  annotated bindings, struct literals and call results with declared return
  types; anything else needs sema's HIR (available whenever sema did not crash).
* The compiler runs in the server process; a compiler bug that loops forever
  would hang the server (restart it with *Charmi: Restart Language Server*).
* Macros (phase 4f, decisions D-189): code a macro's `quote` made has no
  occurrences, hover types or rename edits (its spans are the call's, with
  an expansion link the index skips); hover on the macro's callee shows the
  signature and the expansion's text instead.  A raw `Tokens` argument is
  tokens, not code: names in it are not references, so renaming a name that
  occurs in one is refused.  An item generated under a macro-made name is a
  document symbol at the call and cannot be renamed.

* Formatting (phase 5.2, decisions D-313): there is no on-type formatting
  (reformatting a statement as its `}` is typed surprises, and
  language-configuration.json already indents); `FormattingOptions` are
  ignored (one style, no options); range formatting works on whole
  top-level items, so formatting a selection inside a function formats the
  whole function.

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

The server is started as `charmc lsp` in `${workspaceFolder}`: `charmc` is found
on `PATH`, else in `~/.local/bin`, else as the newest build of the charmi checkout
around the workspace (`build/dev/charmc`, `build/charmc/<hash>/charmc`; D-1458).
Override with `charmi.server.command` / `charmi.server.args` / `charmi.server.cwd` /
`charmi.server.env`, disable with `charmi.server.enable`, and trace the JSON-RPC
traffic with `charmi.trace.server` (`off` / `messages` / `verbose`). *Charmi:
Restart Language Server* restarts it (so does changing a `charmi.server.*`
setting).  `charmi.fmtPlugins.enable` (default on) shows the package's fmt plugin
findings (source `charmi-fmt`, docs/tooling.md "fmt plugins"); off, the server is
initialized with `fmtPlugins: false` and publishes none.

Without a native charmi (the default command finds nothing), the extension runs
its bundled server (decisions D-2110 .. D-2113, D-2460 .. D-2464): this charmc
built for wasm32-wasi by the wasm seed's recipe when the `.vsix` is packaged
(`bun run bundle-server`, `editors/vscode/scripts/bundle_server.py`;
`dist/server/charmc.wasm` + `std` + `version.json`), run by VS Code's own Node
through `node:wasi` (`dist/wasm-host.js`, preopening `/` on POSIX and every
available drive `/c`, `/d`, ... on Windows; `uriConverters` and
`normalize_wasi_drive` map `file:///c%3A/...` / `file:///c:/...` URIs to and
from `/c/...`). On `vscode.dev` / `github.dev`, `dist/web.js` runs the same
`charmc.wasm` through `@vscode/wasm-wasi` + `@vscode/wasm-wasi-lsp` with the
workspace mounted at `/workspace` (or `/workspaces/<name>`) and `std` at `/std`.
It is check only and 1.2-1.5x slower than native -O2 (the numbers are in
D-2110); the status item says *Charmi (bundled, check only)* with "install
charmi for full speed and matching diagnostics", and the *Run test* / *Run bench*
/ audit lenses are labelled `(needs a native charmi)`. `charmi.server.bundled`
(`fallback` / `always` / `never`) controls it; an explicit `charmi.server.command`
is never replaced. Under WASI the server skips the client-process check (no
`kill`; the host ends when the client closes stdin), declares `poll`'s `nfds_t`
as `usize` (32 bits on wasm32), and under wasm32 frees a document's old analysis
before building the new one (4 GiB in all). `tools/master_ci.sh` publishes a
prebuilt `.vsix` on each green `master` run, and `ci.sh`'s `vscode` stage
unpacks the seed with `--from-seed` so `wasm-server.test.ts` runs in gates. The
extension spawns the server process itself and does not wait for its handshake:
a server that never answers `initialize` is killed after 2 seconds when the
server is restarted, its settings change, or the window closes.

Extension tests (Bun): `cd editors/vscode && bun run test` runs the grammar
scope assertions (`vscode-tmgrammar-test`), the spec-example snapshots, a
cross-check of the grammar against charmc's lexer (`check --emit-tokens`), the TypeScript type check,
the bundle, and `bun test` over the client (including an end-to-end run against
this server with the default settings).

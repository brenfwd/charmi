## 11. Roadmap after Checkpoint 1

Phases run in order; each ends with its tests green. Phase 6 is the "real-world capability" bar (sockets, threads, files, compression, crypto, C interop), and Phase 6.1 tests it with an example application; phase 8 is self-hosting.

### Phase 2: Full core language

- [x] All integer widths, `f32`/`f64`, `bool` ops, `char`/byte literals, `never` type.
- [x] Enums with payloads, `match` with exhaustiveness checking, nested patterns, `let` destructuring of tuples/structs/enums.
- [x] Tuples, fixed arrays `[N]T`, slices `[]T`, raw pointers and `unsafe` blocks/functions (7.1).
- [x] `?T` and `E!T` sugar over built-in `Option`/`Result`; `?` operator; explicit error enums (inferred sets come in phase 3).
- [x] `for x in` over arrays, slices, and integer ranges `a..b`.
- [x] `defer` (free-only, `L0201`).
- [x] Multiple files and `import`; `pub` visibility; `L0103` across modules; `pub destructure`.
- [x] Closures with explicit captures, linear closures, `L0105` (3.3).
- [x] Full borrow checker with liveness (4.4), view types, `B0101`, `B0102`.
- [x] DWARF debug info; `-O2`.

### Phase 2.1: Java-style packages and imports

Runs after Phase 2 and replaces its file-relative imports with the package system of 7.6.

- [x] Source roots: find `charmi.toml` by walking up from the input file, honor `[source] roots`, fall back to the input file's directory; `std.*` resolves in the stdlib root.
- [x] Module paths from directories; optional `package a.b` line checked against the directory (`N0202`); `package` becomes a keyword.
- [x] Absolute imports: module, `as` alias, single item, `.*` on a module, `.*` on a package; relative `./`/`../` imports and `mod.charmi` removed, with an error that suggests the absolute path.
- [x] Java conflict rules: duplicate single-item imports and import-vs-declaration clashes (`N0203`), single-item imports shadow on-demand ones, ambiguous on-demand names reported where used (`N0204`).
- [x] `pub(package)` visibility and `pub(package) destructure` (L0103 across the package).
- [x] Import cycles accepted; constant-evaluation cycles still `T0002`.
- [x] `charmc build|run|check` with no file builds the package's `main` module; `main = "..."` override in `charmi.toml`.
- [x] Multi-module test packages under `tests/run/` and `tests/reject/` for every import form and error; Phase 2 relative-import tests migrated.
- [x] Language server: definition, hover and references across modules; completion of module paths after `import`.
- [x] VS Code grammar: `package` keyword, import paths, `.*`.
- [x] Search path: `[source] path` entries and repeatable `-I DIR` / `--path DIR` roots, searched after the package's own roots and before dependencies and `std`; first root wins, warning `N0205` for a shadowed module.

### Phase 2.2: The `??` operator

Runs after Phase 2.1 and adds the option-default operator of 5.1.

- [x] Lexer: `??` as one token; parser: precedence level 12 (below `or`), right-associative; double propagation written `(x?)?`.
- [x] Sema: `?T ?? T`, `?T ?? ?T` and `?T ?? never`, with the usual coercions on the right-hand side; a type error for `E!T` and non-option left operands (code recorded in `docs/decisions.md`).
- [x] Lowering: lazy right-hand side as a branch plus join, `merge_span` at the `??` token; linearity: the left operand is moved when `T` is linear, and disagreeing consumption in the right-hand side is `L0002` at `??`.
- [x] Run and reject tests; `examples/` updated where `??` simplifies code; language-server and VS Code grammar support for the token.

### Phase 2.3: The pipeline operator

Runs after Phase 3 and adds the Hack-style pipeline of section 2 (Pipelines).

- [x] Lexer: `|>` as one token; parser: precedence level 13 (looser than `??`, tighter than `..`), left-associative; a leading `|>` on a new line continues the expression.
- [x] `_` topic references in the right-hand side (nearest enclosing pipeline); errors for a right-hand side without `_`, for `_` outside a pipeline (except `_ = e` and patterns), and for `_` inside a closure body.
- [x] Lowering through a hidden local, so linearity, borrows, range analysis and `?` apply unchanged.
- [x] Run and reject tests; `examples/` updated where pipelines read better; language-server and VS Code grammar support for `|>` and the placeholder.

### Phase 3: No-panic guarantees

- [x] Range analysis on CIR (5.2): intervals, branch narrowing, loop widening, `Range(T, lo, hi)` types.
- [x] Overflow obligations `P0101`; wrapping/checked/saturating ops; `nsw`/`nuw` emission when proven.
- [x] Division `P0102`/`P0103`, shifts `P0104`, indexing `P0001`, slicing rules (5.3).
- [x] `as` restricted to lossless; `try_from`, `truncate`.
- [x] Call graph, recursion rejection `P0201`, `@recursive(max_depth)` with stack-limit prologue.
- [x] Stack-size section parsing and per-entry stack bounds `P0202`.
- [x] Inferred error sets `!T`.
- [x] Remove any remaining runtime traps from codegen; add a test that greps emitted IR for `llvm.trap`/`unreachable` reachable from safe code.

### Phase 4: Comptime and macros

- [x] Comptime interpreter over typed IR: integers, structs, slices, control flow, comptime allocator, eval quota `C0002`.
- [x] `type` as a value; type constructors; memoized monomorphization.
- [x] Reflection (3.2), `comptime if`, `comptime for`, `@compile_error`, `@This`.
- [x] Generic linear pre-check `L0006` (6.2).
- [x] `Tokens`, `Ast(K)`, `quote` with `$` splices and repetition (6.4).
- [x] Raw brace-group arguments: lexing, depth counting, `\{` `\}` `\\` escapes, strings/comments not counted, trailing brace argument; `M0001`, `M0002`.
- [x] Splicing in expression, statement, item, and type positions; hygiene; recursion limit `M0003`; `@compile_error_at`.
- [x] `@embed_file("path")` (6.1): compiler-side read into a `&[N]u8` constant usable in comptime code; string-literal path relative to the calling file and confined to the package; `C0201` for missing, unreadable or escaping paths; embedded files recorded as build inputs (`charmc build --emit-deps PATH`); tests include a comptime parser over an embedded table.
- [x] Interfaces (3.5): `interface { ... }` declarations with method signatures, embedding, default methods and associated constants; structural satisfaction with `T0301` at the constraint site; `comptime T: I` constraints with bodies checked at the definition (`T0302`); `T.satisfies(I)` in reflection.
- [x] `dyn I` (3.5): view types made by `dyn I(&x)` / `dyn I(&mut x)` with static function tables, upcasts to embedded interfaces, `T0303` for methods not callable through the receiver, borrow-checked as views (4.4).
- [x] Tests: the 6.4 examples, nested-brace and escaped-brace cases, unterminated group, hygiene capture cases.

### Phase 5: Standard library, part 1

- [x] `std.mem`, `std.heap` (page, Arena, Gpa, FixedBuffer), `Box(T)`, `std.mem.Deinit` / `disposable` / `dispose`.
- [x] `std.collections`: `List`, `Map`, `Set`, `Deque`, `Slab`, `PriorityQueue`, with linear-aware APIs (`drain`, `remove` returning values), plain / `try_` ownership pairs, `deinit` of disposable elements, sort, `Map.entry`.
- [x] `std.str`: `String`, UTF-8 validation, comptime-checked `fmt`.
- [x] `Env` capability (7.3), `std.io`, `std.fs`, `std.process`, `std.time`.
- [x] `std.testing` with `test` blocks and `charmc test`; tests check for leaks automatically.
- [x] `std.math`, `std.hash` (SipHash, FxHash, CRC32; the SHA/MD5 hashes moved to `std.crypto`).
- [x] `linear dyn I` (3.5) owning a `Box(T)`, consumed exactly once through one of the interface's `self: Self` methods; `std.io` `Reader`/`Writer` and `Allocator` expressed as interfaces.

### Phase 5.1: Linear-aware `errdefer`

Runs after Phase 5. Removes the owner/worker split that `?` forces today in any function owning a live linear value (4.7).

- [x] `errdefer <call>`: an explicit call that runs only on the error exits of its scope (`?`, `return Err(..)`), counted by the linearity checker as the consumption of the values it names on those paths; normal exits still consume them explicitly. Rules for moves out of the named values, loops, nesting with `defer` (`L0201`), hand-back errors (`try_push`) and inferred error sets, with codes recorded in `docs/decisions.md`.
- [x] An unused free `E!T` in statement position is warning `T0905` unless written `_ = e`, so a bare `xs.push(1)` cannot ignore `AllocError` silently.
- [x] Standard library and `examples/` simplified where the split existed only for `?`; run and reject tests; language-server and VS Code grammar support.

### Phase 5.1c: `@satisfies` and variadic `fmt`

Runs after Phase 5.1 and 5.1b (`T0905`) and before Phase 5.2, whose formatter lays out the new attribute and the variadic calls, and 5.3 (user decisions 2026-11-01).

- [x] `@satisfies(I1, I2, ..)` on a `struct` or `enum` type expression (3.5): checked once at the definition, or once per instance of a type function with interface arguments that may use its comptime parameters; `T0301` at the attribute with one note per member, reported once; satisfaction stays structural. Codes recorded in `docs/decisions.md`.
- [x] Every std type documented as satisfying an interface declares it with `@satisfies`; an example and reject tests; language-server hover and diagnostics and VS Code grammar support.
- [x] Variadic macro parameters `comptime args: ..Ast(.Expr)` / `..Tokens` (6.4), and `fmt` written with one: `fmt("the child said: {} ({} bytes)", Str.from_utf8(said)?, said.len)`, with its expansion, checks and output unchanged.
- [x] The anonymous tuple syntax `.{...}` is removed: a parse error with a help naming `(a, b)` and the variadic call, and every use in `std/`, `examples/`, `tests/`, `editors/` and the docs rewritten.

### Phase 5.2: Formatter

Runs after Phase 5.1 and 5.1c, the last 5.x step before 5.3 (moved here from Phase 7, user decision 2026-10-31), so the standard library and `examples/` are formatted once their Phase 5 shape has settled.

- [x] `charmc fmt [FILE|DIR...]` (`--check`, stdin to stdout): one canonical, opinionated style with no configuration, in the manner of `rustfmt` and `gofmt`; the rules (indentation, line width, breaking and alignment, blank lines, trailing commas, imports) are recorded in `docs/decisions.md`.
- [x] Every comment and doc comment is kept, raw brace-group macro arguments (6.4) are left byte for byte, output is idempotent, and the parse tree is unchanged (checked by a round-trip test over every `.charmi` file in the repository); a file that does not parse is reported and left untouched.
- [x] Language server `textDocument/formatting` and range formatting, so the VS Code extension formats on demand and on save with no extra setup.
- [x] `std/`, `examples/` and `tests/` formatted; `./ci.sh` runs `charmc fmt --check`.
- [x] fmt plugins (decision fmt-plugins; `docs/tooling.md` "fmt plugins"): `std.syntax.Rule` lists in a Charmi module, named by `[fmt] plugins` in charmi.toml or `charmc fmt --rule FILE`, lint, forbid or rewrite matched calls, method calls (by name, or `.MethodOn("Option", "unwrap")` by the receiver's declared type), literals, imports, struct literals, field reads, `match`es over a type, `for` loop shapes, attributed declarations and functions, combined with `.All`, `.Any`, `.Not`, `.Inside` and `.InTest`; a dependency publishes rules with `[fmt] export` and a dependent names them `"dep:NAME"`; `// fmt-allow: NAME` silences one.

### Phase 5.3: Vectors and SIMD

Runs after Phase 5.2 and closes Phase 5, so the vector code in std is written once std's Phase 5 shape is settled and is formatted from the start. It comes before Phase 6, so 6e / 6f (zlib, crypto) can use vectors and `crc32c`. It adds no syntax.

- [x] `Vector(N, T)` (3.6): a built-in type constructor with the lane and shape rules, a target-independent layout (bit-packed masks), reflection (`TypeKind.Vector`, `T.child`, `T.lanes`), lane reads `v[i]` under `P0001`, `get`, lane writes, and no lane addresses; codes recorded in `docs/decisions.md`.
- [x] Lane-wise operators: wrapping, bitwise, shift and comparison operators on integer lanes, IEEE arithmetic on floats, masks as `Vector(N, bool)`. Plain `+ - *` and unary `-` on integer lanes are `P0101`, whose help names `+%`, `saturating_*` or `checked_*`; `/ %` only by a comptime divisor vector.
- [x] Methods: `splat`, `from_array` / `to_array`, `select`, `all` / `any` / `count` / `to_bits`, `shuffle` / `swizzle` with comptime-checked indices, `checked_*` (overflow flags OR-reduced into `?V`), `saturating_*`, the `std.math` and `std.math.float` operations lifted per lane, the `llvm.vector.reduce.*` reductions, and conversions; bounds-checked `load` / `store` on slices, with `unsafe` unchecked forms.
- [x] Comptime: the interpreter evaluates every vector operation lane by lane, identically to run time except for NaN payload and sign (D-270); tests run the same code at comptime and at run time and compare the results.
- [x] `std.target` (`TargetArch` / `TargetOs`, later extended by 6h), `--cpu` and `--target-features`, resolved once for checking, comptime and LLVM; `@target_features` functions and their generic instances; `std.arch.cpu_has`; `std.arch.x86` / `std.arch.aarch64` intrinsics that require their feature; `unsafe` calls into code with more features than the caller.
- [x] `std.hint`: `likely` / `unlikely`, `prefetch`, and the `unsafe` `assume` and `unreachable`; std uses neither `assume` nor `unreachable`, and the trap audit skips optimized programs that do.
- [x] `std.simd` slice helpers, tests at every optimization level, aarch64 runs under `qemu-aarch64`, checks that `-O2` IR contains vector instructions, an example, and language-server support.

### Phase 6: Systems capability

- [x] `@repr(c)`, `@export`, variadic externs, function pointers, `@link` (7.2).
- [x] `charmi bindgen` via libclang (can be written in Python first).
- [x] `std.net`: TCP/UDP, DNS, non-blocking sockets.
- [x] `std.event`: epoll (Linux) and kqueue (macOS). The epoll backend landed with `std.net` in 6c, kqueue with 6h (built and link-checked for macOS; not yet run on a Mac, decisions D-386).
- [x] `std.thread` (spawn with stack size, spawn hands the closure back on failure, scoped threads, linear `JoinHandle`), `std.sync` (`Mutex`, `RwLock`, `Atomic`, `Channel`), `Send`/`Sync` checks.
- [x] `std.compress` (zlib), `std.crypto` (AES-128-CFB8, AES-256-GCM, RSA via aws-lc FFI, secure random, constant-time comparison), `std.json`.
- [x] Cross-platform: Linux x86-64 and aarch64, macOS aarch64. Windows is optional (not in v1). Ticked on the IR, object, link and header-probe checks of every target and aarch64 Linux runs under qemu; macOS behaviour is unverified until `tools/target_smoke.sh` runs on a Mac (decisions D-383..D-386).
- [x] `std.fiber` (7.4): stackful fibers on `std.event` with a context-switch intrinsic for x86-64 and aarch64 (Linux, macOS), `spawn` with a P0202-checked stack size and guard page, spawn hands the closure back on failure, closures may borrow through a linear `JoinHandle`, blocking-style `Conn` / `Listener`, cross-thread `Inbox(T)`; no async/await. Checklist: docs/checklists/phase6i-fiber.md.

### Phase 6.1: Example application — Minecraft server

Runs after Phase 6 and before Phase 7 (user decision 2026-11-01; earlier that day the same server was dropped from Phase 9 as a benchmark). It tests the language rather than the compiler: a long-running, networked, threaded and stateful program shows whether linear types, no panics and error values are pleasant to write at application scale before self-hosting freezes the design, and its write-up feeds design changes back. It is an example application, not a benchmark. A vanilla Java Edition client of one pinned release (1.21.1, protocol 767) can join and play on a flat world, but features stop once the language is exercised. The code lives in `examples/minecraft/`, a `charmi.toml` package (7.6) using only std, with no `extern` of its own; until std has TLS, online mode runs `curl` from `PATH` for the session-server check. Three slices: 6.1a covers the protocol, status and login (items 1–3); 6.1b covers configuration, play, the world, multiplayer and the tick thread (items 4–6); 6.1c covers persistence, bots, the load and soak tests and the write-up (items 7–9).

- [x] Protocol layer: VarInt / VarLong (9.6), strings, UUIDs, block positions, NBT (network and file forms) encode and decode, packet framing, the compression threshold (`std.compress` zlib) and AES-128-CFB8 encryption (`std.crypto`). Packet encode, and decode where a generated struct literal is feasible (else hand-written per packet), are generated at compile time from plain struct definitions (`T.fields`, 6.3, 6.4), with `Range` types for bounded fields. Packet IDs sit in one table module and every other version-specific number (data version, block-state, item and entity-type IDs, registry names) in one version module, both mirrored in `docs/minecraft-protocol.md`, so a version bump touches those two files.
- [x] Handshake, status (server list ping with MOTD and player count, via `std.json`) and login: offline mode first (UUID v3 from `md5("OfflinePlayer:" + name)` from `std.crypto.legacy`), then online mode behind a flag (RSA-1024 key exchange, the server hash from `std.crypto.legacy` SHA-1, session-server check over HTTPS).
- [x] An independent protocol test client (Python standard library only, under `tests/minecraft/`, checked against a vendored extract of minecraft-data) drives status, login, compression, encryption and malformed input in CI; a malformed packet disconnects only its own connection. Items 1-3 are slice 6.1a: docs/checklists/phase6_1a-mc-protocol.md, docs/minecraft-protocol.md.
- [x] Configuration and play states: registry data through the Known Packs mechanism, join game, chunk data for a flat world (paletted containers, heightmaps), keep-alive, player position and rotation, and chat.
- [x] Several concurrent players, block break and place broadcast, and entity tracking for players.
- [x] Tick loop at 20 TPS on its own thread, network I/O on a thread running a `std.fiber` scheduler with one fiber per connection (plain blocking-style code with `errdefer`; user decision 2026-11-01), and `std.sync.Channel` / `fiber.Inbox` between them; a console `stop` command (or end of input) kicks every player, joins every fiber and exits cleanly. Items 4-6 are slice 6.1b: docs/checklists/phase6_1b-mc-play.md, docs/minecraft-protocol.md (checked against the independent client; the user's check with a real 1.21.1 client is still to come, examples/minecraft/README.md).
- [x] World persistence in the Anvil region format, using `std.fs` and `std.compress`; `stop` saves the world first, and a restarted server serves the saved blocks.
- [x] Charmi bots for load: in CI, 10 bots for 20 s at `-O2` with `--leak-check`; by a manual script, 50 bots for one hour. Neither may crash or leak, and every `Connection` is disconnected explicitly.
- [x] Write-up `docs/minecraft-writeup.md`: where linearity and the no-panic rules helped or hurt, with code excerpts and line counts. Each pain point becomes a `docs/backlog.md` entry or a proposed spec change, which the write-up proposes but does not apply. Items 7-9 are slice 6.1c: docs/checklists/phase6_1c-mc-persist-bots.md (decisions D-420..D-423).

### Phase 7: Tooling

- [x] `charmi.toml` packages, path and git dependencies with lockfile.
- Formatter (`charmi fmt`): moved to Phase 5.2.
- [x] `charmc audit`: lists every `unsafe` block and macro-generated `unsafe`, and the FFI surface, by package, as text or JSON, with an `[audit]` allow list for `--deny-unsafe` and `--require-safety` (slice 7b: docs/checklists/phase7b-audit.md, decisions D-430..).
- [x] Language server (diagnostics, go-to-definition, hover types) — may wait until after self-hosting.
- [x] Incremental compilation cache keyed on module hashes.
- [x] Static executables via LLVM-libc: `--static` / `[build] static`, the only static libc (no musl target, never static glibc); std replaces the C functions LLVM-libc lacks (slice 7d: docs/checklists/phase7d-static-llvm-libc.md, decisions D-447..D-455).
- [x] Static-PIE (ASLR) by default for static executables: `--pie` / `--no-pie`, `[build] pie`; a self-relocation entry before LLVM-libc's `_start`, RELRO made read-only at start-up (slice 7f: docs/checklists/phase7f-static-pie.md, decisions D-501..D-506).
- [x] Charmi allocator for C libraries (`--c-malloc`): `--c-malloc=scudo|charmi`, `[build] c-malloc`, default Scudo; `--leak-check=all`, `env.c_alloc_stats()` (slice 7g: docs/checklists/phase7g-c-allocator.md, decisions D-507..D-513).
- [x] aws-lc on LLVM-libc: `std.crypto` (AES, RSA, random, constant-time comparison) works in `--static` builds; `tools/awslc_build.py` builds aws-lc's `libcrypto.a` and `libssl.a` from source against the LLVM-libc entry; aws-lc is the only crypto and TLS library (slice 7e: docs/checklists/phase7e-openssl-llvm-libc.md, decision D-459).

### Phase 8: Self-hosting

- [x] `std.llvm`: bindings to the LLVM-C API (`LLVMModuleCreateWithName`, builder, target machine, object emission), generated by bindgen then hand-wrapped in linear types (`Module`, `Builder`, `Context` must be disposed).
- [x] Port each `charmi0` module to Charmi in pipeline order, keeping the same CIR and error codes; run the shared test suite against both compilers. Evidence: every charmi0 module has its charmc counterpart (tests/charmc/check_port.py: 4,001 rows, 0 problems); the differential harness runs check, run and cir on every corpus case against both compilers (D-1372), and charmc passes the whole corpus (tests/known_failures.txt empty, 2026-11-09).
- [x] Recursive-descent parser and checkers use `@recursive(max_depth = ...)` or explicit work stacks. Evidence: charmc's self-build (bootstrap stages 2 and 3) runs the call-graph check on all of charmc and reports no P0201: every recursive cycle is `@recursive(max_depth = ...)` or a work stack.
- [x] Deterministic output (sorted emission, stable hashing). Evidence: stage 2 and stage 3 of the bootstrap are byte-identical at -O0, -O2 and -O0 -g, and from a moved checkout (D-1363, D-1364); `./ci.sh --bootstrap` checks it on every gate.
- [x] Stage 1/2/3 bootstrap; `charmc2` and `charmc3` bit-identical (8.6).
- [x] Freeze `charmi0`; document the bootstrap path in `docs/bootstrap.md`.
- [ ] Post-bootstrap cleanup (user 2026-11-07): the parallel port left integration debt (TEMP shims and adapters with guessed interfaces, `sema/pending`, `stub*` and `temp8*` files, private copies of other slices' functions, `port-partial` markers, workarounds for linearity such as swapping arenas in and out). Once stage 2 and stage 3 match, remove it all and rewrite the worst of it as idiomatic Charmi rather than transliterated Python, with the bootstrap identity check and the parity suite as the regression net. charmc is the largest Charmi program, so friction found here feeds the ergonomics backlog. Checklist: docs/checklists/phase8zb-cleanup.md (written when bootstrap is reached).

### Phase 9: (removed)

Moved on 2026-11-01: the Minecraft server that was planned here as a benchmark was first cancelled, then brought back the same day as an example application in Phase 6.1. The number is kept so references to Phase 10 stay valid.

### Phase 10: Polish (ongoing)

- [ ] Better range analysis (interprocedural summaries for small functions).
- [ ] Async/await designed around linear futures, if event loops prove too painful.
- [ ] Windows target, WebAssembly target.
- [x] Getting-started documentation (`docs/getting-started.md`) and removal of stale `docs/llm.md` (user decision `cce61cd3`): concise "Charmi for Rust developers" mapping moved into `docs/getting-started.md` (11v, D-1813), with runnable examples checked by CI.
- [ ] Language reference and tutorial.
- [x] Port the language server and formatter to `charmc` (tooling lane 2026-11-09: `charmc fmt` D-1410..D-1418, `charmc lsp` D-1450..; docs/lsp.md, editors/vscode starts `charmc lsp`).

### Phase 11: Ergonomics

Starts when the feature freeze ends, after the post-bootstrap cleanup (Phase 8). It fixes the language and std friction measured on two real programs, the Minecraft server (`docs/ergonomics-minecraft.md`) and charmc itself (`docs/ergonomics-charmc.md`), in the order of the combined ranking in `docs/backlog.md` "Language ergonomics". Each slice passes CLAUDE.md's ergonomics gate: a design note with the comparison to other languages, readable diagnostics, before/after counts on charmc, std and `examples/minecraft`, formatter and language-server support, and an ergonomics review. A slice that charmc's own source uses cuts a `charmc-seed-N` first (`docs/bootstrap.md`). Index, dependencies, sizes and reserved numbers: `docs/checklists/phase11-ergonomics.md`; one checklist per slice beside it. Replanned on 2026-11-10 after an outside review (`docs/review-2026-11-10.md`, D-1602): escape analysis is inferred and moves up, annotations are designed with `std.wire`, four slices were added (11w, 11x, 11y, 11z) and partial borrows shrink to a measurement. Order after the running wave (11h, 11e, 11f, 11c, 11j): 11i and 11k, 11g, 11m, 11x, 11w, 11p, 11q, 11y, 11z, 11u, 11l, 11n, 11o, 11r, 11s, 11t, 11v.

- [x] 11a. Infrastructure: the error-code table owned by charmc, message-text checks in the test corpus, `tools/ergo_counts.py` and its baseline.
- [x] 11b. Small sugar: `Ok()` for `E!void`, `&[]` typed from the expected type, string-literal branches joined to `[]u8`, constructor arms typed from sibling arms, linear closure calls, warning N0009 for a local shadowing an import alias.
- [x] 11c. `defer x.deinit()` for linear values, with `errdefer`'s named-value disarm rule on every exit.
- [x] 11d. Pattern tests: `e is PAT` as a boolean, and binding in `if` / `while` conditions with `and` chains.
- [x] 11e. `let PAT = e else { .. }`.
- [x] 11f. Error lifting on `?` and `return Err(e)` through `@from` on enum variants; variant constructors as function values.
- [x] 11g. `?` on an option in an `E!T` function through `@from(None)`.
- [x] 11h. `==` on payload-free enums, `?T`, slices and arrays; explicit enum discriminants.
- [x] 11i. String-literal patterns (phase A: the feature, D-1680, D-1681; phase B: migration).
- [x] 11j. `pub mut` fields: write access to a linear struct's fields from other modules, granted per field.
- [x] 11k. `distinct` numeric types with opt-in operator sets.
- [x] 11l. Typed ids: distinct ids with a niche (`?Id` in 4 bytes), `Arena(T, Id)`.
- [x] 11m. Inferred escape analysis: per-function loan summaries used at every call site, so a slice argument that a function only reads is borrowed for the call only; `@noescape` only where no body is visible (`extern`, `dyn`, `fn` values).
- [x] 11n. Flow facts through `List.len()`, signed-to-unsigned casts and `try_from`; `List` indexing; proven-index iteration.
- [x] 11o. Disjoint-field receivers (`self: &mut Self.{a, b}`): the go/no-go measurement after 11j and 11m; the feature only if it says go.
- [x] 11p. Comptime toolkit: `std.meta` string and type helpers, type match, `@compile_error` as `never`, an unshadowable reflection spelling.
- [x] 11q. Field and type annotations readable by reflection; a reflective struct constructor; `std.wire`, declarative binary protocols (packets as annotated structs, explicit varint kinds, byte order and limits, custom wire types, framing); `std.json` field renaming.
- [x] 11r. std: linear-aware option and result helpers, scoped locking with closures, `List.find` / `position` / `resize`, `std.ascii`, one constructor name.
- [x] 11s. std: composite map keys, `sort_by_key` / `sort_by_ctx` (capturing closures: `sort_by` takes a closure bound, D-2720; was deferred, D-1782), `meta.tag_name`, `fmt` into `List(u8)` and run-time widths.
- [x] 11t. std: allocating like an existing value, and `Shared(T)` for shared immutable data.
- [x] 11u. std: `std.cli`, an argument parser derived from structs: subcommands as enums of structs, library flag groups composed without globals, fully qualified flag names with compile-time collision warnings, typed values, flag > env > config file > default layering, generated help, man page and shell completions.
- [x] 11v. Docs and the re-study: the Rust mapping in `docs/getting-started.md`, `docs/idioms.md` without resolved "Awkward today" notes, counts after Phase 11.
- [x] 11w. Strings and printing: string literals coerce to `Str`, one method naming table across `[]u8` / `Str` / `String`, `==` and string patterns on every string type, one-line printing (`io.println`, a static `write_to`), `.len` on every container.
- [x] 11x. Closures and inference: closure parameter and result types from the expected `fn` type, an optional empty capture list, inferred error sets for closures, and a comptime type parameter inferred from a `T` / `&T` argument.
- [x] 11y. Stream pipelines (`std.pipe`): byte, frame and message layers composed in typed order (ciphers, framing, compression, translation), switched on mid-stream at a packet boundary, bounded and secure by default.
- [x] 11z. Network demos on `std.wire` and `std.pipe`: minimal HTTP/1.1, WebSocket and DNS servers and a port of the protobuf example, proving the two modules fit protocols other than Minecraft's.
- [x] 11aa. Language-server quick fixes and code generation (`docs/checklists/phase11aa-lsp-fixes-codegen.md`, D-1860..D-1867, D-2275..D-2279, D-2286, D-2360..D-2364, D-2500..D-2503): structured diagnostic fixes (`--error-format=json`), `charmc fix` / `charmi fix` (`--dry-run`) across files, packages and workspaces, linearity and borrow quick fixes (`defer`, `errdefer`, release before exit, `?T`, tuple patterns, duplicate/borrowed release removal, borrow/clone), recursive and fallible `Generate deinit` (`std.meta.release_fields`, containers, enums with tuple payloads), interface/match/struct/import/wire/format/hash generators, Phase 11 idiom refactors (`if .. is`, `let .. else`, `?` with `@from`, `==`), and changed-range formatting.
- [x] 11ab. charmc code generation that reads like what it generates: a function builder, named slots, shared entry code (`D-1880..D-1889`).

### Phase 12: The build tool

A first-party build tool as pleasant as Cargo (user request 2026-11-10; an independent review folded in, decisions D-2001). It turns the compiler-shaped command line into a package workflow without giving up what builds guarantee today: offline and reproducible from `charmi.lock` (8.6), caches that never change what a command reports (8.7), and no code from a dependency running at build time. The first measure of success is latency: an unchanged `check` or `build` reuses the whole compile, and an edited one re-checks only what changed. It absorbs `docs/future.md` "A better package management system" and "An HTML documentation generator". Index, dependencies, sizes, reserved numbers and the defaults chosen for the user's questions (the tool's name; v0 is Go-style git dependencies with no registry, D-2004): `docs/checklists/phase12-build-tool.md`; one checklist per slice beside it.

- [x] 12a. Build cache I: the `obj` and `build` namespaces of 8.7 in `charmc` (whole compiles and objects reused while every input is unchanged), `charmc cache dir|stats|clean`, `--no-cache`, the size limit, and CI judging every test case twice.
- [x] 12a2. Relocatable cache entries: no absolute path, user name or `$HOME` in keys and input logs; two checkouts of a package, or a copied cache, share entries (a compile whose output names its directory stays its own) (8.7, D-2006).
- [x] 12b. Build cache II: parsed files, a checked-std cache and the per-function checker entries, for a sub-second `check` after an edit.
- [x] 12c. The `charmi` command (charmc's binary under the language's name, D-2018): `--version`, `new`, `init`, `help`, `target/<profile>/`, `[package] edition` (part 1, D-2019); `clean`, `add`, `remove`, `tree`, editing `charmi.toml` with its formatting kept, Cargo-like status lines, `--json` (docs/checklists/phase12c-charmi-command.md); part 2 `add` / `remove` / `tree` / `update` / `clean` (D-2020..D-2022); part 3 status lines, `--json` (build, check, run, `--version`), `build/bin/charmi` on PATH, `~/.cache/charmi`, per-command usage (D-2023, `tree --json` D-2026; the gate open).
- [x] 12d. Profiles (`[profile.dev]`, `[profile.release]`, custom ones with `inherits`, `--release`, `--profile`, `-O1`, `-O3`) instead of flags (D-2027; docs/checklists/phase12d-profiles.md).
- [x] 12e. Workspaces: several packages with one lock, one cache and one build directory.
- [x] 12f. Features, optional dependencies and `std.build` (the manifest's features, profile, target and options at comptime: comptime is the build script).
- [x] 12g. Git dependencies by semver tag with minimal version selection (including transitive requirements behind pinned `rev`/`tag`/`branch` dependencies and canonical URL deduplication across local dependency keys), one major version per build (`K0102`), reverse-DNS package identifiers (`com.github.foo.http` alongside local key, `N0205` prefix shadowing, `[package] id` with `K0005` mismatch warning, `[audit] allow_unsafe` by name or `id`), `vendor`, `--locked`, `tree --why|--outdated --check|--verbose`, `charmi.lock` v2 (`aliases`), `K0106` library branch warning, `CHARMI_GIT_PROTOCOL`, `[workspace] fetch-limit`, `add` audit line, and LSP locked/vendored dependency navigation.
- [x] 12h. Declarative generators written in Charmi, C sources in the manifest (`system_libs` was later removed); no build scripts (`c_sources`, `c_include`, `c_flags`, `--static` / `aarch64-linux` C sources, `[[build.generate]]` sandboxed & cached in namespace `gen` for root and dependencies, `charmi audit` listing, LSP generator hover attribution; D-2058..D-2065, D-2266..D-2269, D-2310..D-2314, `K0004`, `K0203`).
- [x] 12i. Runners: `watch`, `bench` blocks, more of `test` (docs/checklists/phase12i-watch-bench.md, D-2066).  Unit 1: `charmi watch [CMD ARGS...]` repeats `check` (the default), `build`, `run`, `test` or `fmt` when a file under the package's directory changes (not `target/`, `.git/`, hidden or editors' temporary files); a run starts after 100 ms without changes; a change cancels a `run` / `test` in progress (the program too) and restarts it; polling, at most 1% of a core (D-2067, D-2068).
- [x] 12j. Fuzz blocks with reflection-derived inputs, `charmi fuzz` parallel runner & corpus replay, `charmi target list|add|remove`, auto-installed Linux/WASI cross runtimes, `[targets."TRIPLE"]` manifest overrides and static-by-default Linux cross builds.
- [x] 12k. `charmi doc`: local HTML documentation from doc comments, examples run as tests (unit 1: the package's and std's site, Markdown, cross-links, search, `--open`, doc examples in `charmi test`; D-2082, D-2083; docs/checklists/phase12k-doc.md).
- [x] 12l. Remote build cache (opt-in): `[cache] remote = "URL"` in the workspace root or `CHARMI_REMOTE_CACHE=URL`; plain HTTP `GET` / `PUT` (`<URL>/<ns>/<key>`) or `file:///DIR`; read-only by default (`--remote-cache-write` / `CHARMI_REMOTE_CACHE_WRITE=1` on CI); `charmi cache verify`, `--no-remote-cache`, `-v` download summary, parallel prefetch and background upload during link; a failing remote warns once and continues locally (8.7, D-2090..D-2093, D-2130..D-2132, D-2255..D-2257, D-2440).
- [x] 12m. Scale and affected-only work (docs/checklists/phase12m-scale-affected.md, D-2094..D-2097, D-2180..D-2183, D-2450..D-2454): `build|check|test --affected[=REV]` and `charmi query members|deps|rdeps|why|affected` over the package graph (`build/affected.charmi`); single-read lazy manifest loading and `wsmeta` memoization (`build/workspace.charmi`); dynamic FIFO pool + GNU make `fifo:` jobserver (`build/testjobs.charmi`); stat-validated workspace `check` fast path (`build/fastcheck.charmi`); `git sparse-checkout` cone skipping and shallow-clone diagnostics.
- [x] 12n. Toolchain pinning: `toolchain = "HASH"` in the workspace root (or a lone package) names the compiler by the identity `charmi --version` prints; a different compiler warns once (an error with `--locked-toolchain` / `CHARMI_LOCKED_TOOLCHAIN=1`), `charmi toolchain show|pin` (7.6, D-2098).

A registry, publishing, signing and side-by-side major versions come after Phase 12 (`docs/future.md` "Registry, publishing and signing"; D-2004).

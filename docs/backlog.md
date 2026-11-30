# Backlog

Swept 2026-11-18 (done and obsolete items deleted, duplicates merged; history is in git and the D-numbers).  Every
entry has an id, size and model tier in docs/checklists/w21-backlog-plan.md where triaged; a lane removes the entries
it closes.  Bar: MAGICAL (Minimal ceremony, Accurate errors, Generated boilerplate, Inescapable safety, Composable,
Autocompleted, Lean output) plus compile speed.

## Bugs to fix now

- **A lone `closed()` arm for a cancel signal** (S-M, Opus; std-serve-live, ergonomics): `select { .., c.closed()
  => break }` on a `sync.Cancel` (a channel that is only sealed) is T0807 (`sema/select.charmi` `missing_closed`),
  so it needs a dead `let _ = c.recv() => {}` arm beside it.  Allow a `closed()` arm alone (lower it as a receive
  whose value is impossible) at least for `Cancel`.

- **Inference through a wrapper constructor across modules** (M, Opus; std-serve-live): a std method
  `fn wait(self: &mut Sse, comptime T: type, sub: &mut sync.Watcher(T))` (`sync.Watcher` is the wrapper
  `pub fn Watcher(T) type { watch.Watcher(T) }`) called from another module as `sse.wait(&mut sub)` compiled with no
  T0004 and ran wrong (the wait returned at once, every time); the same call to a method declared in the caller's
  file is T0004.  Repro: in std/http/server.charmi change `import std.sync.watch.Watcher` to
  `import std.sync.Watcher`, then `./x try run tests/run/http_live.charmi` loops on `data: 0`.

- **`?comptime_int`** (S, Sonnet): `==` is T0006 and `x is Some(5)` is T0001 (`sema/pattern.charmi` `int_pattern` has no `ComptimeInt` arm).  Repro: `const A: ?comptime_int = Some(5)`; `comptime if A is Some(5) { .. }`.
- **P0001 after `and`** (S, Sonnet): `if i < xs.len() and j < xs.len() { xs[j] }` on a `List` is P0001 (the second length's equality with `xs.len` is dropped at the `and` join; the slice form is proven).
- **Shadowed import alias** (S, Sonnet; 8zb): a local silently shadows `import a.b as x` that the same function uses; warn, and let a module name itself by full path (N0001 today).
- **Channel send drops the loan** (M, Opus; soundness, w22 review-adversarial): `tx.send(buf[0..])` on `Tx(T)` / `Channel(T)` / `Sender` (`send(self: &Self, x: T)`, stored through a raw pointer) keeps no loan: only `&mut` arguments receive kept loans, so a stack slice reaches `rx.recv()` after its frame died, also across threads.  Repro: `tests/backlog/review_channel_send_drops_loan.charmi`.
- **`const` of a `&self`-writing type faults** (S-M, Opus; soundness): `const G: metrics.Gauge = ..; G.inc()` is SIGSEGV (write into read-only static).  Mark `Counter`/`Gauge` `INTERIOR_MUT` and keep named constants of interior-mutable types out of read-only data (the named-constant path is not `promote_const_ref`).  Repro: `tests/backlog/review_const_interior_mut.charmi`.
- **Two-phase borrows** (M, Opus): reading a Copy field of a base passed `&mut` in the same call is B0001 (`f(x.s, x.s.n)`, `x.s: &mut S`; 4 sites in codegen.charmi); a method receiver is accepted.
- **Kept-argument destinations** (L, Opus; call summaries, kept arguments): a summary says an argument may be kept, not where, so the caller puts the borrow in every other argument's field that could point into it (a `&mut` context with a `[]T` field holds `ck`'s borrow, tests/reject/b0001_ctx_slice_field_holds_borrow).  Record `Summary.into` rows for every store behind a parameter and keep the type rule only for true escapes (statics, untracked, extern); needs a soundness review.
- **Pre-check errors that skip linearity** (M, Opus; soundness, generic pre-check, lanes precheck-coverage, -2, -3): any hidden
  error in a pub generic's pre-check makes `diagnostics.precheck_errors` report `dropped`, and
  `generics.precheck_body` then skips the CIR linearity check of the whole function.  94 functions of std/ and
  charmc/src dropped, 8 after precheck-coverage-2, 0 non-artefact after precheck-coverage-3 (decision
  precheck-opaque-patterns; count: a build that reports the hidden errors, artefacts included).  Left: 4
  functions whose artefact C0003 is a comptime *value* of an opaque parameter that a type depends on, which needs
  opaque comptime values (an unknown `usize` a type such as `[N]Field` or `Digest(N)` can hold): log.kv's
  `const N: usize = S.fields.len`, crypto.hash.digest_of's `Digest(H.DIGEST_LEN)`, rpc.Server's `B.Def.METHODS`,
  and rpc.local's `const Role = SV.Binding.Def.Roles` (a `const` of an associated item is checked as a value; it
  is a type only by its uses).

## Prioritized list

Compile speed (the outside review's #1 adoption issue, docs/review-2026-11-10.md)
1. **Incremental sema / demand-driven `Checker`** (L, Opus, user's call): a one-function edit re-runs resolve, sema, comptime and lowering of the whole program (7-8 s of a 10.4 s minecraft `check`); target < 300 ms; 30-40 agent-hours, high risk (77,000 lines).
2. **Parallel module codegen** (L, Opus): an -O2 charmc build spends about 170 of 185 s in `codegen` (one thread, one 200 MB module); LLVM `SplitModule`-style splitting, output deterministic (stage 2 == stage 3).  Same for `-O0` dev builds: shard `.o` partitions cached in `buildcache` (M, Opus; 1-file rebuild 75 s -> 10-15 s).
3. **LSP staged analysis** (M, Opus): answer hover / completion / definition after resolve + sema, then run lowering and the checkers for diagnostics (check `index.build` needs no CIR); an analysis cannot be cancelled.  Plus per-file reference indexes from one package analysis (M, Opus; `references` is one full ~37 s analysis per mentioning file, bounded at 32).
4. **`heap.page()` scratch lists** (M, Sonnet): ~730 sites (90 in lower.charmi) take an `mmap` / `munmap` each; thread an allocator through lower's `Fl` / `Ctx`; std has no public malloc-backed allocator outside `env.allocator()`.  The 11m summary pass: share CFG / loans / liveness further (+11-15% `check` CPU), fewer lists in `transfer_holds` / `untrack_place` (S, Sonnet).
5. Build-cache replay re-hashes every file read (0.02 s per hit; stat-keyed memo only if measurement shows it matters, S).

Accurate errors
6. **User-span `@compile_error` from std** -- done (lane mg-compile-error-span: a std `@compile_error` reports at the user's call or member use with a generator note; std.wire field checks at the field).  Was (M, Opus, 9a): C0005 of a malformed `io.println`, `json` `skip` on an unfillable field, `make_layer`, linear / borrowing pipe-layer fields cascade T0602/B0102/L0106 from std; the primary span must be the user's call or field (an annotation-time check hook).  Includes `@json.field(skip)`, pipe PP3d and `Stack.with`.
7. **Missing T0001 / N0001 helps** (S each, Sonnet; one lane): `!void` body ending in `x?` or `let` ("end with the call without `?`, or `Ok()`", hit 3 times); `xs[i]` on a `List` (name `xs.get(i)`); `out.println(42)` T0004 and `out.println(&s)` with `s: Str`; `u.eq("abc")` (`&Str` vs `&[3]u8`); fmt-width N0001 inside a closure (span the `w$`); N0001 for `String` / `Str` ("import std.str.String"); capture-list N0001; T0001 arity help for a payload constructor where `fn(u32)` is expected; T0108 for a bare `E.A` statement; L0001 of `build` with a linear field without `deinit` (say add one); by-value `match o { Some("x") .. }` with `o: ?String` L0004 (say match `&o`); `if c { Ok(1) } else { Err(E.A) }` T0002 and the literal `Ok(2)` T0001 / `&[1]u8` char help; C0003 should name the disqualifying signature shape; `else |other|` passed to a function / captured is not narrowed.
8. **Method-macro diagnostics** (S each, Sonnet): receiver spliced into an expansion has no "`Log.line` made this code" note; T0101 names `log_line`, not the macro; bare `Log.line(m, ..)` N0004 ("a method macro: call it as `m.line(..)`"); `t: &T` receiver's `dyn &Log` T0001 should say `&mut`; a plain expression for a fixed `Ast` parameter (help: `expect_eq({ 1 })`); two interfaces declaring one method macro (report when a real case appears); unknown reflection-row member N0003 lists the row's members.
9. **D-numbers in user-facing helps** (S, Sonnet): sema checkers' helps (`linearity`, `borrow_fn`, `ct/*`, `callgraph`) say `(decisions D-NNN)`.
10. **Flow-fact leftovers** (S, Sonnet): `for x in &mut xs` on a `List` (T0001 says `&mut &mut List`); `math.min(usize, a.len, b.len)` not proven; P0001 help after a kill ("test the index after the change"); T0001 `for` help is one long clause; 16 never-taken `?? &` fallbacks in examples/minecraft need range facts kept across a loop or in a struct (`git grep -nE '\.get\([^)]*\) \?\? &|\.slice\([^)]*\) \?\? (""|[a-z_.]+\b)' -- examples/minecraft`).
11. **`charmi doc` unit 2-3** (M, Sonnet): diagnostics on a fence line show rewritten text, no "in doc example ITEM (line N)" note; show module imports on the page; lifted examples run after items; unshown examples (private items, `extern`, nested members; `--private`); `~~~` fences; unresolved-link column (`--check` through the diagnostic renderer); flat side bar (nest, collapse std); type signature body line; summary shows raw Markdown; a syntax error in the package stops `charmi doc` (document modules that parse).

Minimal ceremony
12. **Interface method macros** (M, Opus; lane method-macros-b): `w.println("x = {}", x)` / `w.print(..)` on `List(u8)`, `dyn Writer`, user writers, as default methods of `io.Writer`; then codemod the 553 `io.println(&mut x, ..)` and `fmt(..).write_to(w)` sites; method-macro completion (`s.println` offered: LSP index of interface macros, M).  A multi-line `\\` string is not taken for a format (`io.line_call` tests the first char for `"`; S).
13. **Tail-result error lifting and reflective variant builder** (M, Opus): `Ok(x?)` at a function tail, `@from` constructor mismatches / `CE.W` discard warnings, `meta.build_variant` with partial linear cleanup; std.cli `gen_commands` / `gen_unit_variant` move to `build_variant` in phase B; `std.cli` variant-doc rows wait for `std-cli-phaseb`.
14. **Default arguments phase B** (S, Sonnet): landed; remaining std sites keep non-constant defaults (`open_with`, `decompress_with`, `rsa` / `aes` helpers); charmc's IR builder `fb.binop(op, l, r, "")` (lane 11ab); a method named after a built-in type (`fn i64(..)` is N0002 though `fb.i64(0)` is unambiguous; charmc spells it `const_i64`; S, Opus).
15. **Closure ergonomics** (M, Opus): capture initializer `|var c = 0|`, closure-bound parameter whose call takes `&mut self` needs `var f = f` in the callee (S: implicit mutable copy or `var` parameter); `ok_or` / `ok_or_else` take no hint from a `let` annotation (built-in methods do not see the expected type); a `void` closure accepts a trailing value (decide: non-`void` tail in a `void` body an error?).
16. **Wasi** (S each, Sonnet): `charmc test --target wasm32-wasi` should run under the WASI runner (needs `--no-run` today); F0204 at `import std.thread` should fire only when a refused function is reached; file-I/O `--dir` doc example.
17. **`out.println("x = {}", x)` as a method macro**: same item as 12 (macro expansion resolves callees by name before the receiver type is known).
18. **Strings**: `String.push_bytes` is done; `Str.from_ascii` is not (S, Sonnet); comptime `fmt` to `[]u8` when all arguments are comptime-known (M, Opus).

Generated boilerplate / Inescapable safety
19. **`build(P, ..)` partial linear cleanup** (M, Opus): `build` reads fields into hidden locals with an `errdefer` disposing each when a later field fails (L0001 today, tests/reject/l0001_build_linear_partial.charmi); then lift std.wire's `linear_message` check; unlocks `gen_decode` linear fields.
20. **`@annotation` marker** (M, Opus, lane `annotation-types`): `f.annotation(A)` accepts any struct, a typo reads `None` silently (unmarked types are T0701; a misspelt annotation name or argument now gets a "did you mean" help, and a quick fix for an unknown argument or annotation type: lane mg-annotation-typos).  Branching on an annotation (`a.name ?? v.name`) wants a binding `comptime if .. is Some(a)` or an option chain.
21. **Closure `Sync` for user `linear struct`s** (M, Opus): `Shared(MyStruct)` cannot cross threads; a user-declarable "immutable through `&`" marker or derived `Sync` for linear structs of `Sync` parts (sockets are linear structs whose `&self` methods do I/O: needs a design).
22. **Recursive comptime builder with lazily evaluated arguments** (L, Opus; lane `comptime-lazy-instances`).
23. **Split std.crypto as an optional package** (M, Opus; slice `crypto-pkg`): examples/minecraft's aws-lc comes from std.crypto, not a dependency.
24. **Arena moves**: `mem.replace(T, &mut x, T.init(alloc))` pairs (driver 15, fmt 9, macros 8, lsp 6) because a struct cannot hold a `&mut` across calls; a view struct with `&mut` fields (lane `checker-view`, L, Opus, after a seed refresh); `mem.dispose(T, x)` on `?T` (S, Sonnet; `o.consume(..)` covers it).
25. **Distinct / units leftovers** (S each, Opus): `.niche` without `= N` meaning the base's MAX; the range analysis ignores niches; `d / d` of `.additive` (T1102, waits for units); units slice 2 (`f64 in m`) is scoped.

Composable / Autocompleted (std API)
26. **std.pipe** (M, Sonnet): `Reject.Invalid(209)` has no expected value; compression per-frame allocation (`Zlib` decoder per frame, level fixed at 1 until `Zlib.at`); linear layers in `Switch`; Translate / Tap do not descend into dispatch payloads; a user layer's `LEVEL` in hover; user framers / `Lines` / `Delimited` / MQTT header option; masking as a frame layer (trigger: a second masked protocol); `send(writer)` keeping an offset, `feed` copies from a read buffer (spare-capacity `fill`); a failing-socket regression test for the advanced cipher (needs the fiber scheduler).
27. **std.wire / json** (S, Sonnet): std.json / std.cli variant renames through `v.annotation(..)`; `etag_matches` takes one tag, not `If-None-Match` lists or `*`; a `[` in a glob is C0201.
28. **Flat helpers**: std `Str.lit(` 20 / `dyn io.Writer(` 8 and examples' 52 `dyn io.Writer(` sites (phase B, needs a seed on phase A's commit), the Minecraft server's 4 `Str.lit(` and `.bytes()`, then remove `Str.bytes()` with an N0004 help naming `as_bytes()`; `[_]T` phase B for charmc's hand-counted tables (`codes.charmi` ERROR_CODES, `lexer.PUNCTS`, ...), `x = x +% y` to `x +%= y`, `const_i64` to `i64`; the 79 `List(u8).init(out.alloc)` sites to `init_like()` (cosmetic).
29. **charmc codebase migration** (L, Sonnet, lane-by-file): `List`-backed id tables (`1,255` `NONE`, `894` `.get(as usize)`, `376` `u32.try_from(len)`) to `Arena(T, Id)` + `?Id`; `214` `internal`, `105` `oom(`, `132` `.Variant => "Variant"` arms (~255 irregular name arms; `sema/macro_body.charmi` `delim_text` needs `import std.meta as ..`); `examples/minecraft` 15 manual `unlock`s to `with_lock`; arena accessors returning `?&Node` and the 77 `?? return Err(Abort.Internal)` sites; split sema's `Checker` / `BodyChecker` (8zb 4a); ~1,900 index loops and 2,400 `say` builders (8zb 9); 645 `TEMP(` markers name unfinished work (the spec 11 "Post-bootstrap cleanup" item stays unticked).  Struct keys need `pub` fields and no padding (`T.private_fields` landed, needs a seed).

Lean output
30. **Gpa 64-byte header per block** (M, Opus): a 16-byte block takes a 128-byte stride; a slab with one live block is never returned.
31. **RELR (`-z pack-relative-relocs`)** (S, Sonnet): a static-PIE linking libcrypto carries ~23,300 `RELATIVE` relocs (~560 KB of 6.5 MB); the entry already applies RELR; check the in-process lld takes the flag.
32. **RELRO before init-array** (S, Opus): `mprotect` in the self-relocation entry as machine code; nothing registers init-array callbacks today.
33. **Idle fiber wakeups** (M, Opus): a fiber cannot wait on a socket and a `Channel` at once, so each connection fiber wakes every 50 ms (an idle 50-player server: 1,000 wakeups/s); needs multi-source wait.

Platform and tooling
34. **macOS, unverified without a Mac** (S, Sonnet, needs `ssh machost`): rerun tools/target_smoke.sh and record the results (case-exact lookup, libclang.dylib vs bindings 18.1.1, SDK zlib.h, 29_env_io cross probe); find how a macOS header reached the `aarch64-linux-gnu.2.35` spawn probe (rerun with `CHARMI_NO_CACHE=1`, print `cheaders.preprocessor_commands`); `charmc bindgen /usr/include/X.h` mapping to the SDK; a `// run-hosts:` filter in tests/unit/test_cross.py in place of CROSS_SKIP; AArch64 static-PIE ASLR on a real kernel (`tests/run/static_pie_aslr.charmi addr` twice); `charmi watch` on macOS: `proc_listchildpids` in `sys.child_pids` (a cancelled `run`'s program keeps running) and native FSEvents / kqueue notifications (measure first).
35. **`charmi watch`** (S, Sonnet): path dependencies and workspace members are not watched; `--ignore GLOB` and nested .gitignore; which file changed + run counter (needs per-file hashes).
36. **Remote build cache / workspaces** (L, Opus): prefetch of a `--variants` build's `obj` entries (codegen split from emission across variants) and other members' `build` keys; one compile of a shared path dependency across members (per-module cache entries, 12b); `build --variants` stays `obj`-only until measured.
37. **`getaddrinfo` on LLVM-libc** (M, Opus): no DNS over TCP after TC, no EDNS0, no RFC 6724 ordering, ignores `AI_ADDRCONFIG` (repro: a name with more than 16 addresses); upstream third_party/patches/llvm-libc (each needs `libc/test/src/` tests; 0008 correctly rounded `sinh` / `cosh` / `tanh`); drop each patch once a pinned release has it.
38. **Charmc gaps**: audit items in docs/checklists/phase8zc-m4-triage.md (`@unittest.expectedFailure` markers, grep `charmc gap`); comptime `read` deep copies (8zb item 7 audit).
39. **Packages UX leftovers** (S, Sonnet; packages U1b ergonomics review, 2026-11-25): a `charmi add` usage error prints the whole usage text after its one-line reason (print the reason and `see charmi help add`; shared `usage` of every `pkgcmd`); `charmi add file://$PWD/../repo` keeps `..` in the URL (canonicalize `file:` paths); `charmi update` prints "Unchanged N packages" and then fetch's "locked N packages" line; K0101 covers a module/dependency name clash, a `[patch]` without charmi.toml and a toolchain without the package (a code of its own for the clash, with `charmi explain`).  A moved-module hint for `import std.web` is the lane packages-fix's (`charmi fix` std.web -> web, U3).


## Future work (not scheduled)

- **`charmi.llvm` official package** (L, Opus): raw LLVM C API bindings + safe IR builder, ORC JIT, `clang.compile_c`, `lld.link`; outside core std, static, embedded in release charmc.  Design and slices: docs/decisions/unassigned/charmi-llvm-package.md.
39. **`std.cli` rest positionals** (M, Opus; found converting examples/raft_kv, `client PORTS OP...`): a trailing positional that takes every remaining word (`[][]u8`-like, no allocation: a view of argv for `OsArgv` and `Argv`) with help, usage (`OP...`), completions and `--` handling; today a variable-length operand list is a quoted single string.
40. **`std.cli` optional subcommand** (M, Opus; same lane): `@cli.arg(subcommand) cmd: ?Command` so "no command" is a value (examples/raft_kv: no words runs the simulation); needs `commands`, help, usage, completions, man and config to treat `?E`.  Today it is C0005 at the field (this lane; N0004 follow-ups from std.cli instances trail it, so no reject test: fix with this item) and a program adds an explicit `Idle` variant.
41. **`std.cli` repeated options** (M, Opus): `List(T)` / linear field for `--tag a --tag b`, and bundled short switches (`-abc`).
42. **Variant-by-variant `@from` of a payload-free set** (M, Opus; lane tostring-utf8-error): `@from(FormatError)` on
    a named enum lifts each source variant into the same-named payload-free variant (`OutOfMemory`, `InvalidData`),
    as an inferred set already merges them; then `charmc`'s `Abort.of_format` and similar `.map_err(E.of_format)`
    helpers go away.  Decision tostring-utf8-error.
- **web.Socket: std.wire `In` with `[]u8` views** (M, Opus; lane ws-wire-ts): `web.Socket(Shout, Echo)` with a
  `@wire.field(.Str)` `[]u8` in `In` fails borrowck inside sockets.charmi (`next`'s raw-sink loop, `take_message` in
  the wait loop: B0001, the returned `In` borrows the session's frame across iterations) and a handler cannot `send`
  while it holds the view; std.json also cannot decode `[]u8`.  Needs copy-out decoding (frame bytes into the
  request allocator) or a decode-after-loop restructure; until then a page's wire messages carry numbers and enums,
  text goes as JSON `String`.  Repro: tests/backlog/web_socket_wire_views.md.
- **std.wire.typescript: the cross-field annotations** (M, Opus; decision web-socket-wire-ts): `@wire.bits`,
  `@wire.present_if`, `@wire.tagged_by`, `@wire.sized_by`, `@wire.counted_by`, `@wire.since` / `@wire.until` (with a
  version in the generated value) and `wire.Uuid` are a compile error at the field today; only needed when a script
  must speak a third-party protocol.
- **Build steps follow-ups** (S, Sonnet; review of lane build-steps, decision build-steps): the language server's stale-embed note recomputes the step key (git ls-files, `--version`, input hashes) on every analysis of the file: cache it by the step and its directory's listing, or run it on open/save only; the `Building ...` progress line goes to stderr even under `--json` (route it through the events sink); an `inputs` pattern that matches nothing, or names a path outside the step's directory, is silently ignored (K0206 at the call would be better).

## Review of c9bde6cc0..cdfc12ccc (review-std, 2026-11-21)

- **Borrow check: a view of a handle derived from a parameter escapes the handle's local.**  `var st =
  conn.statement(sql)?; defer st.reset(); ...; st.column_text(0)` returns a `[]u8` that `reset` invalidates, and
  B0102 does not fire (the result is treated as derived from `conn`).  Repro: `tests/backlog/review_sqlite_view_escape.charmi`.
  `examples/notes` `Store.get` returned such a view (fixed: it copies).  Large: borrowck must tie a method result
  to the receiver local, not to what the local was derived from.
- **`cli.Parsed(T).value` can be copied out and outlive `deinit`.**  `let v = parsed.value; parsed.deinit();
  v.names` compiles and reads freed arena memory.  Repro: `tests/backlog/review_cli_parsed_copy_out.charmi`.  Fix:
  a borrowing accessor (`parsed.get()` / `&parsed.value` only), which changes every `.value` user (std, tests,
  examples): a codemod slice.
- **`for x in seq` over a type with `iter()`.**  `rpc.Seq(T)` / `wire.Seq` need `.iter()`; `for` accepts arrays,
  slices, `List` and iterators only (T0001).

## Ergonomics review of magic-error-boundaries (2026-11-24)

- **T0001 for `?` names the set twice** ("propagates the error `f.Error {..}` of `f.Error {..}!u32`").  Low; the
  message is shared by every `?` mismatch (`trycoalesce.check_try`), so a rewording touches many reject goldens.
- **A missing `@from` import cascades.**  An N0001 inside `@from(AllocError)` leaves the enum without that lift, so
  later `return Err(e)` lines also report T0001.  Low; suppressing needs a "lifts refused" mark on the enum
  (`nominal.lift_source`).
- **No unused warning for a never-used `else |e|` name.**  Low; unused-binding warnings are a separate lint family.
## Ergonomics review of magic-concurrency (2026-11-24)

- **Closures without `()`.**  `fn |caps| { .. }` (backlog #15).  (`try_scope` landed in lane magic-try-scope; the
  body-wide C0005 check became per capture in decision loan-field-paths.)
- **A `Cancel` passed into a scope body from outside, taken by a thread, is C0005** (decision loan-field-paths):
  its `&Channel` may hold a non-`Sync` allocator whose owner the body cannot see.  Fix: a summary bit per
  environment capture that reaches a thread, checked where the body closure is made (the owner is visible there).
  Workaround: `g.cancel_signal()`.
- **Per-path closure captures.**  `fn |&mut s| () { s.x += 1 }` borrows all of `s`; Rust 2021 captures `s.x` only.
  A capture-list path (`fn |&mut s.x|`) or by-use narrowing (decision loan-field-paths).

## Ergonomics review of m-coerce-slice (2026-11-22)

- **Slices have no `first()` / `last()`.**  A reviewer passing `&xs` to a `[]T` parameter reached for `w.first()`
  (as on `List`) and got N0004 with no suggestion.  Small: slice built-in methods in `sema/methods` (`check_get`'s
  family) plus an N0004 help naming `xs.get(0)`; not this lane's coercion.
## Ergonomics review of magic-program-frame (2026-11-24)

- **`env.finish()` on `env: &Env` is a bare L0106.**  "cannot move linear value `*env` out from behind a
  reference" points at `env` but does not say the runtime finishes a borrowed `Env`.  A help special-casing a
  `finish` release through a reference to `Env` ("delete this call, or take `env: Env`") in
  checkers/linearity's move-out-of-borrow report; not this lane's sema.
- **An invalid `main` signature cascades.**  `main(env: &mut Env) void { env.println(..) }` adds a T0001 on the
  body after the T0501; the body should be checked as if `env: &Env`, or skipped (sema/entry).

## Compatibility locks after rung 1 (lane idea-compat, 2026-11-22; decision compat-locks)

- **A compat error's label and notes.**  The caret label is `@compile_error_at`'s generic "the library rejects this
  call", and the `comptime for` / instance notes repeat where std.wire derived the codec.  Needs an optional label
  argument (or a quiet mode) on `@compile_error_at`: a compiler change, so a seed-phased slice.
- **Point at the lock line too.**  A secondary span into `compat.lock` (an `@embed_file`'d file) would show the line
  the "accept the break" edit changes; needs a span for a position inside embedded bytes.
- **A missing `compat.lock` is a bare C0201.**  The doc says to create an empty one first; a help from `@embed_file`
  that knows it feeds `@compat.locked` needs the same compiler hook as rung 2's `[compat]` read.
- **Orphan tables.**  A table no locked type uses (a type renamed without `name =`) is not reported; rung 2's
  package-wide check sees every locked type, so it can.
- **A typo in the lock** reads as a change in the code ("is `i32 Varint` here, but peers .. send `i32 varint`");
  the wording is neutral, but validating lock shapes (known kinds, parameters) would name the lock line instead.

### The std prelude (magic-prelude review, 2026-11-24)

- **`charmi fix --imports` does not remove unused imports.**  Charmi has no unused-import diagnostic yet; the pass
  that removes them needs one (usage tracking in sema) first.  Phase B's redundant prelude imports are deleted by a
  `charmi fix` rule instead.
- **`fmt` is not in the prelude** (`import std.str.fmt` in most programs).  Decision std-prelude admits a name only
  with a count of over 100 importing files; count it before the phase B train.
- **`io.stdout()` after `import std.io`** says "cannot find `stdout` in module `std.io`" with no hint at
  `env.stdout()`; a `help` naming the `Env` accessor would fix it.
- **`./x remote try <<EOF`** compiles an empty module (T0501 for `run`, "no tests found" and exit 0 for `test`):
  stdin does not reach the remote host.
## Ergonomics review of magic-tests (2026-11-24)

Fixed in the lane: `env: &Env` among fixtures (L0001 on a fixture's `?` path; the `Env`'s release now comes first),
`charmi test --update-snapshots` spelled as the docs spell it, imports in the fixture snippet of docs/std/05-tests.md.
Recorded (outside the lane's files, time box reached):
- **`./x remote try test` on stdin hides compile errors**: a program that does not parse printed `no tests found
  ... ok` with exit 0 (locally: S0001).  `try test` should fail on a compile error and warn on 0 tests.
- **`pub struct X { .. }` / `impl`** get the generic S0001 "expected an item"; help should say `const X = struct { .. }`.
- **`@compile_error_at` notes leak the library frame** ("reported by @compile_error_at in std.testing.fixture(T =
  Plain) at std/testing.charmi:..."): the C0005 of a non-fixture parameter is at the right token, the note is noise.
## std.db.orm after std-orm-1 (2026-11-24; decision std-orm, docs/ergonomics-orm.md)

- **`query_as(Row) { .. }`** (S, Sonnet; macros): a method macro cannot take a plain argument and a trailing brace
  (fixed `Ast` parameters take only braces, a variadic tail refuses the trailing brace, M0006), so the spelling is
  `query_as(Row, { .. })`.
- **Compile cost of the statement macros** (M, Opus): std-orm-3 sized the tokens and schema columns to the
  statement (15 s CPU, 1.2 GB for orm_fridgie); the rest of the parser state is small fixed arrays, because a
  `std.meta.list.List` or `[]mut` field makes every value read out of the parser borrow all of it (B0002 on
  `let t = tok(p); p.pos += 1`).  Either borrow summaries that see a comptime-only struct's list as owned storage,
  or an interpreter that writes arrays in place, would finish the job.  Also seen: parser tokens kept in a
  `List(Tok)` local (then `as_slice`) gave later macro expansions an earlier statement's tokens (wrong errors,
  "Db.first .. reported by Db.exec"); a raw `@comptime_alloc` block does not.  No small repro yet.
- **Struct spread for views** (M, design): a view over `i.*` repeats the table's columns in its struct.  Embedding
  the table's struct (`pub item: Item`) needs the row decoder to build a nested struct value from reflection (no
  struct spread, no generic struct literal); the macro sees the row type only as tokens.
- **Text parameters take the caller's type** (M, Opus): `$name` binds `[]u8`, so a `String` (or a JSON-decoded
  patch body's `?String` / `??String`) needs `$(s.as_bytes())`.  Needs the generated `run` to take the argument's
  type (a macro gap: a type spliced into generated code, or `@type_of` of the caller's expression).
- **`query_as(Row) { .. }`** (S, Sonnet; macros): a method macro cannot take a plain argument and a trailing brace
  (fixed `Ast` parameters take only braces, a variadic tail refuses the trailing brace, M0006), so the spelling is
  `query_as(Row, { .. })`.
- **Compile cost of the statement macros** (M, Opus): each statement's parser state is fixed arrays (comptime has
  no growable list of structs in comptime); tests/run/orm_fridgie.charmi (45 statements) checks in about
  45 s and 2.4 GB.  A comptime `List` or a lighter interpreter value for arrays would cut it.
- **Struct spread for views** (M, design): a view over `i.*` repeats the table's columns in its struct.

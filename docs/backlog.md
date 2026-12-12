# Backlog

Known defects and agreed work that is not done yet.  Larger ideas that are not scheduled are in `docs/future.md`.  The
bar for the language and std is "magical": minimal ceremony, accurate errors, generated boilerplate, inescapable
safety, composable, autocompleted, lean output; plus compile speed.

## Known bugs

- **Shadowed import alias.**  A local silently shadows `import a.b as x` that the same function uses.  Warn, and let a
  module name itself by full path (N0001 today).
- **Kept-argument destinations.**  A call summary says an argument may be kept, not where, so the caller puts the borrow
  in every other argument's field that could point into it (a `&mut` context with a `[]T` field holds the borrow of
  its sibling argument; see `tests/reject/b0001_ctx_slice_field_holds_borrow.charmi`).  Record rows for every store
  behind a parameter and keep the type rule only for true escapes (statics, untracked data, `extern`); needs a
  soundness review.
- **Pre-check errors skip linearity.**  Any hidden error in a pub generic's pre-check makes the compiler report the
  function as dropped, and the CIR linearity check of the whole function is skipped.  A few std functions remain,
  where an opaque comptime value (an unknown `usize` that a type such as `[N]Field` or `Digest(N)` depends on) is
  needed: `log.kv`'s `const N: usize = S.fields.len`, `crypto.hash.digest_of`'s `Digest(H.DIGEST_LEN)`, `rpc.Server`'s
  `B.Def.METHODS`, and `rpc.local`'s `const Role = SV.Binding.Def.Roles` (a `const` of an associated item is checked as
  a value, though it is a type by its uses).

## Compile speed

1. **Incremental analysis.**  A one-function edit re-runs resolve, sema, comptime and lowering of the whole program
   (most of a multi-second `check` of a large package).  Per-declaration checking is the fix (see `docs/future.md`).
2. **Parallel module codegen.**  An `-O2` charmc build spends almost all its time in `codegen` on one thread with one
   large module.  Split the module LLVM `SplitModule`-style with deterministic output (stage 2 equals stage 3); the same
   for `-O0` dev builds: shard the `.o` partitions and cache each.
3. **Staged analysis in the language server.**  Answer hover, completion and definition after resolve and sema, then run
   lowering and the checkers for diagnostics; an analysis cannot be cancelled.  Per-file reference indexes from one
   package analysis (`references` runs one full analysis per mentioning file, bounded at 32).
4. **`heap.page()` scratch lists.**  Many sites in `lower.charmi` and elsewhere take an `mmap` / `munmap` each; thread
   an allocator through lower's context.  std has no public malloc-backed allocator outside `env.allocator()`.  The
   summary pass could share the CFG, loans and liveness further.
5. **Build-cache replay** re-hashes every file read (0.02 s per hit); a stat-keyed memo only if measurement shows it
   matters.

## Diagnostics

- **Missing helps** (T0001 / N0001 and others): a `!void` body ending in `x?` or `let` ("end with the call without `?`,
  or `Ok()`"); `xs[i]` on a `List` (name `xs.get(i)`); `out.println(42)` T0004 and `out.println(&s)` with `s: Str`;
  `u.eq("abc")` (`&Str` against `&[3]u8`); fmt-width N0001 inside a closure; N0001 for `String` / `Str` ("import
  std.str.String"); capture-list N0001; T0001 arity help for a payload constructor where `fn(u32)` is expected; T0108
  for a bare `E.A` statement; L0001 of `build` with a linear field without `deinit` (say add one); by-value `match o {
  Some("x") .. }` with `o: ?String` L0004 (say match `&o`); `if c { Ok(1) } else { Err(E.A) }` T0002 and the literal
  `Ok(2)` T0001 / `&[1]u8` char help; C0003 should name the disqualifying signature shape; `else |other|` passed to a
  function or captured is not narrowed.
- **Slices have no `first()` / `last()`.**  `xs[..].first()` is N0004 with no suggestion; add the methods or a help
  naming `xs.get(0)`.
- **`pub struct X { .. }` / `impl`** get the generic S0001 "expected an item"; the help should say `const X = struct {
  .. }`.
- **`env.finish()` on `env: &Env`** is a bare L0106 ("cannot move linear value `*env` out from behind a reference");
  a help should say the runtime finishes a borrowed `Env`, so the call is deleted.
- **An invalid `main` signature cascades**: `main(env: &mut Env) void { env.finish() }` adds an L0106 on the body after
  the T0501; the body should be checked as if `env: &Env`, or skipped.
- **Method-macro diagnostics.**  A receiver spliced into an expansion has no "`Log.line` made this code" note; T0101
  names `log_line`, not the macro; bare `Log.line(m, ..)` N0004 should say "a method macro: call it as `m.line(..)`";
  a `t: &T` receiver's `dyn &Log` T0001 should say `&mut`; a plain expression for a fixed `Ast` parameter should help
  with `expect_eq({ 1 })`; unknown reflection-row member N0003 should list the row's members.
- **Flow-fact leftovers.**  `math.min(usize, a.len, b.len)` is not proven; P0001's help after a kill ("test the index
  after the change"); the T0001 `for` help is one long clause; never-taken `?? &` fallbacks need range facts kept across
  a loop or in a struct.
- **Decision references in helps.**  Sema checkers' helps (`linearity`, `borrow_fn`, `ct/*`, `callgraph`) still carry
  internal references in their text; they should name the rule.
- **T0001 for `?`** names the set twice ("propagates the error `f.Error {..}` of `f.Error {..}!u32`").  The message is
  shared by every `?` mismatch, so a rewording touches many goldens.
- **A missing `@from` import cascades.**  An N0001 inside `@from(AllocError)` leaves the enum without that lift, so
  later `return Err(e)` lines also report T0001; suppressing needs a "lift refused" mark on the enum.
- **No unused warning for a never-used `else |e|` name.**
- **Annotation typos.**  `f.annotation(A)` accepts any struct and a typo reads `None` silently (unmarked types are
  T0701); an `@annotation` marker would make that an error.
- **`@compile_error_at` notes** leak the library frame ("reported by @compile_error_at in std.testing.fixture(T =
  Plain) ..."), and its caret label is a generic "the library rejects this call"; an optional label argument (or a
  quiet mode) would fix both.
- **`io.stdout()` after `import std.io`** says "cannot find `stdout` in module `std.io`" with no hint at
  `env.stdout()`.

## Language ergonomics

- **Interface method macros.**  `w.println("x = {}", x)` / `w.print(..)` on `List(u8)`, `dyn Writer` and user writers as
  default methods of `io.Writer`, then a codemod of the `io.println(&mut x, ..)` and `fmt(..).write_to(w)` sites;
  method-macro completion (`s.println` offered; the language server index of interface macros).  Macro expansion
  resolves callees by name before the receiver's type is known.  A multi-line `\\` string is not taken for a format
  (`io.line_call` tests the first character for `"`).
- **Tail-result error lifting and a reflective variant builder.**  `Ok(x?)` at a function tail; `@from` constructor
  mismatches and `CE.W` discard warnings; `meta.build_variant` with partial linear cleanup; `std.cli`'s
  `gen_commands` / `gen_unit_variant` moving to `build_variant`.
- **`build(P, ..)` partial linear cleanup.**  `build` reads fields into hidden locals with an `errdefer` disposing each
  when a later field fails (L0001 today, `tests/reject/l0001_build_linear_partial.charmi`); then std.wire's
  `linear_message` check lifts, and `gen_decode` supports linear fields.
- **Variant-by-variant `@from`** of a payload-free set: `@from(FormatError)` on a named enum lifts each source variant
  into the same-named payload-free variant (`OutOfMemory`, `InvalidData`), as an inferred set already merges them.
- **Default arguments.**  Some std sites keep non-constant defaults (`open_with`, `decompress_with`, `rsa` / `aes`
  helpers); charmc's IR builder `fb.binop(op, l, r, "")`; a method named after a built-in type (`fn i64(..)` is N0002
  though `fb.i64(0)` is unambiguous).
- **Closures.**  A capture initializer `|var c = 0|`; a closure-bound parameter whose call takes `&mut self` needs
  `var f = f` in the callee (implicit mutable copy or a `var` parameter); `ok_or` / `ok_or_else` take no hint from a
  `let` annotation; a `void` closure accepts a trailing value (decide whether a non-`void` tail in a `void` body is an
  error); `fn |caps| { .. }` without `()`; per-path captures (`fn |&mut s| () { s.x += 1 }` borrows all of `s`; a
  capture-list path `fn |&mut s.x|` or by-use narrowing would borrow `s.x` only).
- **A `Cancel` passed into a scope body from outside and taken by a thread is C0005**: its `&Channel` may hold a
  non-`Sync` allocator whose owner the body cannot see.  A summary bit per environment capture that reaches a thread,
  checked where the body closure is made, would allow it.  Workaround: `g.cancel_signal()`.
- **Closure `Sync` for user `linear struct`s.**  `Shared(MyStruct)` cannot cross threads; a user-declarable
  "immutable through `&`" marker or a derived `Sync` for linear structs of `Sync` parts (sockets are linear structs
  whose `&self` methods do I/O: needs a design).
- **Recursive comptime builders** with lazily evaluated arguments.
- **Arena moves.**  `mem.replace(T, &mut x, T.init(alloc))` pairs appear where a struct cannot hold a `&mut` across
  calls; a view struct with `&mut` fields would remove them.  `mem.dispose(T, x)` on `?T` (`o.consume(..)` covers it).
- **Distinct types and units.**  `.niche` without `= N` meaning the base's MAX; the range analysis ignores niches;
  `d / d` of `.additive` (T1102) waits for units; `f64 in m` units are scoped.
- **Strings.**  `Str.from_ascii`; comptime `fmt` to `[]u8` when all arguments are comptime-known.
- **Struct spread for views.**  A view over `i.*` repeats the table's columns in its struct; embedding the table's
  struct (`pub item: Item`) needs the row decoder to build a nested struct value from reflection.

## Standard library

- **`std.cli`.**  A rest positional that takes every remaining word (a view of argv, no allocation) with help, usage
  (`OP...`), completions and `--` handling (today a variable-length operand list is one quoted string); an optional
  subcommand (`@cli.arg(subcommand) cmd: ?Command`, so "no command" is a value; C0005 at the field today, and a
  program adds an explicit `Idle` variant); repeated options (`List(T)` for `--tag a --tag b`) and bundled short
  switches (`-abc`).
- **`std.pipe`.**  `Reject.Invalid(209)` has no expected value; compression allocates per frame (a `Zlib` decoder per
  frame, level fixed at 1 until `Zlib.at`); linear layers in `Switch`; Translate and Tap do not descend into dispatch
  payloads; a user layer's `LEVEL` in hover; user framers / `Lines` / `Delimited`; masking as a frame layer;
  `send(writer)` keeping an offset; `feed` copies from a read buffer (spare-capacity `fill`); a failing-socket
  regression test for the advanced cipher.
- **`std.wire` / json.**  std.json and std.cli variant renames through `v.annotation(..)`; `etag_matches` takes one tag,
  not `If-None-Match` lists or `*`; a `[` in a glob is C0201.
- **`std.wire.typescript`.**  The cross-field annotations (`@wire.bits`, `@wire.present_if`, `@wire.tagged_by`,
  `@wire.sized_by`, `@wire.counted_by`, `@wire.since` / `@wire.until` and `wire.Uuid`) are a compile error at the field;
  they matter only when a script must speak a third-party protocol.
- **Compatibility locks.**  A secondary span into `compat.lock` would show the line that "accept the break" edits
  (needs a span for a position inside embedded bytes); a missing `compat.lock` is a bare C0201 (a help from
  `@embed_file` that knows it feeds `@compat.locked`); a table no locked type uses is not reported; a typo in the lock
  reads as a change in the code (validating lock shapes would name the lock line).
- **`std.db.orm`.**  `query_as(Row) { .. }` is spelled `query_as(Row, { .. })` because a method macro cannot take a
  plain argument and a trailing brace (M0006); the statement macros' parser state is fixed arrays, so a
  statement-heavy file costs seconds and over a gigabyte (a `std.meta.list.List` or `[]mut` field makes every value
  read out of the parser borrow all of it, B0002; borrow summaries that see a comptime-only struct's list as owned
  storage, or an interpreter that writes arrays in place, would fix it); parser tokens kept in a `List(Tok)` local
  gave later macro expansions an earlier statement's tokens (no small repro); text parameters bind `[]u8`, so a
  `String` needs `$(s.as_bytes())` (the generated `run` should take the argument's type).
- **Std prelude.**  `fmt` is not in the prelude (`import std.str.fmt` appears in most programs); `charmi fix --imports`
  does not remove unused imports, for lack of an unused-import diagnostic.
- **Flat helpers.**  `Str.lit(` and `dyn io.Writer(` sites in std and the examples move to the flat forms; remove
  `Str.bytes()` with an N0004 help naming `as_bytes()`; `[_]T` for charmc's hand-counted tables; `x = x +% y` to
  `x +%= y`; `List(u8).init(out.alloc)` sites to `init_like()`.
- **Split `std.crypto` out as an optional package**, so a program's aws-lc comes from a dependency.

## charmc codebase

- `List`-backed id tables (`NONE` sentinels, `.get(as usize)`, `u32.try_from(len)`) to `Arena(T, Id)` and `?Id`; manual
  `internal` / `oom(` helper sites; `.Variant => "Variant"` name arms (reflection would generate them; a few modules
  need `import std.meta as ..`); `examples/minecraft`'s manual `unlock`s to `with_lock`; arena accessors returning
  `?&Node` and the `?? return Err(Abort.Internal)` sites; splitting sema's `Checker` / `BodyChecker`; index loops and
  `say` builders; `TEMP(` markers that name unfinished work.  Struct keys need `pub` fields and no padding.

## Output size and runtime

- **Gpa 64-byte header per block**: a 16-byte block takes a 128-byte stride, and a slab with one live block is never
  returned.
- **RELR (`-z pack-relative-relocs`)**: a static-PIE linking libcrypto carries about 23,000 `RELATIVE` relocations
  (about 560 KB of 6.5 MB); the entry already applies RELR; check that the in-process lld takes the flag.
- **RELRO before init-array**: `mprotect` in the self-relocation entry as machine code; nothing registers init-array
  callbacks today.
- **Idle fiber wakeups.**  A fiber cannot wait on a socket and a `Channel` at once, so each connection fiber wakes every
  50 ms; needs a multi-source wait.

## Platform and tooling

- **macOS, unverified without a Mac.**  Rerun `tools/target_smoke.sh` and record the results (case-exact lookup,
  libclang.dylib against the bindings, the SDK's `zlib.h`, the `29_env_io` cross probe); find how a macOS header
  reached the `aarch64-linux-gnu.2.35` spawn probe (rerun with `CHARMI_NO_CACHE=1`, print
  `cheaders.preprocessor_commands`); `charmc bindgen /usr/include/X.h` mapping to the SDK; a `// run-hosts:` filter in
  `tests/unit/test_cross.py` in place of `CROSS_SKIP`; AArch64 static-PIE ASLR on a real kernel; `charmi watch` on
  macOS: `proc_listchildpids` in `sys.child_pids` (a cancelled `run`'s program keeps running) and native FSEvents /
  kqueue notifications (measure first).
- **WASI.**  `charmc test --target wasm32-wasi` should run under the WASI runner (needs `--no-run` today); F0204 at
  `import std.thread` should fire only when a refused function is reached; a file-I/O `--dir` example in the docs.
- **`charmi watch`.**  Path dependencies and workspace members are not watched; `--ignore GLOB` and nested
  `.gitignore`; which file changed and a run counter (needs per-file hashes).
- **Remote build cache and workspaces.**  Prefetch of a `--variants` build's `obj` entries and other members' `build`
  keys; one compile of a shared path dependency across members (per-module cache entries); `build --variants` stays
  `obj`-only until measured.
- **Build steps.**  The language server's stale-embed note recomputes the step key (git ls-files, `--version`, input
  hashes) on every analysis of the file: cache it by the step and its directory's listing, or run it on open and
  save only; the `Building ...` progress line goes to stderr even under `--json` (route it through the events sink);
  an `inputs` pattern that matches nothing, or names a path outside the step's directory, is silently ignored (K0206
  at the call would be better).
- **`getaddrinfo` on LLVM-libc.**  No DNS over TCP after truncation, no EDNS0, no RFC 6724 ordering, ignores
  `AI_ADDRCONFIG` (a name with more than 16 addresses); upstream `third_party/patches/llvm-libc` (each needs tests in
  `libc/test/src/`; correctly rounded `sinh` / `cosh` / `tanh`); drop each patch once a pinned release has it.
- **Package command UX.**  A `charmi add` usage error prints the whole usage text after its one-line reason (print the
  reason and `see charmi help add`); `charmi add file://$PWD/../repo` keeps `..` in the URL (canonicalize `file:`
  paths); `charmi update` prints "Unchanged N packages" and then fetch's "locked N packages" line; K0101 covers a
  module/dependency name clash, a `[patch]` without charmi.toml and a toolchain without the package (the clash should
  have a code of its own, with `charmi explain`); a moved-module hint for `import std.web`.
- **`charmi.llvm` package.**  Raw LLVM C API bindings and a safe IR builder, ORC JIT, `clang.compile_c`, `lld.link`;
  outside core std, static, embedded in release charmc.

# Backlog

Deferred diagnostic-quality and minor findings, one per line: slice, title, repro.

Triaged 2026-11-14: every entry below has an id, size, model and lane in docs/checklists/w21-backlog-plan.md; a lane
removes the entries it closes.


- user 2026-11-01, returning a capturing closure from a function: a closure literal's type is anonymous and cannot be named (D-094; `{closure@file:L:C}`), so `fn make_adder(n: i32) ??? { fn |n| (x: i32) i32 { x +% n } }` has no writable return type; `@type_of` cannot name the literal from a signature, and only non-capturing closures coerce to `fn` types. Design one (record in docs/decisions.md), e.g. an opaque return type inferred from the body (Rust's `impl Fn`; it must keep the closure's kind: linear if it captured a linear value, affine with a `&mut` capture) or returning a `dyn` view / `linear dyn` Box of a call interface (5c). Repro: there is no way to write `make_adder` today; the workaround is a hand-written struct with a `call` method (D-094).

- 5f (D-279 (f)), `BufWriter(W, N)` keeps about 5 x N bytes of stack at -O0 (by-value copies of its inline `[N]u8` in `init`, the local, `close`'s argument and destructure), so a 2 MiB buffer is P007 (10 MiB) at -O0 while -O2 keeps one copy: copy elision of by-value aggregates at -O0.  Repro: tests/backlog/5f_bufwriter_stack_copies.charmi (`charmc run`: P007 "may need 10493192 bytes").
- 6i review #8 (minor), two fibers waiting on one descriptor through `fiber.wait_readable(S, &src)`: on Linux the second gets an `IoError` at once (epoll `EEXIST`), on macOS kqueue replaces the first registration so the first waiter is never woken; documented on the functions (D-400), but a uniform refusal (e.g. the scheduler tracking a waiter per descriptor, or `EV_ADD` checked against an existing registration) would remove the macOS hang. Repro: tests/backlog/6i_two_waiters_one_fd.charmi (prints `a 1 b 3` on Linux).
- 6.1c (write-up, D-415), a fiber cannot wait on its socket and an `Inbox` (or two sources) at once, so every connection fiber in play wakes every 50 ms to drain its queue (the tick thread's packets wait up to 50 ms; an idle server of 50 players does 1,000 wakeups a second).  Repro: mc.net.server `play_loop` (`poll_packet`, then `drain`).
- 6.1c (write-up, D-402, D-414; D-2910), 16 never-taken fallbacks remain of 47 (lane minecraft converted the ones range analysis proves to `xs[a..b]` / `xs[i]`, and derived the move deltas from `i16.try_from`): loop-carried bounds (`trim`'s `a <= b` after two `while` loops, a count `n <= props.len` after a filling loop, `nlen` from another function) and NBT node offsets the parser checked; each needs a range fact kept across a loop or stored in a struct.  Repro: `git grep -nE '\.get\([^)]*\) \?\? &|\.slice\([^)]*\) \?\? (""|[a-z_.]+\b)' -- examples/minecraft`.
- 6.1c (decisions D-404, write-up proposal 5), a method named `send` (or `sync`, `name`, ...) hides the reflected property `T.send` (T015 in a `T.send` test of `Connection`; `InboxSender(T).send` has the same clash).  Repro: rename `Connection.send_packet` to `send` and build the "what may cross threads" test of mc.net.conn.
- 7a (decisions D-429; for 7b audit), a dependency's `[build] link_args` are passed to the linker unrestricted: `-Wl,-Map=/abs/path` writes a file outside the project at link time and `-Wl,-z,execstack` makes the stack executable; 7b lists them (`charmc audit` shows each package's `link_args` under its group, decisions D-431, D-436) but does not restrict them.  Repro: tests/backlog/7a_dep_link_args/ (`charmc build` there; see its dep/charmi.toml).
- 7d (decisions D-447..D-453; reworded by 7e, D-459), native Charmi AES and RSA (and TLS) would remove the dependency on OpenSSL (the gap of static builds is gone: libcrypto is built from source for LLVM-libc) and its 5 MB (a static `examples/40_crypto` is 5.9 MB, 4.8 MB stripped, a static hello 0.7 MB), and the host's libcrypto of dynamic builds.  Repro: `charmc build examples/40_crypto.charmi --static -O2` and `ls -l`.
- 7f (D-505), RELRO is made read-only by the generated `main`, after LLVM-libc's start-up has run the `.init_array` callbacks; the self-relocation entry could protect it before them (it would need a raw `mprotect` as machine code, like its failure path).  Nothing in Charmi registers an init-array callback today.
- 7f (D-501), the AArch64 static-PIE's ASLR has only been seen under qemu-user, which picks the load address itself; check it on a real AArch64 Linux kernel (`tests/run/static_pie_aslr.charmi addr`, twice).
- 7g (D-511) / 7h (D-522), `--c-malloc=charmi` under contention: tests/c_malloc/threads.charmi (8 std threads and one C thread, 200,000 rounds) takes 0.80 s against Scudo's 0.07 s (2.83 s before 7h's per-thread heaps).  What is left is mostly the `mmap` / `munmap` of blocks above 32 KiB (a 32-entry cache of mappings up to 1 MiB helps only partly); size classes or a larger cache up to a few MiB, or a per-thread mapping cache, would close more.
- 7g (D-509) / 7h (D-521), the Gpa (the correctness allocator, and C's under `--c-malloc=charmi`) gives a 64-byte header to every block and never returns slabs to the OS (Scudo and glibc release memory): a program that frees many small blocks keeps the RSS.  Returning fully empty slabs needs per-slab free lists (today a class's free list spans slabs).
- 7g (D-508), dynamic builds keep the platform's `malloc` (`--c-malloc=charmi` is D014 there): replacing glibc's `malloc` from the executable (glibc manual, "Replacing malloc") would also serve `ld.so`, every shared library and `dlopen`'d code, needs `__libc_memalign`-style behaviour and fork handling, and cannot be tested against the host's glibc versions.
- 7g (D-509), C's `malloc` family under `--c-malloc=charmi` has no `fork` handler: a child that calls `malloc` after a fork while another thread of the parent held the allocator's lock deadlocks (glibc and Scudo register atfork handlers; bionic's `malloc_disable` / `malloc_enable`, which cexport implements, are the manual form).  std never forks (it spawns with `posix_spawn`).
- 7h (D-519), `RawAllocator` has only in-place `resize_bytes`, so `Allocator.realloc` over the platform `malloc` always copies (glibc's `realloc` could `mremap` a large block, and grow small ones in place): a moving `remap_bytes` in the interface, used by `List` growth, would let the default allocator use `realloc`.
- 7h (D-520), `alloc_stats().peak_bytes` is a lower bound when several threads allocate (no counter shared by all threads; exact for one thread).
- 7g (D-511), a newer LLVM-libc that adds a malloc-family function to Scudo's `wrappers_c.cpp.o` fails the `--c-malloc=charmi` link with D002 naming it (by design, so Scudo is never mixed in): add it to std/heap/cexport.charmi and `staticlink.C_MALLOC_FAMILY` at the pin bump.
- 7f (D-503), a static-PIE that links libcrypto carries about 23,300 `RELATIVE` relocations (RELA: 24 bytes each, about 560 KB of the 6.5 MB executable); `-z pack-relative-relocs` (RELR, which the entry already applies) would shrink them to a few KB, but `zig cc` (the AArch64 linker) filters that flag out: decide once both linkers can take it.
- 7d (D-456), LLVM-libc's `getaddrinfo` (tools/llvm-libc-patches 0013) has no DNS over TCP after a truncated answer, no EDNS0 and no RFC 6724 ordering, and ignores `AI_ADDRCONFIG`: a static build keeps the addresses that fit in 512 bytes, in the order found.  Repro: a name with more than 16 addresses, or a server that sets TC.
- 7d (D-456), submit tools/llvm-libc-patches upstream (all unsubmitted): each needs LLVM-libc unit tests under `libc/test/src/`, and 0008 (`sinh`/`cosh`/`tanh`) correctly rounded results; drop each patch once a pinned release has it.
- 7d (D-457), `errno` of a cross target comes from `zig cc`'s bundled headers when the C compiler has none (macOS and AArch64 glibc on a Linux host): a target zig does not know and the compiler has no sysroot for is D013.  Repro: `CC=/bin/false charmi0 build --target aarch64-apple-darwin x.charmi` with no zig on `PATH`.
- 7e (D-459), libssl / TLS on LLVM-libc is not built (std has no TLS; `@link("ssl")` is D012 in static builds).  When `std.tls` arrives, add `libssl.a` to the OpenSSL entry (it needs the sockets BIOs `no-sock` removes, and probably `no-thread-pool`'s opposite).  Repro: `@link("ssl")` with `--static`.
- 7e (D-459), a trimmed libcrypto (`no-deprecated no-dh no-dsa no-ec no-chacha ...`) would save 1.65 MB of the 4.8 MB stripped `examples/40_crypto` (3.17 MB) and all tests pass with it, but a user's own `@link("crypto")` calls into EC, DH, DSA or ChaCha would then be D012 in static builds only; decide when `std.crypto` grows (ECDSA, X25519) or a size budget exists.  Repro: `tools/openssl_build.py` with the extra options (see D-459).


### Compile speed (D-1870, D-1871, 2026-11-11; the outside review's #1 adoption issue, docs/review-2026-11-10.md)
After D-1870's comptime-name index and D-1871's indexes the self-check is flat: no charmc function above 2% of the
self time, the phases (wall, load 5, `CHARMI_PHASE_TIMES`) ranges 8.8 s, linearity 7.3 s, borrow 7.2 s, sema
5.8 s, lower 4.8 s, resolve 2.9 s (37 s of CPU; 55 s before D-1871).  What is left is the cost of
`-O0` code itself (every `List.get`, `Map.get`, accessor and `?`/`oom` is a call) spread over the checkers, and
allocation churn (libc about 8%, the kernel about 7-14%).  Measured, not done:
- Done (D-1872): the chain builds its links and HEAD's charmc at -O2, and the tests, the tools and the bootstrap's
  comparison use that binary.  What is left of a charmc build is LLVM: an -O2 build of charmc spends about 170 s of
  its 185 s in `codegen` (the checkers about 11 s), one thread optimizing and emitting a 200 MB module.  Splitting
  the module for parallel code generation (LLVM's `SplitModule`, as `-flto-jobs`/`codegen-units` do) would cut the
  chain's HEAD build and the bootstrap's stages; the output must stay deterministic (stage 2 == stage 3).
- `heap.page()` scratch lists: about 900 sites (90 in lower.charmi) take a fresh `mmap` per list and an `munmap` per
  free (1.36M of each in one self-check); D-1871 moved the hottest six to the caller's allocator.  The rest (lower's
  `Fl` and `Ctx` lists, `lower_call`, `lower_rvalue`, `Fl.finish`) need an allocator threaded through; std has no
  public malloc-backed allocator outside `env.allocator()`.
- `lower.lower_for_checks` still builds the `HErrWiden` matches of the whole program for each comptime body it
  lowers (D-1871 only stopped the scan of every expression); a per-`Hir` cache of the check-only matches would
  drop the rest, if the new expression ids it saves change no output (needs the oracle).

- **11m summary pass (D-1720 item 6): +11-15% user CPU on charmc's `check`, pass about 0.75 s** (lane 11m-perf, 2026-11-11, -O2 builds; was +20%).  Next ideas:
  share the CFG, loans and liveness between a function's summary run and its check run (the setup is the same; about
  a third of what is left); fewer temporary lists per instruction in `transfer_holds` / `untrack_place`.

### Language ergonomics (Phase 11 closed 2026-11-14; docs/ergonomics-charmc.md, D-1814)

Phase 11 (`11a`..`11ab`) closed the `11a` combined ranking below.  Re-ranked open items from the `11v` re-study (`tools/ergo_counts.py` + `tests/run/ergo_log_query.charmi`, `D-1814`..`D-1815`) and slice reviews follow the closed-item record.

#### Remaining ergonomics backlog (re-ranked 2026-11-14)

1. **`Str` / `[]u8` ordering & `&"lit"` coercion (`11v` review, D-1815):** add `<` / `.cmp()` on `Str` (fixing `T007`'s `"== does not compare structs"` wording when the operator is `<`) and allow `&"lit"` to coerce cleanly to `&Str` in calls such as `Map(Str, V).get(&"key")`.
2. **Pattern narrowing & binding modes (`11e` & `11j` reviews):** narrow `let .. else |other|` to the remaining enum variants; support per-field binding modes in `match &mut` and irrefutable `let S { a, b } = ref` (`T001` help); emit `pub mut` in `N008` when the site writes or takes `&mut`.
3. **Loop-invariant & container flow facts (`#6` / `11n` follow-ups):** done in wave 21 (D-2760..D-2763).  Left from its review: `for x in &mut xs` on a `List` (T001 says `&mut &mut List` for a `&mut List` parameter; `as_mut_slice()` is the form); `math.min(usize, a.len, b.len)` is not proven (a call; `a.len.min(b.len)` is); P005's help after a kill should say "test the index after the change"; the T001 `for` help is one long clause.
2. **Pattern narrowing (`11e` review):** narrow `let .. else |other|` to the remaining enum variants (lane patterns unit 2).  Per-field binding modes, `let S { a, b } = ref` and N008's `pub mut` are done (D-2740..D-2742).
1. **`Str` / `[]u8` ordering & `&"lit"` coercion:** done (D-2747, D-2748).  The patterns unit 2 review's leftovers are done (w21 diag-misc).
2. **Pattern narrowing (`11e` review):** done (D-2745): `else |other|` is narrowed for `match other` and `let .V(x) = other`.  Per-field binding modes, `let S { a, b } = ref` and N008's `pub mut` are done (D-2740..D-2742).
3. **Loop-invariant & container flow facts (`#6` / `11n` follow-ups):** join `min(a.len, b.len)` bounds across `if/else` in `for i in 0..limit`, allow direct `for x in list` iteration without `.as_slice()`, and widen list-fact retention across non-mutating helpers.
4. **Tail-result error lifting & reflective builder (`11f` / `#5` / `11q` / `11u` leftovers):** lift `E2!T` at a function's tail (`Ok(x?)`), allow `@from` constructor mismatches / `CE.W` discard warnings, add a reflective enum/struct variant builder (`meta.build` for variants + partial linear error cleanup, `D-1807`), and move std `@compile_error` primary spans to user call sites (`D-1807`, `9a`, `D-1827`).
5. **Codebase migration & port-artifact cleanup (no language work needed):** migrate remaining `charmc/src` `List`-backed id tables (`1,255` `NONE`, `894` `.get(as usize)`, `376` `u32.try_from(len)`) to `Arena(T, Id)` + `?Id`, replace remaining `214` `internal` / `105` `oom(` / `132` `.Variant => "Variant"` arms, replace `examples/minecraft`'s `15` manual `unlock`s with `with_lock`, and reduce `charmc`'s `731` `heap.page()` sites (`D-1793`).
6. **Other open language/std follow-ups:** `mem.dispose(T, x)` on `?T` (`D-1776`), user `linear struct` `Sync` design (`11t` review), and C-compatible `@repr` on enums (`#15b`).

#### Closed Phase 11 items (2026-11-08 .. 2026-11-14)

- **#1 (`defer <call>`):** **Done in 11c (D-1620..D-1629).** `errdefer` fell `1,667 -> 950` in `charmc` (`2,470` `defer` calls).
- **#2 (error lifting on `?` via `@from`):** **Done in 11f (D-1650..D-1659).** `oom(` dropped `2,713 -> 105` (-96.1%). Review leftovers listed in item 5 above.
- **#3 & #10 (`e is PAT` & `let PAT = e else { .. }`):** **Done in 11d & 11e (D-1630..D-1649).** `bool-arm` `334 -> 40` (-88.0%), `None => {}` `1,518 -> 351` (-76.9%).
- **#4 & #15b (`==` on enums/?T/slices & explicit discriminants):** **Done in 11h (D-1670..D-1679).** `mem.eql` against literals `720 -> 0` (-100%).
- **#5 & std #3 (`std.meta` toolkit, type match, annotations):** **Done in 11p & 11q (D-1750..D-1769).**
- **#6 & #8c (`List.len()` / `mem.index_of` / `as` flow facts, `enumerate`):** **Done in 11n + `11n-phaseb` (D-1730..D-1739).** `coalesce-&0` `402 -> 58` (-85.6%).
- **#6a (inferred escape analysis / `@noescape` summaries):** **Done in 11m (D-1720..D-1722).**
- **#7 (disjoint-field receivers):** **Closed no-go (D-1740): use sub-struct pattern (idioms L4).**
- **#8a, #8b, #8d, #14, #15a, #15c (`Ok()`, linear closures, `[CONST]T`, `&[]`, variant fns, string branches):** **Done in 11b & 11f (D-1610..D-1619, D-1651).** `Ok({})` `2,015 -> 6` (-99.7%), `no_labels()` `44 -> 0`.
- **#8e & std #6 (`new_like()` & `Shared(T)`; `init_in` dropped):** **Done in 11t (D-1790..D-1793).**
- **#9 (`?` on `?T` via `@from(None)`):** **Done in 11g (D-1660..D-1669).** `internal` `1,773 -> 214` (-87.9%).
- **#11 (string-literal patterns):** **Done in 11i & 11w (D-1680..D-1689, D-1820..D-1825).**
- **#12 (niche `distinct` ids & `Arena(T, Id)`):** **Done in 11l (D-1710..D-1719);** `charmc/src/ids.charmi` migrated, `List`-backed call-site migration open in item 6.
- **#13 (`pub mut` fields):** **Done in 11j (D-1690..D-1699).** `accessor fn` / `ck.ds()` `125 / 1,170 -> 0 / 0` (-100%).
- **#15d, std #1, std #2, std #4, std #8 (std helpers, `with_lock`, `std.ascii`, `List.find`/`position`, `X.init`):** **Done in 11r (D-1770..D-1779).**
- **std #5 (`std.cli`):** **Done in 11u (D-1800..D-1812);** 11u findings `(a)`–`(k)` remain below.
- **std #7 (`std.wire`):** **Done in 11q (D-1760..D-1769).**
- **std #9, #10, #11, #12 (composite map keys, `sort_by_key`/`sort_by_ctx`, `meta.tag_name`, `fmt` to `List(u8)` + widths):** **Done in 11s (D-1780..D-1785).** `packed-key` `87 -> 44`, `name-arm` `260 -> 132`.
- **Additional Phase 11 slices:** `11k` `distinct` numerics (`D-1700..D-1709`), `11w` `Str`/printing (`D-1820..D-1829`), `11x` closures/inference (`D-1830..D-1833`), `11y` `std.pipe` (`D-1840..D-1849`), `11z` network demos (`D-1850..D-1859`), `11aa` LSP quick fixes & generated `deinit` (`D-1860..D-1869`), `11ab` codegen builder (`D-1880..D-1889`), and `11v` Rust mapping in `docs/getting-started.md`, `idioms.md` cleanup, & re-study (`D-1813..D-1815`).

*(Original `11a` / `11u` / `11f` detailed review notes preserved below where open items remain.)*

- 11f reviews (2026-11-10): (a)-(f) done in errlift (D-2770..D-2774).  (g), (h) done in errlift2 (D-2776, D-2777).  Open from errlift ergonomics review: T001 for a multi-payload / payload-free constructor where a `fn(u32)` is expected has no help naming the arity; W008 does not cover a bare payload-free `E.A` statement; the L001 of `build` with a linear field without `deinit` could say to add one.
- 11u reviews (2026-11-11), open: (a) bare `bool` annotation fields (`@arg(positional)`); (b) reflective enum variant constructor; (c) untyped integer in tuple `T004` help; (d) comptime `cli` default validation; (e) std `@compile_error` call-site primary span (`D-1807`); (f) shell-quoting program names in `write_completions`/`write_man`; (g) `W003` instantiation notes; (h) overflowing duration diagnostic; (i) `µs` unit alias; (j) enum variant `.doc` rows; (k) `--no-x` / nested subcommand completions (`D-1810`).


### Found by the 11c reviews (2026-11-10)
Fixed in the slice: `defer unsafe { .. }` / `defer comptime { .. }` (accepted, then a formatter I001) are S001 again; the T024 help names
`defer f.close()` (not `?`); the T038 help for a `defer` in a deferred call; the L001 "already moved into an operand" help also at a
`break` / `continue`; the docs say that a deferred call's result is dropped and how a one-branch hand-off is written.  Fixed after the
reviews (2026-11-11, each with a test): `defer drop1({ a })` then `return a` was L002 (a block argument names its tail's value now,
run/defer_block_argument); L012 says "consumed by another `defer`" when a later `defer` consumed the value at the same exit
(reject/l012_defer_consumed_by_defer); the L010 help for a value made inside a `defer` block no longer suggests a `defer` there
(reject/l010_defer_block_value_made_inside); `defer t.redeem` is one T038 that names `defer t.redeem()`, without the N003
(reject/t038_defer_method_without_call); the L001 help for a parameter says "at the top of the body" (reject/l001_param_defer_help);
std.sync is in llm.md §8.  The review friction (L003 at a one-branch hand-off, one L001 per value, consuming methods, nested
call-form `defer`, `defer { r }.drop()`, a deferred `E!T`) was settled in w21 diag-linear (D-2710..D-2719).

### Found by the 11e reviews (2026-11-10)
Fixed in the slice: no N001 cascade after a `let .. else` pattern of the wrong type, an N001 help for a pattern name used in the
`else` block, L014 (not the generic L006) for a tuple or struct of linear enums, T023 wording "unreachable alternative" for a dead
`|` alternative of an `is` / `let .. else` pattern, the always-true `is` test no longer T023 (D-1630 item 8 promised it), docs on
what `else |other|` binds.  Recorded, not fixed:
- Done (D-2745): `else |other|` is narrowed to the values the pattern did not match.  Not narrowed: `other` passed on
  to a function or captured by a closure (only a `match` / `let` of the name itself).

### Found by the 11d reviews (2026-11-10)
Fixed in the slice: the L014 hole for a refutable sub-pattern under a named variant (`Ok((a, Some(c)))`), the T052 help for `or` / `not`,
S007 for `is` chained with a comparison.  (The T007 `*e` help for `t +% e` with `e: &T`: done, D-1831.)

### Found by the 11j ergonomics review (2026-11-10)
Fixed in the slice: S001 for module-level `pub mut const` and for `mut pub x: T` (one error each, no cascade); the L011 help for a
consuming method on a field behind a `&mut` and the L005 help for assigning over a linear value behind a reference now name
`mem.replace(T, &mut place, new)`; llm.md shows that idiom.  The rest (N008 `pub mut` for a write, per-field binding
modes, `let S { .. } = ref`) is done: D-2740..D-2742.

### Ergonomics friction found while porting charmc (Phase 8, 2026-11-07)

- `Ok(..)` as a match arm's value needs a type annotation (same as 11f review (h)).
- Arenas moved into a `Checker` and back (8zb item 5, 2026-11-09): `mem.replace(T, &mut x, T.init(alloc))` pairs remain in
  driver.charmi (15), fmt.charmi (9), macros.charmi (8), lsp (6): each moves an owned arena (Diagnostics, Ast,
  TokenArena, Resolve) into a struct that owns it for the phase and takes it back, because a struct cannot hold a `&mut`
  to a caller's value across calls (no struct-lifetime borrows, D-086).  sema.run's repeated list moves went to two
  generic helpers (`move_list`, `put`).  A view struct with `&mut` fields would remove the rest; blocked by D-086.

### macOS, unverified without a Mac (D-514..D-518, 2026-11-07)
- Rerun tools/target_smoke.sh on the Mac (scratch/macos-recheck.md) and record it under D-386: the case-exact lookup,
  Homebrew OpenSSL discovery, libclang.dylib (Xcode CLT libclang vs the bindings 18.1.1), the SDK zlib.h and the
  29_env_io cross probe were checked only with fakes on Linux.
- Find how a macOS header reached the `aarch64-linux-gnu.2.35` spawn probe (D-517 guards against it without a
  reproduction): rerun with `CHARMI_NO_CACHE=1` and print `cheaders.preprocessor_commands`.
- `charmc bindgen /usr/include/X.h` itself (not the harness) could map to the SDK on macOS.
- A `// run-hosts:` filter in tests/unit/test_cross.py's corpus_programs in place of CROSS_SKIP.

### Distinct numeric types and units of measure (user, 2026-11-07; design answers below, not yet scheduled)

**`distinct` landed in phase 11k (D-1700..D-1705); open friction from its reviews (2026-11-11):**
- `std.mem.zero_is_valid(T)` is true for every integer kind, so a `distinct(.niche = 0)` type counts as
  zero-valid (std-internal: `Box.new_zeroed` is `pub(package)`).  `T.niche` exists (D-2840); phase B (lane
  lang-misc, DN4-B): `return T.niche != Some(0)` in the integer branch, std/mem.charmi:609.  The range analysis
  ignores niches (a precision loss, not a hole).  (D-1715)
- `fuzz` of a niche distinct type can generate the niche (`fuzz "x" (a: distinct(.niche = 255) u8)` fails with
  a = 255): std/testing.charmi `fuzz_int` truncates raw bits to `T`.  Phase B with DN4-B (lane lang-misc): skip
  `T.niche` there (`T.try_from(x) ?? T.MAX`, typed since D-2842).  (lane reflect review)
- `?comptime_int` (lane reflect, D-2840): `==` is T007 and `x is Some(5)` is T001 "expected `comptime_int`, found an
  integer pattern" (sema/pattern.charmi `int_pattern` has no `ComptimeInt` arm); comptime_int is comparable, so its
  option should be too.  Repro: `const A: ?comptime_int = Some(5)` then `comptime if A is Some(5) { .. }`.
- `.niche` without `= N` meaning "the base's MAX" (11l's ergonomics default spells `.niche = u32.MAX`; the shorthand
  needs an AST field plus macro, formatter and LSP plumbing; D-1713 (1)).
- `d / d` of an `.additive` type (a dimensionless ratio) is T058 (`a.raw() / b.raw()`); units of measure collapse
  it to the base automatically, so it waits for them.

Motivation: safety-critical use (unit confusion, e.g. the Mars Climate Orbiter's lbf*s vs N*s).  Charmi has no
general operator overloading, so units are a compiler-known type (like `Range(T, lo, hi)`) whose dimensions are
computed at compile time; zero run-time cost.  The user's answers to the open questions:

- **Order:** `distinct` numeric types first (one slice), then units built on the same mechanism (about two slices).
- **`distinct` operators: opt-in sets.**  `const UserId = distinct u64` gets comparison and hashing only;
  `distinct(.additive) f64` adds same-type `+`/`-` and scaling by the base type; `distinct(.all)` inherits every
  operator.  Mixing with the base type or another distinct type needs an explicit conversion.  Integer rules
  (overflow proofs, `+%`, `checked_*`) apply unchanged.
- **Unit syntax: infix `in`** in types: `fn speed(d: f64 in m, t: f64 in s) f64 in m / s { d / t }`.  Unit
  expressions are comptime products/quotients of unit constants (`N = kg * m / (s * s)`); values are written
  `9.81 * m / s / s`.  `as` between units is forbidden; conversions are explicit (`d.to(km)`).
- **Affine quantities: point/delta pairs** (as Boost.Units / mp-units): point - point = delta, point + delta =
  point, point + point = error; conversions apply offsets (deg C <-> K) to points only.  std.time's
  `Instant`/`Duration` are the existing hand-written instance.
- **Angles: their own dimension.**  `rad` is a base dimension, `deg = rad * pi / 180`, trig takes angles;
  `angle * radius` gives `rad*m` and needs an explicit strip to a length.  (Same treatment to decide for sr and
  cycles / Hz vs rad/s during design.)
- **Integer quantities: proof rules + explicit rounding.**  Units on integers are allowed (`i32 in mm`, `u64 in
  ns`); up-scaling conversions must be proven not to overflow (or use `checked_to`); down-scaling only via
  `to_floor` / `to_round` / `to_exact` (`?T`).
- **Dimensionless and boundaries:** fully cancelled results (`m / m`) collapse to the base type automatically; FFI
  (`extern "c"`), `fmt`, `json` and I/O require `.value_in(unit)` (or a unit-aware fmt/json that prints the unit),
  so units never vanish silently.
- **std units:** SI base and derived units (N J W Pa Hz C V ...), SI prefixes, `rad`/`deg`, time units up to days,
  and information units (bit/byte with SI and IEC prefixes).  Everything else is user-defined
  (`unit.base("..")`, `unit.derived(..)`) or a later package.
- Both slices follow CLAUDE.md's "Language features must be ergonomic" gate (before/after on real code,
  common case first, readable diagnostics, comparison with F#/Boost.Units/mp-units/uom, an ergonomics reviewer).
- Still to design: diagnostics that print `m/s^2`-style units (the main usability risk; Rust's `uom` is the
  cautionary example), generic code over a comptime unit parameter, `sr` and Hz vs rad/s, formatter/LSP support.
- 8zb (decisions D-1373), a local binding silently shadows an import alias of the same name (`import sema.variants as tv` and a pattern `TypeValue(tv) => tv.value` in one function): moving code between charmc modules had to rename locals (`hty`, `tv`, `stmts`) or qualify calls. Consider a warning when a local binding shadows an import alias that the same function also uses, and allowing a module to name itself by its full path (`sema.static_paths.x` inside sema/static_paths is N001 today). Repro: any module with `import a.b as x` and `let x = ...` followed by `x.f()`.

### Charmc gaps found by the M4 test port (2026-11-09; docs/checklists/phase8zc-m4-triage.md)
Each is an `@unittest.expectedFailure` in tests/unit (grep `charmc gap`); fix the gap and the test starts passing (remove the marker).
- Aggregate constants emitted as 3 globals; the printed name
  of an instance's error set (`parse(T = u8).Error { Bad }`, charmi0 `parse(u8).Error`; cosmetic, the display rule of
  D-124 holds).  Fixed by the bugfix lane (2026-11-11): P001 help for macro-made code, the cycle span, the T004 member
  note; the concurrent `git init` of a package mirror (`fs.File.lock`, D-1962); an entry file in a later source root;
  the `--c-malloc=charmi` collision help; `build --emit-obj` of a static manifest without its LLVM-libc.  Not
  charmc's: the dependency entry-point notes (charmc prints them; the test shim reads no `note:` lines).
- 8zb item 7 (2026-11-09), comptime memory and the 8 GiB pipeline stack: `ct.eval.read` deep-copies every aggregate it reads into the append-only Values arena (copy-on-write needs a share count per aggregate and every writer -- `write`, `set_elem`, `set_payload` -- to un-share first; a missed writer is a silent miscompile), and `main.PIPELINE_STACK` (8 GiB of address space) is sized by `MAX_EVAL_DEPTH = 100000` plus a `-g` charmc's frames (D-1260, D-1364).  Baseline to beat: self-build peak RSS 2,844 MB, stage 2 353 s (-O0).  A slice of its own with the whole comptime corpus (tests/comptime_semantics) as its net; not before Phase 11's language slices.
- audit 2026-11-10, 8zb leftovers: item 4a (split sema's `Checker` / `BodyChecker` god objects), item 7 (comptime `read` deep copies; see below) and item 9 (idiomatic rewrite of the transliterated code: about 1,900 index loops, 2,400 `say` message builders) are open in docs/checklists/phase8zb-cleanup.md, and charmc/src still has 645 `TEMP(` markers (`grep -rn 'TEMP(' charmc/src`, 654 -> 645 since item 10's count) that name work not done; spec 11 Phase 8's "Post-bootstrap cleanup" box stays unticked for this.

### Annotations (phase 11q, 2026-11-11)

- `@json.field(skip = true)` on a field decoding cannot fill (not `?T` / `bool`) is C011 whose primary span is
  std.json's `@compile_error`, with the user's `decode` call as the secondary and the field only named in the text
  (ergonomics review of unit 6).  Pointing at the annotated field needs `@compile_error` with a user span (C014,
  D-1760) or an annotation-time check hook for library annotation types; both are language work of their own.
- std.json has no one-call encode to bytes / decode from text (`ListWriter` + `json.Writer.init(dyn io.Writer(..))`
  + `finish` to encode; `parse` + `decode` + `deinit` to decode); a `json.to_bytes(T, alloc, &x)` /
  `json.decode_text(T, alloc, text)` pair would make the common case one line (ergonomics review of unit 6; std API
  work outside the dotted-names change).

### Build cache follow-ups (phase 12a, 2026-11-11; D-2000)

- `--static` builds have a `build` entry (D-2805).  `build --variants` stays `obj`-only until measured (D-2804).
- **Incremental sema (proposed slice, D-2010, user's call).**  12b's measurements: a one-function edit of
  examples/minecraft re-runs resolve, sema, comptime and lowering of the whole program (7-8 s of a 10.4 s `check` on
  a loaded host); 12b's `check` namespace removes only the checkers' share (27%; 56% for charmc).  The planned "< 300 ms
  after a one-function edit" needs sema and lowering per declaration, re-run only for what the edit reaches (rustc's
  query system, Zig's `-fincremental`): sema's whole-program `Checker` made demand-driven.  Size it after 12b part C
  has measured what is left.
  Target: < 300 ms for a one-function body edit of minecraft with the release charmc; rough size 30-40 agent-hours
  (refine after part C); risk high (sema's whole-program `Checker`, 77,000 lines).
- **Language server: staged analysis (12b ergonomics review).**  Every analysis runs lowering and the three checkers
  (4.9 of 10.3 s at -O0, 0.98 of 2.05 s at -O2 after an edit of minecraft) before a request on a stale document is
  answered; hover, completion, definition and signature help read only the index (sema).  Answer requests after
  resolve + sema, then run lowering and the checkers for diagnostics (check first that `index.build` needs no CIR);
  an analysis cannot be cancelled once started.
- **The replay re-hashes every file the compile read** (measured D-2800: a hit is 0.02 s user, not worth a memo) (sha256 of std and the program on each hit); a stat-keyed
  memo of file hashes would make a hit cheaper (Go's approach), if measurements show the hashing matters.

## 9a `@embed_dir` leftovers (ergonomics review, 2026-11-10)
* `Entry.etag()` / `etag_matches` added (D-2820); `etag_matches` takes one tag, not an `If-None-Match` list or `*`.
* A `[` in a glob is C004 (no character classes; D-2820), so a literal `[id].html` name cannot be matched.
### Closures and inference (phase 11x, 2026-11-11; D-1830, D-1831)

- **A closure bound's result taken from the closure** (D-2690 follow-up): `comptime F: fn(&mut T) R` needs `R` known
  before the closure is checked, so `fiber.with_lock` / `Mutex.with` (`F.result`) cannot take a bound and their
  closures keep writing `(t: &mut T) bool`.  A design: `comptime F: fn(&mut T) _`, the closure's written (or tail)
  result standing for `_`.

### std helpers left after 11r (2026-11-11; D-1770..D-1775)

- **`mem.dispose(T, x)` on `?T`** (11r checklist item 1): not added in unit 2 (D-1776); `o.consume(fn (x) {
  x.deinit() })` covers the call sites, and std's `mem.disposable` would need an `is option` comptime query.
- **11r-2 ergonomics review (2026-11-11), deferred.**  (1) A `void` closure accepts a trailing value
  (`fn (back) { back.deinit(); 7 }` compiles; `return 7` is T001): general tail-value rule for `void` functions,
  not the helpers'; decide with the language owner whether a non-`void` tail in a `void` body is an error.
- **11r ergonomics review (2026-11-11), deferred.**  ((1)-(3) done in w21 diag-misc.)  (4) No `String.push_bytes([]u8)` / `Str.from_ascii`: ASCII bytes go through
  `Str.from_utf8(..)?`.
- **11r ergonomics review (2026-11-11), deferred.**  (1) `ok_or` / `ok_or_else` take no hint from a `let` annotation
  (built-in methods do not see the expected type); only the enclosing `E!T`.  (2) N001 for a name in a closure's
  capture list `|n|` does not say captures name existing locals.  (3) N001 for `String` / `Str` has no "import
  std.str.String" help.  (4) `String.push_bytes([]u8)` / `Str.from_ascii` added (D-2820).
- **LSP: a `let` bound to a desugared built-in call** (`let r = o.ok_or(.X)`) has no type in the index, so `r.`
  completes nothing (a `let w = f()` does).  The index takes a `let`'s type from its init; the desugared block's
  type is not recorded there.

### wasm32-wasi follow-ups (lane wasm, 2026-11-11; D-1940..D-1950)

- **Ergonomics review, deferred.**  (F2) `charmc test --target wasm32-wasi` needs `--no-run`: it could run the test
  binary under the WASI runner as `charmc run` does (wasmtime or `$CHARMI_WASM_RUNNER`).  (F3) D005 is reported at
  the `import`, so a portable program cannot import std.thread at all, even behind `comptime if target.is_wasi()`;
  better: refuse only when a refused module's function is reached in the call graph.  (F4) a file-I/O example run with
  `--dir` in the docs (llm.md says that without `--dir` every open is `Os(44)`, WASI's ENOENT, and to test the
  error kind).  (F8, the WASI SDK's location, is in llm.md.)

## 12c part 3 (D-2023) left open (2026-11-11)

- D-numbers in user-facing helps: swept in the build-command messages (deps, driver, resolve, project, features,
  targets; D-2700).  Still there: the sema checkers' helps (`linearity`, `borrow_fn`, `ct/*`, `callgraph`), which
  say `(decisions D-NNN)`; a sweep of those is its own change.

### 11ab findings (charmc code generation readability, 2026-11-11; D-1883)

- **Reading a Copy field of a base passed `&mut` in the same call is B001** (borrow checker, two-phase borrows):
  `global_or_declare(fb.g, "environ", fb.g.ptr_type)` and `message_with(fb.g, .., wasi_stack_size(fb.g.opts.main_stack), ..)`
  (charmc/src/codegen.charmi `gen_main_wasi`, `gen_main`, `protect_relro`: 4 sites) need the field in a `let` first,
  while `fb.store_i64(thread_stack_size(fb.g.opts.main_stack), size)` (a method receiver) is accepted.  Rust evaluates
  the arguments before activating the `&mut` (two-phase borrows).  Repro: `fn f(a: &mut S, n: i64) {}` called as
  `f(x.s, x.s.n)` with `x.s: &mut S`.
- **A method cannot be named after a built-in type** (11w naming table): `fn i64(self: &mut Self, v: i64)` on
  `FnBuilder` is N002 "`i64` is a built-in type and cannot be redefined", although `fb.i64(0)` (the slice's target
  spelling, like Cranelift's `ins().iconst(types::I64, 0)`) is unambiguous after a `.`; charmc spells it
  `fb.const_i64(0)`.  Repro: any struct with `fn i64(self: &Self) i64 { 0 }`.
- **No default arguments** (11x): `fb.binop(op, l, r, "")`, `fb.ptr_to_i64(v, "")`, `fb.load_i64(p, "")` pass an empty
  IR name at nearly every call (FnBuilder could grow `_named` variants, which is the copy-a-variant pattern the
  conventions forbid).
- **A message with a number known at generation time** still takes `List(u8)` + `[20]u8` + `fmt_u64` + `deinit` in
  charmc (now once, in `message_with`); std's `fmt(..)` gives a `Formatted` that still needs an allocator and a release
  to become bytes (11w: a comptime `fmt` to a `[]u8` when every argument is comptime-known would make it one line).
- **11g follow-up: arena accessors that only held the `None` fallback** (D-1661).  With `Abort.Internal` marked
  `@from(None)`, an accessor `fn node(self, id) Abort!&Node { match self.nodes.get(..) { Some(n) => Ok(n), None =>
  Err(.Internal) } }` can return `?&Node` (idioms E4); changing them touches every caller, so phase B left them.  Also
  the 77 `?? return Err(Abort.Internal)` sites the codemod kept (non-chain operands, closures).
### Allocate-like and `Shared(T)` follow-ups (phase 11t, 2026-11-11; D-1790..D-1792)

- A user `linear struct` is never `Sync` (D-350: only std overrides), so `Shared(MyStruct)` cannot cross threads;
  share std containers / `String` / free types, or `Shared` per field.  A user-declarable "immutable through `&`"
  marker (or `Sync` derived for linear structs of `Sync` parts with no raw pointers or fds) would lift it; it needs
  a design (sockets are linear structs of an `i32` whose `&self` methods do I/O).
- Migration done in phase B (D-1793).  Left: the 222 charmc `heap.page()` uses with no allocator in reach (D-1793
  item 1); the 79 `List(u8).init(out.alloc)`-like sites could become `new_like()` where the receiver has the same
  type (cosmetic, no codemod yet).
- Borrow (found by the borrow lane's review, 2026-11-14), a call that stores a loan of one `&mut` parameter into memory
  behind another (`spawn_into(&s, &mut q, &mut x)` pushing a handle of a fiber that borrows `*x` into `q`) does not
  make the caller's `q` hold the loan of `x`: `x = 7` while the fiber is queued is accepted (unsound).  Summaries say
  only "kept", not "kept in argument j"; needs a per-parameter store target in `Summary`.  Repro:
  tests/backlog/borrow_param_stored_into_param.charmi.
- The Minecraft writer fiber can now clone each `Payload` under the queue lock (D-2850: a `Shared` clone keeps
  no loan on the guard); the server still copies bytes into its `stash` (unchanged code).


- 11p (D-1750 item 5, user decision default), a type match `comptime match F { bool => .., u8 => .., _ => .. }` (C012
  was planned for "no arm matches"): deferred in favour of `comptime if F == bool {..} else if F == u8 ..` chains, which
  11h made legal; a match needs arms that parse as types (`List(u8)`, `?T`, `[]u8` are not patterns) and guards for
  the `is_option(F)` / `.Struct and F.has("WIRE")` arms.  Repro: examples/minecraft/src/mc/proto/codec.charmi `put_value`.
- 11p (D-1750 item 6), `meta.TypeSet`: generators that walk nested types keep the visited set as a byte string of
  names (codec: `|`-separated `seen_has` / `seen_add`; std.json.derive: length-prefixed); a comptime set of types
  needs comptime `[]type` values.  Repro: `seen_has` in examples/minecraft/src/mc/proto/codec.charmi.
- 11p review (D-1755 items 2, 6), comptime string builders: a recursive function that returns a `[]u8` built from a
  value computed inside a `comptime { }` block (`header(f.ty, text.concat(p, "."))` inside `comptime { for f in .. }`)
  is C008 "`f` is not known when this call is checked"; and C012 points at the whole `text.fmt` call, not at the
  tuple element it cannot show.  Repro: a nested CSV header generator over `T.fields` returning `[]u8`.
- 11p phase B (D-1756), std/str/format.charmi keeps a comptime `cat` with `unsafe` writes for `Formatted.text`'s
  buffer (not a message), which `text.concat` could replace once measured.  (`hides_reflection`'s two copies are
  one since D-1757.)

### Strings and printing follow-ups (phase 11w, 2026-11-11; D-1820..D-1826)

- **11w review leftovers** (D-1827): C011 of a malformed `io.println(..)` points into std/io.charmi instead of the
  call; a bare `let x = "abc"` is `&[3]u8` (by design; the N004
  help names the annotation).  (LSP hover on a coerced literal and `len` in completion after `xs.`: done, D-1829.)
- **w21 diag-misc ergonomics review, open (minor):** a `!void` body ending in a `let` or in a value-yielding `x?`
  (`E!u32` -> `u32`) has no T001 help (only a `void` tail does); the fmt-width N001 help says "declare it before the
  call" also inside a closure, where it needs a capture too, and its span is the whole `fmt(..)` call, not `w$`;
  `io.println(out, ..)` with `out` not a reference names the macro's expansion in its T001; `u.eq("abc")` with
  `u: Str` is T001 (`&Str` vs `&[3]u8`: a literal argument is not read as a `Str`).  DN10 (a warning for a local
  shadowing an import alias; a module naming itself by its full path) was not started (time box).
- **`out.println("x = {}", x)` with a format string** (D-1829 (3)): needs a method that is a macro (macro expansion
  resolves callees by name, before the receiver's type is known).  Today `io.println(&mut out, "x = {}", x)` or
  `out.println(fmt("x = {}", x))`.  (`String` as an `io.Writer`, so `io.print(&mut s, ..)` appends: done, D-3280.)
- **11w unit 2 ergonomics review** (D-1829): a `!void` body ending in `x?` (a `void`) is T001 with the D-124
  inferred-set help; the help should say "end with the call without `?`, or `Ok()`" (hit three times).  `xs[i]` on a
  `List` is T007 with no help (name `xs.get(i)`).  `out.println(42)` is T065 (an untyped literal; `n` or `42 as
  i64` print); `out.println(&s)` with `s: Str` errs inside std (T001 on `[]u8`), a reference should be read through.
- **`String` inside another value in a pattern or `==`** (D-1829 (1), (2); deferred again by D-2746: needs a view pattern
  kind with its own lowering in `test_pattern`, M-L): `Some("x")` on a `?String` is T016,
  `(owned_pair) == ("x", 1)` with a `(String, u32)` value is T007; bind the element and compare with `==`.
- **Phase B migration** (11w items 9-10, needs a seed on phase A's master commit): std's 20 `Str.lit(` and 8
  `dyn io.Writer(`, examples' 52 `dyn io.Writer(` (25 files), the Minecraft server's 4 `Str.lit(` and `.bytes()`
  calls, tests/run print boilerplate (`write_to(dyn io.Writer(&mut o))` is now `write_to(&mut o)`, D-1829); then remove `Str.bytes()` with an N004 help naming `as_bytes()`;
  tools/ergo_counts.py rows `Str\.lit\(`, `\.bytes\(\)`, `dyn io\.Writer\(`.
### Flow facts follow-ups (phase 11n, 2026-11-11; D-1730..D-1732)
- 11n-c (D-1733): done: `x as usize` after `x >= 0` (a P008 obligation, sema T012 only for narrowing and negative
  literals), `try_from` keeping its input's facts (a test), `xs.indices()` (decided against: `0..xs.len()` is proven).
- A sema error (T007 for a temporary list) hides every P005 of the file, since ranges runs only on a clean check
  (FF3, D-2760..D-2769): needs per-function sema error tracking and a lowering that skips errored bodies.
- `if i < xs.len() and j < xs.len() { xs[j] }` on a `List` is P005 (the slice form is proven): the second test's
  length is a call result whose equality with `xs.len` is dropped at the `and`'s join, while its pred keeps the fact.

- 11s (D-1781), struct keys need `pub` fields and no padding: std's reflection sees only `pub` fields, so it proves no
  private data by `sum(field sizes) == K.size`; `{ pub a: u32, pub b: u8 }` is refused.  A reflection member counting
  hidden fields (`T.private_fields`, D-2841, landed in phase A) would allow padding; needs a seed.
- 11s (D-1785), `fmt("{:>w$}", x)` with no `w` in scope is N001 at the call without a fmt-specific help (the macro
  cannot test whether a name exists).
  hidden fields (`T.private_fields`, charmc reflect.charmi `field_rows_in`) would allow padding; needs a seed.
- 11s, remaining migration items (item 8; `charmc` typed tuple-key maps and `support/sort.charmi` -> `sort_by_ctx`/`mem.compare`
  done, bit-tagged/hash `u64` maps like `llvmir.bases` and `resolve` `mkey` intentionally kept): the ~255 irregular name
  arms (most map to text that differs from the variant name; `sema/macro_body.charmi` `delim_text` needs `import std.meta as ..`
  because a local fn `meta` clashes), and the decimal formatters.

### Annotations and `build` follow-ups (phase 11q unit 2, 2026-11-11; D-1760 "Reviews of unit 2")
- `build(P, ..)` cannot drop the linear fields it built when a later field's value fails (`?`): L001, exactly as a
  hand-written literal (tests/reject/l001_build_linear_partial.charmi).  Decoders with linear fields keep
  errdefer-guarded locals.  Fix: `build` reads fields into hidden locals with an `errdefer` that disposes each
  (`mem.dispose`) when a later one fails; owner: 11q unit 5 (Minecraft migration, which needs it for `gen_decode`).
- `f.annotation(A)` / `of_field` accept any struct `A`, also one never used as an annotation: a typo of `json` for an
  unrelated struct reads `None` silently.  Needs a notion of "annotation type" (D-1760 has none by design).

### std.wire follow-ups (phase 11q unit 3, 2026-11-11; D-1766 "Reviews"; owner: 11q unit 4 unless noted)
- Linear fields in wire messages are a compile error until `build` releases the fields it built when a later one
  fails (the entry above); then lift the check (std/wire.charmi `linear_message`).
- Done in unit 4 (D-1767): length-delimited sub-messages (`.Sub`, `out.mark()` / `out.prefix_from`), a per-field
  varint byte cap (`max_bytes`).  Bit fields (`@wire.bits(n)`) and conditional fields (`@wire.present_if`) are done
  (lane std-wire, D-2780).  Open from that lane's reviews: `present_if` reads only a flag of the same struct (MQTT's
  `qos` is in the outer fixed header); encode drops a `Some` whose flag is clear silently and `Missing` does not name
  the flag; `OutOfRange` could print the range (-8..7); `VarIntTooLong` does not say its cap; a `.Sub` `TooLong` from
  `prefix_from` has no unit; an uncaught `wire.Error` out of `main` prints only the variant (not `format`).
- Decoding a `[]T` list (T not `u8`) is a compile error (decode never allocates): a lazily decoded view type
  (`wire.Seq(T)`: validated at decode, items decoded again on iteration) or an allocator-taking `decode_alloc`; the
  Minecraft codec needs neither (its non-byte lists are clientbound).
- Annotations on enum variants (11f's `@from` path in parser.charmi `parse_member`): no std.wire form needs them since
  dispatch enums carry `@packet` structs; wanted by std.json / std.cli variant renames.
- From the unit 4 ergonomics review (D-1767 "Reviews"; `max_bytes` on prefixes done, D-2780): `invalid(offset, value)` takes only a number (a reason
  string would put a reference in `Error`, D-1766: a static-string table index would do); custom codecs repeat
  `comptime proto: Protocol, .., cx: Ctx` even when `cx` is unused; `max_bytes` on `.Str` / `.Bytes` / `.List`
  prefixes (only `.Sub` and varint fields have it); conditional fields block a declarative MQTT PUBLISH.
- From the Minecraft migration (unit 5, D-1768; owner: a std.wire follow-up unit unless noted):
  * Done (lane fielddefaults-b, D-3265): `Protocol.unit` (default `.Bytes`); Minecraft sets `unit: .Utf16` once.
  * `dispatch_skipping(.., &E.SKIP)` (D-2780) removed `codec.dispatch`'s loop; the server's `read_login` still loops
    (it reads frames, not packets), and `skip = (..)` on the enum waits for the item below.
  * T030 (charmc; owner: a charmc lane): an inferred error set that gets both `ProtoError` (which lifts
    `@from Wire(wire.Error)`) and `wire.Error` reports "conflicting variants `Truncated`"; the example's tests use
    helpers with one error type (world.charmi `sections_ok`, configuration.charmi `biomes_plains`).  Lifting through
    `@from` should unify them.
  * `Error.name()` exists (D-2780), but `types.wire_name` stays: it maps to the protocol's own names, which
    tests/minecraft/test_fuzz.py pins ("OutOfRange").
  * A non-allocating decode of `[]T` (`wire.Seq(T)`): the server's Known Packs list is `.Rest` + `wire.read` per item.
- `skip = (..)` on a dispatch enum (Minecraft's per-state skipped ids) needs list-valued annotation fields; today the
  caller matches `Error.UnknownId(f)` and checks `f.value`.

- From the RESP2 review (lane 11q-c, D-2210; a text protocol with decimal lengths): every type needed a custom codec.  Wanted:
  `In.rest` advances (name or add a peek); a bounded `r.line(field, data, max, term)` and `r.decimal(..)` (RESP, HTTP, SMTP
  all need them: done, `In.line` / `In.decimal` / `In.peek`, with `negative` / `truncated` / `too_deep` and
  `Error.TooDeep`, D-2780).  Open: a custom `wire_encode` must end in a bare `out.raw(..)` (an `Ok()` tail gives T001);
  a `Protocol.prefix = .Decimal` text length (`Protocol.unit` is done); a `Ctx` user value for codec state (DNS compression on encode).

- From the network demos (phase 11z, D-1850..D-1853; owner: a std.wire / std.pipe follow-up unit):
  * Bit fields: done (`@wire.bits`, D-2780; examples/dns `Flags` migrated).  examples/websocket `Frame` stays a custom
    codec: its 7-bit length selects one of three extended-length forms, which `present_if` (nonzero) cannot express.
  * Custom codec state: `Ctx` carries only the version, so DNS name *compression on encode* (which needs the names
    already written) is a `Compressor` outside the codec (examples/dns `msg.charmi`).  A `Ctx` user value (`cx.user`) or
    an `Out` that can hold codec state would put it inside.
  * Delimiter / line framing (`Framing` kind with a delimiter and a max): examples/http parses CRLF text by hand
    (`parse_head`, `parse_chunked`, `Session`: std.pipe's idea written again for text).
  * A framer interface for std.pipe: a WebSocket frame's length is in its header in three forms, so `pipe.Framed` (length
    prefix) cannot cut it; examples/websocket keeps its own buffer.  A framer that is "decode a whole frame from the front,
    or need more" (`Frame.wire_decode` itself) would also make masking a frame layer.  The HTTP -> frames protocol switch is
    hand-written for the same reason (`pipe.Switch` swaps byte layers only).
  * `std.wire.Error.Truncated` and `std.pipe.Error.Truncated` share a variant name, so a function meeting both cannot use an
    inferred `!T` (T030): each demo declares an enum with `@from`.  Renaming one (`pipe.Error.StreamEnd`) would remove it.
  * std has no base64 (examples/websocket/src/ws/base64.charmi: encode only).
  * A path dependency's modules are `DEP.<file path under its src>`: examples/websocket imports the HTTP demo's
    `src/http/parse.charmi` as `http.http.parse`.

### std.pipe follow-ups (phase 11y unit 1, 2026-11-11; D-1845 "Reviews"; owner: 11y units 2-6 as noted)
- ~~`Reject` with the expected value; stream offsets in framer errors~~ done in unit 2b (D-1848: `Reject.Mismatch`,
  `dropped_in` / `dropped_out`).  Still open: the user's `Reject.Invalid(209)` has no expected value (a layer that wants
  one returns `Mismatch`).
- **Compression allocates per frame** (unit 4, D-1849): `Zlib` / `Deflate` make a decoder (zlib.decompress) and an
  output list per compressed frame, bounded by `inflate_max`; keeping one `Inflater` / `Deflater` per direction needs
  linear layers in `Switch`.  Compression level is fixed at 1 (`Zlib.at(level)` constructor later).
- **Ergonomics review of units 2b/3** (unit 6): `Stack.with` needs a named layers struct with every field repeated
  (a `from(.{..})` that fills `init()` layers); Translate/Tap do not descend into a dispatch enum's payloads (documented);
  a linear or borrowing field in a layer cascades T006/B004/L011 errors from std (one C011 at the field is wanted);
  `make_layer`'s C011 points into std, not at the user's field
  (same span need as the order error).
- **`pipe.TapStderr`** (unit 6): a std sink for `Tap` that writes to stderr; std has no fd writer without an `Env`.
- **The order error's span** (unit 6, or with std.wire's same need, D-1767): C011's primary span is std's
  `check_levels`; the user's field needs `@compile_error_at` with a reflection-row span.
- **User framers, lines, MQTT** (unit 6, D-1844): a framer interface (`find_frame(buf)`), `Lines`, `Delimited`,
  and a fixed header before the length (MQTT's type byte) as a `Framing` option.
- **Byte layers that cannot be copied** (unit 4): the prefix is read through a copy of the reading layers (D-1841);
  a linear cipher clears eagerly or offers a state snapshot.
## 12k unit 1 (`charmi doc`, doc examples) review findings left for units 2-3 (2026-11-11)

Fixed in unit 1: members on the type's line took its doc (one-line `enum { X, Y }`); the summary column ignored
links; an unclosed fence was silent in `charmi doc` (now a warning); examples got a "runs in charmi test" label; an
example in a comment inside a body was S008 (now lifted); `//host` and `\host` links; files whose name is no module
path; (bug-fix lane) longer backtick fences close only on one at least as long, an unresolved link is warned once
per comment with a `src/..` path, a module that does not parse is warned about and left out instead of stopping
`charmi doc`.  Left, with the unit that owns them:
* Diagnostics on a fence line show the rewritten text (`test "doc: X (line N)" {`, the C011 of an unclosed fence)
  instead of the user's `/// ```` line; an error inside an example has no note naming the example; a failing
  example's report names the test (with the fence line) but not the failing line (rustdoc does).  Unit 2: a note
  "in doc example ITEM (line N)" and the source line restored in the snippet.
* Examples see the module's imports; the page does not show them, so a reader copying an example may miss an
  import.  Unit 2: show the module's imports at the top of its page (D-2083 records the trade-off).
* Lifted member examples run after the module's items, not in source order.  Unit 2 (sort the lifted tests in).
* Examples that run but are not shown: before a `test` block, a private item, `extern` blocks (not documented),
  a dangling `///` at the end of a body, members of nested types (the nested type is listed, its members are not).
  Unit 2 (`--private`, nested members, extern fns).
* `~~~` fences are not recognised (CommonMark has them; four-or-more-backtick fences are handled); unit 3 with the
  renderer's CommonMark tests.
* Unresolved-link warnings carry a line, not a column; unit 3 (`--check` through the compiler's diagnostic renderer).
* The side bar lists every std module flat on every page; nest submodules and collapse std.  A type's signature
  is its header only (`pub const E = enum`); show a short one-line body.  The module summary takes the first
  paragraph, so it can show raw `#` / `-` Markdown.  Unit 2.
* `charmi doc` stops on a syntax error in the package (D-2082 says a package that does not type-check still gets
  docs, which holds; a syntax error stops it).  Unit 2: document the modules that parse, warn for the others.
## 12e workspaces (D-2034..D-2037) left open (2026-11-11)

- **One compile of a shared dependency**: two members that use one path dependency each compile it inside their own
  whole-program compile (12a caches whole compiles); per-module entries are 12b's (owner: 12b).

- **Review findings left (2026-11-11)**: fixed in bugs-12en: (a) `-p` from another member printed absolute paths
  (find_manifest now spells a manifest beside or above the working directory with `..`); (b) the build cache's key
  depended on the invoking directory (the entry path is keyed absolute, the working directory only when a relative
  `-I` / `--stdlib` / ... exists, and the input log records relative paths absolute); (c) `--profile nope` in a member
  names the root's file; (d) the ignored-profile note has a span; (f) `clean -p LIB` says "Clean LIB (nothing
  built)".  (e), (g), (h) are fixed (D-2752); (i) `--exclude` without `--workspace` is accepted (documented: it implies
  `--workspace`; not a bug).
- 12n ergonomics review (D-2098), fixed in bugs-12en: a root charmi.toml that is not valid TOML is reported from a
  member as from the root; a `toolchain` in a member's `[package]` is a note; `--error-format=short` makes the
  mismatch warning one line; `toolchain pin` twice says "(unchanged)".  `-q` stays as it is (status lines only, as
  for every other warning; not a bug).  (12) the hash -> commit index and the language server's log notice are done
  (D-2753, D-2754).

## 12f features (D-2042..D-2046) left for unit 2 (2026-11-11)

- **Unit 2b (2026-11-11), done in 12f-2**: the optional-dependency rule (D-2047), `tree` marks and `--features`, `add --optional/--features`, `--features pkg/feat`, `-v` sets, flag hint, LSP feature names.  Still left: everything below marked [open].  The flag hint's list (`LONG_FLAGS` in cli.charmi) is a hand-written copy of the parser's flags (the parser is an if-chain, not a table); tests/unit/test_cli_flags.py keeps it equal (D-2755); [open, L] make the parser table-driven.  The off dependency's files are still loaded and checked (cost, not correctness): [open]; examples/minecraft's OpenSSL comes from std.crypto, not a dependency: [open] needs it as a package.
## Phase 12l: remote build cache (units 1-4 landed; D-2090..D-2093, D-2130..D-2132, D-2255..D-2257, D-2440)

- **Uploading the `build` entry after exit / surviving a kill** (`obj` and `check` entries now upload in the
  background while `stage_link` runs, D-2440; the `build` entry is stored after `stage_link` succeeds and flushed before
  exit; a killed command still drops un-flushed entries).  **Prefetch of a `--variants` build's `obj` entries** (their
  keys need the front end's IR and each variant's options) and of a package's other members (D-2256 prefetches the two
  `build` keys of one compile).
- **`cache verify` of `run` / `test` commands** (only `build` and `check` are recorded: a rebuild must not run the
  program) and of hits whose local entry was evicted (skipped today, not refetched).
- **A `file://` remote keeps a `.tmp-*` file after a crash** (needs a sweep on upload); a crashed command's journal
  in `<cache>/remote-pending/` is never read by another command (needs a pid-alive check).
### `charmi watch` follow-ups (phase 12i unit 1, 2026-11-11; D-2067, D-2068)

- **watch on macOS: the program of a cancelled `run`.**  watch.stop finds the child's descendants in Linux's
  /proc; on macOS only the `charmi` child is signalled, so a `charmi watch run` server keeps running after a
  restart there.  Fix: `proc_listchildpids` (libproc) in sys.child_pids.  Reason not now: no macOS host in this
  lane's time box.
- **watch: native notifications on macOS** (FSEvents or kqueue): macOS polls (50 ms ticks, walks bounded at 1% of
  a core), Linux takes inotify as a hint.  Only latency on large trees gains; measure first.
- **watch: path dependencies and workspace members** (12e) are not watched yet; only the package's own directory.
- **watch: `--ignore GLOB` and nested .gitignore files.**  The root's .gitignore is honoured since 12i unit 2
  (common subset: names, globs, `/anchored`, `dir/`, `**`, `!`); a nested .gitignore and a command-line
  `--ignore` are not.  Add when someone needs them.
- **watch: which file changed, a run counter** (ergonomics review): `[Running charmi test] (src/main.charmi
  changed)` needs the walk to keep per-file hashes (a map of up to 20000 paths per walk, a redesign of the
  fingerprint); not a bug.

## std.pipe: left open (std-pipe lane, wave 21)
- Done: `Error.kind()`, `send_to` / `unsent`, `spare` / `commit`, `TapStderr`, `StreamEnd`, `Invalid(Expect)`, std.base64.  A stack member named `send` hides the built-in `T.send` property (`Link.send` is then the method): the method is `send_to` (a member shadowing a type property is itself worth a diagnostic).
- Done in std-pipe2 (wave 21): `Reject.Malformed(i64)` (an `Invalid` with a real expected value 0 was printed as malformed), `Reject.format`, `Stack.Layers` (`Link.with(alloc, Link.Layers { .. })`: `.{..}` literals are gone, D-293), `Zlib` / `Deflate` `new(..)` + `at(level)` (a `level` field; no field defaults yet, so the literals became `new`; after lane fielddefaults' seed the field can default and the two-field literal work again), `pipe.Mqtt(max)` and `pipe.WebSocket(max)` framers, the framer interface in the header comment, a user linear byte layer through `Switch` + `peek_in_place` (PP8: tested; linear is the only non-copyable kind).
- Open: PP2 per-direction inflater state (`inflate.decompress` / `zlib.decompress` are one-shot and rebuild their tables per call; reuse needs a resumable inflater API in std.compress); PP3d linear-field cascades (lane userspan); PP7 HTTP scanning framer (needs header parsing: the http example keeps its parser); PU1 (hover shows a user layer's `LEVEL`); WR12 path-dependency module naming docs.

## std.pipe friction from the Minecraft migration (11y unit 7 ergonomics review, D-1894)
- A `pipe.Error` has no short name / kind: `fault().why` and a match over `Reject` is 20 lines in each of conn.charmi (`link_name`) and the bot.  Wanted: `Error.kind()` or a name method.
- Every socket send repeats `consume_all_output`, `write`, a drain loop over `output()`; wanted a `send(writer)` that keeps an offset for retries (the server needs the offset for its `broken` flag and `check(w)` between waits).
- `feed` copies from a caller's read buffer (`fill(reader)` cannot express the 50 ms park + `check`); a `fill` taking a read closure or a spare-capacity slice would avoid the copy.
- A frame that failed to reach the socket with encryption on has advanced the cipher: fixed in conn.charmi (`broken` also when `crypt.is_on()`); no regression test (needs a failing socket under the fiber scheduler).
## std.pipe unit 6 leftovers (lane 11y-u5, D-2192; D-2280, D-2281)

- Done in 11y-c (D-2280): hover lists a stack's layers (a const bound to `pipe.Stack(..)`); `upgrade_to` is symmetric (a
  fall-back is a second `upgrade_to`, tested).  Left: a user layer's level in the hover (needs `LEVEL` evaluated in the index).
- A scanning framer for a length-in-the-header protocol (WebSocket) is a user type: std ships none; the WebSocket demo
  keeps its own `Conn` (D-2281).

## Compiler build & table ergonomics follow-ups (lane workflow-dx, 2026-11-13; D-2480..D-2487)

- **Phase B of `[_]T` (lane arrinfer-b, D-2650).** `[_]T = [...]` landed in phase A; after the seed refresh, migrate
  charmc's hand-counted `const NAME: [N]T = [...]` tables (`codes.charmi`'s `ERROR_CODES`, `lexer.PUNCTS`,
  `ast.ASSIGN_OPS`, `parser.ASSIGN_TEXTS`, declare_fns, reflect, lsp/features, macros, ...) to `[_]T`, the
  `x = x +% y` lines to `x +%= y` (D-2651) and `const_i64` / `const_i32` / `const_bool` to `i64` / `i32` / `bool`
  (D-2652).
- **Multi-shard `.o` codegen partitioning for `-O0` `charmc` dev builds.** `./x dev` links in ~0.3s with `lld` (`-fuse-ld=lld`, `CHARMI_DEV_LINK=dynamic|static`), leaving single-module LLVM IR emission + `-O0` instruction selection on `charmc`'s 280+ modules (~75s) as the dominant self-compile cost. Partitioning `-O0` codegen by module group into cached `.o` shards in `buildcache` would reduce 1-file compiler rebuilds to ~10-15s.


## LSP references: one full analysis per mentioning file (lane lsprefs, fix19f, 2026-11-14; D-2580..D-2582)

`textDocument/references` now analyzes only the package files whose text mentions the name, reuses up-to-date open
documents, and stops at `maxReferenceFiles` (default 32) with a partial result and a warning.  Each analyzed file is
still a full analysis with its imports (about 37 s per charmc/src file at -O0), so a name used in many files of a large
package is slow up to the bound and then incomplete.  Wanted: per-file reference indexes built from one analysis of the
package (and kept across requests), so references cost one package analysis, not one per file.  Repro: references on a
widely used charmc name, e.g. `CompileError` in charmc/src, with `$/setTrace` on: the trace line shows the files
analyzed and `partial result` past 32 (tests/lsp/test_references_bound.py drives the same path with a small package).
- errlift2 ergonomics review (2026-11-14, D-2777/D-2778), open: `if c { Ok(1) } else { Err(E.A) }` without an expected type is still T018 (no deferred arms in `if`); a literal-only `Ok(2)` arm makes `E!i32`, and returning that `let` from an `E!u32` fn is T001 with no help naming the literal; T001 on a `&[1]u8` where `u32` is expected suggests single quotes (the char help should need a `u8`/char target); an unresolved `build_variant` (wrong import) cascades into a C008 on `v`; std.cli's `gen_commands` / `gen_unit_variant` move to `build_variant` in phase B.

* Overwriting a field does not drop the loan it held (`rd.src = &tmp; rd.src = &arr` keeps `tmp` borrowed) — imprecision, not unsound (sealedview review, D-3281).

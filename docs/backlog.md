# Backlog

Deferred diagnostic-quality and minor findings, one per line: slice, title, repro.


- user 2026-11-01, `-O1` and `-O3` optimization levels: `charmc` accepts only `-O0` / `-O2` / `-Os` (charmc/src/cli.charmi flag parsing and `--variants`). Add `-O1` and `-O3` through the same optimisation-level path to `std.llvm.passes`' pass pipelines, in spec §8 / the CLI help, and in `--variants`; add at least one corpus run at each (not a full CI variant unless cheap). Repro (still open 2026-11-10): `charmc build -O3 examples/01_hello.charmi` is rejected as an unknown flag.
- user 2026-11-01, returning a capturing closure from a function: a closure literal's type is anonymous and cannot be named (D-094; `{closure@file:L:C}`), so `fn make_adder(n: i32) ??? { fn |n| (x: i32) i32 { x +% n } }` has no writable return type; `@type_of` cannot name the literal from a signature, and only non-capturing closures coerce to `fn` types. Design one (record in docs/decisions.md), e.g. an opaque return type inferred from the body (Rust's `impl Fn`; it must keep the closure's kind: linear if it captured a linear value, affine with a `&mut` capture) or returning a `dyn` view / `linear dyn` Box of a call interface (5c). Repro: there is no way to write `make_adder` today; the workaround is a hand-written struct with a `call` method (D-094).
- 5.1c (decisions D-294), language-server quick fix "add missing members" for a failed `@satisfies(I)`: the server has no code actions yet; a C005 at the attribute could offer stubs (`fn flush(self: &mut Self) IoError!void { .. }`) of the members its notes list, with `Self` kept as written. Repro: open examples/rejected/satisfies_missing.charmi; the C005 has no quick fix.
- 2026-11-01, timing tests not marked `@performance` still run in the parallel shards (found while adding ci.sh's serial performance stage, e094910): tests/unit/test_std_perf.py (MB/s floors, isqrt < 1 s, import budget < 3 s, const digests < 2 s), tests/unit/test_embed.py (1 MiB embed adds < 1 s), test_error_sets.py (< 30 s), test_diagnostic_messages.py (< 10 s). Mark each wall/CPU-time assertion `@performance` (it then also leaves `--quick`) or record why it stays.
- 6e (decisions D-366), a reader that keeps a `[]u8` cannot become a `dyn io.Reader`: the view's table instantiates std.io's default `read_exact` / `read_u8` for it and their bodies get B001 / B003 inside std/io.charmi (D-279 (c)), although `read` never stores what it is lent; std.compress's tests copy their data into inline buffers instead. Repro: tests/backlog/6e_slice_reader_dyn.charmi (should compile).
- 6e (decisions D-366), one `dyn io.Writer` of a type holding `&mut List(u8)` anywhere in the program makes every slice written through any `dyn io.Writer` count as kept: `w.write_all(xs.as_slice())` then `xs.clear()` is B002 (std.compress.zlib's `ZlibWriter.drain` has exactly this shape, so a user list-backed writer passed to it would break std). Repro: tests/backlog/6e_list_writer_dyn.charmi (should compile).
- 6e (decisions D-366), a `ZlibReader` made into a `dyn io.Reader` is P006 (its `read` calls `inner.read` through a view that may be a `ZlibReader`): nesting a zlib stream in a zlib stream is real recursion, but its depth is fixed by how the readers were built; consider a bound from the construction, or document `io.read_to_end(zlib.ZlibReader, ..)` as the only form. Repro: `dyn io.Reader(&mut zr)` with `zr: zlib.ZlibReader` in any program.

- 6e review #4 (diagnostic), making a `ZlibWriter` or `ZlibReader` into a `dyn io.Writer` / `dyn io.Reader` gives B001 / B002 / P006 errors located only inside std/compress/zlib.charmi and std/io.charmi (7 for a ZlibWriter nested in a ZlibWriter, 10 for a ZlibReader passed as `dyn io.Reader`), none at the user's conversion: errors that a conversion causes in the converted type's (or std's default) methods should be reported once at the user's `dyn I(&mut x)` with a note naming the method, or the nesting made legal (D-366 documents it as unsupported for both adapters). Repros: tests/backlog/6e_nested_zlib_writer_dyn.charmi, tests/backlog/6e_zlib_reader_as_dyn.charmi.
- 6e review #6 (minor), feeding one `Inflater` into two `List(u8)`s from different allocators is B003: `Inflater` holds an `Allocator`, so under the D-047 / D-099 call model `feed(&mut self, .., out: &mut List(u8), ..)` may carry a loan between `self` and `out`, and after feeding a FixedBuffer-backed list then `out`, `out` is assumed to hold the FixedBuffer's loan. Correct per the recorded model, but a natural pattern (try a capped list, then a big one); a way for a signature to say "no loan moves between these parameters" (or inferring it for std bodies) would accept it. Workaround: declare the FixedBuffer before every list. Repro: tests/backlog/6e_feed_two_allocators_b003.charmi (should compile).
- 6g review #4 (minor, pre-existing 5d), `Map(Str, V).insert` is B004 at std/collections.charmi `try_insert` ("the returned `(AllocError, Str, u8)!?(Str, u8)` may borrow from `self` and `k`"; its 7 B001 at `insert_new` went with D-1960), so no `Map(Str, V)` value can be built and the documented `Map(Str, V)` encoding (D-379) is untested; `Map(String, V)` is tested.  Slice 11m. Repro: tests/backlog/6g_map_str_insert_b001.charmi (should compile).
- 6i review #8 (minor), two fibers waiting on one descriptor through `fiber.wait_readable(S, &src)`: on Linux the second gets an `IoError` at once (epoll `EEXIST`), on macOS kqueue replaces the first registration so the first waiter is never woken; documented on the functions (D-400), but a uniform refusal (e.g. the scheduler tracking a waiter per descriptor, or `EV_ADD` checked against an existing registration) would remove the macOS hang. Repro: tests/backlog/6i_two_waiters_one_fd.charmi (prints `a 1 b 3` on Linux).
- 6i review fixer (minor, D-400), a handle popped from a container of handles (`Deque(JoinHandle(R)).pop_front`, `List.pop`) keeps the container borrowed until joined (D-099: a result reaching a raw pointer keeps every argument loan), so popping a handle and pushing it back is B001; a fiber pool that re-queues unfinished fibers must use a second container. A result filter for values whose raw pointers reach only sealed memory (`Anchor`) that drops the container's own loan -- while keeping `spawn`'s loan of the scheduler -- would accept it. Repro: tests/backlog/6i_pop_push_back_handle.charmi (should compile).
- 6.1c (decisions D-420, write-up), a `[]u8` field anywhere in a struct makes every `&mut self` method's slice or reference argument storable there (D-047 / D-099), so once `World` (inside `Game`) held `?Disk { dir: []u8, .. }`, six unrelated methods of mc.game.tick were B001 -- e.g. `copy_to(t, bytes)` called in a loop, whose `List(u8).from_slice` copy is taken to keep `bytes`; the error points at the methods, not at the field.  Either a copy made by `from_slice` / `extend_from_slice` of a free element type carries no loan of its source, or a note names the field that can hold the loan.  Repro: tests/backlog/6.1c_slice_field_b001.charmi (should compile; it does with the field's type changed to `?u8`).
- 6.1c (decisions D-420), a writer holding `&mut List(u8)` reached through a reference parameter is assumed to keep every slice passed to its methods, so `w.string(name.as_bytes())` then `name.deinit()` is L008 + B003 although `string` copies the bytes (mc.nbt's `Writer`; examples/minecraft writes block names from `const` tables instead).  Repro: tests/backlog/6.1c_writer_string_l008.charmi (should compile).
- 6.1c (write-up, D-407, D-402), building an owner from a borrowed input and an allocator cannot be a constructor: `fn chunk_of_doc(doc: &Document, x: i32, z: i32, alloc: Allocator) ChunkError!Chunk` is B004 ("may borrow from `doc` and `alloc`") although the chunk copies everything it reads; met three times in the application (`Profile`, `Reader`, `Chunk`), each time rewritten as `fill(&doc, &mut owner)`.  Repro: change `mc.world.anvil.fill_chunk` back into a function returning the `Chunk`.
- 6.1c (write-up, D-416), no signal handling: Ctrl-C (SIGINT) or SIGTERM kills the server without `stop`, so the world changes since the last autosave (up to 5 minutes) are lost.  std needs a way to receive signals as messages (a self-pipe `Inbox`; write-up proposal 3).  Repro: run examples/minecraft with `--world /tmp/w`, place a block with a client or a bot, press Ctrl-C: `/tmp/w/region` is not written.
- 6.1c (write-up, D-415), a fiber cannot wait on its socket and an `Inbox` (or two sources) at once, so every connection fiber in play wakes every 50 ms to drain its queue (the tick thread's packets wait up to 50 ms; an idle server of 50 players does 1,000 wakeups a second).  Repro: mc.net.server `play_loop` (`poll_packet`, then `drain`).
- 6.1c (write-up, D-401, D-421), P007 bounds are dominated by the default 64 KiB stack hint of `extern` calls without a `@stack_hint`: a connection fiber needs 83,872 bytes at -O2, 64 KiB of it `posix_spawnp` (the curl pipe of `has_joined`); measured hints for std's remaining externs would let a connection fiber fit 64 KiB.  Repro: set `CONN_STACK` in examples/minecraft/src/mc/net/server.charmi to 32768: P007 "may need 83872 bytes", extern `posix_spawnp`: assumed 65536 bytes.
- 6.1c (write-up), the application's 3 `unsafe` are language gaps: two join strings in compile-time memory (`mc.proto.codec.cat`: `@comptime_alloc` and raw writes; write-up proposal 6) and one consumes a linear value after `@compile_error` in a branch that never runs (`mc.proto.codec.drop`).  Repro: `grep -n unsafe examples/minecraft/src/mc/proto/codec.charmi`.
- 6.1c (write-up, D-411), mc.version parses data/registries.json with `@embed_file` at compile time, about 2.5 s of every build, check and language-server open of a module importing mc.version (the bots pay it too); a `const` table generated by a script (checked by test_data.py) would cost nothing.  Repro: `time uv run charmi0 check` in examples/minecraft/bot (4.1 s, of which about 2.5 s is the parse).
- 6.1c (write-up, D-415), chunks are encoded per player and broadcasts copied per recipient: a `List(u8)` has one owner and std has no shared immutable buffer (reference-counted bytes), so a joining player queues 25 x 55,899 bytes and the server's RSS grows 1.2 - 2 MB per player until the queue drains.  Repro: tests/minecraft/test_load.py's RSS at 5 s (about 20 MB with 10 bots) against the end (6.5 MB).
- 6.1c (write-up, D-402, D-414), 47 never-taken fallbacks: 32 `get(i) ?? &0` / `slice(..) ?? ""` whose index the loop bound keeps in range (the range analysis does not see a `List`'s or a slice's length), 10 `try_from(..) ?? 0` after a check the range facts do not survive, 4 float conversions, 1 saturating bound; each is a silent default if a later change breaks its premise.  Repro: the appendix of docs/minecraft-writeup.md (kinds `index`, `convert`, `float`).
- 6.1c (decisions D-404, write-up proposal 5), a method named `send` (or `sync`, `name`, ...) hides the reflected property `T.send` (T015 in a `T.send` test of `Connection`; `InboxSender(T).send` has the same clash).  Repro: rename `Connection.send_packet` to `send` and build the "what may cross threads" test of mc.net.conn.
- 6.1c (decisions D-420), the Anvil reader accepts only the 11 block states of mc.version (by `Name` and their one property): a chunk of a world written by vanilla is `UnknownBlock`, logged and regenerated (so overwritten at the next save); the region format itself is vanilla's.  Repro: put a vanilla 1.21.1 `r.0.0.mca` into `--world DIR/region` and join.
- 7a (decisions D-429; for 7b audit), a dependency's `[build] link_args` are passed to the linker unrestricted: `-Wl,-Map=/abs/path` writes a file outside the project at link time and `-Wl,-z,execstack` makes the stack executable; 7b lists them (`charmc audit` shows each package's `link_args` under its group, decisions D-431, D-436) but does not restrict them.  Repro: tests/backlog/7a_dep_link_args/ (`charmc build` there; see its dep/charmi.toml).
- 7d (decisions D-447..D-453; reworded by 7e, D-459), native Charmi AES and RSA (and TLS) would remove the dependency on OpenSSL (the gap of static builds is gone: libcrypto is built from source for LLVM-libc) and its 5 MB (a static `examples/40_crypto` is 5.9 MB, 4.8 MB stripped, a static hello 0.7 MB), and the host's libcrypto of dynamic builds.  Repro: `charmc build examples/40_crypto.charmi --static -O2` and `ls -l`.
- 7f (D-505), RELRO is made read-only by the generated `main`, after LLVM-libc's start-up has run the `.init_array` callbacks; the self-relocation entry could protect it before them (it would need a raw `mprotect` as machine code, like its failure path).  Nothing in Charmi registers an init-array callback today.
- 7f (D-501), the AArch64 static-PIE's ASLR has only been seen under qemu-user, which picks the load address itself; check it on a real AArch64 Linux kernel (`tests/run/static_pie_aslr.charmi addr`, twice).
- 7f (D-506), std.fiber's test "timers wake by deadline" (timers 10 ms apart) failed once in the AArch64 std tests under qemu while the full ./ci.sh loaded the host; it passed 3 of 3 alone and in the next full run.  Widen the spacing or order by deadline only once a second flake is seen.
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
- **Toy programs take 2-5 s per build** (examples 41_json, 44_fibers, 29_env_io, 2026-11-11): every build re-checks
  and re-generates the std code the program reaches (codegen about 1.2 s, the checkers the rest), and charmc's build
  cache stores nothing yet (`charmc cache stats` stays at 0 files, D-625), so an unchanged rebuild costs the same:
  phase 12a/12b (the build cache).  `hello` builds in 0.2-0.5 s.
- `heap.page()` scratch lists: about 900 sites (90 in lower.charmi) take a fresh `mmap` per list and an `munmap` per
  free (1.36M of each in one self-check); D-1871 moved the hottest six to the caller's allocator.  The rest (lower's
  `Fl` and `Ctx` lists, `lower_call`, `lower_rvalue`, `Fl.finish`) need an allocator threaded through; std has no
  public malloc-backed allocator outside `env.allocator()`.
- `lower.lower_for_checks` still builds the `HErrWiden` matches of the whole program for each comptime body it
  lowers (D-1871 only stopped the scan of every expression); a per-`Hir` cache of the check-only matches would
  drop the rest, if the new expression ids it saves change no output (needs the oracle).
- `generics.set_comptime_params` still scans all of `insts.cparams` per template to find a replaced entry (D-1870
  removed the two copies), and `comptime_params` scans it per read; a `Map(SymId, u64)` of each template's records
  would make both O(1) (patch drafted with D-1872, not yet through the oracle).
- `support.intern.Interner.intern` hashes a new name twice (`find`, then the insert): 7% of the codegen stage.
- HEAD's charmc is still built by `charmc-seed-5` (the old quadratic lookups; at -O2 since D-1872, 412 s of CPU for
  HEAD at -O2 against 177 s by HEAD's own charmc): the speed-up reaches the chain build when the next link is cut
  (docs/bootstrap.md); the bootstrap's stage 2 and 3 get it now.

- **11m `@noescape` limits left after unit 4 (D-1721):** a type that satisfies a promised interface without declaring
  `@satisfies(I)` and is never made into a `dyn` view is not checked (it is never called through the promise);
  generic inference does not look through a `fn` type's promise (`fn(T) void` vs `fn(@noescape []u8) void`); the
  language server offers no completion of `@noescape` inside a `fn` type's parentheses.  A B005 for a function used as a
  promised `fn` type points at the keeping line in the function, not at the coercion that made the promise (review
  2026-11-11, minor); a `const` table of promised `fn`s nothing uses is not checked (nothing calls it).
- **11m summary pass (D-1720 item 6): +11-15% user CPU on charmc's `check`, pass about 0.75 s** (lane 11m-perf, 2026-11-11, -O2 builds; was +20%).  Next ideas:
  share the CFG, loans and liveness between a function's summary run and its check run (the setup is the same; about
  a third of what is left); fewer temporary lists per instruction in `transfer_holds` / `untrack_place`.
- **11m phase B blockers (std `@noescape`):** with `@noescape` on `io.Writer.write/write_all`, `io.Reader.read/
  read_exact` and `Hasher.update` (patch: `scratch/11m-b-std.patch` in the 11m-4 worktree), std's own implementations
  break the promise by inference: `Stdout.write` passes `buf` to an extern (`os.write_fd`: every extern argument
  is kept), `ListWriter` / `FmtSink` copy through raw pointers (`extend_from_slice`), `Stdin.read` likewise.  Needed
  first: a trusted `@noescape` on extern parameters (an `unsafe` promise; D-1721 item 4 refuses it today), and a
  summary rule for a raw-pointer copy (`mem.copy`) of the pointee's bytes and for re-slicing (`rest.slice(n, len)` in
  the default `write_all` / `read_exact` keeps `buf` today).  (`FxHasher.update`'s byte reads were a blocker too;
  fixed in unit 4.)  The patch is not on a branch: phase B cannot compile std until these land.

### Language ergonomics (study of examples/minecraft, 2026-11-07; docs/ergonomics-minecraft.md)

Ranked as in the study's section 1.  Language-level first, then std, then docs.  Scheduled 2026-11-08 as Phase 11
(docs/checklists/phase11-ergonomics.md maps every item below to a slice or a recorded "won't do"); each slice starts
with a design decision (the study's section 6 lists the open questions).

2026-11-08: docs/ergonomics-charmc.md repeated the study on charmc (200k lines; the "charmc:" notes below) and re-ranked
across both corpora.  Combined rank: (1) #1 defer, (2) #3 pattern tests, (3) #2 error lifting, (4) #9 `?` on an
Option, (5) #4 with #11 equality and string patterns, (6) #13 writable `pub` fields, (7) #12 typed ids, (8) #10 `is`,
(9) #6a `@noescape`, (10) #8a `Ok()`; then std #9 map keys, #14 `&[]`, #8e, std #10 sort, #6, std #11, #15, #7, #5.

- ergonomics #1 (§3.1, highest), **`defer <call>` for linear values**: `defer x.deinit()` runs on every exit with
  `errdefer`'s named-value / disarm rule (skipped when the value was consumed, L012 when only some paths consume it);
  no implicit drop.  Evidence: 299 bare release statements, 143 `errdefer`s mostly paired with a tail `x.deinit()`,
  duplicated cleanup cascades (server.charmi:244-279, tick.charmi:1192-1199).  Checker; reuses the errdefer machinery.
  charmc: 3,539 bare releases, 1,667 errdefers, 265 functions releasing one value on 2+ exits (most often `continue` in
  a worklist loop, so the defer is per block as in Zig); CONVENTIONS.md's outer/inner function split exists only to
  dodge it.  Combined rank 1.
- ergonomics #2 (§3.2, very high), **automatic error lifting on `?`** into the variant of the target error set that
  wraps the source error (`Io(IoError)`; opt-in per variant), plus `AllocError` -> `OutOfMemory`.  Errors that hand a
  linear value back stay explicit.  Evidence: 19 `Err(e) => return Err(X.Wrap(e))` arms, 33 `map_err`, 14 adapter fns
  (`oom`, `oom_box`, `oom_chunk`, `proto`, `ior`, `nbt_error`, ...) used 64+ times.  Checker (typing of `?`).  charmc:
  2,713 `oom(..)` calls through 43 module-private adapters, because `Abort` has no `OutOfMemory`; the opt-in should name
  the source (`Internal @from(AllocError, None)`, shared with #9).  Combined rank 3.  **Done in 11f (D-1650, D-1651).**
  Left from its reviews (2026-11-10): (a) a whole `E2!T` is not an `E!T`, so a tail `oom(x)` became `Ok(x?)` (20 sites in
  the Minecraft server, ~370 in charmc): consider lifting whole results at a function's tail (the T001 help says
  `Ok(x?)`); (b) lifting cannot nest, so an enum that wrapped `AllocError` inside another variant
  (`ConnError.Proto(ProtoError.OutOfMemory)`) needs its own `OutOfMemory`; (c) `.V` where a `fn(P) ?E` is expected is
  T018 (unwrap the option like `check_dot_variant` does for values); (d) a multi-value variant `Pair(A, B)` as a
  function is `fn((A, B)) E`, not `fn(A, B) E`; (e) constructor-value mismatches: `CE.W == e` (T007) has no `CE.W(..)`
  help, `let f: fn(u32) u32 = Some` says "a value of `?T`", a wrong arity says "takes a payload"; (f) a bare `CE.W`
  statement is a silently discarded function value (a "constructor value discarded" warning would catch `CE.W` for
  `CE.W(x)`); (g) T055 for a linear source misses a source struct still being defined when the enum's body is checked
  (uses are still L001/L006); (h) `Ok`/`Err` as functions without an expected type (generic `map`) stay T018.
- ergonomics #3 (§3.3, very high), **pattern tests**: `let PAT = e else { <diverges> }`, `if PAT = e { }` and
  `while PAT = e { }`, desugared to `match`; the `else` must bind the non-matching value unless every other variant
  is a free value (linearity).  Evidence: 62 `None => {}`, 55 `Ok(_) => {}`, 15 `Err(_) => {}`, 8 `_ => return Err`
  arms; Option matches nested 3-4 deep (tick.charmi:726-736).  Parser + desugar.  charmc: 1,518 `None => {}`, 641 `_ =>
  {}`, 320 `Ok(_) => {}`, 897 `_ => return` arms (let-else shapes), 778 nested `=> match`; suggested spelling `e is PAT`
  (with #10).  Combined rank 2.
- ergonomics #4 (§3.4, high; **done in 11h, D-1670**; remaining here: the integer tag constants that are not yet enums and the `NONE` sentinels (11l), the lint for numeric ASCII is won't-do), **`==` on payload-free enums and on slices** (`[]u8` with `mem.eql` semantics, or at
  least a lint pointing at `mem.eql`).  Evidence: `(a as usize) == (b as usize)`, `WIRE: u32` magic tags instead of an
  enum (types.charmi:43-54), 3 hand-written `mem_eq`/`eq`.  Also a lint for numeric ASCII where `b'x'` would do.
  charmc: 1,036 `mem.eql(u8, ..)` (720 against a literal), 251 integer tag constants standing in for enums, `kind_is(a,
  b) { (a as u8) == (b as u8) }` helpers; `==` on `?T` is the porting-friction item below.  Combined rank 5 (with #11).
- ergonomics #5 (§3.5, high), **comptime toolkit in `std.meta`**: comptime string concat / format / eq, matching on
  type kind (`T.is(.Struct)`), a reflective struct constructor (so `gen_decode` need not be a macro), and user field
  annotations.  codec.charmi and std/json/derive.charmi each re-implement `is`, `same`, `eq`, `cat`, `drop`; the
  write-up's two `unsafe` comptime string joins go away.  New comptime builtins + std; medium cost.  charmc: no new
  evidence (not derive-heavy); rank unchanged, last of the language items.
- ergonomics #6 (§3.6, high), **flow facts that survive conversions and container lengths**: `if i < xs.len()` proves
  `xs[i]` on a `List`, `x >= 0` proves `x as usize`, `enumerate` / `indices` yield proven indices.  Evidence: 47
  never-taken fallbacks, 18 `?? &0`, 265 wrapping operators, dead guards (`if n < 36 { out[n] = .. }`),
  `(len as i64).bit_cast(u64) as usize` x6.  Range analysis; medium-high cost.  charmc: 402 `?? &0`; probe: `if i <
  xs.len() { xs.as_slice()[i] }` is still P005 and its note prints raw bounds (`[0, 18446744073709551614]`), while `i +=
  1` under `while i < xs.len()` is already accepted (so charmc's 1,967 `+% 1` are port style).  Combined rank after #15.
- ergonomics #6a (docs/minecraft-writeup.md proposal 1, D-420; high; **2026-11-10: planned as inferred escape analysis,
  slice 11m, D-1602**, after docs/review-2026-11-10.md §5.3: per-function loan summaries, `@noescape` only where no
  body is visible), **`@noescape` parameters** (spec 4.4): *"A
  reference or slice parameter may be declared `@noescape` (a function's body is checked to store no loan of it in
  another argument, a result or a global); a call then passes no loan from that argument anywhere."*  std marks the
  copying methods (`List.extend_from_slice`, `List.from_slice`, `String.push_str`, `io.Writer.write` and those built
  on them).  Today a call is judged by its signature alone, so a method that only copies from a slice is assumed to
  keep it: one `[]u8` field makes every `&mut self` method's argument storable (the B001 cascade), a writer over
  `&mut List(u8)` keeps every written slice borrowed (`Writer.string` L008), and `fn of(doc: &Document, alloc)
  Owner` that copies from `doc` is B004, which forces owner / worker splits and long loose parameter lists
  (server.charmi's 6-parameter handlers, §3.9).  Sound because the body is checked; inferring it for read-only
  parameters is a later, interprocedural step.  Checker (callee body rule + call-site loan rule) + std annotations;
  medium cost.  charmc: CONVENTIONS.md bans slices and references in any struct a `&mut` method receives, so all text is
  `Text` pool ids (1,873 uses) and argv is `Arg { i, from, to }`; probe: a `Lexer { src: []u8 }` with `bump(self: &mut
  Self, name: []u8)` keeps the argument's owner borrowed (B002 / L008).  Combined rank 9 (up).
- ergonomics #7 (§3.7), **CLOSED, no-go (D-1740, the user, 2026-11-11): use the sub-struct pattern (docs/idioms.md L4;
  tick.charmi `Outbox`).**  Original entry: **disjoint-field method receivers / partial `self` borrows**
  (`self: &mut Self.{out, stats}`), so a method can hold `&mut self.players[i]` while calling one that touches only
  `self.out`.  Evidence: tick.charmi re-looks players up 26 times, 5 copy-a-tuple-to-end-the-borrow blocks,
  `to_viewers` allocates a temporary list per broadcast.  Borrow checker + signature syntax; high cost (splitting
  the struct is the interim workaround).  charmc: 1,096 `= *(arena.get(id) ?? ..)` copy-outs and 126 extract-to-tuple
  matches; #13 removes the worst source (whole-`self` accessors).  Stays medium.
- ergonomics #8a (§3.9), **`Ok()` for `E!void`** (67 `Ok({})` sites).  Parser only.  charmc: 2,015 `Ok({})`.  Combined
  rank 10 (up).
- ergonomics #8b (§3.8), **calling a linear closure value directly** (`f()` consumes `f`; today `var g = f; g()`,
  server.charmi:303-314).  Checker fix.
- ergonomics #8c (§3.9), **`for (i, x) in xs.enumerate()`** (19 manual index loops) and the formatter normalising
  fully qualified enum arms to `.Variant` where the scrutinee type is known (175 sites).
- ergonomics #8d (§3.9), check that `[SAMPLE_MAX]T` works as an array length (server.charmi `Roster` repeats `12`
  five times beside `SAMPLE_MAX = 12`); a bug if it does not, an llm.md line if it does.
- ergonomics #8e (2026-11-07 discussion; keeps spec 3's "no global allocator", D-224), **allocate like an existing
  value**: sugar for the common `List(u8).init(self.alloc)` inside methods, e.g. `List(u8).init_in(self)` /
  `xs.new_like()`, taking the allocator from a value that stores one.  The allocator source stays visible; no
  default or implicit allocator (rejected: failure injection, `@export` C threads, `FixedBuffer`/`Arena`
  semantics, capability discipline).  Only 32 of the example's 484 functions take an allocator, so low priority.
  charmc: 759 scratch containers made on `heap.page()` (whole OS pages each, outside the leak checker), 395 of them in
  functions that already receive a context or allocator: where the allocator is more than a word away, code reaches for
  a global one.  Raised to medium.
- ergonomics #9 (ergonomics-charmc §3.3, high), **`?` on an Option in an `E!T` function**: `None` lifts into the one
  variant of `E` marked `@from(None)` (opt-in, shares #2's attribute; without the marker it stays T001, D-071).
  `xs.get(i)?`, `u32.try_from(n)?`, `c.func(fid)?`.  Evidence: charmc's 1,629 `?? return Err(Abort.Internal)` (+104
  `LOWER_ERROR`, 40 `PErr.Internal`) on lookups and conversions that cannot fail.  Today's best (docs/idioms.md): one
  `Abort!&T` accessor per arena.  Rust `.ok_or(E)?`, Zig `orelse return error.X`.  Checker; low cost.
- ergonomics #10 (§3.2, medium-high), **`e is PAT` boolean test** (Rust `matches!`, C# `is`): `tok.kind is .Kw`,
  `ck.ts.kind(t) is .Int(_)`; on a linear scrutinee it borrows.  The same construct can bind in `if`/`while`
  conditions and so spell #3.  Evidence: charmc's 334 `match e { P => true, _ => false }` and the `is_x` helper fns
  around them.  Parser + desugar; low cost.
- ergonomics #11 (§3.4, high with #4), **string-literal patterns** for `[]u8` scrutinees (`match op { "fadd" | "fsub"
  => .., _ => .. }`), today T015 "not supported yet".  Evidence: charmc's 720 `mem.eql(u8, x, "lit")`, 45 if-chains
  of 4+ literal compares (299 lines; parser.charmi:104 has 23, deps.charmi:1803 the TOML keys).  Lowered to a length
  switch + memcmp.  Low-medium cost.
- ergonomics #12 (§3.6, medium-high; on top of "Distinct numeric types" below), **typed ids and arenas**: `const
  NodeId = distinct u32` ids, a std `Arena(T, Id)` whose `push` returns the id (minting checked inside std) and whose
  `get(id)` needs no `as usize`, and a niche (`distinct(.niche = MAX) u32`) so `?NodeId` is 4 bytes with `==`.
  Evidence: charmc's 590 `.get(id as usize)` + 143 `.get_mut(id as usize)`, 278 `u32.try_from(xs.len())`, 1,439
  `NONE` sentinels (567 `== NONE`), and D-660 (all ids are interchangeable `u32` aliases).  Raise the `distinct`
  slice's priority with ids as its first use.
- ergonomics #13 (§3.5, high), **write access to `pub` fields of a linear struct from other modules**, granted per
  field (`pub mut ds: Diagnostics`; D-086's read-only default stays).  This is the fourth porting-friction item below.
  Evidence: charmc's 125 `fn ds(self: &mut Self) &mut Diagnostics { &mut self.ds }` accessors and ~2,300 calls
  (`ck.ds()` 1,170); an accessor borrows all of `self`, so `ck.ds().add(ck.ts.name())` is B001 where
  `ck.ds.add(ck.ts.name())` compiles.  Visibility rule; low cost.
- ergonomics #14 (§3.9), **`&[]` typed from the expected type** (parameter, field, annotated `let`); today T018.
  This is the first porting-friction item below.  Evidence: charmc's 159 `const NO_X: [0]T = []`, 44 copies of
  `fn no_labels() []Label { NO_LABELS[0..0] }`.  Low cost.
- ergonomics #15 (§3.11, small batch): (a) a variant constructor as a function value, `r.map_err(CE.Proto)?` (T002
  today); (b) explicit discriminants `enum(u8) { A = 1, B = 2 }` (**done in 11h, D-1671**; the stored tag is still the variant index, so a C-compatible enum layout, `@bit_cast` of such an enum to its discriminant and an `extern "c"` enum parameter are a separate feature: D-330 refuses `@repr` on enums);
  (c) branches of string literals of different lengths unify to `[]u8` without an expected type (`fmt(.., if n == 1
  { "" } else { "s" })` is T001 `&[0]u8` vs `&[1]u8`); (d) one constructor name across std containers
  (`List.init(alloc)` vs `String.new(alloc)`).
- ergonomics std #1 (§4), **linear-aware Option/Result helpers**: `as_ref` / `as_mut`, `opt.consume(|x| ..)` /
  `mem.dispose_opt`, lazy `opt.ok_or(e)`, `r.or_dispose()` / `r.or_else_back(f)` for hand-backs (43
  `Err((_, back)) => back.deinit()` arms), a generic `mem.dispose(T, x)` covering `?T`.  charmc: 0 `map_err`; lazy
  `ok_or` is the no-marker spelling of #9.
- ergonomics std #2 (§4), **scoped locking**: `mutex.with(|g| ..)` / `fiber.with_lock(m, |x| ..)` returning the
  closure's value (17 manual `unlock`s; no holding across a park).
- ergonomics std #3 (§4), **`std.meta` comptime helpers** shared by std.json and user derives (moves codec/json's
  private `is`, `same`, `eq`, `cat`); the library half of #5.
- ergonomics std #4 (§4), **byte / ASCII helpers**: `ascii.is_alpha/is_digit/is_alnum`, `str.trim_bytes` where it is
  found, `List.resize(n, v)` / `push_n`, `List.put_be(at, x)` / `Writer.put_be32`.
- ergonomics std #5 (§4), **a small CLI argument parser**: unit 1 done (`std.cli`, phase 11u, D-1800..D-1806;
  examples/minecraft migrated).  Open (D-1806): W003 / `@compile_warning` and `@compile_error` at the user's span,
  `doc` on `Field` rows (so `///` is the help), qualified names, `List(T)`, `Duration` / `ByteSize`, config file and
  `--print-config`, man page and completions, `-abc`, charmc's driver (phase B, needs a seed).
- 11u findings (2026-11-11): (a) an annotation's `bool` field cannot be named alone (`@arg(positional)` is T062;
  clap's `#[arg(short)]`): a bare name of a `bool` field could mean `= true` for every annotation (11q's parser);
  (b) no reflective enum constructor: std.cli builds subcommand variants with a `quote` macro (`gen_commands`), as
  std.json does; a `meta.build` for a variant would remove both; (c) `text.fmt("{}", (V.MIN, V.MAX))` with a `u32`
  `V` is T004 "4294967295 does not fit in `i32`" inside std (untyped integers in a tuple are `i32`, D-003); std.cli
  types the bounds first, but the error should say "untyped integer in a tuple" and suggest a typed `let`;
  (d) `cli`'s `default = ".."` is checked only at run time (a comptime `convert` would check it at the declaration).
  (e) a std `@compile_error` keeps its primary span in std (D-1807 adds a label at the user's call); moving the
  primary span to the user's call changes 114 reject expectations in 46 files (`C011 at fn .. in <std>/..`).
- 11u unit 2 review (2026-11-11), deferred: (f) the program name given to `cli.write_completions` / `write_man` is
  written as is: a name with spaces or quotes (`"my prog's"`) gives a broken bash function name, `#compdef` line and
  `.TH`; it is a run-time value (often `argv[0]`'s base name), so the fix is quoting per shell plus a sanitized
  function name (`_my_prog_s`), not a C011.  Real programs pass a plain command name; not done for lack of time.
  (g) W003 has no "in the instance .." notes (C011 has them): `@compile_warning` in a generic user function used with
  two types prints the same warning twice at one span; the notes would tell them apart (or identical ones could be
  merged, as `iteration_notes` does for `comptime for`).  (h) an overflowing duration (`--t 99999999999999999999d`)
  gets the generic "must be a duration such as 90s .." message; `duration()` returns `?Duration` and cannot say "too
  long".  (i) `µs` is not a unit (Go takes it; `us` is).  (j) enum variants have no `.doc` row (subcommand help
  still comes from the payload struct's `@arg`).  (k) completions leave out `--no-x` and nested subcommands' options
  (D-1810).
- ergonomics std #6 (§4; also 6.1c write-up, D-415), **a shared immutable buffer** for broadcasts (an `Arc`-like
  `Shared(List(u8))` or a refcounted slab entry): 168 million per-player copies in the soak.
- ergonomics std #7 (§4), **packet metadata helper** (`pub const META = proto.packet(ids.X, .Login, .In)` instead of
  three consts; ids generated from the same table).
- ergonomics std #8 (§4), **`List.find` / `position(|x| ..)`** and `iter().enumerate()` (`Game.find`,
  tick.charmi:352).
- ergonomics std #9 (ergonomics-charmc §3.10), **composite map keys**: tuples, plain-data structs and payload-free
  enums whose parts are keys hash and compare structurally (extend `key_kind`); and C011 for such a type must not say
  "declare `fn hash`" (impossible for a tuple) or point into std.  Evidence: charmc packs `(a << 32) | b` keys by hand
  87 times (77 `Map(u64, ..)`, borrow.charmi:905 `TypeMemos`).
- ergonomics std #10 (§3.10), **`sort_by` / `sort_by_key` with a capturing closure** (inferred `comptime F: type`, as
  `thread.spawn` takes one).  Evidence: charmc's support/sort.charmi `sort_ctx`, three copies of `sort_texts` and a
  `less_bytes` duplicating `mem.compare`.
- ergonomics std #11 (§3.10), **`meta.tag_name(E, &e)`** (five lines over `E.variants` + `@tag_of`, works today).
  Evidence: charmc's 260 `.Variant => "Variant",` arms.
- ergonomics std #12 (§3.10), **`fmt` into `List(u8)`** (`append_to_bytes`, or `List(u8)` as an `io.Writer`) and
  runtime widths (`{:>w$}`).  Evidence: charmc builds all text in `List(u8)`; about 30 hand-written decimal
  formatters (`std.str.fmt_u64` exists) and llvmir's hand padding.
- ergonomics docs (§4 item 9), **discoverability**: a "Charmi for Rust developers" table in docs/llm.md mapping
  `if let`, `?` with `From`, `Drop`, `==` to today's idioms (`match`, `map_err`, `errdefer`, `mem.eql`, `b'x'`);
  the example re-implemented four helpers std already has (`std.str.trim`, `std.mem.eql`, `std.math.to_be_bytes`,
  `b'x'` literals).  Also a style line: `let _ =` on a plain integer result (`fetch_add`) is not required by W001.

### Found in the wave-5 integration (integ6, 2026-11-11)

- **borrow_fn is not served from the `check` cache.**  Since D-1720 a function's borrow check reads its callees'
  inferred escape summaries, which come from their bodies, and checkkey keys only callee headers; integ6 keeps
  linearity and ranges cached and runs borrow_fn always.  Signed off by the user (D-2010, 2026-11-11): borrow_fn
  stays uncached.

### Found by the 11c reviews (2026-11-10)
Fixed in the slice: `defer unsafe { .. }` / `defer comptime { .. }` (accepted, then a formatter I001) are S001 again; the T024 help names
`defer f.close()` (not `?`); the T038 help for a `defer` in a deferred call; the L001 "already moved into an operand" help also at a
`break` / `continue`; the docs say that a deferred call's result is dropped and how a one-branch hand-off is written.  Fixed after the
reviews (2026-11-11, each with a test): `defer drop1({ a })` then `return a` was L002 (a block argument names its tail's value now,
run/defer_block_argument); L012 says "consumed by another `defer`" when a later `defer` consumed the value at the same exit
(reject/l012_defer_consumed_by_defer); the L010 help for a value made inside a `defer` block no longer suggests a `defer` there
(reject/l010_defer_block_value_made_inside); `defer t.redeem` is one T038 that names `defer t.redeem()`, without the N003
(reject/t038_defer_method_without_call); the L001 help for a parameter says "at the top of the body" (reject/l001_param_defer_help);
std.sync is in llm.md §8.  Friction and design, not bugs (the diagnostics are right):
- L003 at the join after a one-branch hand-off of a value a `defer` names (`if n > 0 { insert(key, ..)? }`): the message does not point
  at the `defer` nor suggest `else { key.deinit() }` (the docs do).  Needs linearity to know which copies name the joined local.
- One forgotten release gives one L001 per `?` exit (6 for one value in the review program); report once per value with "and N other
  exits" (pre-existing, more visible now that the help suggests a `defer`).
- `defer f.close()` drops `close()`'s error silently (no W001; documented in spec 4.6, llm.md §6, idioms E5).  A lint for a deferred call
  whose result is an `E!T` of a type the program otherwise checks could follow.
- L001 help names `defer <a call consuming env>` for `Env` (it knows `deinit` only for disposable types); a table of consuming methods
  (`finish`, `close`, `unlock`) would name them.
- A call-form `defer` inside a block argument of a deferred call is T038, a block-form one is accepted (D-1620 item 4).
- `defer { r }.drop()` parses as `defer { r }` and a statement `.drop()`: L010 and a T018; a help for a `.` right after a `defer` block
  could name `defer r.drop()`.

### Found by the 11e reviews (2026-11-10)
Fixed in the slice: no N001 cascade after a `let .. else` pattern of the wrong type, an N001 help for a pattern name used in the
`else` block, L014 (not the generic L006) for a tuple or struct of linear enums, T023 wording "unreachable alternative" for a dead
`|` alternative of an `is` / `let .. else` pattern, the always-true `is` test no longer T023 (D-1630 item 8 promised it), docs on
what `else |other|` binds.  Recorded, not fixed:
- `else |other|` binds the whole value, and a `match other` must still name the variant that matched (no narrowing), so a linear
  `Result` / enum without a consuming method needs a never-taken arm.  Fix: flow facts (11n) narrowing a value to the variants a
  failed test leaves, or binding the payload when exactly one other variant carries one; both need a design decision.
- `let x = opt else { .. }` (a bare name: T023 with a help naming `let Some(x) = ..`) is followed by the T001s of the later uses of
  `x` (which has type `?T`).
- With `else |_| { .. }` on a linear scrutinee, L014's help still says `else |other|`; it could say that `|_|` drops the value.

### Found by the 11d reviews (2026-11-10)
Fixed in the slice: the L014 hole for a refutable sub-pattern under a named variant (`Ok((a, Some(c)))`), the T052 help for `or` / `not`,
S007 for `is` chained with a comparison.  Recorded, not fixed:
- A binding used in the `else` is a plain N001 "cannot find value"; a help "`x` is bound only in the then-branch of the `is` test"
  needs the name's origin in the resolver.
- (The `else`-branch errors repeated per conjunct, `not o is None`'s double T001 without a hint, and the two L006 of
  `if mk() is Some(_)` were fixed by the bugfix lane, 2026-11-11: tests/reject/n001_is_else_branch_once.charmi,
  t001_not_is_precedence.charmi, l006_if_is_linear_temporary.charmi.  A line starting with `is` does not continue the
  previous line (N001 `is`); the docs say so.)
- Matching through a reference binds references (`while xs.get(i) is Some(e)`: `e: &T`), as `match` does; the T007 for `t +% e` does not
  hint `*e` (a general T007 help, not `is`).

### Found by the 11j ergonomics review (2026-11-10)
Fixed in the slice: S001 for module-level `pub mut const` and for `mut pub x: T` (one error each, no cascade); the L011 help for a
consuming method on a field behind a `&mut` and the L005 help for assigning over a linear value behind a reference now name
`mem.replace(T, &mut place, new)`; llm.md shows that idiom.  Recorded, not fixed:
- N008 for a *write* to a private field of another module (`srv.secret = 1`) helps "declare it `pub secret`", which leads straight into
  T005; it should say `pub mut` when the use is an assignment or a `&mut` borrow (the N008 report does not know the use today).
- A struct pattern matched through `&mut` outside the defining module binds every field `&mut`, so naming a plain-`pub` field there is
  T006 even when the arm only reads it (`match s { Server { stats, name } => stats.hits = stats.hits +% *name }`).  Binding the
  non-writable fields as `&T` (per-field binding modes) would fix it; until then read `s.name` before the match.
- `let Server { stats, ticks } = s` with `s: &mut Server` is T001 "found struct pattern" with no help; only a one-arm `match` works.
  Irrefutable `let` patterns through references (Rust's binding modes) or a help pointing at `match`.
- There is no `+%=`, and `+=` on an unbounded counter needs a proof (P001), so `x = x +% 1` stays the wrapping counter (11j's `after`
  for `bc.v().dead_foreign = bc.v.dead_foreign +% 1` is `bc.v.dead_foreign = bc.v.dead_foreign +% 1`, not `+= 1`).

### Found by the 11b ergonomics review (2026-11-10)

* `&[1, 2]` where `[]u32` is expected is T001 (`&[2]i32`), while `&[]` is typed from the expected slice; the hint for a non-empty
  array literal needs the element type pushed into `check_array_lit` (a `[]T` hint -> `[N]T` of its element).  Documented in llm.md.
* W002 does not cover function parameters named like an alias (the common case); parameters are bound in declare_fns / entry, not
  through `pat_support.scope_define`.  The T018 help for an all-constructor `match` does not say that a typed arm fixes it.

* A hand-back closure bound by a pattern (`Err((_, f)) => f()`) cannot be called when it mutates its captures (T006); `var g = f; g()` stays in
  examples/minecraft (9 sites).  A `var` binding in patterns (`Err((_, var f))`) would remove it.

### Ergonomics friction found while porting charmc (Phase 8, 2026-11-07)

- An empty `&[]` argument is not inferred from the parameter type it is passed to (T018 today). Numbered ergonomics #14
  above.
- `Ok(..)` as a match arm's value needs a type annotation.
- `f(ck, g(ck).x)` with `f` taking `&mut` is B001: two-phase borrows (D-048) cover receivers only, not a `&mut`
  argument followed by a shared read of the same place; the read must move to a `let` first (seen 2026-11-09 in
  sema.generics `precheck_binds`).
- `==` does not work on `?T`. Part of ergonomics #4 (charmc keeps `NONE` sentinels partly because of it, #12).
- A linear struct's fields are read-only outside its module (D-086), so every shared state struct grows setter or
  accessor methods (charmc's `ck.x()`, `ck.v().x = ..`, D-700); consider field-level `pub mut` or module-group
  visibility. Numbered ergonomics #13 above (charmc: 125 accessors, ~2,300 calls).
  The same rule blocks splitting a large module by moving functions out (8zb item 4b: codegen's vector code mutates
  `Gen.m` and `FnGen.b`), and made 8zb item 4a route every mutation of the new Checker owners through `&mut`
  accessors (D-1376).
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
- `NodeId.MAX` / `MIN` on a distinct int: the base's constant arrives as an untyped `comptime_int` (T004 "does
  not fit in `i32`" without context).  11l kept that (D-1713 (5)): on a niche type `NodeId.MAX` is usually the niche,
  and using it as a `NodeId` is T059; a typed `NodeId.MAX` (the largest valid id) is still open.
- An index with a distinct `usize` is T001 even for `.all`; `xs[i.raw()]` works.  Done for ids by 11l:
  `Arena(T, Id).get(id)` (D-1713).
- Done (11l, D-1712): `NodeId.try_from(x)` converts any integer in one step (`None` out of range or at the niche).
- `std.mem.zero_is_valid(T)` is true for every integer kind, so a `distinct(.niche = 0)` type counts as
  zero-valid (std-internal: `Box.new_zeroed` is `pub(package)`); it should be false for a niche-0 type (needs a
  reflection member for the niche).  The range analysis ignores niches (a precision loss, not a hole).  (D-1715)
- T014 "type `?&Node` has no fields" after `arena.get(id).field` gives no help; it should suggest `?` (with
  `@from(None)`) or `?? return Err(..)`.  A linear local without `defer` gives one L001 per scope exit (21 in one
  program); collapse to one at the declaration.  (11l ergonomics review, D-1715)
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
- 8z/8zb (decisions D-1365), `rest.slice(k + 1, rest.len)` after `mem.index_of(u8, rest, c)` is P001 (`k + 1` may overflow): range analysis does not know an index returned by `index_of` is below `rest.len`, so callers write `+%`. Found splitting `std.heap.cexport` on dots in charmc's resolve. Either give `index_of`'s result a range (`?usize in [0, s.len)`) or add a `split_once`-style helper on `[]u8`.
- 8zb (decisions D-1373), a local binding silently shadows an import alias of the same name (`import sema.variants as tv` and a pattern `TypeValue(tv) => tv.value` in one function): moving code between charmc modules had to rename locals (`hty`, `tv`, `stmts`) or qualify calls. Consider a warning when a local binding shadows an import alias that the same function also uses, and allowing a module to name itself by its full path (`sema.static_paths.x` inside sema/static_paths is N001 today). Repro: any module with `import a.b as x` and `let x = ...` followed by `x.f()`.

### Charmc gaps found by the M4 test port (2026-11-09; docs/checklists/phase8zc-m4-triage.md)
Each is an `@unittest.expectedFailure` in tests/unit (grep `charmc gap`); fix the gap and the test starts passing (remove the marker).
- Aggregate constants emitted as 3 globals; no `CHARMI_PHASE_TIMES` counters (the stage times are written since
  D-1870, but nothing calls `phases.count`, so the cache counters of 8zb item 7 cannot be observed); the printed name
  of an instance's error set (`parse(T = u8).Error { Bad }`, charmi0 `parse(u8).Error`; cosmetic, the display rule of
  D-124 holds).  Fixed by the bugfix lane (2026-11-11): P001 help for macro-made code, the cycle span, the T004 member
  note; the concurrent `git init` of a package mirror (`fs.File.lock`, D-1962); an entry file in a later source root;
  the `--c-malloc=charmi` collision help; `build --emit-obj` of a static manifest without its LLVM-libc.  Not
  charmc's: the dependency entry-point notes (charmc prints them; the test shim reads no `note:` lines).
- 8zb item 7 (2026-11-09), comptime memory and the 8 GiB pipeline stack: `ct.eval.read` deep-copies every aggregate it reads into the append-only Values arena (copy-on-write needs a share count per aggregate and every writer -- `write`, `set_elem`, `set_payload` -- to un-share first; a missed writer is a silent miscompile), and `main.PIPELINE_STACK` (8 GiB of address space) is sized by `MAX_EVAL_DEPTH = 100000` plus a `-g` charmc's frames (D-1260, D-1364).  Baseline to beat: self-build peak RSS 2,844 MB, stage 2 353 s (-O0).  A slice of its own with the whole comptime corpus (tests/comptime_semantics) as its net; not before Phase 11's language slices.
- audit 2026-11-10, 8zb leftovers: item 4a (split sema's `Checker` / `BodyChecker` god objects), item 7 (comptime `read` deep copies; see below) and item 9 (idiomatic rewrite of the transliterated code: about 1,900 index loops, 2,400 `say` message builders) are open in docs/checklists/phase8zb-cleanup.md, and charmc/src still has 645 `TEMP(` markers (`grep -rn 'TEMP(' charmc/src`, 654 -> 645 since item 10's count) that name work not done; spec 11 Phase 8's "Post-bootstrap cleanup" box stays unticked for this.

### Annotations (phase 11q, 2026-11-11)

- **std.wire and std.cli spelled through their modules (11q unit 6 follow-up; D-1760 "Dotted annotation names"): done (branch wire-dotted, 2026-11-11).**
  The field annotation is `std.wire.field` (was `wire`): `import std.wire` and `@wire.field(.Str, max = 16)`,
  `@wire.packet(..)`, `@wire.since(..)`, `@wire.until(..)`; examples/minecraft, the bot, tests/run/wire_* and pipe_*,
  tests/reject and the docs use them (about 230 wire sites), and `@arg(..)` is `@cli.arg(..)` after `import std.cli`
  (no rename; the `import std.cli.arg` lines are gone).

- `@json.field(skip = true)` on a field decoding cannot fill (not `?T` / `bool`) is C011 whose primary span is
  std.json's `@compile_error`, with the user's `decode` call as the secondary and the field only named in the text
  (ergonomics review of unit 6).  Pointing at the annotated field needs `@compile_error` with a user span (C014,
  D-1760) or an annotation-time check hook for library annotation types; both are language work of their own.
- std.json has no one-call encode to bytes / decode from text (`ListWriter` + `json.Writer.init(dyn io.Writer(..))`
  + `finish` to encode; `parse` + `decode` + `deinit` to decode); a `json.to_bytes(T, alloc, &x)` /
  `json.decode_text(T, alloc, text)` pair would make the common case one line (ergonomics review of unit 6; std API
  work outside the dotted-names change).

### Build cache follow-ups (phase 12a, 2026-11-11; D-2000)

- **`check` namespace, after 12b C2** (D-2010 "Part C2").  *Closed: the user stopped 12b at C2 (D-2010, 2026-11-11);
  kept as the record of what C3 would have done:* (1) a check that reported anything is not stored, so a
  function with a warning or an error is checked every compile; replaying reports needs spans relative to the
  function and expansion links by content (D-2010's plan; test_incremental's `test_reports_with_notes_are_replayed`
  stays an expected failure until then); (2) a span outside the function is keyed absolutely, so an instance whose
  CIR points at a closure (or any outside declaration) misses when lines above that declaration move, and a
  generic instance named after a closure (`Wrapper({closure@f:7:30})`) keys that name; (3) the language server opens
  a session that stores nothing.
- **Relocatable entries**: done in 12a2 (D-2006).  Left (its reviews, 2026-11-11): (1) an absolute entry path,
  `-I` or `[source] path` root makes `span.file` absolute, which pins the entry (a value path relative to the package
  root would make it shareable, but changes what `span.file` says: a language decision); (2) a `-g` build is pinned
  unless `--debug-prefix-map` maps every anchor away (12l, the remote cache, is where it pays); (3) a checkout and a
  symlinked one may miss each other (an anchor as found vs. its real path: sound, not shared); (4) a directory
  listing is logged whole, so a stray file in a source root (`.x.swp`, `charmc build` with no FILE from `src/`
  writing `./x` there) is a miss: log only the names an import can use (`*.charmi` and directories); (5) a cache
  directory owned by another user, or a symlink to a group-writable one, is ignored silently: `cache stats` / `cache
  dir` should say "not used: <reason>" (coordinate with 12c's `cache` commands); (6) `charmc build` with no FILE is
  keyed by the working directory, so `build` from `src/` and from the root are two entries: 12c's `charmi` command
  should resolve the package first and key from its root, as Cargo does; (7) the pin digest covers every anchor, so a
  pinned entry misses under another `$HOME` even when its output names only the package root; (8) the IR text is
  searched for anchors as written, not in LLVM's escaped form (`\C3\A9`): the value-path and file-content pins cover
  the ways known to put a path into a constant.
- **`--variants` and static builds** have no `build` entry yet (each variant's object comes from `obj`; a static
  link's checks read the CIR).
- **`ast` and `check` namespaces** and the checked-std cache: slice 12b.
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
- **The editor launches an -O0 charmc** (editors/vscode/src/config.ts `checkoutCharmc`: build/dev, build/charmc,
  build/chain/head, all -O0); the release (-O2) build is 3-4.5x faster on every check (D-2010).  The extension and
  12c's `charmi` command should prefer a release charmc.
- **`CHARMI_PHASE_TIMES` friction** (12b ergonomics review): no `total` (process start, the cache key and store are
  not in any stage: hello's 30-50 ms show 1.5 ms of stages); the value is only a path (`=1` writes a file `1`); no
  human-readable form (`-` for a sorted table on stderr); not in `--help`.
- **Ergonomics review of 12a (2026-11-11), deferred.**  (1) A hit is silent and nothing says why a compile missed:
  right for scripts (spec 8.7 promises identical output), but a user cannot tell; Cargo's `Fresh` / `Compiling`
  status lines are slice 12c's, and a `--explain-cache` (which input changed) belongs with them.  The counters exist
  (`CHARMI_PHASE_TIMES`: `build_hits`, `build_misses`, `obj_hits`, `obj_misses`).  (2) A `CHARMI_CACHE_MAX` that is
  not a size means the default silently during a compile (`cache stats` says so; a compile warning would change
  every compile's output); decimals (`1.5G`) are not sizes.  (3) `CHARMI_NO_CACHE` turns the cache off only when it is
  exactly `1` (charmi0's rule, documented).  (4) `cache clean` reports files removed, not bytes freed, and has no
  `--dry-run`.
- **The replay re-hashes every file the compile read** (sha256 of std and the program on each hit); a stat-keyed
  memo of file hashes would make a hit cheaper (Go's approach), if measurements show the hashing matters.

## 9a `@embed_dir` leftovers (ergonomics review, 2026-11-10)
* The C011 of `embed.file(SITE, "typo")` points at the `@compile_error` in std/embed.charmi and shows the instantiating
  call only in a note that prints the start of the table (`Dir { blob: "\x03..."`).  The span should be the user's call and
  the blob should not be printed.  Needs `@compile_error_at` with the caller's span from a plain function (or the instance
  note abbreviating long comptime arguments); not done because both are compiler-wide changes outside this slice.
* `hash_hex()` returns `[64]u8` by value, so comparing it with a header takes a binding and a slice; a `Entry.etag()` helper
  or slice-returning API waits for how `std.str` wants to spell small fixed strings.
* A malformed glob such as `["["]` is a literal `[` (there are no character classes) and reports "matches no file".
### Closures and inference (phase 11x, 2026-11-11; D-1830, D-1831)

- **Untyped parameters of a closure passed for a `comptime F: type`** (D-351: `spawn`, `apply`, `once`): `F` has no
  `fn` signature to take parameter types from, so such closures (which have captures, and so never coerce to `fn`)
  still write their parameter types.  Closing it needs a bound on `F` (`F: fn(&T) bool`-like), a design of its own.
- **11x review friction (2026-11-11), deferred.**  (1) A left-out result with no expected type is `void` and a
  non-void tail is dropped silently (`let c = fn (x: i32) { x }`): infer `R` from the tail, or a note at the use's
  T001 (a declared `fn g(x: i32) void { x }` is accepted too, so a wider rule).  (2) In an `if` / `while` head `fn (`
  is a type: a closure there gives N001 / S001 instead of "wrap it in parentheses".  (3) S001 at `name:` when the `{` of
  `fn (x: i32) i32` is on the next line or the `)` is missing says nothing about the closure rule.  (4) An arity
  mismatch is one T064 per untyped parameter; one error naming both arities would read better.  (5) `&i32 > 0` (a
  reference against an integer constant) has no dereference help yet.  (6) T001 for a body against an inferred
  result type has no note naming the expected `fn` type it came from.  (7) `if c { fn (x) {..} } else { fn (x) {..} }`
  with no expected type cascades into a T001 between two closure types.
- **11x unit 3 review friction (2026-11-11), deferred.**  (1) The D-1832 T001 ("the closure can fail with `Bad`, which
  the expected error type `MyError` does not have") labels only the closure's `!T`; a secondary label at each
  `error.Bad` / `Err(..)` / `?` that added a missing variant needs the set's sources kept per variant (they are
  flattened at resolution).  (2) `match e` on a closure set that took `io.IoError` lists all its variants; llm.md could
  show the `_ =>` arm for the "everything else" case.
- **11x unit 2 review friction (2026-11-11), deferred.**  (1) T065 for a `&T` parameter given `3` says "`&T`, but this
  argument is `i32`": the `i32` is the defaulted literal; say "a literal has no reference" and suggest `&x`.  (2) The T065
  wording calls a named constant (`const N = 3`) a literal; a constant is a value with a type of its own (`comptime_int`),
  and the help should say "give it a type: `const N: u32 = 3`".  (3) A `fn(T) R` parameter is not a source of `T`
  (`apply(x, f)` with a typed closure still needs `T`).  (4) When only some comptime arguments are given the T002 help
  names the missing parameter but not which of the given ones was meant for which parameter.
- **11x unit 4 review friction (2026-11-11), deferred.**  (1) D-1832's T001 names the missing errors bare (`Closed`,
  `BadId(u8)`); `IoError.Closed` would say where each came from, but the set keeps no per-variant source (unit 3 (1)).
  (2) T055 "`@from` needs a source type here" always suggests `@from(AllocError)`; an error enum of the file would read
  better (11f).  (3) After a malformed `@from` (T055), the closure's T001 also suggests "mark a variant with `@from(..)`":
  suppress it for a source whose `@from` was refused.  (4) `return Err(.Typo)` in a `!T` closure gets the generic help:
  no did-you-mean against `E`'s variants.  (5) Signature help guesses whether a call leaves out its comptime type
  arguments from the first argument's text (`&x`, a literal, a local); a call or a field access as the first argument
  keeps `comptime T: type` highlighted until sema's view of the call is read instead.
### std helpers left after 11r (2026-11-11; D-1770..D-1775)

- **`mem.dispose(T, x)` on `?T`** (11r checklist item 1): not added in unit 2 (D-1776); `o.consume(fn (x) {
  x.deinit() })` covers the call sites, and std's `mem.disposable` would need an `is option` comptime query.
- **11r-2 ergonomics review (2026-11-11), deferred.**  (1) A `void` closure accepts a trailing value
  (`fn (back) { back.deinit(); 7 }` compiles; `return 7` is T001): general tail-value rule for `void` functions,
  not the helpers'; decide with the language owner whether a non-`void` tail in a `void` body is an error.  (2) L001
  in a `consume` / `or_else_back` closure has the generic help; it could name `x.deinit()` when the type has one.
- **11r ergonomics review (2026-11-11), deferred.**  (1) `ok_or` / `ok_or_else` take no hint from a `let` annotation
  (built-in methods do not see the expected type); only the enclosing `E!T`.  (2) N001 for a name in a closure's
  capture list `|n|` does not say captures name existing locals.  (3) N001 for `String` / `Str` has no "import
  std.str.String" help.  (4) No `String.push_bytes([]u8)` / `Str.from_ascii`: ASCII bytes go through
  `Str.from_utf8(..)?`.
- **LSP: a `let` bound to a desugared built-in call** (`let r = o.ok_or(.X)`) has no type in the index, so `r.`
  completes nothing (a `let w = f()` does).  The index takes a `let`'s type from its init; the desugared block's
  type is not recorded there.

### wasm32-wasi follow-ups (lane wasm, 2026-11-11; D-1940..D-1950)

- **The wasm seed (part c).**  bootstrap/charmc.wasm.gz and its manifest, tools/wasm_seed.py and test_wasm's
  `SeedTests` land in a commit after the target, rebuilt from the landed commit (`--twice` for determinism).
- **Ergonomics review, deferred.**  (F2) `charmc test --target wasm32-wasi` needs `--no-run`: it could run the test
  binary under the WASI runner as `charmc run` does (wasmtime or `$CHARMI_WASM_RUNNER`).  (F3) D005 is reported at
  the `import`, so a portable program cannot import std.thread at all, even behind `comptime if target.is_wasi()`;
  better: refuse only when a refused module's function is reached in the call graph.  (F4) a file-I/O example run with
  `--dir` in the docs (llm.md says that without `--dir` every open is `Os(44)`, WASI's ENOENT, and to test the
  error kind).  (F8, the WASI SDK's location, is in llm.md.)

## 12d profiles (D-2027) review findings left open (2026-11-11)

- Ergonomics: `--profile benc` lists the profiles but has no "did you mean `bench`?" (no edit-distance helper in
  cli yet; the list is short); `--profile "a b"` says "no profile" rather than "not a profile name".
- Ergonomics / correctness: a D004 in any `[profile.*]` table (even one the command does not use) fails every
  command, as any manifest error does (Cargo's rule too).  Kept: a manifest is valid or not.
- Correctness: D014 for `leak-check = "all"` from a profile says "`--leak-check=all` needs `--c-malloc=charmi`",
  naming the flag the user did not write; the driver does not know where the setting came from.  Needs the
  setting's origin in driver.Options (one more field); small, next profile-touching slice (12f).
- `charmi check --release` is accepted and changes nothing (check generates no code); Cargo's check does switch
  profile, which matters only once 12f's `std.build` exposes the profile at comptime.

## 12c part 3 (D-2023) left open (2026-11-11)

- `tree --json`: done in 12d's lane (D-2026).  Part 2's F5/F7/F11/F12 (whole usage on a usage error, no `Finished` line) are done in part 3.
- `Compiling` is printed with the compile's diagnostics, not before the compile starts: whether a compile is a cache
  hit is known only after the lookup inside driver.compile_file.  A progress line needs a callback from the driver.
- Ergonomics review (sonnet, part 3): unknown command / `help nope` still print the whole overview after the error
  (the overview is one screen, which part 1 chose, D-2019); `test` outside a package lacks the `= help: charmi new`
  line that build/run have, and `tree` / `clean` outside a package exit 1 with ` = help:` (one space) while the
  build commands exit 2: one shared "not in a package" helper for pkgcmd, testrun and cli.  `charmi test` with no
  tests says `0 passed` without "no tests found".  `clean --cache` is not in the overview.  D-numbers in user-facing
  helps (L001's `(decisions D-1620)`, D008/D009's D-424): a sweep over every help text, not this slice.
- Part 2's F6 (a help naming `charmi add` when an import's first segment names no package) is not done.

## 12c part 2 review findings left for part 3 (2026-11-11)

- Ergonomics (F5, F7, F11, F12): messages that name a decision (`(decisions D-424)`) in D008/D009 helps; `build`/`run`
  outside a package and a one-flag usage error print the whole long usage: both are item 16's per-command usage split;
  `build` prints no `Finished ... target/dev/app` line: item 12's status lines.
- Ergonomics (F6): after `charmi remove util`, `import util` gives N009 with a help pointing at the spec; a help "add
  the package with `charmi add`" when the first segment names no root (resolve.not_found_error).  Not done in part 2:
  the help needs to know the import is a package name, part 3 with item 16's messages.
- Correctness (nit 4): removing a `[dependencies.x]` sub-table leaves its trailing comment and blank lines (only
  statements are cut, D-2020); replacing one in place leaves two blank lines.  Cosmetic; the result re-parses equal.
- Correctness (nit 6): keys are compared as written, so `"a\"b"` and `a"b` differ: a re-add is then refused
  (Unsupported, file unchanged) and `remove` says not found.  Unescape key segments in manifest_edit.key_path.
- Correctness (nit 7): `update` without a lock reports every package as `Adding`, and a source change with the same
  commit and version is not reported.
- `charmi add URL` with the same URL replaces the entry with the table form, dropping other keys of it (a
  re-add of the same path keeps the entry as written).
### 11ab findings (charmc code generation readability, 2026-11-11; D-1883)

- **A method cannot be named after a built-in type** (11w naming table): `fn i64(self: &mut Self, v: i64)` on
  `FnBuilder` is N002 "`i64` is a built-in type and cannot be redefined", although `fb.i64(0)` (the slice's target
  spelling, like Cranelift's `ins().iconst(types::I64, 0)`) is unambiguous after a `.`; charmc spells it
  `fb.const_i64(0)`.  Repro: any struct with `fn i64(self: &Self) i64 { 0 }`.
- **Reading a Copy field of a base passed `&mut` in the same call is B001** (borrow checker, two-phase borrows):
  `global_or_declare(fb.g, "environ", fb.g.ptr_type)` and `message_with(fb.g, .., wasi_stack_size(fb.g.opts.main_stack), ..)`
  (charmc/src/codegen.charmi `gen_main_wasi`, `gen_main`, `protect_relro`: 4 sites) need the field in a `let` first,
  while `fb.store_i64(thread_stack_size(fb.g.opts.main_stack), size)` (a method receiver) is accepted.  Rust evaluates
  the arguments before activating the `&mut` (two-phase borrows).  Repro: `fn f(a: &mut S, n: i64) {}` called as
  `f(x.s, x.s.n)` with `x.s: &mut S`.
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
- `Shared(&T)` cannot be made: `new` / `try_new` are B004 inside std (the result would borrow `alloc` and `x`),
  reported at std/sync.charmi, not at the call.  `Shared(T)` is for owned values; a user-facing message would need
  the B004 report to move to the call of a std function.
- Migration done in phase B (D-1793).  Left: the 222 charmc `heap.page()` uses with no allocator in reach (D-1793
  item 1); the 79 `List(u8).init(out.alloc)`-like sites could become `new_like()` where the receiver has the same
  type (cosmetic, no codemod yet).
- The Minecraft writer fiber still copies each payload's bytes into its `stash` under the queue lock: taking a
  `clone()` of each `Payload` instead keeps the guard borrowed (L008 at `unlock`), because `List(u8)` holds an
  `Allocator` view, so the clone may carry a loan of what the guard reaches (D-419's limit; tried 2026-11-11).  A
  rule that an `Allocator` copied out of a std owner borrows nothing (it is `Sync` and outlives its blocks by
  contract) would let the fiber take handles.  Chunk packets are encoded per player (D-415), so sharing does not
  apply to them; a cache of encoded chunks as `Payload`s would be a separate change.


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
  call; N001 for `Str` could suggest `import std.str.Str`; a bare `let x = "abc"` is `&[3]u8` (by design; the N004
  help names the annotation).  (LSP hover on a coerced literal and `len` in completion after `xs.`: done, D-1829.)
- **`out.println("x = {}", x)` with a format string** (D-1829 (3)): needs a method that is a macro (macro expansion
  resolves callees by name, before the receiver's type is known).  Today `io.println(&mut out, "x = {}", x)` or
  `out.println(fmt("x = {}", x))`.  Also `String` as an `io.Writer` (so `io.print(&mut s, ..)` appends).
- **11w unit 2 ergonomics review** (D-1829): a `!void` body ending in `x?` (a `void`) is T001 with the D-124
  inferred-set help; the help should say "end with the call without `?`, or `Ok()`" (hit three times).  `xs[i]` on a
  `List` is T007 with no help (name `xs.get(i)`).  `out.println(42)` is T065 (an untyped literal; `n` or `42 as
  i64` print); `out.println(&s)` with `s: Str` errs inside std (T001 on `[]u8`), a reference should be read through.
- **`String` inside another value in a pattern or `==`** (D-1829 (1), (2)): `Some("x")` on a `?String` is T016,
  `(owned_pair) == ("x", 1)` with a `(String, u32)` value is T007; bind the element and compare with `==`.
- **Phase B migration** (11w items 9-10, needs a seed on phase A's master commit): std's 20 `Str.lit(` and 8
  `dyn io.Writer(`, examples' 52 `dyn io.Writer(` (25 files), the Minecraft server's 4 `Str.lit(` and `.bytes()`
  calls, tests/run print boilerplate (`write_to(dyn io.Writer(&mut o))` is now `write_to(&mut o)`, D-1829); then remove `Str.bytes()` with an N004 help naming `as_bytes()`;
  tools/ergo_counts.py rows `Str\.lit\(`, `\.bytes\(\)`, `dyn io\.Writer\(`.
### Flow facts follow-ups (phase 11n, 2026-11-11; D-1730..D-1732)
- P005 after a kill does not say what killed the fact: `if i < xs.len() { xs.push(1); xs[i] }` gets the same note
  as an unguarded index.  Wanted: a note "`xs` may have changed at `xs.push(1)`" with a secondary span (ranges would
  record the instruction that killed a place's relational facts).  Ergonomics review of 11n; not done in phase A
  (time box): needs kill provenance in the fact states.
- Not in 11n phase A (docs/checklists/phase11n-flow-facts.md items 1c-1f): `x as usize` after `x >= 0` (sema T012 ->
  a ranges obligation), `try_from` / `truncate` results keeping their input's facts, `xs.indices()`, and
  `mem.index_of`'s result `< s.len`.
- A sema error (T007 for a temporary list) hides every P005 of the file, since ranges runs only on a clean check.
- `xs[xs.len() - 1] = v` and `xs[f(&xs)] = v` on a `List` are B001: `xs[i] = v` is `xs.as_mut_slice()[i]`, and
  the `&mut xs` borrow is taken before the index is evaluated (no two-phase borrow for it).  Bind the index first
  (`let last = xs.len() - 1`).  Correctness review of 11n.
- A `&mut self` method on a `List` element (`rows[i].push(x)`) borrows the element through `as_slice()` (shared),
  so it is rejected; only assignment targets and `&mut` operands select `as_mut_slice()`.  Workaround:
  `rows.as_mut_slice()[i].push(x)`.  Wanted: method receivers that need `&mut` mark the index (11n follow-up).

- 11s (D-1782, user decision default), `sort_by` with a capturing closure: a closure passed for a `comptime F: type`
  parameter gets no expected `fn` type (T064 for `fn (a, b) {..}`), so 11s kept `sort_by(fn(&T, &T) bool)` and added
  `sort_by_ctx(&ctx, ..)`.  A capturing form needs a compiler rule giving a closure literal an expected shape from the
  callee (a bound such as `comptime F: fn(&T, &T) bool`).  Repro: `fn run(comptime F: type, f: F) .. run(fn (p, q) {
  *p < *q })` is T064.
- 11s (D-1781), struct keys need `pub` fields and no padding: std's reflection sees only `pub` fields, so it proves no
  private data by `sum(field sizes) == K.size`; `{ pub a: u32, pub b: u8 }` is refused.  A reflection member counting
  hidden fields (`T.private_fields`, charmc reflect.charmi `field_rows_in`) would allow padding; needs a seed.
- 11s (D-1781), C011 from a key guard is reported at the `@compile_error` inside `Map` / `Set` (the user's line is in
  the "first instantiated at" note); the checklist wants the primary span at the user's `Map(K, V)`: a charmc rule for
  C011 raised by a type constructor's guard.  Also the `@performance` test `(u32, u32)` vs packed `u64` keys, and
  hover on `Map((u32, u32), V)` showing the key kind (11s items 4, 5).
- 11s (D-1785), `fmt("{:>w$}", x)` with no `w` in scope is N001 at the call without a fmt-specific help (the macro
  cannot test whether a name exists).
- 11s, migration (item 8) partly done by lane 11s-c (see the checklist): left are the other ~80 packed keys
  (`Map(u64`, borrow_fn `hkey`, loan keys), the 17 stable `sort.sort_ctx` callers (-> `sort_by_ctx`), the irregular name
  arms (`sema/macro_body.charmi` `delim_text` needs `import std.meta as ..`: a local fn `meta` clashes), and the decimal
  formatters.

## wasmswitch: the wasm seed no longer fits in wasm32's 4 GiB (2026-11-11, D-1951)

- **Resolved (D-1964, D-1953).**  memcut cut stage 0 to under 3 GiB; the seed was refreshed to 16989ce1 and the
  route builds no links after it.  The history below is kept for the measurements.
- **The seed cannot be refreshed past 1c6d0a11.**  A seed built by tools/wasm_seed.py at 9f2a3aa6 (charmc-seed-41;
  9,311,471 B, `--check` reproduced it) fails stage 0 with `error[I001]: internal compiler error in the command-line
  driver: Internal` after about 4 minutes: bootstrap/wasm.c now prints `wasm: memory.grow by 4096 pages refused: 3931
  MiB in use, the limit is 4096 MiB` (the allocation failure that `Internal` hides).  The native IR-only compile of the
  same tree peaks at 2.29 GB (64-bit); the seed's 576 MiB `--main-stack` (tools/wasm_seed.py) is part of the 4 GiB.
  Until it fits (a smaller main stack with a measured comptime depth, freeing per-phase data in the seed's IR-only
  pipeline, or wasm64/memory64 in the interpreter), the wasm route builds the chain's links after the seed's commit
  (bootstrap/wasm_bootstrap.sh "links"; today charmc-seed-41), so links are still cut.  Repro: build the seed at
  charmc-seed-41 (`git worktree add W charmc-seed-41`, `CHARMC=<that link's charmc> uv run python
  tools/wasm_seed.py` in W), copy bootstrap/charmc.wasm.{gz,txt} here, `sh bootstrap/wasm_bootstrap.sh --stop-after 0`.

### Annotations and `build` follow-ups (phase 11q unit 2, 2026-11-11; D-1760 "Reviews of unit 2")
- `build(P, ..)` cannot drop the linear fields it built when a later field's value fails (`?`): L001, exactly as a
  hand-written literal (tests/reject/l001_build_linear_partial.charmi).  Decoders with linear fields keep
  errdefer-guarded locals.  Fix: `build` reads fields into hidden locals with an `errdefer` that disposes each
  (`mem.dispose`) when a later one fails; owner: 11q unit 5 (Minecraft migration, which needs it for `gen_decode`).
- `f.annotation(A)` / `of_field` accept any struct `A`, also one never used as an annotation: a typo of `json` for an
  unrelated struct reads `None` silently.  Needs a notion of "annotation type" (D-1760 has none by design).
- T008 for an unknown annotation argument (`@json(nme = ..)`) has no "did you mean `name`" (nor does any struct
  literal's T008).

### std.wire follow-ups (phase 11q unit 3, 2026-11-11; D-1766 "Reviews"; owner: 11q unit 4 unless noted)
- Linear fields in wire messages are a compile error until `build` releases the fields it built when a later one
  fails (the entry above); then lift the check (std/wire.charmi `linear_message`).
- Done in unit 4 (D-1767): length-delimited sub-messages (`.Sub`, `out.mark()` / `out.prefix_from`), a per-field
  varint byte cap (`max_bytes`).  Still open: bit fields (`.bits(n)`, D-1761; DNS / WebSocket headers, slice 11z's
  demos are the first users) and conditional fields (`present_if`, D-1765): a custom codec covers both today.
- Decoding a `[]T` list (T not `u8`) is a compile error (decode never allocates): a lazily decoded view type
  (`wire.Seq(T)`: validated at decode, items decoded again on iteration) or an allocator-taking `decode_alloc`; the
  Minecraft codec needs neither (its non-byte lists are clientbound).
- Schema errors (C011) still point into std/wire.charmi: reflection rows (`T.fields`, `T.variants`) carry no span for
  `@compile_error_at`.  A `f.span` row member (charmc) would let every std.wire / std.json schema error point at the
  user's field.  Owner: a charmc lane (C014 stays spare).
- Annotations on enum variants (11f's `@from` path in parser.charmi `parse_member`): no std.wire form needs them since
  dispatch enums carry `@packet` structs; wanted by std.json / std.cli variant renames.
- From the unit 4 ergonomics review (D-1767 "Reviews"): `invalid(offset, value)` takes only a number (a reason
  string would put a reference in `Error`, D-1766: a static-string table index would do); custom codecs repeat
  `comptime proto: Protocol, .., cx: Ctx` even when `cx` is unused; `max_bytes` on `.Str` / `.Bytes` / `.List`
  prefixes (only `.Sub` and varint fields have it); conditional fields block a declarative MQTT PUBLISH.
- From the Minecraft migration (unit 5, D-1768; owner: a std.wire follow-up unit unless noted):
  * A protocol default string unit (`Protocol.unit`): every Minecraft string repeats `unit = .Utf16` (17 fields).
  * `dispatch` with the enum's skipped ids (returning `?E`), so `mc.proto.codec.dispatch` and the server's
    `read_login` need no `SKIP` loop of their own (also the `skip = (..)` item below).
  * A run-time frame `max` (`next_frame(.., max)` or a `Framing` whose `max` is not comptime): the server keeps
    two consts and a `match` on the state.
  * Recursive packet types: a "recursive type `Node` at `Node.kids[]`" C011 instead of C002 at the 128-instantiation
    limit (tests/minecraft/test_codec_errors.py pins today's text).  The duplicate-id C011 names the packet type
    twice when one type is in two variants: name the variants.
  * T030 (charmc; owner: a charmc lane): an inferred error set that gets both `ProtoError` (which lifts
    `@from Wire(wire.Error)`) and `wire.Error` reports "conflicting variants `Truncated`"; the example's tests use
    helpers with one error type (world.charmi `sections_ok`, configuration.charmi `biomes_plains`).  Lifting through
    `@from` should unify them.
  * The example keeps `ProtoError` beside `wire.Error` (frames, compression and NBT are hand-written); a std
    `Error.name()` would remove `types.wire_name`.
  * A non-allocating decode of `[]T` (`wire.Seq(T)`): the server's Known Packs list is `.Rest` + `wire.read` per item.
- `skip = (..)` on a dispatch enum (Minecraft's per-state skipped ids) needs list-valued annotation fields; today the
  caller matches `Error.UnknownId(f)` and checks `f.value`.
- `import std.wire.*` brings generic names (`Kind`, `Unit`, `Prefix`, `read`, `In`, `Out`): dotted annotation names
  now exist (D-1760), so users can `import std.wire` and write `@wire.packet(..)`; the rename of `wire.wire` is the
  "std.wire and std.cli spelled through their modules" item above.
- A `TooLong` from the byte cap of a `.Scalars` / `.Utf16` string says "length 21 exceeds max 20" for `max = 5`
  (the cap is in bytes): say the unit.  `Protocol { max_len: 0 }` is accepted silently.  `TrailingBytes` prints "1
  bytes".

- From the network demos (phase 11z, D-1850..D-1853; owner: a std.wire / std.pipe follow-up unit):
  * A custom codec cannot build `Error.TooLong` (std/wire.charmi `fault` is private): examples/websocket reports an
    over-size frame as `Invalid` with a positive length.  Export `wire.too_long(field, offset, value, max)`,
    `wire.truncated(..)` and friends.
  * Bit fields (`.bits(n)`): examples/dns `Flags` (QR, opcode, AA, TC, RD, RA, RCODE in one u16) and examples/websocket
    `Frame` (FIN, RSV, opcode, MASK, 7-bit length) are custom codecs with shifts and masks.  Two demos, same need.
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
  * Review findings left open (11z): WebSocket duplicate Sec-WebSocket-Key/Version are not rejected; Transfer-Encoding on HTTP/1.0 is accepted; DNS qclass ANY is refused and AXFR gets an empty NOERROR.  (Fixed: chunked/buffer work is linear, out-of-zone names are REFUSED, `Limits.buffered` is computed from the chunk-line limit.)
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
  `main` returning a `pipe.Error` prints only the variant; `make_layer`'s C011 points into std, not at the user's field
  (same span need as the order error).
- **Message layers run before a failing lower layer** (write side): a `Tap` counter or stateful layer has advanced when
  the frame then fails (`TooLarge`); documented in `write`.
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

- **Prune a workspace lock**: a member's resolution keeps the lock entries it did not reach (D-2035), so an entry no
  member needs stays until a whole-workspace resolve; 12g's MVS resolves every member in one pass and should write
  the exact union (owner: 12g).
- **One compile of a shared dependency**: two members that use one path dependency each compile it inside their own
  whole-program compile (12a caches whole compiles); per-module entries are 12b's (owner: 12b).
- **`charmi fetch` / `update` at a virtual root** resolve only the root manifest (no dependencies), so they do not
  refresh the members' entries; with 12g's whole-workspace resolve they should resolve every member (owner: 12g).
- **`check` of a library member** is skipped by `build` / `check` of several members (it needs an entry module);
  `charmi check` of a library should check its modules as `test --no-run` does (owner: 12i's test additions).
- **The language server** finds a member's lock through project.lock_dir; go-to-definition across members works as
  for any path dependency, but there is no test of it yet (owner: 12e follow-up).

- **Review findings left (2026-11-11)**: fixed in bugs-12en: (a) `-p` from another member printed absolute paths
  (find_manifest now spells a manifest beside or above the working directory with `..`); (b) the build cache's key
  depended on the invoking directory (the entry path is keyed absolute, the working directory only when a relative
  `-I` / `--stdlib` / ... exists, and the input log records relative paths absolute); (c) `--profile nope` in a member
  names the root's file; (d) the ignored-profile note has a span; (f) `clean -p LIB` says "Clean LIB (nothing
  built)".  Still open: (e) a symlinked member directory is a member from the root but on its own from inside
  (find_workspace walks the real path; design: which spelling wins); (g) D004 / D008 for members have no span on the
  `members` line (the TOML tree keeps no spans of array items; owner: 12g's manifest rewrite); (h) `charmi new`
  inside a workspace still writes a member `.gitignore` with `/target/` (harmless, the scaffold text is documented in
  `charmi help new`; no owner); (i) `--exclude` without `--workspace` is accepted (documented: it implies
  `--workspace`; not a bug).
- 12n (D-2098), the language server parses the `toolchain` key (a malformed one is D004) but does not warn once in its log when it differs from the server's compiler: the server has no log line for manifest-level notices yet.  Repro: pin another hash, open the package in an editor, see nothing.  Low value (the build says it).
- 12n ergonomics review (D-2098), fixed in bugs-12en: a root charmi.toml that is not valid TOML is reported from a
  member as from the root; a `toolchain` in a member's `[package]` is a note; `--error-format=short` makes the
  mismatch warning one line; `toolchain pin` twice says "(unchanged)".  `-q` stays as it is (status lines only, as
  for every other warning; not a bug).  Open: (12) no way to find the commit of a hash (a feature: needs a hash to
  commit index, owner: the release/seed tooling); the language server does not warn once in its log about a different
  compiler (no manifest-level log notice exists in the server yet)
- **Review findings left (2026-11-11)**: (a) a member selected with `-p` from another member's directory prints
  absolute paths in diagnostics and the `Finished` line (find_manifest returns an absolute path for a start
  directory above the working directory; print paths relative to the working directory); (b) building one member from
  the root and then from its own directory recompiles once (the build cache key includes how the entry path is
  spelled; 12a2's relocation should key it relative to the package root); (c) `--profile nope` in a member says
  "`[profile.nope]` in charmi.toml" without naming the root's file; (d) the note on a member's ignored `[profile.*]`
  has no span (key_span finds no `profile` key for `[profile.X]` headers); (e) a symlinked member directory is a member
  from the root but on its own from inside (find_workspace walks the real path); (f) `clean -p NAME` of a library
  says "Removed NAME (0 files)"; (g) D004 / D008 for members have no span on the `members` line; (h) `charmi new`
  inside a workspace still writes a member `.gitignore` with `/target/` (harmless; the root's should be written
  instead); (i) `--exclude` without `--workspace` is accepted (documented: it implies `--workspace`).

## 12f features (D-2042..D-2046) left for unit 2 (2026-11-11)

- **Unit 2b (2026-11-11), done in 12f-2**: the optional-dependency rule (D-2047), `tree` marks and `--features`, `add --optional/--features`, `--features pkg/feat`, `-v` sets, flag hint, LSP feature names.  Still left: everything below marked [open].  The flag hint's list (`LONG_FLAGS` in cli.charmi) is a hand-written copy of the parser's flags (the parser is an if-chain, not a table): [open] make the parser table-driven.  The off dependency's files are still loaded and checked (cost, not correctness): [open]; examples/minecraft's OpenSSL comes from std.crypto, not a dependency: [open] needs it as a package.
- **[open] `[options]` and `std.build.option(T, "name")`** (checklist items 2, 6): typed per-build values with a default in
  the manifest, `--option NAME=VALUE` (spelling to decide), `error: option `max_players` is not declared in
  charmi.toml` + `= help: add it under [options]`; the build cache keys the values.  The intrinsic needs a type
  argument (`comptime T: type`), unlike `build.feature`.
- **`std.build.profile()`** exposes the profile's settings (opt level, debug), not its name (D-2043): the cache keys
  settings (12d), so a name would split entries for nothing.
- **A disabled optional dependency is still mounted** (unit 1 resolves and fetches it like any dependency; only its
  features depend on `dep:`).  Planned rule (D-2047, unit 2): its `import` resolves, but every use outside an untaken
  `comptime if build.feature(..)` branch is an error naming the feature that turns it on; no `@cfg` needed.  This is
  what makes a feature able to drop a dependency (and, for examples/minecraft, OpenSSL from an offline-only build).
- **`charmi tree`** marks feature-gated edges (`http v1.4.2 (feature "tls")`) and `tree --features` lists each
  package's set; **`charmi add NAME --optional` / `--features a,b`** (12c's editor); **`--features app/tls`** (a
  member's or a dependency's feature on the command line); the language server's hover and completion of feature
  names in `std.build.feature("..")` (the server reads manifests only for roots: a dependency's file needs its own
  manifest read, about one TOML parse per package per analysis).
- **Weak dependency features** (Cargo's `serde?/derive`, turn on a feature of an optional dependency only if something
  else built it): not in v0; the explicit `dep:` plus `features = [..]` on the entry covers the common case.
- **A corpus case with `--features`** (tests/run sidecar): the harness has no per-case flags file for package
  features; tests/charmc/test_features.py covers the behaviour (record: needs a harness change).
## Phase 12l: remote build cache (units 1 and 2 landed; D-2090..D-2093, D-2130..D-2132)

- **Parallel prefetch** of a `build` entry's `obj` (and 12b's `check`) entries once the `build` entry is fetched, and
  **uploads in the background** awaited at exit with a time cap (today: synchronous, one curl per entry).  Not
  done in unit 2 (time box); the measured cost is small (charmc at -O0: a fresh checkout 6.6 s against 218 s cold).
- **`cache verify` of `run` / `test` commands** (only `build` and `check` are recorded: a rebuild must not run the
  program) and of hits whose local entry was evicted (skipped today, not refetched).
- **A `file://` remote keeps a `.tmp-*` file after a crash** (needs a sweep on upload; with the background uploader).
- **The header file is read without a size cap** and may set any header (documented: it is the user's own file).
### `charmi watch` follow-ups (phase 12i unit 1, 2026-11-11; D-2067, D-2068)

- **watch on macOS: the program of a cancelled `run`.**  watch.stop finds the child's descendants in Linux's
  /proc; on macOS only the `charmi` child is signalled, so a `charmi watch run` server keeps running after a
  restart there.  Fix: `proc_listchildpids` (libproc) in sys.child_pids.  Reason not now: no macOS host in this
  lane's time box.
- **watch: native notifications on macOS** (FSEvents or kqueue): macOS polls (50 ms ticks, walks bounded at 1% of
  a core), Linux takes inotify as a hint.  Only latency on large trees gains; measure first.
- **watch: path dependencies and workspace members** (12e) are not watched yet; only the package's own directory.
- **watch: killed alone (`kill PID`, SIGTERM / SIGHUP), it leaves the run's program running.**  Ctrl-C works
  (the terminal signals the whole process group).  Fix: signal handlers that set a flag the loop reads, then
  watch.stop; std has no signal API yet (the slice that adds `std.os.signal` owns it).  Linux alternative:
  `PR_SET_PDEATHSIG` needs a spawn hook in std.process.
- **watch: `--ignore GLOB` and nested .gitignore files.**  The root's .gitignore is honoured since 12i unit 2
  (common subset: names, globs, `/anchored`, `dir/`, `**`, `!`); a nested .gitignore and a command-line
  `--ignore` are not.  Add when someone needs them.
- **watch: which file changed, a run counter** (ergonomics review): `[Running charmi test] (src/main.charmi
  changed)` needs the walk to keep per-file hashes (a map of up to 20000 paths per walk, a redesign of the
  fingerprint); not a bug.

### `charmi bench` follow-ups (phase 12i unit 2, 2026-11-11; D-2069..D-2071)

- **`charmi test` on a package whose only blocks are benches** prints `0 passed`; a line naming `charmi bench`
  would help.  Needs sema to count the benches it skipped into the test list (small); not a bug.
- **`--compare NAME` with a missing file** is reported after the build, not before it (the file is read in the
  runner).  Cheap to move into the CLI; harmless.
- **std and examples use `bench`** (phase B, `12i-b`): after the wasm seed refresh on this lane's master commit.

## std.pipe friction from the Minecraft migration (11y unit 7 ergonomics review, D-1894)
- A `pipe.Error` has no short name / kind: `fault().why` and a match over `Reject` is 20 lines in each of conn.charmi (`link_name`) and the bot.  Wanted: `Error.kind()` or a name method.
- Every socket send repeats `consume_all_output`, `write`, a drain loop over `output()`; wanted a `send(writer)` that keeps an offset for retries (the server needs the offset for its `broken` flag and `check(w)` between waits).
- `feed` copies from a caller's read buffer (`fill(reader)` cannot express the 50 ms park + `check`); a `fill` taking a read closure or a spare-capacity slice would avoid the copy.
- The server and bot `Layers` differ by one `crypt` line; a stack-composition helper is not worth it for two uses.
- A frame that failed to reach the socket with encryption on has advanced the cipher: fixed in conn.charmi (`broken` also when `crypt.is_on()`); no regression test (needs a failing socket under the fiber scheduler).
## 12j fuzz blocks: review findings left open (2026-11-11)

- A struct with a non-`pub` field reaches `build` and gets N008 (its help already says to declare every field `pub`) instead of C011: field rows have no visibility to test in `fuzz_kind`.
- A tuple parameter gives C011 (the stray C012 is fixed).
- Shrinking is a hill climb: `xs` of bytes summing to at least 1000 can stop at 6 elements instead of 4 (no pass moves value between elements).
- Fixed in the same lane: `?` on any error in a body, duplicate parameter names (S008), bad `CHARMI_FUZZ_*` values (the test fails naming the variable), missing `import std.testing` (N009 with the fix), reserved `__fuzz_st` / `st.pass()` names, small integers drawn one time in 4.

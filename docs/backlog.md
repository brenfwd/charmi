# Backlog

Deferred diagnostic-quality and minor findings, one per line: slice, title, repro.


- user 2026-11-01, `-O1` and `-O3` optimization levels: `charmi0` accepts only `-O0` / `-O2` / `-Os` (`charmi0/__main__.py` flag parsing and `--variants`). Add `-O1` and `-O3` through the same `opt_level` path to llvmlite's pass builder, in spec §8 / the CLI help, and in `--variants`; add at least one corpus run at each (not a full CI variant unless cheap). Repro: `uv run charmi0 build -O3 examples/01_hello.charmi` is rejected as an unknown flag.
- user 2026-11-01, std file tested by path is not treated as std: `charmi0 test std/testing.charmi` (also with an absolute path) checks the file as a user module, so type names print without the `std.` prefix (2 expect_eq tests in std/testing.charmi fail: "expected std.testing.Color.Red, actual Color.Red") and the D005 target check, which looks for the `std.sys` module, does not fire (on macOS the build reaches the linker and fails on `__errno_location` / `clock_nanosleep` instead of reporting D005). `charmi0 test std` passes. Fix: a file under the stdlib directory resolves as its `std.*` module. Repro: `uv run charmi0 test std/testing.charmi`.
- user 2026-11-01, returning a capturing closure from a function: a closure literal's type is anonymous and cannot be named (D-094; `{closure@file:L:C}`), so `fn make_adder(n: i32) ??? { fn |n| (x: i32) i32 { x +% n } }` has no writable return type; `@type_of` cannot name the literal from a signature, and only non-capturing closures coerce to `fn` types. Design one (record in docs/decisions.md), e.g. an opaque return type inferred from the body (Rust's `impl Fn`; it must keep the closure's kind: linear if it captured a linear value, affine with a `&mut` capture) or returning a `dyn` view / `linear dyn` Box of a call interface (5c). Repro: there is no way to write `make_adder` today; the workaround is a hand-written struct with a `call` method (D-094).
- 5.1c (decisions D-294), language-server quick fix "add missing members" for a failed `@satisfies(I)`: the server has no code actions yet; a C005 at the attribute could offer stubs (`fn flush(self: &mut Self) IoError!void { .. }`) of the members its notes list, with `Self` kept as written. Repro: open examples/rejected/satisfies_missing.charmi; the C005 has no quick fix.
- 5.1c review (pre-existing), a user method named `name` on an enum breaks `{:?}` of that enum: std/str/format.charmi:1141 `let n = T.name` resolves to the user's `fn name` instead of the type's reflected name, giving N007 / T014 / T001 inside std.str.format (the pre-5.1c compiler gives the same errors). Decide how a reflected property (`T.name`, `T.fields`, ..) and a same-named associated member are told apart (or give std a way to ask for the reflected one), record it, and fix format.charmi. Repro: tests/backlog/5.1c_enum_name_method.charmi (`fmt("{:?}", k)` should print `Kind.Line(21)`).
- 2026-11-01, timing tests not marked `@performance` still run in the parallel shards (found while adding ci.sh's serial performance stage, e094910): tests/unit/test_std_perf.py (MB/s floors, isqrt < 1 s, import budget < 3 s, const digests < 2 s), tests/unit/test_embed.py (1 MiB embed adds < 1 s), test_error_sets.py (< 30 s), test_diagnostic_messages.py (< 10 s). Mark each wall/CPU-time assertion `@performance` (it then also leaves `--quick`) or record why it stays.
- 6b review #14 (diagnostic), bindings of libc functions that std declares privately conflict with std: binding `<fcntl.h>` with `--allow 'open|write|close'` and importing std.fs gives `T026 conflicting declarations of extern fn open: fn(*u8, i32, u32) i32 here, fn(*i8, i32, ...) i32 in ux.charmi`, pointing into std/sys.charmi:41 with a help the user cannot follow (std uses `*u8` and a fixed `mode`, bindgen `*i8` and `...`). Either make the message say the user's bindings conflict with std's private declaration (and point at the user's binding), or let bindgen skip / adapt symbols std already declares. Repro: tests/backlog/6b_bindgen_std_conflict.h + .charmi.
- 6d: B001 false positive inside `List(H).try_push` (std/collections.charmi) for a user linear struct holding `*mut St` (St holds an `Allocator`) and `*mut u64` (`*mut u32` passes); std.thread handles avoid it by keeping the result slot as a `usize` (D-360) — tests/backlog/6d_list_raw_ptr_u64_b001.charmi
- 6e (decisions D-366), a reader that keeps a `[]u8` cannot become a `dyn io.Reader`: the view's table instantiates std.io's default `read_exact` / `read_u8` for it and their bodies get B001 / B003 inside std/io.charmi (D-279 (c)), although `read` never stores what it is lent; std.compress's tests copy their data into inline buffers instead. Repro: tests/backlog/6e_slice_reader_dyn.charmi (should compile).
- 6e (decisions D-366), one `dyn io.Writer` of a type holding `&mut List(u8)` anywhere in the program makes every slice written through any `dyn io.Writer` count as kept: `w.write_all(xs.as_slice())` then `xs.clear()` is B002 (std.compress.zlib's `ZlibWriter.drain` has exactly this shape, so a user list-backed writer passed to it would break std). Repro: tests/backlog/6e_list_writer_dyn.charmi (should compile).
- 6e (decisions D-366), a `ZlibReader` made into a `dyn io.Reader` is P006 (its `read` calls `inner.read` through a view that may be a `ZlibReader`): nesting a zlib stream in a zlib stream is real recursion, but its depth is fixed by how the readers were built; consider a bound from the construction, or document `io.read_to_end(zlib.ZlibReader, ..)` as the only form. Repro: `dyn io.Reader(&mut zr)` with `zr: zlib.ZlibReader` in any program.

- 6e review #4 (diagnostic), making a `ZlibWriter` or `ZlibReader` into a `dyn io.Writer` / `dyn io.Reader` gives B001 / B002 / P006 errors located only inside std/compress/zlib.charmi and std/io.charmi (7 for a ZlibWriter nested in a ZlibWriter, 10 for a ZlibReader passed as `dyn io.Reader`), none at the user's conversion: errors that a conversion causes in the converted type's (or std's default) methods should be reported once at the user's `dyn I(&mut x)` with a note naming the method, or the nesting made legal (D-366 documents it as unsupported for both adapters). Repros: tests/backlog/6e_nested_zlib_writer_dyn.charmi, tests/backlog/6e_zlib_reader_as_dyn.charmi.
- 6e review #6 (minor), feeding one `Inflater` into two `List(u8)`s from different allocators is B003: `Inflater` holds an `Allocator`, so under the D-047 / D-099 call model `feed(&mut self, .., out: &mut List(u8), ..)` may carry a loan between `self` and `out`, and after feeding a FixedBuffer-backed list then `out`, `out` is assumed to hold the FixedBuffer's loan. Correct per the recorded model, but a natural pattern (try a capped list, then a big one); a way for a signature to say "no loan moves between these parameters" (or inferring it for std bodies) would accept it. Workaround: declare the FixedBuffer before every list. Repro: tests/backlog/6e_feed_two_allocators_b003.charmi (should compile).
- 6g review #4 (minor, pre-existing 5d), `Map(Str, V).insert` is B001 at std/collections.charmi `insert_new` (`self.reserve(1)` then `self.free_slot(h)`, with the view `k: Str` in the `(AllocError, K, V)` error), so no `Map(Str, V)` value can be built and the documented `Map(Str, V)` encoding (D-379) is untested; `Map(String, V)` is tested. Repro: tests/backlog/6g_map_str_insert_b001.charmi (should compile).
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
- 6.1c (decisions D-409, write-up proposal 4), std.json cannot rename fields: the status JSON struct has a field named `enforcesSecureChat`.  Repro: examples/minecraft/src/mc/net/server.charmi's status struct.
- 6.1c (decisions D-404, write-up proposal 5), a method named `send` (or `sync`, `name`, ...) hides the reflected property `T.send` (T015 in a `T.send` test of `Connection`; `InboxSender(T).send` has the same clash).  Repro: rename `Connection.send_packet` to `send` and build the "what may cross threads" test of mc.net.conn.
- 6.1c (decisions D-420), the Anvil reader accepts only the 11 block states of mc.version (by `Name` and their one property): a chunk of a world written by vanilla is `UnknownBlock`, logged and regenerated (so overwritten at the next save); the region format itself is vanilla's.  Repro: put a vanilla 1.21.1 `r.0.0.mca` into `--world DIR/region` and join.
- 7a (decisions D-429; for 7b audit), a dependency's `[build] link_args` are passed to the linker unrestricted: `-Wl,-Map=/abs/path` writes a file outside the project at link time and `-Wl,-z,execstack` makes the stack executable; 7b lists them (`charmi0 audit` shows each package's `link_args` under its group, decisions D-431, D-436) but does not restrict them.  Repro: tests/backlog/7a_dep_link_args/ (`charmi0 build` there; see its dep/charmi.toml).
- 7d (decisions D-447..D-453), native Charmi AES and RSA (and TLS) would remove the OpenSSL gap of static builds (and the dependency of dynamic ones): `std.crypto.aes` / `std.crypto.rsa` are D012 in a static build.  Repro: `charmi0 build app.charmi --static` with `import std.crypto.aes`.
- 7d (D-447), `-static-pie` (ASLR) for static executables: they are non-PIE `ET_EXEC`; decide once the measured LLVM-libc supports it (self-relocation in its start-up) and record the cost.
- 7d (D-456), LLVM-libc's `getaddrinfo` (tools/llvm-libc-patches 0013) has no DNS over TCP after a truncated answer, no EDNS0 and no RFC 6724 ordering, and ignores `AI_ADDRCONFIG`: a static build keeps the addresses that fit in 512 bytes, in the order found.  Repro: a name with more than 16 addresses, or a server that sets TC.
- 7d (D-456), submit tools/llvm-libc-patches upstream (all unsubmitted): each needs LLVM-libc unit tests under `libc/test/src/`, and 0008 (`sinh`/`cosh`/`tanh`) correctly rounded results; drop each patch once a pinned release has it.
- 7d (D-457), `errno` of a cross target comes from `zig cc`'s bundled headers when the C compiler has none (macOS and AArch64 glibc on a Linux host): a target zig does not know and the compiler has no sysroot for is D013.  Repro: `CC=/bin/false charmi0 build --target aarch64-apple-darwin x.charmi` with no zig on `PATH`.
- 8a (decisions D-473), linking a std.llvm program without `tools/llvm_config.py --link static` words gives D002 with ld's raw undefined references to `LLVMContextCreate` etc. and no hint; the D002 text could name `tools/llvm_config.py --link static` / a `[build] link_args` entry when the undefined symbols start with `LLVM`.  Repro: `charmi0 build tests/backlog/8a_llvm_link_hint.charmi`.

- **tools/llvm_libc_probe.py counts std.llvm's LLVM-C API as C-library symbols** (found 2026-11-07, D-500): since
  8a, `extern "c"` blocks under std/llvm/ are read as libc needs, so `--archive` reports ~830 "missing" names
  (`LLVMBuildAdd` ...) under `<unistd.h>`.  Exclude std/llvm/ (as std/sys/macos.charmi's names are) and list it apart.

### Language ergonomics (study of examples/minecraft, 2026-11-07; docs/ergonomics-minecraft.md)

Ranked as in the study's section 1.  Language-level first, then std, then docs.  None is scheduled; each needs a
design decision before work starts (the study's section 6 lists the open questions).

- ergonomics #1 (§3.1, highest), **`defer <call>` for linear values**: `defer x.deinit()` runs on every exit with
  `errdefer`'s named-value / disarm rule (skipped when the value was consumed, L012 when only some paths consume it);
  no implicit drop.  Evidence: 299 bare release statements, 143 `errdefer`s mostly paired with a tail `x.deinit()`,
  duplicated cleanup cascades (server.charmi:244-279, tick.charmi:1192-1199).  Checker; reuses the errdefer machinery.
- ergonomics #2 (§3.2, very high), **automatic error lifting on `?`** into the variant of the target error set that
  wraps the source error (`Io(IoError)`; opt-in per variant), plus `AllocError` -> `OutOfMemory`.  Errors that hand a
  linear value back stay explicit.  Evidence: 19 `Err(e) => return Err(X.Wrap(e))` arms, 33 `map_err`, 14 adapter fns
  (`oom`, `oom_box`, `oom_chunk`, `proto`, `ior`, `nbt_error`, ...) used 64+ times.  Checker (typing of `?`).
- ergonomics #3 (§3.3, very high), **pattern tests**: `let PAT = e else { <diverges> }`, `if PAT = e { }` and
  `while PAT = e { }`, desugared to `match`; the `else` must bind the non-matching value unless every other variant
  is a free value (linearity).  Evidence: 62 `None => {}`, 55 `Ok(_) => {}`, 15 `Err(_) => {}`, 8 `_ => return Err`
  arms; Option matches nested 3-4 deep (tick.charmi:726-736).  Parser + desugar.
- ergonomics #4 (§3.4, high), **`==` on payload-free enums and on slices** (`[]u8` with `mem.eql` semantics, or at
  least a lint pointing at `mem.eql`).  Evidence: `(a as usize) == (b as usize)`, `WIRE: u32` magic tags instead of an
  enum (types.charmi:43-54), 3 hand-written `mem_eq`/`eq`.  Also a lint for numeric ASCII where `b'x'` would do.
- ergonomics #5 (§3.5, high), **comptime toolkit in `std.meta`**: comptime string concat / format / eq, matching on
  type kind (`T.is(.Struct)`), a reflective struct constructor (so `gen_decode` need not be a macro), and user field
  annotations.  codec.charmi and std/json/derive.charmi each re-implement `is`, `same`, `eq`, `cat`, `drop`; the
  write-up's two `unsafe` comptime string joins go away.  New comptime builtins + std; medium cost.
- ergonomics #6 (§3.6, high), **flow facts that survive conversions and container lengths**: `if i < xs.len()` proves
  `xs[i]` on a `List`, `x >= 0` proves `x as usize`, `enumerate` / `indices` yield proven indices.  Evidence: 47
  never-taken fallbacks, 18 `?? &0`, 265 wrapping operators, dead guards (`if n < 36 { out[n] = .. }`),
  `(len as i64).bit_cast(u64) as usize` x6.  Range analysis; medium-high cost.
- ergonomics #6a (docs/minecraft-writeup.md proposal 1, D-420; high), **`@noescape` parameters** (spec 4.4): *"A
  reference or slice parameter may be declared `@noescape` (a function's body is checked to store no loan of it in
  another argument, a result or a global); a call then passes no loan from that argument anywhere."*  std marks the
  copying methods (`List.extend_from_slice`, `List.from_slice`, `String.push_str`, `io.Writer.write` and those built
  on them).  Today a call is judged by its signature alone, so a method that only copies from a slice is assumed to
  keep it: one `[]u8` field makes every `&mut self` method's argument storable (the B001 cascade), a writer over
  `&mut List(u8)` keeps every written slice borrowed (`Writer.string` L008), and `fn of(doc: &Document, alloc)
  Owner` that copies from `doc` is B004, which forces owner / worker splits and long loose parameter lists
  (server.charmi's 6-parameter handlers, §3.9).  Sound because the body is checked; inferring it for read-only
  parameters is a later, interprocedural step.  Checker (callee body rule + call-site loan rule) + std annotations;
  medium cost.
- ergonomics #7 (§3.7, medium), **disjoint-field method receivers / partial `self` borrows**
  (`self: &mut Self.{out, stats}`), so a method can hold `&mut self.players[i]` while calling one that touches only
  `self.out`.  Evidence: tick.charmi re-looks players up 26 times, 5 copy-a-tuple-to-end-the-borrow blocks,
  `to_viewers` allocates a temporary list per broadcast.  Borrow checker + signature syntax; high cost (splitting
  the struct is the interim workaround).
- ergonomics #8a (§3.9), **`Ok()` for `E!void`** (67 `Ok({})` sites).  Parser only.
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
- ergonomics std #1 (§4), **linear-aware Option/Result helpers**: `as_ref` / `as_mut`, `opt.consume(|x| ..)` /
  `mem.dispose_opt`, lazy `opt.ok_or(e)`, `r.or_dispose()` / `r.or_else_back(f)` for hand-backs (43
  `Err((_, back)) => back.deinit()` arms), a generic `mem.dispose(T, x)` covering `?T`.
- ergonomics std #2 (§4), **scoped locking**: `mutex.with(|g| ..)` / `fiber.with_lock(m, |x| ..)` returning the
  closure's value (17 manual `unlock`s; no holding across a park).
- ergonomics std #3 (§4), **`std.meta` comptime helpers** shared by std.json and user derives (moves codec/json's
  private `is`, `same`, `eq`, `cat`); the library half of #5.
- ergonomics std #4 (§4), **byte / ASCII helpers**: `ascii.is_alpha/is_digit/is_alnum`, `str.trim_bytes` where it is
  found, `List.resize(n, v)` / `push_n`, `List.put_be(at, x)` / `Writer.put_be32`.
- ergonomics std #5 (§4), **a small CLI argument parser** (`std.cli`; a reflective `args.parse(Config)` once field
  annotations exist).  main.charmi:85-150 is an 11-way `if mem_eq(a, "--x")` chain with a separate `takes_value` list.
- ergonomics std #6 (§4; also 6.1c write-up, D-415), **a shared immutable buffer** for broadcasts (an `Arc`-like
  `Shared(List(u8))` or a refcounted slab entry): 168 million per-player copies in the soak.
- ergonomics std #7 (§4), **packet metadata helper** (`pub const META = proto.packet(ids.X, .Login, .In)` instead of
  three consts; ids generated from the same table).
- ergonomics std #8 (§4), **`List.find` / `position(|x| ..)`** and `iter().enumerate()` (`Game.find`,
  tick.charmi:352).
- ergonomics docs (§4 item 9), **discoverability**: a "Charmi for Rust developers" table in docs/llm.md mapping
  `if let`, `?` with `From`, `Drop`, `==` to today's idioms (`match`, `map_err`, `errdefer`, `mem.eql`, `b'x'`);
  the example re-implemented four helpers std already has (`std.str.trim`, `std.mem.eql`, `std.math.to_be_bytes`,
  `b'x'` literals).  Also a style line: `let _ =` on a plain integer result (`fetch_add`) is not required by W001.

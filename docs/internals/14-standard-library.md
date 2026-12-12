## Standard library

For a contributor to `std/`: how the library is organised, which rules its tests enforce, where the compiler
cooperates with it (threads, fibers, atomics, intrinsics), and how a vendored C library is built, linked, patched and
shipped.  The user guide is docs/std/index.md; each module's header comment says what it is for.

* **Layout.**  `std/` is a source root (`charmc --stdlib DIR` names another; the default is the `std` of the
  installation or checkout).  A module such as `std.net` is `std/net.charmi`, and a directory `std/net/` holds
  parts that the facade `pub import`s.  By area:
  * memory and the process: `std.mem` (`Allocator`, `Box`, `Deinit`, `disposable`), `std.heap` (page, arena,
    fixed-buffer and general-purpose allocators, the process state), `std.env` (`Env`, `Caps`, start-up), `std.process`,
    `std.time`, `std.os` and `std.sys` (the private OS layer, below);
  * I/O: `std.io`, `std.fs`, `std.pipe`, `std.net` (with `std.netcap`, the `Net` capability alone), `std.event`,
    `std.url`, `std.http`, `std.rpc`, `std.service`;
  * data: `std.collections`, `std.str`, `std.json`, `std.toml`, `std.wire`, `std.table`, `std.base64`, `std.hash`,
    `std.math`, `std.units`, `std.uuid`, `std.db` (with the raw `std.sqlite3`);
  * concurrency: `std.thread`, `std.sync`, `std.fiber`, `std.rand`, `std.sim`;
  * security and codecs: `std.crypto`, `std.compress`, and the raw bindings of vendored C libraries (`std.awslc`,
    `std.blake2_raw`, `std.lz4_raw`, `std.sqlite3`, `std.turbojpeg_raw`, `std.wamr_raw`);
  * the compiler's own support: `std.meta`, `std.syntax`, `std.build`, `std.llvm`, `std.target`, `std.arch`,
    `std.simd`, `std.hint`, `std.testing`, `std.bench`.
* **Owners and `?`.**  Code that holds handles or containers needs no split into an owner that creates and releases
  them and a worker that borrows them and uses `?`: an owner declares `errdefer v.release()` right after making `v` and
  uses `?`.
* **Rules** (checked by tests):
  * every `unsafe` block or function has a `// SAFETY:` comment (the line, the three lines before it, or the comment
    block directly above); the check is `charmc audit std` (tests/unit/test_std.py);
  * `std.sys` declares `_exit` and never libc `exit` (the process ends through `exit_now`; nothing in std calls
    `abort`);
  * every module has `test` blocks (tests/unit/test_std_tests.py), run by `charmc test std`;
  * std is vendor-neutral: no mention of a vendor-specific service under `std/` or `docs/std/`
    (tests/unit/test_std_vendor_neutral.py; such support is a package under `pkg/`).
* **Allocators and collections.**  Every allocating type stores its allocator at `init` in a read-only `pub alloc`
  field; out-of-memory is a value.  A container `X(T)` is a `linear struct` with private fields and the constants
  `DISPOSABLE` (`mem.disposable(T)`) and `OWNS_POINTEE`.  Methods that would drop a linear element (`clear`,
  `truncate`, `deinit`) are guarded by `comptime if not mem.disposable(T) { @compile_error(..) }`; such elements leave
  through `drain()`.  `Map` / `Set` hash with `Hashable` or the built-in key kinds; the borrowed-key probes
  (`find_str`, `remove_str`) are guarded by `K != str.String` (std/collections/map.charmi).

### std on Linux, macOS and WASI

std's OS layer is `std.sys`, the facade every other std module imports, over `std.sys.linux`, `std.sys.macos` and
`std.sys.wasi`.  All of them type-check on every host.  The facade declares what the systems share (the POSIX calls,
equal constants, atomics, the lock word) and selects the rest with `match target.os { .Macos => macos.X, .Linux =>
linux.X, .Wasi => wasi.X, .. }`, which folds at compile time: only the taken arm is lowered, so an `extern` of another
system is never a symbol of the object.  A program whose module graph holds `std.sys` and whose target is not a
supported (architecture, OS) pair is F0204; on WASI preview 1 so are `std.process` spawning, `std.thread`, `std.net`,
`std.fiber` and `std.event`.  Only `std.event` imports the per-OS modules itself (its two backends).  Calls that report
an `IoError` live in `std.os`, so that `std.heap`, which needs only pages, does not import `std.io`.

How the Linux and macOS modules differ, each as a function of the same name in both:

| Fact | Linux (`std.sys.linux`) | macOS (`std.sys.macos`) |
| --- | --- | --- |
| `errno` | the C library's errno address, found by `std.sys.errno_slot` | `__error` |
| close-on-exec pipe | `pipe2` | `pipe` + `fcntl(FD_CLOEXEC)` |
| accepted socket | `accept4` | `accept` + `fcntl` (`accept_wait`, `accept_pending`) |
| SIGPIPE | `MSG_NOSIGNAL` in `send_flags` | `SO_NOSIGPIPE` on every socket, send flags 0 |
| sockaddr head | the family in 16 bits | `sin_len` before a one-byte family (`sockaddr_head`, `sockaddr_family`) |
| sleep | `clock_nanosleep`; `sleep_until` absolute | `nanosleep`; `sleep_until` recomputes what is left |
| `File.sync` (`full_sync`) | `fsync` | `fcntl(F_FULLFSYNC)` |
| anonymous pages | `MAP_ANONYMOUS` | `MAP_ANON` |
| wait / wake on a word | the parking lot in `std.sys` | `__ulock_wait2` / `__ulock_wake` |
| event loop | epoll + eventfd | kqueue + `EVFILT_USER` |
| random bytes | `getrandom` | `getentropy` |
| CPU features (`cpu_has`) | `getauxval(AT_HWCAP)` | `sysctlbyname` |

`open` is declared variadic (Apple's arm64 ABI passes variadic arguments on the stack).  Every extern in `std.sys` has a
`@stack_hint`: 2048 for the calls a fiber's I/O makes, 16384 for the rest, so that a C entry (64 KiB) and a 32 KiB fiber
can do I/O through std.

Everything that cannot run on the host is checked on the x86-64 Linux host: tests/unit/test_cross.py (IR facts,
object symbols, executable headers, `_Static_assert` probes of every `std.sys` constant and hand-built layout against
each triple's C headers, std's tests built for macOS and run for aarch64 Linux under qemu), the `cross` stage of
./ci.sh (every run program linked for aarch64 Linux and macOS, the aarch64 Linux ones run under qemu-user) and
examples/check.py.  tools/target_smoke.sh runs the corpus, the examples and std's tests natively on a Mac.

### Intrinsics

A body-less `@intrinsic("name")` declaration is allowed only in std.  Compile-time ones are the `meta.*` functions
(charmc/src/sema/declare_fns.charmi).  Run-time ones are listed in `RUNTIME_INTRINSICS` / `TYPED_INTRINSICS`
(charmc/src/sema/calls_intrinsic.charmi): a call becomes an `HIntrinsicCall`, then a `cir.Intrinsic`, and codegen
lowers it (`intrinsic` in charmc/src/backend/codegen/bodies.charmi; atomics, math, vectors and fibers have their own
files beside it).  At compile time the interpreter evaluates the math names (`MF_INT_NAMES`, `MF_FLOAT_NAMES`) and the
`arch` intrinsics (`ev_arch_intrinsic`, charmc/src/sema/ct/eval/intrinsics.charmi); any other is C0003.

### std.math and std.hash

`std/math.charmi` (integer helpers, `min` / `max` / `clamp`, rotations, counts, byte swaps, the float constants),
`std/math/float.charmi` (`pub import`ed: the `float.*` intrinsic wrappers, classification, the libm wrappers) and the
package-private `std/math/libm.charmi` (`@link("m")`, the `extern "c"` block; libm comes from LLVM-libc).  `std.hash`
re-exports `hasher`, `fxhash`, `siphash` and `crc32` and defines `to_hex`; it is pure safe Charmi.  Only the libm
wrappers contain `unsafe`, each with a `// SAFETY:` comment.  The cryptographic digests are in `std.crypto.hash`.

### std.net and std.event

* `std.netcap` holds the `Net` capability token alone, with its `pub(package)` `make_net` / `retire_net` (std.env's,
  like `fs.Fs`).  `std.env` imports this module, not `std.net`, so a program that takes `Env` but never imports
  `std.net` or `std.event` does not type-check them; diagnostics and hovers name the type `std.netcap.Net`.
  `env.net()` adds the `net_tok` field to `Env` and `net` to `Caps`.
* `std.net`: the address types, their parser and printer, the `@repr(c)` `SockaddrIn` / `SockaddrIn6` (port and
  address as big-endian byte arrays), then `TcpListener`, `TcpStream`, `UdpSocket` (each a `linear struct { fd }`) and
  `resolve` over `AddrInfo`.  Nothing allocates except `resolve`'s list, which stores the caller's allocator.  The
  address code is safe Charmi and runs in the compile-time interpreter.
* `std.event`: `Interest`, `Token`, `Source`, `Event`, `Events(N)`, `Poller`, `Waker` over a backend (epoll on Linux,
  kqueue on macOS).  `EpollEvent` differs by architecture (`@repr(c, packed)` on x86-64, `@repr(c)` on aarch64).
* The per-OS constants (socket families and flags, `SOL_SOCKET` options, `EAI_*`, `EPOLL*`, the network errnos) are in
  `std.sys`.  `std.net` and `std.event` read them only in their OS-layer and backend functions, the seam that
  tests/unit/test_std_net_event.py checks.

### std.thread, std.sync and `Send` / `Sync`

* **Send / Sync** (`is_send` / `is_sync` in charmc/src/sema/types_sendsync.charmi, the reason from
  `send_sync_problem`): a walk over the type's parts with a visited set; a nominal reached again or still being
  defined counts as `Send`.  The answer is cached per nominal (`kind_cache`) when it does not rest on a pending
  answer, and the walk is bounded by `MAX_SEND_DEPTH`.  Raw pointers, `dyn` views and type parameters are neither;
  `&T` and `[]T` ask `T.sync`, `&mut T` and `[]mut T` ask `T.send`; a linear type is `Sync` only by an override.  A
  std type overrides with `@send(cond)` / `@sync(cond)` (`send_attr` / `sync_attr`: "", "true", "false", "pending").
  Sema queues each condition when the type's fields are final and `resolve_pending_send`
  (charmc/src/sema/send.charmi) evaluates them in passes until nothing changes: a "no", or a "yes" that rests on no
  pending answer, is final (the conditions are monotone); the rest assume one another and become "yes" (the greatest
  fixpoint), so the CIR checkers never see "pending".  The borrow checker is stricter than an override for a type that
  holds a reference.
* **Spawn checks.**  A std function marked `@thread_spawn(thread | scoped | fiber, stack_size, f)` is checked at each
  call (`spawn_attr`, `check_spawn_closure`, `check_fiber_closure`: charmc/src/sema/spawn_dyn.charmi): C0005 at the
  closure unless it takes no parameters, its captures are `Send`, and its result is `Send`, holds no reference and
  is not `never`; a fiber's stack size must lie in `FIBER_MIN_STACK` .. `FIBER_MAX_STACK` (32 KiB .. 1 GiB).  A good
  closure appends `(stack_size, span)` to the call's `thread_entries` (HIR, then CIR).  The spawn functions
  themselves are marked `thread_spawn`.  The borrow checker (charmc/src/checkers/borrow_fn/threads.charmi) refuses a
  closure argument of a `thread` spawn that holds any loan (C0005 at the call, naming the borrowed place: a container
  from `heap.page()` holds none), and for `scoped` checks the owner of every loan (`Sync` for a shared loan, `Send` for
  a mutable one; `check_thread_loans`), silences later errors on the refused locals (`thread_refused`) and checks that
  no call or assignment stores into a live value a loan a scoped closure could not hold (`check_thread_inflow`,
  `report_inflows`).
* **The trampoline and P0202.**  `std.thread`'s one `@thread_start extern "c" fn thread_main` is a C entry that sets the
  thread's `@recursive` limit (`charmi:foreign_limit`) and calls the packet's `run` through a `fn` pointer.
  `@thread_start` exempts it from the driver's 64 KiB C-caller check (`c_entry_extra`).  The driver checks each
  `thread_entries` pair with `check_stack_bounds` with an `EntryKind` whose `thread_site` is set
  (charmc/src/checkers/stack.charmi): the closure's
  deepest path + `THREAD_ENTRY_FRAME` + `LEAF_RESERVE` + `thread_body_frames` (the frames of the trampoline and of the
  `run` that calls the closure) must fit the stack size.  Closures with entries are run-time roots of the call graph.
* **Atomics.**  The `atomic.*` intrinsics take the memory order (and a compare-exchange failure order) as comptime
  operands, checked by `comptime_u8` into integer literals.  `atomic_intrinsic`
  (charmc/src/backend/codegen/atomics.charmi) lowers them to `load atomic`, `store atomic`, `atomicrmw` (xchg, add,
  sub, and, or, xor, max, min, umax, umin), `cmpxchg` (the old value is extracted) and `fence`; a `bool` goes through
  its byte.  The compile-time interpreter performs them on the cell a pointer reaches (`ev_atomic`).
* **The wait / wake layer** (`std.sys`): `futex_wait` and `futex_wake`, the one pair every blocking `std.sync` type
  and `std.heap`'s process lock use.  On Linux it is a parking lot of 64 buckets, each a POSIX mutex and a condition
  variable on the monotonic clock, in `heap.process_state` from byte 1024 (made on first use; an address hashes to its
  bucket; a waker changes the word first, then broadcasts under the bucket's lock, so no wake-up is lost; a bucket's
  waiters re-check after a spurious wake-up); no raw system call.  On macOS it is `__ulock_wait2` / `__ulock_wake`.
  Above it, `lock_word` / `try_lock_word` / `unlock_word` are the three-state lock used by `Mutex`, `Channel` and the
  general-purpose allocator's per-heap locks.
* **Handles.**  A `JoinHandle(R)` / `ScopedHandle(R)` holds the thread id, a raw pointer to `Start` (the run pointer,
  the packet address, the `Allocator`, size and alignment) and the address of the result slot.  Because the handle
  reaches raw memory holding a reference, the borrow checker gives a spawn's result every loan of its arguments; the
  spawn functions launder the packet address through a `usize` so their own returns hold no loan (B0102).  `Start`
  declares `SEALED_FIELDS`, so no stored reference can point into it.  `collections.drain_take_raw` lets a drain hand
  out such elements without keeping the container borrowed.

### std.fiber: the switch, the stacks and the loop

The module header (std/fiber.charmi) is the user-level contract: one scheduler per OS thread, no preemption, a park
never
allocates, fibers do not exist at compile time (C0003, `fail_fiber`).  The compiler's part:

* **The switch** is the only compiler-made piece: the run-time intrinsics `fiber.switch(from, to)` (unsafe) and
  `fiber.tls_slot()` (charmc/src/backend/codegen/fibers.charmi).  A switch site loads `charmi:stack_limit` and every
  `charmi:depth:<sym>` (`recursive_functions`) into values, calls `charmi:fiber_switch(from, to,
  @"charmi:fiber_entry")` -- the target's machine code (`fiber_switch_code`, from `FIBER_SWITCH_X86_64` or
  `FIBER_SWITCH_AARCH64` and the saved registers `FIBER_SAVED_*`), in an internal constant global, called through its
  address -- and stores the values back.  The contexts are `std.fiber`'s `@repr(c)` context, read at the `FIBER_CTX_*`
  offsets: a context whose `fresh` word is set is started on its stack instead of resumed (sp at the top, a zero return
  address, a jump to `charmi:fiber_entry`, which clears `fresh`, sets the limit, zeroes the depth counts and calls the
  context's `run`, a `never` function).  `charmi:fiber_slot` is one internal thread-local word.
* **Stacks and P0202.**  A fiber's mapping is a guard page, `stack_size - FIBER_RESERVE` bytes of stack (the region
  P0202 checks; its bottom is the `@recursive` limit) and a 16 KiB reserve holding the fiber's record.  The driver's
  `stack` stage calls `check_stack_bounds` with an `EntryKind` whose `fiber` is set: the bound of the `std.fiber` `run`
  that calls the closure
  (`fiber_runs`) + `FIBER_ENTRY_FRAME` + `LEAF_RESERVE` against `stack_size - FIBER_RESERVE`.  The call graph marks the
  functions that contain a `fiber.switch` (`switches`); their frames grow by `FIBER_SWITCH_FRAME` and a P0202 path
  names them (`switch_note`).  Linux programs bind their symbols at load, so no lazy binding runs on a fiber's stack.
* **Borrows.**  The scheduler and the join handles hold raw pointers to memory that holds references, so the results of
  `init` and `spawn` carry every loan of their arguments, but of a type no caller reference fits, so no call stores a
  loan there.  `check_fiber_result` reports B0102 when a fiber entry's call function returns a value holding a loan on
  its captures' own storage; `check_fiber_store` reports B0101 when such a loan reaches the sink
  (charmc/src/checkers/borrow_fn/returns.charmi).
* **Handles stored whole.**  `call_stores` (charmc/src/checkers/borrow_fn/holds.charmi) collects the arguments whose
  loans their types cannot place (`opaque_args`: a value reaching a raw pointer to reference-holding memory, not itself
  a reference) and stores all of an argument's loans into a holder whose memory can contain its type (`opaque_fits`;
  `opaque_fits_ext` for outside memory).  A std struct that declares `INTERIOR_MUT` (`sync.Mutex`, `sync.Channel`, ...)
  is writable behind a `&`, and a shared loan of one is a store target when the argument reaches it or memory inside it.
* **The loop** runs on the stack of `run`'s caller: run the fibers queued at the start of the round, `poll` the
  scheduler's `Poller` (timeout 0 with fibers queued, else until the earliest timer, else none), re-queue each fiber
  whose
  I/O token arrived and, on the waker's token, every fiber parked on a channel, then fire the expired timers
  (deadline, spawn order).  A park records its wait and switches back to the loop.  The run queue and the timer heap
  have a slot per live fiber, reserved at spawn.

### std.compress

Pure, safe Charmi (no `extern`, no `unsafe`): `std.compress` is a facade over `inflate`, `deflate`, `zlib`, `gzip`,
`adler32`, `lz4` and `zip`.  Nothing recurses and every index is masked or tested, so no proof needs `unsafe`.

* **Inflater.**  The decoder is a resumable state machine (header, block, stored, dynamic-table and code modes, trailer)
  whose every step is atomic: it pulls input into the bit buffer until it has the bits it needs and changes nothing
  else when the input runs out, so the next `feed` repeats it.  Pulling on demand keeps fewer than 8 bits buffered at a
  step boundary, so `Done` reports the exact bytes used.  The 32 KiB window is flushed to the output before the
  trailer so that the running Adler-32 / CRC-32 is final.  The match copy is a byte loop with masked indices and no call
  (tests/unit/test_std_perf.py checks the IR).  The fixed codes and the length / distance tables are built at compile
  time.
* **Deflater.**  A 64 KiB window with hash chains, a fast matcher (levels 1-3) and a lazy matcher (4-9); each block
  is sent stored, fixed or dynamic, whichever is smallest.  Room for all the output a call can cause is reserved in
  the output list first, so the bit writer never fails.
* **Made in place.**  Both states are boxed with `Box(T).new_zeroed(alloc)` (`pub(package)`; C0005 unless `T` is plain
  data, so zero bytes are a valid `T` and the module stays free of `unsafe`), and `Box.deinit` of a free `T` frees the
  block without moving the value out (`unbox`).  So neither the large encoder nor the decoder is ever a stack value, and
  a 64 KiB fiber can compress (tests/run/compress_in_fiber.charmi).
* **Containers.**  zlib and gzip framing live in the inflater's header and trailer modes (so `ZlibReader` streams
  them) and in `zlib.compress` / `gzip.compress` around `deflate.compress`.
* **Compile-time acceleration.**  charmc/src/sema/ct/native.charmi intercepts `std.compress.inflate.{decompress,
  decompress_format}`, `gzip.decompress` and `zlib.decompress` over static or gathered bytes and `heap.page()`
  `List(u8)` outputs, running the same std functions compiled into charmc, with bit-identical output and errors.
  charmc/src/sema/ct/byte_heap.charmi reclaims freed byte blocks through a sorted, coalescing free list, so looped
  inflate and buffer allocations stay bounded (tests/run/ct_native.charmi, tests/unit/test_ct_inflate_perf.py).

### std.json

* **Files.**  std/json.charmi (the model and the parser), std/json/write.charmi (`Writer`, `ListWriter`, `Pretty`),
  std/json/derive.charmi (reflection-derived encode and decode) and std/json/ct.charmi (compile-time parsing).  The
  facade `pub import`s them and declares `encode` (a thin generic) and `decode` (a macro).  No `extern`; `unsafe` is
  confined to what each file's comments say.
* **DOM layout.**  A `Document` owns a flat preorder array of `Node`s and one byte buffer holding every unescaped
  string and every number's source text.  A scalar's `next` is its index + 1; a container's `next` is written when
  its closer is read and its `count` grows as each element (an object's: each key) starts.  `{"a":1,"b":[2]}` is
  `[Object(count 2, next 6), String "a", Number 1, String "b", Array(count 1, next 6), Number 2]`.  A `JsonRef` walks
  `next` links; there is no recursive type anywhere (std may not recurse).
* **Parser.**  Iterative, over an explicit stack of open containers, so nesting depth is a number (`max_depth`), not a
  stack frame.  Two states: before a value and after one.  An error returns through one discard path that frees the
  lists.
* **Writer.**  Tracks the legal next token in a small fixed state stack; `value_begin` checks legality and writes the
  separator, `value_end` updates the enclosing state.
* **Derive.**  `encode_at` and the decoder are `comptime if` chains over `T.kind_of`; the path of types being derived is
  a comptime string, and a struct or enum already on it is C0005 "recursive type".  Structs, tuples and enums with
  payloads are expanded by the macros `gen_struct` / `gen_tuple` / `gen_enum` inside the generic function (`quote`,
  `meta.ident`, `meta.gensym`).  `decode` is a macro so that its one decoder parameter is made at the call site
  (B0102).

### std.crypto

Every primitive is aws-lc's; no algorithm is implemented in Charmi (CLAUDE.md, "No home-made crypto").
std/crypto.charmi
is a facade over `hash`, `mac`, `kdf`, `password`, `aead`, `unauthenticated`, `kx`, `sign`, `pke`, `keys`, `pem`,
`x509`,
`tls`, `random`, `ct`, `secret` and `fips`.

* **Layers.**  `std.awslc` is the raw, `unsafe` binding of every `openssl/*.h` declaration, generated by
  `tools/gen_std_awslc.sh` with `charmc bindgen`.  The safe modules call it, keep every handle a `linear` struct
  released by `deinit`, and report failure as a `CryptoError` value.  `std.blake2_raw` and `std.lz4_raw` are the same
  for vendored C libraries that are not aws-lc.
* **Visibility.**  All std modules are one package for `pub(package)` (`same_package` / `is_std_module` in
  charmc/src/frontend/resolve.charmi; N0101 and N0102 name the package `std`), so `std.crypto` reaches `std.sys` and
  `std.os`, and `std.env` reaches `random.make_random` / `retire_random`.
* **Random and constant time.**  `random` calls `std.os`'s `getrandom_into` and needs no `@link`.  `ct.eq` ORs XORs into
  one accumulator with no data-dependent branch; `ct.zero` is the `crypto.secure_zero` intrinsic (a wipe the optimizer
  keeps).  `Secret(N)` is key material: linear, wiped on release, never printed, compared in constant time.
* **Tests.**  `charmc test std` does not link aws-lc.  tests/unit/test_std_crypto_awslc.py runs the modules' `test`
  blocks with `charmc test FILE --static` against the vendored entry (skipped without one); tests/unit/test_awslc.py
  checks the pin and the recipe hash, builds the package tests/awslc (known-answer tests of the raw bindings) `--static`
  with no other flag, requires that the test binary has no `DT_NEEDED` entry, and checks that std/awslc.charmi equals
  what tools/gen_std_awslc.sh generates.

### Vendored dependencies

`third_party/deps.toml` lists every vendored third-party source, one table per dependency: `version`, `url`, `sha256`,
`license`, and the build keys below.  `./x deps` is tools/deps.py (stdlib only; `python3 tools/deps.py` prints its
help):

| Command | Does |
| --- | --- |
| `./x deps list` | one line per entry: name, version, hash prefix, build kind |
| `./x deps fetch [NAME...] [--link DIR]` | download once, verify, unpack, print the tree's root |
| `./x deps add NAME URL --license SPDX` | pin a new C library (below) |
| `./x deps bind NAME [OUT.charmi]` | write its raw `std` bindings with `charmc bindgen` |
| `./x deps build NAME [--arch A]` | build an entry (a `cmake-runtimes` entry runs its hook) |
| `./x deps patch NAME [--save]` | edit its patches (below) |

`fetch` downloads an archive once, **fails closed** on a sha256 mismatch (nothing is unpacked), unpacks it to
`<cache>/<name>-<sha256[:12]>/` (`$CHARMI_DEPS_CACHE`, else `~/.cache/charmi/deps`) and prints the tree's root.  A
package's `[build] c_sources` / `c_include` are relative to its `charmi.toml`, so `./x deps fetch NAME --link DIR` makes
`DIR` a symbolic link to the tree.  A tool names the dependency, never a path: `deps.fetch(name, deps.manifest())`.

The entries are of four kinds:

* **C sources** (`build = "c-sources"`): SQLite, zlib, zstd, BLAKE2, lz4, WAMR, libjpeg-turbo.  Built by
  `tools/cdep_build.py` (below).
* **aws-lc** (`build = "cmake"`): `tools/awslc_build.py` builds `libcrypto.a` and `libssl.a` with cmake and ninja
  (`BUILD_TESTING=OFF`, `DISABLE_GO=ON`) against the target's LLVM-libc; `--host` uses the system compiler and C
  library.  Its C++ is compiled `-fno-exceptions -fno-rtti` against libc++'s headers and needs no C++ runtime.  aws-lc
  is
  the only TLS and crypto library.
* **The LLVM tree and what is built from it** (`[llvm]`, then `source = "llvm"` with `build = "cmake-runtimes"` and a
  `hook` script): LLVM-libc (`tools/llvm_libc_build.py`, plus the macOS overlay and the wasm32 build), libc++, libc++abi
  and libunwind (`tools/libcxx_build.py`: static, compiler-rt, no localization or filesystem; `--profile llvm` turns
  localization on; `--lto` makes the full-LTO bitcode entry of the release link), AddressSanitizer's runtime
  (`tools/asan_rt_build.py`) and charmc's own static LLVM, clang and lld (`tools/llvm_static_build.py`: no PIC, libc++,
  the X86, AArch64 and WebAssembly back ends, tools off, built against the LLVM-libc and libc++ entries; its tablegens
  and
  `llvm-config` are linked `-static -nostdlib`).  `tools/llvm_config.py` finds that LLVM: `--link static` prints the
  `--link-arg=` words for charmc, `--link cc` adds LLVM-libc's start files for a clang-driver link (the bootstrap's
  stage
  1); no Linux link is dynamic.  The hook's `pristine_source()` is the tree `deps patch` opens.
* **Data and the seed** (`seed`, `tzdata`, `compact-icc-profiles`), fetched by hash and not built.

`make vendored` fetches and builds the entries a build host needs (`TARGETS=host|all|"x86_64-linux wasm32-wasi ..."`);
`make vendored-all` builds every target this host can; `./x doctor` reports what is missing.

Cache entries live in `<cache>` = `$CHARMI_LLVM_LIBC_CACHE`, else `$XDG_CACHE_HOME/charmc/llvm-libc`, else
`~/.cache/charmc/llvm-libc` (`cache_root` in charmc/src/backend/staticlink/dirs.charmi), one directory per target and
recipe, `<NAME>-<version>-<target>-<recipe hash>/` with `lib/lib<lib>.a`, `include/`, `VERSION` and `COMPLETE`; the
builders write it atomically under `<entry>.lock` (tools/cache_entry.py).  `<target>` is an architecture for a
`--static` link (the entry must be built against the LLVM-libc in use: its `VERSION` names that recipe) or `host`, for
the dynamic host link of `charmc run` and `charmc test`.

**Linking a vendored dependency.**  A program that imports `std.awslc` (`@link("crypto")`), `std.crypto`, `std.sqlite3`
or `std.db.sqlite` (`@link("sqlite3")`), or another raw module of the table `VENDORED` in
charmc/src/backend/staticlink.charmi (`lib`, `prefix`, `builder`, `host`), needs no flag: charmc adds `-L<entry>/lib`
for the newest complete entry `<prefix>-<version>-<target>-<recipe>`, so `-lsqlite3` / `-lcrypto` take the static
archive and the binary has no `NEEDED` entry for it.  A missing entry is F0202 with the command that builds it, e.g.
`./x run -- uv run python tools/cdep_build.py sqlite --arch aarch64` or `tools/awslc_build.py --host`.  charmc does not
build it on demand: aws-lc needs cmake, ninja, the network once and minutes of CPU, which a compile must not start
unasked.  Cross builds work wherever the target's LLVM-libc entry exists (tests/unit/test_vendored_link.py builds for
aarch64 and runs under qemu).

### Embedded vendored libraries

A release charmc carries the cache entries above for every target (x86_64-linux, aarch64-linux, aarch64-macos,
wasm32-wasi): `tools/embed_vendored.py pack OUT [--targets ...]` packs the entries `make vendored-all` built (LLVM-libc,
aws-lc, SQLite, libc++, zlib and zstd, and the other C-source entries; not charmc's own LLVM, the wasi-sdk or the seed)
into `OUT/<target>/<entry>.cvp.<NNN>`: one zlib stream per entry, cut into 15 MiB chunks to stay under `@embed_dir`'s
file and call limits.  `stage PACK...` copies packs into `charmc/embedded-vendored/<target>/`, which
charmc/src/build/vendored_embed.charmi embeds with one `@embed_dir` each (it also packs `std/` into
`charmc/embedded-std/`), and writes `MANIFEST.txt`, which keys the build (tools/chain_hash.py); `clear` returns to the
empty directories of a development build, `unpack PACK CACHE` is what charmc does, for tests.  When no complete entry
of a kind exists for an architecture, or none built against the LLVM-libc in use, the embedded ones are extracted into
the cache (under `<entry>.lock`, into `<entry>.stage-<pid>`, renamed into place); a cache hit reads nothing embedded.
`$CHARMI_VENDORED_PACK` names a pack directory read instead of the embedded one (tests/charmc/test_embed_vendored.py).
The stream is DEFLATE (`std.compress`) because charmc links no C library for another codec.

#### Adding a static library: 3 steps

A C library built from plain sources (no configure step) needs no script of its own: `tools/cdep_build.py NAME [--arch
x86_64|aarch64|wasm32|all | --host]` builds any `build =
"c-sources"` entry against LLVM-libc for each Linux architecture,
with the system C library for `host`, and with the wasi-sdk for `wasm32`.  Its docstring documents the entry's keys
(`lib`, `sources`, `local_sources`, `include`, `headers`, `defines`, `cflags`, `prelude`, `targets`, `std`, `confine`,
`patches`, `stack_hint`, `noescape`).

1. **Pin it.**  `./x deps add NAME URL --license SPDX` downloads the release archive once, hashes it and appends
   `[NAME]` (`version` from the URL, `url`, `sha256`, `license`, `build = "c-sources"`) to `third_party/deps.toml`.
   Fill
   in `sources`, `include`, `headers`, `defines`, `targets`, `std` (the raw module's name) and `confine` (the only
   directories that may import it).  `./x run -- uv run python tools/cdep_build.py NAME --arch all` builds every entry.
   The license must be on the allowlist of tools/third_party_licenses.py.
2. **Bind it.**  Write the module doc `tools/<std>_doc.txt` (the module is `unsafe`; say which safe module to use
   instead), then `./x deps bind NAME` writes `std/<std>.charmi` with `charmc bindgen` over `headers`
   (`@link("<lib>")`).  tests/unit/test_vendored_libs.py checks every entry: the bindings exist and link their archive,
   and only the `confine` directories import them.
3. **Register and wrap it.**  Add one row to `VENDORED` in charmc/src/backend/staticlink.charmi (`lib`, `prefix:
   "NAME-"`, `builder: "tools/cdep_build.py NAME"`, `host`), so charmc finds the entry, adds its `lib` directory to the
   link and names the build command in its F0202; then write the safe API over the raw module (`std.crypto.hash` over
   `std.blake2_raw`) with known-answer tests.

#### Patching a vendored library

Any `third_party/deps.toml` entry may carry `patches = "third_party/patches/<name>/"` (or a list of directories):
git-format patches, `NNNN-topic.patch`, applied in order (each directory's files by name, the directories in list order)
with `git apply` to a copy of the pristine fetched tree before the build (tools/dep_patches.py).  Every patch's name and
contents are part of the entry's recipe hash, so a changed patch makes a new cache entry; an entry with no patches keeps
the key it had.  A patch that does not apply stops the build, naming the patch and the upstream version; rebase it as
below.

1. `./x deps patch NAME` makes `build/deps-patch/NAME/`, a git checkout of the pristine tree (commit `upstream`) with
  one
   commit per patch, and prints it.  An open checkout is kept, edits and all.
2. Edit there and commit, one commit per patch (`git rebase -i upstream` to reorder, squash or reword).
3. `./x deps patch NAME --save` writes the commits after `upstream` back as the patch files (`git format-patch
   --zero-commit --no-signature --no-numbered`, replacing the old `*.patch`; other files such as a README stay) and adds
   `patches = "third_party/patches/NAME/"` to an entry that had none.  The next build applies them.

LLVM-libc's series is `third_party/patches/llvm-libc/` (its README says what each patch adds and its upstream status).

### std.llvm: the LLVM-C API for the self-hosted compiler

* **Modules.**  `std.llvm` (std/llvm.charmi: `init`, `set_fatal_hook`; `pub import`s the modules below) and the package
  std/llvm/: `std.llvm.c` (raw bindings, generated, `pub(package)`), `std.llvm.heavy` (hand-declared calls with
  `@stack_hint(2097152)`), `std.llvm.ir` (`Context`, `MemoryBuffer`, `Module`, `Builder`, the free views `Type` /
  `Function` / `Value` / `Block`, `parse_ir`, `LlvmError`), `std.llvm.target` (`TargetMachine`, `OptLevel`, `emit`,
  `host_cpu`, `default_triple`) and `std.llvm.passes` (`PassBuilderOptions`, `pipeline`, `run`, `run_passes`).
* **Ownership and disposers.**  Every owner is linear, `DISPOSABLE`, released by `deinit`; `Module` and `Builder` are
  linear views of `&Context`.  Handles are stored as `usize` addresses.  LLVM strings are copied into `str.String` and
  freed at once with their own disposer (the table at the top of std/llvm/ir.charmi).  Error text goes to the caller's
  `&mut String`, except `parse_ir`'s, which the context keeps (`take_message`).
* **The handler.**  Each context's boxed sink receives LLVM's diagnostics (`diag_handler`, a C entry) as raw records in
  a
  buffer of C's `realloc` (no `Allocator` is called from the C entry, so no program allocator counts toward its 64 KiB);
  `target.emit` drains it with the context's allocator: remarks dropped, frame-size warnings into `frames`, the rest as
  lines.
* **No crash from safe code.**  `emit` and `run_passes` verify the module first (`VerifyFailed`), since LLVM's code
  generator and passes assume valid IR; `Module.set_data_layout` checks the string with LLVM's IR parser before
  `LLVMSetDataLayout`, which aborts on a bad one; `MemoryBuffer` hands out no view of its bytes (`to_list` copies).
  LLVM's fatal-error path ends the process with `abort()` after the hook.
* **init.**  Once per process under `std.heap`'s `llvm_init_words` lock: the X86 and AArch64 initializers, the options
  `-no-x86-call-frame-opt -vectorize-slp=false`, the default fatal handler.
* **Linking.**  No `@link`: `tools/llvm_config.py --link static` prints the `--link-arg=` words.  `charmc test std`
  leaves `std.llvm` out (charmc/src/tools/testrun_select.charmi); its tests are the package tests/llvm and
  tests/unit/test_std_llvm.py, run by ci.sh's `llvm` stage (tools/ci_llvm.sh, which skips and passes without the pinned
  LLVM).
* **Regeneration.**  `tools/gen_std_llvm.sh [OUT]` rewrites std/llvm/c.charmi from std/llvm/llvm_c.h and the pinned
  LLVM's
  headers; the regeneration test fails when the file is stale.

### std.simd, std.arch, std.target, std.hint

std/target.charmi (`arch`, `os`, `cpu`, `has_feature`, ...), std/arch.charmi (`cpu_has`; `pub import`s `arch.x86` and
`arch.aarch64`, whose intrinsics carry `@target_features`), std/hint.charmi and std/simd.charmi.  The intrinsics are
`TYPED_INTRINSICS` of sema; their compile-time folds are in `ev_arch_intrinsic`
(charmc/src/sema/ct/eval/intrinsics.charmi)
over charmc/src/sema/simdfold.charmi (`lane_op`, `reduce`, `div_ok`, `try_lane`, `pshufb`, `tbl1`, `crc_step`), which
evaluates a vector lane by lane and reuses the scalar math folds of charmc/src/sema/fold.charmi.  The interpreter's
vector values are `VVector`s; they convert to and from bytes in charmc/src/sema/ct/memory.charmi.

### std.str

* std/str.charmi (`Str`, `String`, `StrBuf(N)`, `CharError`, the iterators, `fmt`, `Format`), std/str/utf8.charmi
  (validation, `decode`, `encode`, `lossy`), std/str/num.charmi (integer and float text), std/str/parse.charmi
  (integer, float and bool parsing, ASCII helpers) and std/str/format.charmi (`fmt`'s machinery).
* **The UTF-8 invariant.**  `Str`'s and `String`'s bytes are private, and every path that sets them validates
  (`from_utf8`, `from_list`, `lit` at compile time) or appends whole encoded scalars or other `Str`s.
* No `extern`; `unsafe` only for `fmt`'s compile-time cell writes and the float bit casts.  Every byte is read through
  `.get(i) ??` / `.slice(a, b) ??`, divisors are proven nonzero by an explicit range test, and `String` grows through
  `List(u8)`'s API (tests/unit/test_std_str.py greps for `extern`, `printf` and `unsafe`).
* **Floats.**  `std/str/num.charmi`'s `Decimal` (an exact decimal with shifts by powers of two, half-even rounding and
  `round_shortest`) formats; `parse_bits` / `float_bits` in std/str/parse.charmi parse with it.  `std.testing` renders
  floats with `std.str.num`.
* **`fmt`.**  A macro (`comptime args: ..Ast(.Expr)`) that checks the template against the argument types at compile
  time and builds a `format.Formatted(F, A)` value.  std/str/format.charmi holds `parsed` (one pass over the template,
  memoized per string: the layout of slots, the text pieces and the first error), `check` / `verdict` (per template and
  argument types), `why` (the error message) and `Formatted(F, A)`, one type per template with thin members (`write_to`,
  `len`, `append_to`) that call `write_shaped`, one instance per layout and argument types, shared by every template
  with
  that layout; the text pieces are read from the per-template constant at run time.  Every writer takes `comptime W:
  type, w: &mut W`: at run time `W` is a `dyn io.Writer` (the caller's, or a `Counter` that measures length), or
  `StringSink` for `append_to` / `to_string`; at compile time `Formatted.text()` writes into a `CtText` block, since no
  `dyn` view exists then.  Every `comptime if` there that returns has an `else` (code after a taken branch is still
  checked for that `T`).

## Standard library (phase 5b, D-222)

* **Layout.** `std/` is a source root (`project.make_search_path` appends
  `SourceRoot(stdlib, ["std"], "std")`; default `<repo>/std` from
  `project.default_stdlib`, else `--stdlib DIR`).  Modules: `std.meta`
  (4e), `std.testing` (5a), `std.mem` (helpers, `Deinit` / `disposable` /
  `dispose`, `RawAllocator`, `Allocator`, `Box(T)`), `std.heap` (`page()`,
  `Arena`, `FixedBuffer`, `Gpa`, the process allocator) and `std.sys` (Linux
  `mmap` / `munmap` / `getpagesize`, all `pub(package)`).  Phase 5f
  (D-255..D-260) adds `std.env` (`Env`, `Caps`, the start-up's `from_os`
  / `start_ok` / `start_err`), `std.io`'s concrete streams (`StdioToken`,
  `Stdin` / `Stdout` / `Stderr`, `BufWriter`, `BufReader`, `copy`,
  `read_to_end`, `ErrorKind`), `std.fs` (`Fs`, `File`, `Dir`, `DirEntry`,
  `Metadata`, `OpenOptions`, `SeekFrom`) with `std.fs.path`, `std.process`
  (`exit`, `abort`, `id`, `Args`, `Vars`, `Command`, `Spawner`, `Child`
  and its pipe ends, `Waited`, `ExitStatus`), `std.time` (`Duration`,
  `Instant`, `SystemTime`, `Clock`), and the private OS layer: `std.sys`
  (libc declarations, Linux constants, `exit_now`) and `std.os` (the
  `IoError`-reporting wrappers, kept out of std.sys so that std.heap does
  not import std.io).
* **Owners and `?`.** Phase 5f split code that holds handles or
  containers into an owner, which created and released them, and a
  worker, which borrowed them and used `?` (D-071).  Phase 5.1's
  `errdefer` (D-290) removed those splits from std and the examples: an
  owner declares `errdefer v.release()` after making `v` and uses `?`;
  `main` is `errdefer env.finish()`, `run(&env)?`, `env.finish()`.  The
  user-facing guide is docs/std/index.md.

### std on Linux and macOS (phase 5f, D-256; phase 6h, D-383..D-388)

std's OS layer is three modules: std/sys.charmi (`std.sys`, the facade every
other std module imports), std/sys/linux.charmi (`std.sys.linux`) and
std/sys/macos.charmi (`std.sys.macos`).  Both per-OS modules always exist and
type-check on every host (D-208); the facade declares what the two share and
selects the rest with `match target.os { .Macos => macos.X, .Linux =>
linux.X, .Windows => linux.X }`, which folds, so only the taken arm is
lowered and an extern of the other OS is never a symbol of the object.
Windows (and x86-64 macOS) is F0204 whenever std.sys is in the module graph.
Only std.event imports the per-OS modules itself (its two backends).

D-256's list, resolved:

| Fact | Linux (`std.sys.linux`) | macOS (`std.sys.macos`) |
| --- | --- | --- |
| errno | `__errno_location()` | `__error()` |
| `O_*`, errno above 34, `CLOCK_MONOTONIC`, `_SC_*`, socket constants, `EAI_*` | generic / asm-generic values | BSD values (probed against the SDK headers) |
| metadata | POSIX `stat` / `fstat`, offsets from the headers (`sys.c_layout`, D-458; glibc x86-64 mode 24, mtime 88 / 96; LLVM-libc 16, 72 / 80) | `stat` / `fstat`, offsets from the headers (mode 4, mtime 48 / 56, size 96) |
| `struct dirent` | `d_type` 18, `d_name` 19 | `d_namlen` 18, `d_type` 20, `d_name` 21 |
| close-on-exec pipe | `pipe2(O_CLOEXEC)` | `pipe` + `fcntl(FD_CLOEXEC)` under std.sys's descriptor lock, which spawns hold too; no `POSIX_SPAWN_CLOEXEC_DEFAULT` or `addinherit_np` (D-458) |
| accepted socket | `accept4(SOCK_CLOEXEC)` (never inherits `O_NONBLOCK`) | `poll` outside the descriptor lock, then `accept` + `fcntl` close-on-exec and `O_NONBLOCK` cleared under it (BSD copies it from the listener) |
| sleep | `clock_nanosleep` (relative; absolute for `sleep_until`) | `nanosleep`; `sleep_until` recomputes what is left from the clock |
| `File.sync` | `fsync` | `fcntl(F_FULLFSYNC)`, else `fsync` |
| `addchdir` file action | what `<spawn.h>` declares (`sys.spawn_addchdir`): glibc 2.29+ `_np`, LLVM-libc the POSIX.1-2024 name | `_np` (macOS 10.15, below the minimum, 11) |
| start-up stack | mapped by the start-up (`mmap`, guard, `pthread_attr_setstack`) | the same |
| SIGPIPE | `MSG_NOSIGNAL` on every send | `SO_NOSIGPIPE` on every socket, send flags 0 |
| sockets | `SOCK_CLOEXEC` / `SOCK_NONBLOCK`, `accept4` | `socket` / `accept` + `fcntl`; `sin_len` before a one-byte family; `addrinfo`'s `ai_canonname` before `ai_addr` |
| anonymous pages | `MAP_ANONYMOUS` = 32 | `MAP_ANON` = 0x1000 |
| futex pair | std.sys's parking lot (`pthread_mutex_*`, `pthread_cond_*`, D-458) | `__ulock_wait2` / `__ulock_wake` |
| event loop | epoll + eventfd | kqueue + `EVFILT_USER` (`KEvent`, 32 bytes) |
| OS random bytes | `getrandom` | `getentropy` (256 bytes per call) |
| page size | 4 KiB (x86-64), up to 64 KiB (aarch64) | 16 KiB |
| `cpu_has` (codegen) | `getauxval(AT_HWCAP)` | `sysctlbyname("hw.optional...")` |

`open` is declared variadic (Apple's arm64 ABI passes variadic arguments on
the stack).  The per-OS bodies are `pub(package)` functions of the same
signature in both modules: `errno`, `set_errno`, `futex_wait`, `futex_wake`,
`pipe_cloexec`, `socket_fd`, `accept_fd`, `send_flags`, `sockaddr_head`,
`sockaddr_family`, `stat_raw`, `full_sync`, `sleep_rel`, `sleep_until`,
`random_bytes`, `spawn_flags`.

**Verification (D-386).**  Every check runs on the x86-64 Linux host:
tests/unit/test_cross.py (IR facts, object symbols, executable headers,
`_Static_assert` probes of every std.sys constant and hand-built layout
against each triple's C headers via `zig cc -c`, `@repr(c)` layouts against
C, std's tests built for macOS and run for aarch64 Linux under qemu, the
determinism of a macOS build), the `cross` stage of ./ci.sh (every run
program linked for aarch64 Linux and macOS with `zig cc`, the aarch64 Linux
ones run under qemu-user), and examples/check.py's cross builds.  Cross
links use `$CC` (`zig cc -target aarch64-macos`, `zig cc -target aarch64-linux-gnu.2.35`, link only: there is no
aarch64 glibc sysroot to run against) and stub libcrypto / libz; the aarch64 Linux programs that run under qemu are
the static ones (LLVM-libc, see "Static executables").  macOS code has not
run on a Mac: tools/target_smoke.sh is the native run of the corpus, the
examples and std's tests for whoever has one.

* **Intrinsics.** Std-only body-less `@intrinsic("name")` declarations:
  the comptime ones of 4e (`meta.*`, `HMeta`) and the run-time ones of
  `sema.RUNTIME_INTRINSICS` (`HIntrinsicCall` -> `cir.Intrinsic` -> codegen
  above).
* **Rules** (tests/unit/test_std.py): a `// SAFETY:` comment before every
  `unsafe { }` / `unsafe fn` (three lines, or the comment block directly
  above); no `abort` / `exit` / `_exit` / `@recursive` outside
  std/sys.charmi's `extern` block; no module-level `var`; every module has
  `test` blocks (tests/unit/test_std_tests.py), run by `charmc test std`.
* **Allocators** call their backing inside `unsafe { }` (a view call is a
  callee of every `alloc_bytes`, D-224 (f)); the depth bound is 15 layers.
  Stack bound of a chain (D-280): the call cycle counts once
  (`unchecked_depths`), so 14 activations of a layer's deepest chain
  (`Allocator.bytes` + `Arena.alloc_bytes`, or + `Gpa.alloc_bytes` +
  `gpa_alloc`: 288 B at -O0, 56 B at -O2) are unchecked and stay under
  4 KiB (tests/unit/test_phase5h.py).
  `Allocator.of` is `unsafe` (D-230); std's own depth-0 allocators use the
  `pub(package)` `Allocator.trusted`.

* **Containers** (phase 5d, D-241..D-243): `std.collections` (List,
  Deque, Slab, PriorityQueue, Map, Set).  Each `X(T)` constructor returns a
  `linear struct` with private fields, the read-only `pub alloc:
  Allocator` stored at `init(alloc)` / `with_capacity(alloc, n)` (no other
  method takes one), `pub const DISPOSABLE = mem.disposable(T)` and D-233's
  `OWNS_POINTEE`; storage is the `pub(package)` `Buf(T)` (`ptr`, `cap`;
  `resize` / `free` take the allocator), shared with 5e's `String`.
  Ownership pairs: a plain form guarded by `comptime if not
  mem.disposable(T) { @compile_error(..) }` that disposes what it cannot
  store, and a `try_` form handing it back.  `clear` / `truncate` /
  `deinit` are guarded likewise and dispose what they discard (deep
  deinit); other linear elements leave through `drain()` -> `Drain.next` ->
  `Step.Item` / `Step.Done(Empty)` -> `Empty.free_empty()` (made by the
  private `DrainOf` / `StepOf` / `EmptyOf`; each container has a private
  `drain_take(at)` and `release()`).  Sorting (`sort`, `sort_by`: merge
  sort with scratch from `alloc`; `sort_unstable[_by]`: heapsort) and
  PriorityQueue order by `Ordered.less` or `<` (`orderable`,
  `less_than`); Map / Set hash with `hash_key` / `keys_equal` (`Hashable`
  or the built-in key kinds).  Copy-only methods are guarded on
  `T.copyable`.
* **Hashing** (phase 5d, D-242): `std.hash.fxhash` (`std/hash/fxhash.charmi`):
  `FxHasher` (`init`, `update`, `update_u64`, `finish`) and `fxhash`, the
  first file of 5g's `std.hash`.

### std.math and std.hash (phase 5g, D-267..D-277)

* `std/math.charmi` (integer helpers, `Unsigned` / `Signed`, `min` / `max` /
  `clamp`, rotations, counts, byte swaps, byte order, the float constants),
  `std/math/float.charmi` (`pub import`ed by `std.math`: the `float.*`
  intrinsic wrappers, classification, the libm wrappers, the constants) and
  the package-private `std/math/libm.charmi` (`@link("m")` and the `extern
  "c"` block).  `std/hash.charmi` re-exports `std/hash/{hasher, fxhash, siphash,
  crc32, sha1, sha256, md5}.charmi` with type aliases (`Hasher` lives in
  `std/hash/hasher.charmi` since 5.1c, D-294) and defines `to_hex`.  All of std.hash is pure safe Charmi (grep-tested); only the
  libm wrappers contain `unsafe`, each with a `// SAFETY:` comment.
* Compile-time costs: the first use of `std.math` / `std.hash` adds under 3 s
  to `check`; the CRC table is built once (a constant global); a `const`
  digest runs in the interpreter (about 1 s for 1 KiB).
* Run-time `@intrinsic` call path: declaration in std (`@intrinsic("name")`
  on a body-less `fn`) -> `declare_runtime_intrinsic` -> a call becomes
  `HIntrinsicCall` -> `cir.Intrinsic` -> `FnCodegen.intrinsic` (5b) or
  `math_intrinsic` (5g); at comptime the interpreter evaluates the math names
  (`comptime.MF_INT_NAMES`, `MF_FLOAT_NAMES`) and raises C0003 for the others.

### std.net and std.event (phase 6c, D-343..D-348)

* `std/netcap.charmi` (module `std.netcap`): the `Net` capability token
  alone, with its `pub(package)` `make_net` / `retire_net` (std.env's,
  like `fs.Fs`).  std.env imports this module, not std.net, so a program
  that takes `Env` but never imports std.net or std.event does not
  type-check them (D-349); diagnostics and hovers name the type
  `std.netcap.Net`.
* `std/net.charmi` (module `std.net`): the alias `Net = netcap.Net`, the address types and their
  parser (`Cursor`) and printer (`Text`, a 64-byte buffer), then the "OS
  layer" -- the `@repr(c)` `SockaddrIn` / `SockaddrIn6` (port and address
  as big-endian byte arrays), `to_c` / `from_c`, `open_socket`,
  `send_flags`, the `setsockopt` / `fcntl` / `connect` / `recv` / `send`
  helpers -- then `TcpListener`, `TcpStream`, `UdpSocket` (each `linear
  struct { fd: i32 }`) and `resolve` over the `@repr(c)` `AddrInfo`.
  Nothing allocates except `resolve`'s list, which stores the caller's
  allocator.  The address code is safe Charmi and runs in the comptime
  interpreter.
* `std/event.charmi` (module `std.event`): `Interest`, `Token`, `Source`,
  `Event`, `Events(N)` (a `[N]EpollEvent` and a length), `Poller`, `Waker`,
  then the backend (`backend_init` / `backend_ctl` / `backend_wait`,
  `waker_init` / `waker_wake` / `waker_reset`).  `EpollEvent` is chosen per
  architecture by `epoll_event_type()` (`@repr(c, packed)` on x86-64,
  `@repr(c)` on aarch64).
* Per-OS constants: std.sys holds Linux's (socket families and flags,
  `SOL_SOCKET` options, `MSG_NOSIGNAL`, `F_GETFL` / `F_SETFL` /
  `O_NONBLOCK`, glibc's `EAI_*`, `EPOLL*`, `EFD_*`, the network errnos);
  all are the same on x86-64 and aarch64 Linux.  std.net and std.event read
  them only in their OS-layer / backend functions (the D-348 seam,
  checked by tests/unit/test_std_net_event.py), which is what Phase 6h replaces
  for macOS (`sin_len`, `SO_NOSIGPIPE`, kqueue).  `env.net()` adds the
  `net_tok` field to `Env` and `net` to `Caps`.

### std.thread, std.sync and `Send` / `Sync` (phase 6d, D-350..D-360)

* **Send / Sync** (`types.is_send` / `is_sync`, `send_sync_problem` for the
  reason): a walk over the parts with a visited set keyed by (uid, query)
  -- a nominal reached again or still being defined counts as `Send` --
  cached per nominal in `kind_cache` ("send" / "sync") when untainted
  (D-284's rule), depth-limited by `MAX_SEND_DEPTH`.  Raw pointers, `dyn`
  views and `ParamType`s are neither; `&T` / `[]T` ask `T.sync`, `&mut T`
  / `[]mut T` ask `T.send`; a linear type is `Sync` only by an override.
  `StructType` / `EnumType` carry `not_send` and the std overrides
  `send_attr` / `sync_attr` ("" / "true" / "false" / "pending").  Sema
  (`send_sync_attrs`) queues each `@send(cond)` / `@sync(cond)` when the
  type's fields are final; `resolve_pending_send` evaluates them (with
  `send_cond_depth` set, so `T.sync` is the reflection even when `T` has
  a method `sync`) in passes until nothing changes: a "no" or an
  untainted "yes" is final (the conditions are monotone); then, with no
  type being defined (or before sema returns the HIR), the rest all said
  "yes" assuming one another and become "yes" -- the greatest fixpoint
  (D-359), so the CIR checkers never see "pending".  `send_problem`
  answers "no" for a query outside a condition that still rests on a
  pending one (`taint_out[1]`).  `strict` (the borrow
  checker, through parameters) does not trust an override on a type that
  holds a reference.  Reflection: `T.send`, `T.sync`, `T.result`
  (`reflect.result_type`; a type in type position, like `T.child`).
* **Spawn checks**: `check_template_call` binds a left-out `comptime F:
  type` to a closure literal's type (`closure_type_args`, D-351); for a std
  function marked `@thread_spawn[(scoped)]` (`spawn_attr`),
  `check_spawn_closure` reports C0005 at the closure (no parameters, `Send`
  captures, a `Send` result holding no reference and not `never`, D-360)
  and appends
  `(stack_size, closure span)` to the closure's call
  `HFunction.thread_entries` -> `cir.Function.thread_entries`.
  `HFunction.thread_spawn` / `cir.Function.thread_spawn` mark the spawn
  functions themselves; for "thread" the borrow checker's
  `check_spawn_loans` refuses a closure argument holding any loan (C0005
  at the call naming the borrowed place, D-360: a container from
  `heap.page()` holds none); for "scoped" its
  `check_thread_loans` checks the owner of every loan the closure argument
  holds (`Sync` for a shared loan, `Send` for a mutable one; an EXTERNAL
  loan by its parameter's type, strict) and silences later errors on the
  refused locals (`thread_refused`).  The loans a scoped closure holds are
  collected before the check pass (`collect_thread_loans`); while a live
  value holds one, a call or assignment storing a loan into its owner
  (`check_thread_inflow`, replayed on a copy of the state with the owners
  emptied) must store only loans a scoped closure could hold, else C0005 at
  the first such instruction per loan (`report_inflows`, D-410).
* **The trampoline and P0202**: std.thread's one `@thread_start extern "c"
  fn thread_main` is a C entry (D-336: it sets the thread's `@recursive`
  limit via `charmi:foreign_limit`) that calls `Start.run(packet)` through
  a `fn` pointer.  `thread_start` exempts it from the driver's 64 KiB
  C-caller check and from `callgraph.c_entry_extra`.  The driver checks
  each `thread_entries` pair with `check_stack_bounds(.., thread_site=..)`:
  the closure's deepest path + `THREAD_ENTRY_FRAME` + `LEAF_RESERVE` +
  `thread_body_frames` (the trampoline's frame and that of the
  `Packet(F).run` calling the closure, which holds the closure and its
  result, D-360) must fit `stack_size`; closures with entries are
  run-time roots.
* **Atomics**: `atomic.*` run-time intrinsics (`RUNTIME_INTRINSICS`, comptime
  `order` / `fail` operands checked by `comptime_u8` into `HIntLit`s, so the
  CIR operands are `Const`s) -> `codegen.atomic_intrinsic`: `load atomic`,
  a hand-made `StoreAtomicInstr` (llvmlite's builder wants typed
  pointers), `atomicrmw` (xchg / add / sub / and / or / xor / max / min /
  umax / umin), `cmpxchg` (old value extracted; weak emitted strong),
  `fence` (none for Relaxed); `bool` through its byte.  The interpreter
  (`Evaluator.ev_atomic`) performs them on the cell a `VPtr` reaches.
* **The futex layer** (std.sys): `futex_wait` / `futex_wake` -- on Linux
  since D-458 a parking lot of 64 POSIX mutex / condition-variable buckets
  from byte 1024 of `heap.process_state` (16 KiB), made on first use; before,
  `syscall(SYS_futex, FUTEX_*_PRIVATE)` -- the only futex users
  (tests/unit/test_std_thread_sync.py), and the three-state lock
  word `lock_word` / `try_lock_word` / `unlock_word` used by `Mutex`,
  `Channel` and the Gpa's per-heap locks (phase 7h; before, one process
  Gpa lock at byte 1016 of `heap.process_state`).
  Phase 6h replaces the two bodies for macOS (D-356).
* **Handles**: a `JoinHandle(R)` / `ScopedHandle(R)` is `{ tid, start: *mut
  Start, result: usize }` (the slot's address, D-360); `Start` (in the packet) holds the `run`
  pointer, the packet address, the `Allocator`, size and alignment.
  Because the handle reaches raw memory holding a reference, the borrow
  checker gives a spawn's result every loan of its arguments (D-099); the
  spawn functions launder the packet address through a `usize` so their
  own returns hold no loan (B0102).  `collections.drain_take_raw` lets a
  drain hand out such elements without keeping the container borrowed.

### std.fiber: the switch, the stacks and the loop (phase 6i, D-391..D-400)

* **The switch** (the only compiler piece, D-391): run-time intrinsics
  `fiber.switch(from, to)` (unsafe) and `fiber.tls_slot()` in
  `sema.RUNTIME_INTRINSICS` -> `cir.Intrinsic` -> `FunctionGen.fiber_switch`
  / `ModuleGen.fiber_slot`.  A switch site loads `charmi:stack_limit` and
  every `charmi:depth:<sym>` (`ModuleGen.recursive_functions`, by symbol)
  into values, calls `charmi:fiber_switch(from, to, @"charmi:fiber_entry")`
  -- the target's machine code (`fiber_switch_code`; the listing it encodes
  is `FIBER_SWITCH_X86_64` / `FIBER_SWITCH_AARCH64`, the saved registers
  `FIBER_SAVED_*`) in an internal constant global in the text section,
  called through its address -- and stores the values back.  The contexts
  are std.fiber's `@repr(c) Context`, read by the `FIBER_CTX_*` offsets: a
  context whose `fresh` word is set is started on its stack instead of
  resumed (sp = its top, a zero return address / zero x29-x30, a jump to
  `charmi:fiber_entry(ctx)`, which clears `fresh`, sets the limit, zeroes
  the counts and calls `ctx.run(ctx.arg)`, a `never` function).
  `charmi:fiber_slot` is one internal thread-local word.
* **Stacks and P0202** (D-393): a fiber's mapping is a guard page
  (`sys.protect_none`), `stack_size - FIBER_RESERVE` of stack (the region
  P0202 checks; its bottom is the `@recursive` limit), and the 16 KiB
  reserve holding the fiber's record.  `@thread_spawn(fiber, stack_size,
  f)` (`sema.spawn_attr_form`, shared with std.thread's
  `@thread_spawn(thread|scoped, stack_size, f)`) makes
  `check_spawn_closure` -> `check_fiber_closure` check the closure (C0005:
  no parameters, a stack size in [32 KiB, 1 GiB], a result holding no
  reference and not `never`) and append `(size, span, "fiber")` to the
  closure's `thread_entries`; the driver's `stack` stage calls
  `check_stack_bounds(.., fiber=True)`: the bound of the
  `std.fiber.Packet(F).run` that calls the closure (`fiber_runs`) +
  `FIBER_ENTRY_FRAME` + `LEAF_RESERVE` against `stack_size -
  FIBER_RESERVE`.  `CallGraph.switches` marks the functions with a
  `fiber.switch`; `StackBounds.frame` adds `FIBER_SWITCH_FRAME` to theirs
  and the P0202 path notes them (`switch_note`).  std's I/O externs carry
  `@stack_hint(2048)` and the driver links Linux programs with `-z now`,
  so no lazy binding runs on a fiber's stack.
* **Borrows** (D-394): `Scheduler.state` and `JoinHandle.header` are raw
  pointers to `Anchor { pin: &Pin }`: reference-holding memory, so the
  results of `init` and `spawn` carry every loan of their arguments, but of
  a type no caller reference fits, so no call stores a loan there.
  `borrow.collect_returned` did not count a by-value closure parameter as
  a source of the single-parameter view rule (gone since decisions
  view-many-params), and `check_fiber_result`
  reports B0102 when a fiber entry's call function returns a value holding
  a loan on its captures' own storage (replayed without the receiver's
  `StorageDead`, which would fold those loans into the receiver's
  pseudo-loan); `check_fiber_store` reports B0101 when such a loan reaches
  SINK.  `Anchor` (and std.thread's `Start`) declare `SEALED_FIELDS`, so
  `reaches_open_raw` skips them in D-240's target rule (D-400).
* **Handles stored whole** (D-400): `call_stores` collects the arguments
  whose loans their types cannot place (`opaque_args`: a value reaching a
  raw pointer to reference-holding memory, not itself a reference) and
  stores all of an argument's loans into a holder whose memory can contain
  its type (`opaque_fits`; outside memory: `opaque_fits_ext`, by the
  parameter's pointee types).  A std struct declaring `INTERIOR_MUT`
  (`types.StructType.interior`: `sync.Channel`, `sync.Mutex`,
  `sync.RwLock`, `fiber.Inbox`) is writable behind a `&`
  (`writable_pointees`, `interior_mut`), and a shared loan of one is a
  store target when the argument reaches it, or memory inside it
  (`reaches_inside`: a guard's value), that way; such a target receives
  the other arguments' loans, not those of the argument's own path (D-410).
* **The loop** (std/fiber.charmi `drive`, on the stack of `run`'s caller):
  run the fibers queued at the start of the round (`resume`: switch from
  the loop's `main` context to the fiber's; after the switch back release
  a finished fiber's stack to the cache), then `poll` the scheduler's
  `Poller` (timeout 0 with fibers queued, else until the earliest timer,
  else none), re-queue each fiber whose I/O token arrived (the token is the
  fiber record's address, registered only while it waits) and, on the
  waker's token 0, every fiber parked on an `Inbox`, then the expired
  timers of the indexed heap (deadline, spawn order).  Parks
  (`yield_now`, `sleep`, an I/O wait, `join`, `Inbox.recv`) record the
  wait and switch to `main`; the run-queue ring and the timer heap have a
  slot per live fiber, reserved at spawn (`reserve`).  An off-fiber `join`
  drives until its packet's header says done; `close` drives until no
  fiber is live.  At compile time a fiber intrinsic is C0003 at the call
  into std.fiber (`comptime.fail_fiber`, D-398).

### std.compress (phase 6e, D-361..D-367)

Pure, safe Charmi (no `extern`, no `unsafe`; a grep test): std/compress.charmi
(module `std.compress`, `pub import`s and aliases) over
std/compress/{inflate,deflate,zlib,gzip,adler32}.charmi.  Nothing recurses
(P0201 is never needed) and every index is masked (`& WMASK`, `& WIN_MASK`,
`% 288`) or tested, so no proof needs `unsafe`.

* **Inflate state.** `Inflater` holds a `mem.Box(State)`: the 32 KiB window
  `win`, `produced` / `flushed` (bytes of this member made and appended to
  `out`; the window holds the `produced - flushed <= WSIZE` unflushed ones),
  `total` (the stream's output, for `limit`), the bit buffer `bits` / `cnt`
  (LSB first), the current block's codes `lit` / `dist` (a `Huff`: a
  1024-entry `fast` table of `sym | len << 9` for codes up to 10 bits, and
  RFC 1951's `count` / `sym` for the canonical walk of longer ones), the
  dynamic header's `lens`, the container's header / trailer bytes and the
  running Adler-32 or CRC-32 `check` (folded in as the window is flushed),
  and the sticky `err`.
* **The state machine** (`run`): modes `HEADER` (zlib's 2 bytes; gzip's
  sub-steps `FIXED`, `XLEN`, `EXTRA`, `NAME`, `COMMENT`, `HCRC`), `BLOCK`
  (3 bits), `STORED_LEN` (align, 4 bytes), `STORED` (bytes straight from the
  input), `DYN_COUNTS` (14 bits), `DYN_CLENS` (3 bits each), `DYN_LENS`
  (code-length symbols with their repeats), `CODES` (`code_step`: one
  literal, end of block, or length + distance pair), `TRAILER` (after the
  window is flushed, so `check` is final) and `DONE`.  Each step is atomic:
  it pulls input bytes into the bit buffer until it has the bits it needs
  (`need`, `peek_symbol`) and changes nothing else when the input runs out,
  so the next `feed` repeats it; each completed step consumes input or
  produces output, so `run` terminates.  Pulling only on demand keeps fewer
  than 8 bits buffered at every step boundary, so `Done` reports the exact
  bytes used.  Before a `CODES` step the window keeps room for a 258-byte
  match (`make_room` flushes); the match copy is a byte loop with masked
  indices and no call (tests/unit/test_std_perf.py checks the IR).  `stop`
  (only `ZlibReader`, through `feed_until`) ends a call once `total`
  reaches it.  The fixed codes and the length / distance tables are built
  at compile time by the same `build` (comptime `const`s).
* **Deflate state.** `Deflater` holds a `mem.Box(DState)`: the 64 KiB window
  (`strstart`, `lookahead`), `head` / `prev` hash chains (`u16`, 0 = none),
  the block's symbol buffer (`sym_lit`, `sym_dist`, 16,384 entries) and
  frequencies, `block_start` / `block_bytes` (the input the block covers,
  for a stored block), the lazy-match state, a 16 KiB output stage `obuf`
  with the bit buffer, and three work trees.  `absorb` copies input into
  the window and runs `fast` (levels 1-3) or `lazy` (4-9) down to 262 bytes
  of lookahead (all of it when flushing); a full window ends the block and
  `slide`s by 32 KiB.  `end_block` computes the stored, fixed and dynamic
  sizes (`build_lengths`: Moffat's in-place construction, then miniz's
  length limit; `cl_runs` for the code-length RLE) and sends the smallest.
  Room for all the output a call can cause is reserved in `out` first
  (`reserve_for`), so the bit writer never fails.
* **Made in place (slice 6.1a, D-408).**  Both states are boxed with
  `mem.Box(T).new_zeroed(alloc)` (`pub(package)`; C0005 unless `T` is plain
  data -- booleans, integers, floats, arrays and structs of them -- so zero
  bytes are a valid `T`, and std.compress stays free of `unsafe`), then the few non-zero fields
  are set (`fresh` / `fresh_state` stay as the reference the tests compare
  with).  `Box.deinit` of a free `T` frees the block without moving the
  value out (`unbox`).  So neither the 340 KiB encoder nor the 38 KiB
  decoder is ever a stack value, and a 64 KiB fiber can compress
  (P0202 bounded `zlib.compress` at about 1 MiB before;
  tests/run/compress_in_fiber.charmi).
* **Containers.** zlib and gzip framing live in the inflater's `HEADER` /
  `TRAILER` modes (so `ZlibReader` streams them) and in
  `zlib.compress` / `gzip.compress` around `deflate.compress`.
  `zlib.ZlibReader` feeds 4 KiB input chunks to its `Inflater` with
  `feed_until` and serves `read` from a pending `List(u8)`; after `Done`
  it checks what follows by the decoder's `format()` (zlib: nothing; gzip:
  more members or zero padding; raw: stop), and a decoding error clears
  `pending` and is kept in `failed` for every later `read` (D-367);
  `zlib.ZlibWriter` stages a `Deflater`'s output and writes it to the inner
  writer after each call.  The constructors take the `Inflater` /
  `Deflater` by value (B0102's single-parameter rule, D-366; lifted by decisions view-many-params).

### std.json (phase 6g, D-376..D-381)

* **Files.** std/json.charmi (the model and the parser, D-376, D-377), std/json/write.charmi (the writer,
  `stringify`, `ListWriter`, D-378), std/json/derive.charmi (reflection-derived encode and decode, D-379).
  The facade `std.json` `pub import`s `write` and `derive` and declares `encode` (a thin generic) and `decode` (a
  macro).  No `extern`, and `unsafe` only in derive's comptime string building (`cat`, three lines) and one `leak`
  in `drop` that is unreachable in a program that compiles.
* **DOM layout.** `Document { alloc, nodes: List(Node), bytes: List(u8) }`; `Node { kind: NodeKind, start, end, count,
  next }` in preorder.  A scalar's `next` is its index + 1; a container's `next` is written when its closer is read
  (`Parser.close`) and `count` is incremented as each element (an object's: each key) starts (`Parser.bump`).
  An object `{"a":1,"b":[2]}` is `[Object(count 2, next 6), String "a", Number 1, String "b", Array(count 1, next 6),
  Number 2]`.  Strings are appended to `bytes` unescaped (one `extend_from_slice` per run of ordinary bytes, escapes
  one `put` each); numbers' source text too.  `JsonRef.at(i)` walks `next` links, `get(key)` walks the members.
* **Parser state machine.** `Parser { pos, tok, opts, nodes, bytes, stack: List(Frame { node, obj }) }` (no slice of the
  input: it is a parameter `t` of every method, so `Parser` is not a view, D-376).  `run` is one loop over two
  states: *value* (skip whitespace; `{` / `[` call `open` -- depth check, node, frame, `pos+1` -- then either close at
  once for `{}` / `[]` or read the first key / element; `"` `string`; `t f n` `literal`; `-` or a digit `number`;
  else `UnexpectedByte`) and *after a value* (empty stack: only whitespace may remain, else `TrailingData`; a `,`
  bumps the top container and, in an object, reads the next key and its `:`; the matching closer `close`s; else
  `UnexpectedByte`).  `string` scans a run of ordinary bytes (ASCII fast path, `utf8.decode` for the rest), then an
  escape (`escape`: simple escapes, `\uXXXX` with a mandatory low surrogate after a high one) or the closing quote.
  Every error returns through `Parser.discard`, which frees all three lists.
* **Writer.** `Writer { out: dyn io.Writer, stack: [128]u8, depth, done, indent }`; the five container states are
  `S_ARR_EMPTY` .. `S_OBJ_VALUE`; `value_begin` checks legality and writes the separator, `value_end` updates the
  enclosing state; `close` checks the top state and the opener kind.  `stringify` walks the nodes once with a
  `[128]usize` of container ends and uses `expecting_key()` to tell a key from a string value.
* **Derive generator.** `encode_at(T, x, w, path, seen)`: a `comptime if` chain on `T.kind_of` (helpers `is_bytes`,
  `is_option`, `is_list`, `is_text`, `is_text_map` recognise `[]u8`, `?T`, `List`, `Str` / `String` and `Map` by name
  or type); `path` and `seen` are comptime `[]u8` built with `cat` (`@comptime_alloc`).  `seen` is `"|A|B|"`, the names
  of the types on the current path: a struct or enum already in it is C0005 "recursive type".  `Dec.at(T, id, path,
  seen, owned)` is the decoder's equivalent; for a struct, tuple or enum with payloads it calls the macros
  `gen_struct` / `gen_tuple` / `gen_enum` (`gen_fields`), which expand per instance inside the generic function: the
  macro runs with `T` bound, builds `Tokens` with `quote` / `concat` / `meta.ident("T")` (the generic function's own
  names, so hygiene lets the expansion see them) / `meta.gensym("g")` (one local per field) and the literal.
  `decode` is a macro too so that the one `Dec` parameter is made at the call site (B0102, D-379).
* **Borrow-checker interactions found on the way** (decisions D-376, D-378, D-379): a function returning an owner built
  from a call with two loan-carrying arguments is B0102, a type holding a `&mut List(u8)` that satisfies `io.Writer`
  makes the program-wide `dyn io.Writer` analysis too coarse for std.compress, and a writer that outlives an
  `errdefer`/`?` on the list it borrows is L0104 (so the tests write through an owning `ListWriter`).

### std.crypto (phase 6f, D-368..D-374)

std/crypto.charmi (module `std.crypto`: `pub import`s of `aes`, `ct`,
`random`, `rsa` and aliases of their main types) over
std/crypto/{random,ct,aes,rsa,openssl}.charmi.  Nothing recurses.

* **OS and library layers.** `random` calls std.os's `getrandom_into`
  (getrandom(2) flags 0, EINTR retried, count checked) over std.sys's
  `getrandom` extern; it has no `@link` and no `unsafe`.  `openssl` is
  private (every item `pub(package)`): opaque `@repr(c) struct {}` types,
  the `#define` constants, and one hand-written `@link("crypto") extern
  "c"` block of 28 OpenSSL 3 EVP / ERR functions (parameters std passes as
  NULL are `?*`); `take_error` reads and clears the thread's error queue,
  `version_num` is `OpenSSL_version_num`.  The `@link` reaches the link
  line (`-lcrypto`) only when std.crypto.aes or std.crypto.rsa is in the
  module graph; std.env imports only std.crypto.random.  The declarations
  are checked against the host headers by `charmc bindgen` in
  tests/unit/test_std_crypto.py.
* **Visibility.** std.crypto is a subpackage, so it reaches std.sys /
  std.os, and std.env reaches `random.make_random` / `retire_random`,
  through D-368's rule that all std modules are one package for
  `pub(package)` (`resolve.same_package` / `is_std_module`; N0101 / N0102
  name the package `std`).
* **Handles.** Each cipher / key is a `linear struct` whose private field
  is the OpenSSL object's address as a `usize` (`ctx_at` / `key_at` turn
  it into a pointer at each `unsafe` call): a raw-pointer field would make
  every constructor's result keep its arguments' loans (D-240, D-371).
  Constructors `errdefer x.deinit()` once the value exists; `deinit`
  destructures and frees (`EVP_CIPHER_CTX_free` / `EVP_PKEY_free`).
* **AES.** `aes.stream` feeds `EVP_CipherUpdate` in calls of at most
  2^30 bytes and requires each output count to equal its input (CFB8 and
  GCM are stream modes; in place allowed).  GCM re-initializes per message
  (cipher + direction, `SET_IVLEN` 12, key + nonce), feeds the AAD with a
  NULL output, and checks the tag in `EVP_CipherFinal_ex`; `open` wipes
  `out` with `ct.zero` on every `Err`.
* **RSA.** Buffers crossing the ABI are fixed stack arrays (keys are
  1024..4096 bits: 512-byte ciphertexts, a 2 KiB DER buffer) appended to
  the caller's `List(u8)` afterwards; `from_der` checks that `d2i_PUBKEY`
  consumed every byte, the key type and the size.
* **ct.** `eq` ORs XORs into one accumulator (no data-dependent branch:
  an -O2 IR check), `zero` is the `crypto.secure_zero` intrinsic
  (`sema.RUNTIME_INTRINSICS`, codegen above).
### Vendored dependencies and std.awslc (decision awslc-vendor)

`third_party/deps.toml` lists every vendored third-party source, one table per dependency: `version`, `url`,
`sha256` and an optional `build` hint (`"cmake"`, `"c-sources"`).  `./x deps fetch [NAME] [--link DIR]`
(tools/deps.py, stdlib only) downloads an archive once, **fails closed** on a sha256 mismatch (nothing is
unpacked), unpacks it to `~/.cache/charmi/deps/<name>-<sha256[:12]>/tree/` (`$CHARMI_DEPS_CACHE`) and prints the
tree's root (the archive's single top-level directory).  A tool names the dependency, never a path:
`deps.fetch(name, deps.manifest())`.  A package's `[build] c_sources` / `c_include` are relative to its
`charmi.toml`, so `./x deps fetch NAME --link DIR` makes `DIR` a symbolic link to the root (git-ignored);
`c_sources = ["DIR/x.c"]` then reaches the fetched tree.

aws-lc is the first entry and the only crypto library of Charmi.  `tools/awslc_build.py` builds `libcrypto.a`
with cmake and ninja (`BUILD_TESTING=OFF`, `DISABLE_GO=ON`; Perl optional, else the pregenerated assembly) against
the target's LLVM-libc into `<cache>/awslc-<version>-<arch>-<recipe>/` (`--host`: with the system compiler and C
library, `awslc-<version>-host-<recipe>/`), in the layout of an OpenSSL entry (`lib/libcrypto.a`,
`include/openssl/`) plus `lib/libssl.a` (std.crypto.tls), whose C++ is compiled `-fno-exceptions -fno-rtti` against
libc++'s headers and needs no C++ runtime.  OpenSSL itself is gone: aws-lc is the only TLS and crypto library.

The C++ runtime is a vendored entry too: `tools/libcxx_build.py` builds libc++, libc++abi and libunwind (static
only, compiler-rt, no localization or filesystem; `--profile llvm` turns localization on) from the pinned llvm-project commit's runtimes against the
target's LLVM-libc into `<cache>/libcxx-<commit12>-<arch>[-lto]-<recipe>/` (`lib/libc++.a`, `lib/libc++abi.a`,
`lib/libunwind.a`, `include/c++/v1/`); `--lto` makes the full-LTO (`-flto=full`) bitcode entry of the release
link.  It is what a static charmc (LLVM, clang and lld are C++) links; tests/unit/test_libcxx_build.py links a C++
program that throws and catches into a static executable with it.  charmc itself is fully static (CLAUDE.md, Fully
static): `tools/llvm_static_build.py` builds LLVM, clang and lld (`LLVM_ENABLE_PIC=OFF`, `LLVM_ENABLE_LIBCXX=ON`, the
X86, AArch64 and WebAssembly back ends, tools off) from the same pinned commit against the LLVM-libc entry (its
kernel headers too) and the `--profile llvm` libc++ entry, following https://libc.llvm.org/complete_runtimes_build.html,
into `<cache>/llvm-static-<commit12>-<arch>[-lto]-<recipe>/` (`bin/llvm-config`, `lib/*.a`, `include/`); its
tablegens and llvm-config are linked `-static -nostdlib` against those archives, so the toolchain is proven on the
build host.  `--lto` is the release's full-LTO entry.  `tools/llvm_config.py` takes its llvm-config on Linux:
`--link static` is charmc's `--link-arg=` words (the archives and libc++), `--link cc` adds LLVM-libc's start files
and archives for a clang driver link (the bootstrap's stage 1).  No Linux link is dynamic (there is no
`CHARMI_HOST_GLIBC_LINK` any more).  `std/awslc.charmi` is the raw, unsafe binding of every `openssl/*.h` declaration, generated by
`tools/gen_std_awslc.sh` with `charmc bindgen`; `std.crypto` is to hold the safe wrappers.  Tests:
tests/unit/test_awslc.py (known-answer tests and an in-memory TLS 1.3 handshake, client against server over a BIO
pair with a certificate made in the test, in the package tests/awslc; no `DT_NEEDED` and no `INTERP` in the
binary, which runs the handshake).

**Linking a vendored dependency (decision charmc-link-deps).**  A program that imports `std.awslc` (`@link("crypto")`),
`std.crypto`, `std.sqlite3` or `std.db.sqlite` (`@link("sqlite3")`) needs no flag: charmc links the static archive of
the dependency's cache entry for the current target, statically, on every target.  The entries live where the
LLVM-libc entries do, `<cache>` = `$CHARMI_LLVM_LIBC_CACHE`, else `$XDG_CACHE_HOME/charmc/llvm-libc`, else
`~/.cache/charmc/llvm-libc` (staticlink `cache_root`), and are found the same way: the newest complete entry
`<prefix>-<version>-<target>-<recipe>` (`staticlink.VENDORED`: `awslc-`, `sqlite-`, `blake2-`).  `<target>` is the architecture
of a `--static` link, whose entry must be built against the LLVM-libc in use (its `VERSION` names that recipe), or
`host` for a dynamic link on the host (`charmc run`, `charmc test`).  charmc adds `-L<entry>/lib` ahead of the system
directories, so `-lsqlite3` / `-lcrypto` take the static archive and the binary has no `NEEDED` entry for it.  A missing entry is F0202 with the one command that builds
it, e.g. `./x run -- uv run python tools/cdep_build.py sqlite --arch aarch64` or `tools/awslc_build.py --host`.  charmc
does not build it on demand: aws-lc needs cmake, ninja, the network once and minutes of CPU, which a compile must
not start unasked (the builders take the entry's lock, so concurrent builds are safe).  Cross builds work wherever
the target's LLVM-libc entry exists: aarch64 is built and run under qemu by tests/unit/test_vendored_link.py.

### Embedded vendored libraries (decision embed-vendored)

A release charmc carries the cache entries above for every target (x86_64-linux, aarch64-linux, aarch64-macos,
wasm32-wasi): `tools/embed_vendored.py pack OUT` packs the entries `make vendored-all` built (LLVM-libc, aws-lc, SQLite,
libc++, zlib/zstd; not charmc's own LLVM, the wasi-sdk or the seed) into `OUT/<target>/<entry>.cvp.<NNN>`, one zlib
stream per entry cut into 15 MiB chunks (`@embed_dir`'s 16 MiB file and 64 MiB call limits); `stage PACK...` copies
packs into `charmc/embedded-vendored/<target>/`, which `charmc/src/build/vendored_embed.charmi` embeds with one `@embed_dir`
each, and writes `MANIFEST.txt`, which keys the head build (scripts/chain_hash.py).  A dev build embeds the empty
directories.  When `staticlink.entries` finds no complete entry of a kind for an architecture, or `find_vendored` none
built against the LLVM-libc in use, the embedded ones are extracted into the cache as the builders write theirs
(tools/cache_entry.py): under `<entry>.lock`, into `<entry>.stage-<pid>`, renamed into place; a cache hit reads
nothing embedded.  Host entries are taken only from the host's own macOS pack.  `$CHARMI_VENDORED_PACK` names a pack
directory read instead of the embedded one (tests/charmc/test_embed_vendored.py).  The stream is DEFLATE (std.compress)
rather than zstd: std has no zstd decoder yet, and charmc links no C library for it.  The release workflow builds the
packs in a `vendored` job per build OS and stages all of them in every native build job.

#### Adding a static library: 3 steps

A C library built from plain sources (no configure step) needs no script of its own: `tools/cdep_build.py` builds
any `build = "c-sources"` entry of `third_party/deps.toml` against LLVM-libc for each Linux architecture, with the
system C library for `host`, and with the wasi-sdk for `wasm32`.  SQLite, BLAKE2, zlib and zstd are built this
way; aws-lc (cmake) and libc++ keep their builders.

1. **Pin it.**  `./x deps add NAME URL --license SPDX` downloads the release archive once, hashes it and appends
   `[NAME]` (`version` from the url, `url`, `sha256`, `license`, `build = "c-sources"`) to `third_party/deps.toml`.
   Fill in `sources` (globs in the unpacked tree), `include`, `headers`, `defines`, `targets` (`linux`, `macos`,
   `wasm32`), `std` (the raw module's name) and `confine` (the only directories that may import it); the keys are
   documented at the top of tools/cdep_build.py.  `./x run -- uv run python tools/cdep_build.py NAME --arch all`
   builds every entry; `make vendored` and `./x doctor` now build and list it too.
2. **Bind it.**  Write the module doc `tools/<std>_doc.txt` (unsafe, which safe module to use instead), then
   `./x deps bind NAME` writes `std/<std>.charmi` with `charmc bindgen` over `headers` (`@link("<lib>")`).
   tests/unit/test_vendored_libs.py checks every entry: the bindings exist and link their archive, and only the
   `confine` directories import them.
3. **Register and wrap it.**  Add one row to `VENDORED` in charmc/src/backend/staticlink.charmi (`lib`, `prefix: "NAME-"`,
   `builder: "tools/cdep_build.py NAME"`), so charmc finds the entry, adds its `lib` directory to the link and
   names the build command in its F0202; then write the safe API over the raw module (std.crypto.hash over
   `std.blake2_raw`) with known-answer tests.

#### Patching a vendored library

Any `third_party/deps.toml` entry may carry `patches = "third_party/patches/<name>/"` (or a list of directories):
git-format patches, `NNNN-topic.patch`, applied in order (each directory's files by name, the directories in list
order) with `git apply` to a copy of the pristine fetched tree before the build (tools/dep_patches.py).  Every
patch's name and contents are part of the entry's recipe hash, so a changed patch makes a new cache entry; an entry
with no patches keeps the key it had.  A patch that does not apply stops the build, naming the patch and the
upstream version (`0003-x.patch does not apply to llvm 24.0.0git (c42928e0fdd9)`); rebase it as below.

1. `./x deps patch NAME` makes `build/deps-patch/NAME/`, a git checkout of the pristine tree (commit `upstream`)
   with one commit per patch, and prints it.  An open checkout is kept, edits and all.
2. Edit there and commit, one commit per patch (`git rebase -i upstream` to reorder, squash or reword).
3. `./x deps patch NAME --save` writes the commits after `upstream` back as the patch files (`git format-patch
   --zero-commit --no-signature --no-numbered`, replacing the old `*.patch`; other files such as a README stay)
   and adds `patches = "third_party/patches/NAME/"` to an entry that had none.  The next build applies them.

LLVM-libc, libc++ and charmc's static LLVM (`[llvm-libc]`, `[libcxx]`, `[llvm-static]`) are regular entries built
from the `[llvm]` tree (`source = "llvm"`) by a hook script (`build = "cmake-runtimes"`, `hook = "tools/*_build.py"`;
`./x deps build NAME --arch A` runs it); the hook's `pristine_source()` is the tree `deps patch` opens.
LLVM-libc's series is `third_party/patches/llvm-libc/` (its README: what each patch adds, upstream status).


### std.llvm: the LLVM-C API for the self-hosted compiler (phase 8a, D-470..D-480)

* **Modules.**  `std.llvm` (std/llvm.charmi: `init`, `set_fatal_hook`; `pub import`s the three below) and the
  package std/llvm/: `std.llvm.c` (raw bindings, generated, `pub(package)`), `std.llvm.heavy` (hand-declared
  calls with `@stack_hint(2097152)`, D-476), `std.llvm.ir` (`Context`, `MemoryBuffer`, `Module`, `Builder`, the
  free views `Type` / `Function` / `Value` / `Block`, `parse_ir`, `LlvmError`), `std.llvm.target`
  (`TargetMachine`, `OptLevel`, `emit` -> `Emitted`, `host_cpu`, `default_triple`) and `std.llvm.passes`
  (`PassBuilderOptions`, `pipeline`, `run`, `run_passes`).
* **Ownership and disposers.**  Every owner is linear, `DISPOSABLE`, released by `deinit`; `Module` and `Builder`
  are linear views of `&Context`.  Handles are stored as `usize` addresses (D-371, D-474).  LLVM strings are copied
  into `str.String` and freed at once with their own disposer (`LLVMDisposeMessage`, `LLVMDisposeErrorMessage`,
  `LLVMDisposeMemoryBuffer`; the table at the top of ir.charmi).  Error text goes to the caller's `&mut String`,
  except `parse_ir`'s, which the context keeps (`take_message`).
* **The handler.**  Each context's boxed `Sink` receives LLVM's diagnostics (`diag_handler`, a C entry) as raw
  records in a buffer of C's `realloc` (no `Allocator` is called from the C entry, so no program allocator counts
  toward its 64 KiB, D-480); `target.emit` drains it with the context's allocator: remarks dropped, frame-size
  warnings into `frames` (`ir.frame_report` = charmi0's FRAME_SIZE_RE), the rest as lines (D-475).
* **No crash from safe code** (D-480).  `emit` and `run_passes` verify the module first (`VerifyFailed`), since
  LLVM's code generator and passes assume valid IR; `Module.set_data_layout` checks the string with LLVM's IR
  parser (`target datalayout = "..."` in a scratch module) before `LLVMSetDataLayout`, which aborts on a bad one;
  `MemoryBuffer` hands out no view of its bytes (`to_list` copies).  LLVM's fatal-error path ends the process
  with `abort()` (SIGABRT), after the hook.
* **init.**  Once per process under std.heap's `llvm_init_words` lock: X86 + AArch64 initializers, the options
  `-no-x86-call-frame-opt -vectorize-slp=false`, the default fatal handler (D-472, D-477).
* **Linking.**  No `@link`: `tools/llvm_config.py --link static|dynamic` prints the `--link-arg=` words (D-473).
  `charmc test std` leaves std.llvm out (`testrun.without_std_llvm`); its tests are the package tests/llvm and
  tests/unit/test_std_llvm.py, run by ci.sh's `llvm` stage (tools/ci_llvm.sh, D-479).
* **Regeneration.**  `tools/gen_std_llvm.sh [OUT]` rewrites std/llvm/c.charmi from std/llvm/llvm_c.h and the pinned
  LLVM's headers; `RegenTests` fails when the file is stale.

### std.simd, std.arch, std.target, std.hint (phase 5.3, D-324..D-328)

std/target.charmi (`arch`, `os`, `cpu`, `has_feature`, ...), std/arch.charmi
(`cpu_has`; `pub import`s `arch.x86` and `arch.aarch64`, whose intrinsics
carry `@target_features`), std/hint.charmi and std/simd.charmi.  The
intrinsics are sema `TYPED_INTRINSICS`; their compile-time folds live in
comptime.py (`ev_arch_intrinsic`) over simdfold.py.  The comptime
interpreter's vectors: `comptime.VVector(ty, lanes)` (immutable; `ev_vector_op`,
`vector_load` / `vector_store`; images in `value_bytes` / `bytes_value`
with bit-packed masks) and charmi0/simdfold.py (`lane_op`, `reduce`,
`shuffle`, `overflows`, `div_ok`, `try_lane`, `pshufb`, `tbl1`,
`crc_step`), which reuses mathfold.py's scalar rules.

### std.str (phase 5e, D-247)

* `std/str.charmi` (`std.str`: `Str`, `String`, `StrBuf(N)`, `CharError`,
  the iterators, `fmt`, `Format` and the forwarders), `std/str/utf8.charmi`
  (validation, `decode`, `encode`, `lossy`), `std/str/num.charmi` (integer
  and float text), `std/str/parse.charmi` (integer / float / bool parsing,
  ASCII helpers), `std/str/format.charmi` (fmt's machinery).
* The UTF-8 invariant: `Str.b` and `String.bytes` are private, and every
  path that sets them validates (`from_utf8`, `from_list`, `lit` at
  compile time) or appends whole encoded scalars / other `Str`s.
* No P-obligations and no `extern`; `unsafe` only for fmt's comptime cell
  writes (the float bit casts are the safe `x.bit_cast(U)`, D-268): every byte is read through `.get(i) ??`
  / `.slice(a, b) ??`, divisors are proven nonzero by an explicit range
  test, wrapping operators carry a comment proving their bound, and
  `String` grows through `List(u8)`'s API (tests/unit/test_std_str.py
  greps for `extern`, `printf`, `@bit_cast` and `unsafe`).
* `Map` / `Set` borrowed-key methods live in std/collections (`find_str`
  is the probe loop comparing with `String.eql_str`), guarded by
  `K != str.String` (C0005); `Map.take_slot` moves an entry out of a found
  slot, so `Set.remove` / `remove_str` return a key that borrows nothing
  of the lookup key (D-252).
* Floats (D-251): `std/str/num.charmi`'s `Decimal` (an exact
  800-digit decimal; shifts by powers of two, half-even rounding,
  `round_shortest`) formats, and `std/str/parse.charmi`'s `parse_bits` /
  `float_bits` parse with it; the only run-time `unsafe` of std/str are the
  float bit casts there.  std.testing renders floats with `std.str.num`.
* `fmt` (D-252, D-253, D-293): the macro (std/str.charmi; `comptime args:
  ..Ast(.Expr)`, three statements, as it is instantiated per call) quotes
  `{ let args = TUP  comptime if not format.check(F, @type_of(args)) {
  @compile_error(format.why(..)) }  format.Formatted(F,
  @type_of(args)).new(args) }`, TUP `( $( $args, )* )` or `{}` for no
  argument.
  `std/str/format.charmi` holds `parsed(f)` (no template: one pass,
  `parse_into`, memoized per string because its result holds a `type`;
  the layout `[]Slot`, the text pieces, the placeholder columns and the
  first error), `check(F, A) bool` (`comptime { verdict(F, A).0 == 0 }`;
  `verdict(f, A)` is one instance per argument types, memoized per
  string: `check_codes` over the layout and `codes_of(A)`), `why` (the
  message, comptime-only cell writes), and `Formatted(F, A)` -- one type
  per string, with thin members: `write_to`, `len` and `append_to` call
  `write_shaped(A, SHAPE, &args, TEXTS, W, w)`, one instance per layout
  (`Slot`s carry the spec without its column) and argument types, shared
  by every string with that layout; text pieces are read from the
  per-string `TEXTS` at run time.  Every writer takes `comptime W: type,
  w: &mut W` (`w.write_all(b)`): at run time `W` is `Out` (a `dyn
  io.Writer` -- the caller's or a `Counter`'s), so one set of instances
  serves `write_to`, `len` and padding, and `StringSink` (a `&mut String`,
  no `Writer`) for `append_to` / `to_string`, whose user `format`
  arguments write to a `dyn io.Writer` over `FmtSink`, which reaches the
  string only through the sealed `dyn Appender` (D-254); `Formatted.text()` (comptime-only)
  runs them with `Counter` and `CtText` (a `@comptime_alloc` block), as
  no `dyn` view exists at compile time.  Every `comptime if` there that
  returns has an `else` (code after a taken branch is still checked for
  that `T`).


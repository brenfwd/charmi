# Allocators

Spec: 5.4.  Library: `std.mem` (`RawAllocator`, `Allocator`, `Box`), `std.heap` (`Arena`, `Gpa`, `FixedBuffer`, the
process allocator).

## The rule

- `RawAllocator` is an interface: a safe `alloc_bytes(size, align)` returning `AllocError!*mut u8`, and unsafe
  `free_bytes`, `resize_bytes` (in place, default `false`) and `remap_bytes` (a moving resize, default `None`).  A bad
  alignment, a size above `isize.MAX` or an overflow is `OutOfMemory`, never a crash.
- `Allocator` is a free, copyable view: a `dyn &RawAllocator` plus a layer depth.  It borrows the allocator it views, so
  `deinit` or `reset` while a view, or a `Box` made from it, is live is `L0104` / `B0002`.
- **Allocation failure is always a value.**  Every allocating function returns `AllocError!T` (or the hand-back form
  `(AllocError, T)!R`).  Std has no exit-on-OOM tier.
- **Every std type that allocates takes its `Allocator` when created**, stores it in a read-only `pub alloc` field, and
  allocates and frees only through it.  Holding `&owner` grants the right to allocate from it, never to free.
- A method that takes ownership has a plain form (only for a disposable value; it disposes what it cannot store) and a
  `try_` form that hands the value back.
- `Allocator.of(r)` is `unsafe`: its caller promises that every `Ok(p)` of `r.alloc_bytes` is a fresh block of the size
  and alignment asked for.  Implementing `RawAllocator` and calling `alloc_bytes` stay safe.
- `Allocator.realloc` tries `resize_bytes`, then `remap_bytes`, then allocate, copy and free.  `List` and `Deque`
  growth goes through it.
- **Layers** (`Arena`, `Gpa` over a backing) take their backing's depth + 1; `init` fails with `OutOfMemory` over a
  backing already 15 deep.  Layers call their backing inside `unsafe { }`, so the view call graph is not a cycle.
- Across threads: `Allocator` is `@send(true) @sync(true)` and a `RawAllocator` reachable from two threads must be
  thread-safe.  `Arena`, `FixedBuffer` and a user `Gpa` are not `Sync`; their views borrow them, `spawn` refuses
  closures holding loans, and a `Scope` refuses loans of non-`Sync` owners.  A spawned thread allocates from
  `heap.page()` (stateless) or from a `Gpa` it makes itself.

## Why

- **A view, not a bare context pointer.**  A loan-free pointer would let `arena.deinit()` free memory that a live copy
  still hands out.  Making the view borrow its allocator puts the lifetime in the borrow checker.
- **`Allocator.of` is unsafe** because `Box`, `Arena` and `Gpa` write through whatever `alloc_bytes` returns.  A
  `RawAllocator` in safe code returning `mem.dangling(u8)` made `Box(u64).new` write to address 1, and one returning
  the same cell twice gave two aliasing boxes: undefined behavior from safe code.  The unsafe call also closes the
  depth bypass: re-viewing a layer at depth 0 to stack more than 15 needs `unsafe`, whose caller takes over the bound.
  std's own depth-0 allocators use a `pub(package)` constructor.
- **Failure as a value** keeps every container usable with a `FixedBuffer`, makes failure injection possible in tests,
  and means a library never decides to exit.
- **The depth bound is measured, not a guess.**  14 unchecked layers fit in the 4096-byte stack bound (about 288 bytes
  a layer at `-O0`, 56 at `-O2`); a unit test fails when a new local in `Arena.alloc_bytes` or `gpa_alloc` breaks the
  budget, and the fix is to shrink another frame.
- **`remap_bytes` is a default method**, not a second interface: every existing allocator keeps compiling and an
  allocator implements only what it can do better.  The platform allocator implements it with C's `realloc`; the
  `Gpa` keeps the default because its blocks live in its own slabs and a copy is what it would do.
- **The process allocator is the platform's `malloc`** (`env.allocator()`, `heap.process()`), unless the build has
  `--leak-check`, which makes it the process `Gpa`.  The choice is compile-time (`heap.leak_checked` is folded by sema),
  so nothing runs before `main`.  NULL is `OutOfMemory`.  `free_sized` is used when the target's `<stdlib.h>` declares
  it; nothing is hard-coded per libc.  Static builds get LLVM-libc's Scudo (or the `Gpa` with `--c-malloc=charmi`).
- **charmc compiles with the process allocator, not one arena.**  An arena frees only its last block, so every
  per-function checker's scratch stayed live: `charmc check` of its own sources peaked at 6.1 GB, and the self-check
  with the process allocator at 1.27 GB.
- **The `Gpa` is the correctness allocator.**  A freed small block is filled with `0xdd`; a header or tag magic is
  checked before a free trusts it, and a bad free is counted and ignored.  `Gpa.deinit` reports leaks from counters, and
  `peak_bytes` is exact across threads by credit accounting.  It keeps 16 per-thread heaps of 192 bytes: one lock per
  size class plus shared byte counters was slower than a single lock under 8 threads (86% of the time on one cache
  line), and 128-byte heap records still shared prefetch pairs.
- **A 16-byte tag per block, not a 64-byte header.**  With the header, 200,000 live 16-byte blocks peaked at 24.6 MiB
  against 7.6 (glibc) and 6.4 (Scudo); with the tag, 6.3 MiB.  The tag holds a magic, its offset in the slab, the
  alignment, heap and class; `free` needs only the pointer.  Slabs keep their own free slots (the mimalloc shape), so
  an empty slab leaves its lists in O(1).
- **Dynamic builds keep the platform's `malloc`.**  Interposing needs `RTLD_DEEPBIND` and preloads, and macOS differs;
  no user needs C leak counts there.

## Alternatives rejected

- **A default heap reachable without `Env`.**  A global allocator again: it races on a single-threaded `Gpa` from
  `@export` C threads, exits on a `FixedBuffer` push, and cannot be failure-injected.
- **An implicit `using` allocator token.**  A language slice of 6-10 hours with invisible arguments, picked up by macros
  by type, storable, and able to call libc `exit`.
- **A `WrongAllocator` error.**  Not needed: every allocating type stores its allocator and frees through it.
- **An unsafe impl or an unsafe interface** to carry `RawAllocator`'s contract.  It would be a new language feature;
  an unsafe `Allocator.of` is the simplest rule.

## What would change the answer

- Speculative: a language-level implicit-context feature that stays visible in signatures and is not storable would
  reopen the `using` token.
- Speculative: a user with C-level leak-count needs under dynamic linking would reopen interposing.

See also: `ownership-and-linearity.md`, `borrowing.md` (a view borrows its owner), `fibers.md`.

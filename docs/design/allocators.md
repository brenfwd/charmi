# Allocators

Spec: 5.4 (allocators), 6.3.  Library: `std.mem` (`RawAllocator`, `Allocator`), `std.heap` (`Gpa`, `Arena`,
`FixedBuffer`, the process allocator).

## The rule

`RawAllocator` is an interface with `alloc_bytes(size, align)`, `free_bytes` and an optional in-place
`resize_bytes` (default `false`).  `Allocator` is a copyable *view*: a `dyn &RawAllocator` plus a layer `depth`.
There is no global allocator and no implicit one:

- Every std type that allocates takes its `Allocator` when it is created, stores it, and allocates and frees only
  through it.  Holding `&owner` conveys authority to allocate from it, never to free.
- Allocation failure is always a value (`AllocError.OutOfMemory`); std has no exit-on-OOM tier.  A function that
  allocates returns `AllocError!T`, or hands a value it could not store back as `(AllocError, T)!R` (an error enum with an `OutOfMemory` variant also
  qualifies).
- A method that takes ownership has a plain form (only for a disposable value) and a `try_` form that hands the
  value back.
- An `Allocator` borrows the allocator it views, so `deinit` or `reset` while the view (or a `Box` from it) is live
  is a borrow or linearity error.  Raw `free`, `resize` and `realloc` are `unsafe`.
- `Allocator.of(r)`, which wraps a user `RawAllocator`, is `unsafe`: Charmi code writes through what `alloc_bytes`
  returns, so a safe allocator that returned a dangling pointer, or one cell twice, would give undefined behaviour
  from safe code.  The `// SAFETY:` contract is that every `Ok(p)` is a fresh block of the requested size and
  alignment that nothing else uses until freed, and that `r` is no std.heap layer (or the caller bounds the chain
  itself).  This also closes the way around the 15-layer bound: re-viewing an `Arena` or `Gpa` at depth 0.
- Allocators are thread-safe by contract: `Allocator` is `@send(true) @sync(true)`, and a `RawAllocator` must be
  thread-safe if two threads can reach it.  Soundness comes from loans: `Arena`, `FixedBuffer` and a user `Gpa` are
  not `Sync`, their views borrow them, and `spawn` refuses closures holding loans (a `Scope` refuses loans of non-`Sync` owners).  `Env` is `@sync(true)`,
  but `env.allocator()` and every container made from it borrow `env`, so they never enter a plain `spawn`.  A spawned thread allocates from
  the stateless page allocator or from a `Gpa` it makes itself.
- Allocators layer (an `Arena` over a `Gpa` over a page allocator).  Layers call their backing inside `unsafe`, so
  the call graph does not see a stack-depth cycle; the bound is `depth`: a layer's depth is its backing's plus one,
  and `init` fails with `OutOfMemory` over a backing already 15 deep.  Measured, 14 unchecked layers fit in the
  4096 B P0202 budget (288 B per layer at `-O0`, 64 B of slack).

## The default heap

`env.allocator()` (and the test runner's allocator) is the platform C allocator: `malloc`, or `posix_memalign` for
an alignment above the target's `max_align_t`; `free_sized` where the target's headers declare it, else `free`
(a `posix_memalign` block always takes plain `free`).
NULL is `OutOfMemory`, never an abort.  Statically it is LLVM-libc's allocator (or std's own with
`--c-malloc=charmi`).  Which C functions exist is probed from the target's headers, not hard-coded per libc.  The
choice is made at compile time, so nothing runs before `main`.  `resize_bytes` is true only for an unchanged size
(a sized free must name the size `malloc` was given), so `realloc` copies; a moving `remap` was added later for the
platform allocator (`realloc`).

With `--leak-check` the process allocator is std's `Gpa`, the correctness allocator:

- Exact live accounting; `Gpa.deinit` reports leaks.  The test runner fails a test that returns `Ok` with live
  blocks (`leaked N allocations`); a failed test reports its error, not its leaks.
- 16 per-thread heaps (one lock each) with a size class per slab, so threads rarely share a lock or cache line.  A
  first design (a lock per class plus shared atomic counters) was slower than one global lock under 8 threads:
  profiling put 86% of the time on one counter's cache line.  `peak_bytes` is exact with several threads by
  crediting per heap.
- A block carries a 16-byte tag (magic, slab offset, alignment, heap, class, requested size) instead of a 64-byte
  header; `free` needs only the pointer.  200,000 live 16-byte blocks peaked at 24.6 MiB with the old header and
  6.3 MiB with the tag (glibc 7.6, Scudo 6.4).  Slabs keep their own free slots; leaks are counted, not walked.
- Freed bytes are poisoned.  A slab that empties goes back to its backing except one kept per heap and class, so an
  alloc/free loop maps nothing while bulk frees return memory.
- A bad free is counted and ignored on a best-effort basis; a double free into a slab already given back faults
  instead of being counted.

## Why

- A default heap without `Env` is a global again: it races on a single-threaded `Gpa` from C threads, exits when a
  `FixedBuffer` fills, and cannot be failure-injected.
- Making the view borrow its allocator turns "freed the arena while a copy of the view is live" into a compile error
  rather than a dangling pointer.
- The platform allocator is the default; the exact-bookkeeping `Gpa` is selected by `--leak-check`.  The per-thread
  heaps exist because the first process `Gpa` was much slower than the C allocators under 8 threads.

## Alternatives rejected

- **A default heap reachable without `Env`.**  A global again: racy before threads are supported, exits on a full
  `FixedBuffer`, cannot be failure-injected.
- **An implicit `using` allocator token.**  A large language slice that adds invisible arguments, is picked up by
  macros by type, can be stored, and would call libc `exit` on failure.
- **A loan-free context pointer in `Allocator`.**  `arena.deinit()` could free memory a live copy still hands out.
- **A safe `Allocator.of`.**  Safe code could cause undefined behaviour (see above).
- **A lock per size class with shared counters for the leak-check heap.**  Measured slower than one lock.
- **Keeping every empty slab.**  Keeps the RSS after a bulk free.

## Consequences

- Every allocating API carries an `Allocator` parameter and an error; this is the main ergonomic cost, paid for the
  properties above.
- Layers are bounded at 15 deep, and a layer's frame size matters: a new local in `Arena.alloc_bytes` or the Gpa's
  alloc path can break the 4 KiB budget and must shrink another frame instead.

## What would change the answer

Interposing the C allocator in dynamic builds stays rejected (`RTLD_DEEPBIND`, preloads and macOS make it
unreliable) unless those reasons change; the small-block overhead that was its other open point is now met.

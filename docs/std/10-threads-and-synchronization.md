## Threads and synchronization

`import std.thread` starts threads.

* `thread.spawn(alloc, stack_size, fn |x| () R { .. })` runs the closure on
  a new thread with its own stack and gives `(SpawnError, F)!JoinHandle(R)`:
  a failed spawn hands the closure back unrun, so it can run inline.  The
  closure must be `Send` (C0005): it owns what it captures, and it may hold
  no loan -- no `&` / `&mut` borrow of the caller's stack, nor a container
  made from `env.allocator()` or an `Arena` (one made from `heap.page()`
  borrows nothing and may move in).  Its result holds no reference.  `stack_size` is a
  constant, and the closure's deepest call must fit it (P0202, as for
  `main`).  `JoinHandle(R)` is linear: `h.join()` waits and gives the `R`.
* `spawn_or_defer` (on `thread`, `Scope`, `fiber` and `Scheduler`, the same
  arguments as `spawn`) never fails: it gives a linear `thread.Task(H, F)`
  whose `join()` waits for the thread, or, when none could start, runs the
  kept closure on the joining thread.  `let t = sc.spawn_or_defer(STACK,
  fn |&cfg| () R { .. })` ... `let r = t.join()` replaces `match h { Ok(h)
  => h.join(), Err((_, var f)) => f() }`.  `join()` is the whole API of a
  `Task` (not a future).  Use `spawn` where a failed spawn must be seen, or
  where the closure must not wait for `join()`: tasks that wait on each
  other, or on a later spawn, would run one after the other, or block.
* `thread.scope(alloc, fn |&data, &total| (g) { .. })` runs the body, then
  waits for every thread it started with `g.spawn(fn |part, &total| () {
  .. })`: the common way to run threads that borrow.  `spawn` cannot fail
  (a thread that cannot start runs on the caller), the stack is
  `thread.GROUP_STACK` (1 MiB; `g.spawn_sized(stack_size, f)` for another),
  and the body's result is the call's.  What a thread borrows stays
  borrowed until the scope ends (B0002), and a thread cannot borrow a local
  of the body (B0101).  `g.cancel()` sets the scope's `sync.Cancel` signal,
  which the threads watch through `let stop = g.cancel_signal()`
  (`stop.is_cancelled()`, `stop.wait()`, `while stop.sleep(d) { .. }`, a
  `select` arm); the scope still waits for them.  A scope's thread may
  capture `g` and start more threads in it.  A scope's thread returns
  `void`: collect results in an `Atomic`, a `Mutex` or a channel (or use
  `Scope.spawn`, whose handle's `join()` gives the result).  A thread is
  checked by the captures it takes: the body may capture an allocator for
  its own use, but a thread that captures one (it may view a non-`Sync`
  `Arena`) is refused (C0005: allocate in the thread from `heap.page()`).
  `for x in &mut xs { g.spawn(fn |x| () { .. }) }` gives each thread its
  own element.
* `thread.try_scope(E, alloc, fn |paths, &total| (g) { .. })` is `scope` for
  threads that can fail: `g.spawn(fn |p, &total| () { use(fetch(p)?) })`
  takes a closure returning `E!T` (its `?` errors convert to `E`) or `void`.
  The first error cancels the scope (`g.cancel_signal()` fires) and is the
  call's result once every thread has ended; else the body's result as an
  `E!T` (a body using `?` gives its own).  `E` is free: later errors are
  dropped ([by example 61](../by-example/61-fallible-scopes.md)).
* `thread.Scope.init(alloc)` makes a linear scope (the lower level); `s.spawn(stack_size,
  closure)` starts a scoped thread whose closure may borrow from the
  enclosing stack (`&x` needs `x` `Sync`, `&mut x` needs it `Send`), and its
  `ScopedHandle(R)` keeps those borrows alive until `join`.  Join every
  handle, then `s.close()`.
* `thread.Pool.init(alloc)` (every core) / `Pool.init_threads(alloc, n)` starts `n - 1` workers once and parks
  them; `pool.deinit()` joins them (the pool is linear: `defer let pool = ..`).  Its loops (`for_each`,
  `for_each_mut`, `chunks`, `chunks_mut`, `for_each_entry_mut`, `map`, `parallel_for`) and
  `pool.scope(fn |..| (s) { s.spawn(..) })` / `pool.try_scope(E, ..)` hand tasks to the parked workers and wait
  for them, starting no thread: a 20 Hz tick that fans out every phase pays no thread creation.  `s` is a `Group`,
  so cancellation and borrowing are `thread.scope`'s; a task may spawn into its scope or open a nested one, and a
  waiting scope runs queued tasks itself.  A `spawn_sized` task bigger than `GROUP_STACK` gets its own thread.
  `pool.threads_started()` counts the threads the pool created.  The one-call forms (`thread.par_map`, ...) make a
  pool per call; keep a `Pool` for repeated work.  Protocol: specs/tla/sync/PoolScope.tla.
* `thread.available_parallelism()` (on Linux the processors the thread may run on, so `taskset` and a container's cpuset count) and `thread.yield_now()`.
* Collections and threads: `List`, `Map`, `Set`, `Deque`, `Slab`, `PriorityQueue` are `Send` / `Sync` exactly when
  their elements (and keys) are, so a pool task may capture `&m` of a shared map.  Disjoint mutable parts:
  `pool.for_each_entry_mut(&mut m, fn (k, v) { .. })` (each entry's value to one task; keys and shape fixed),
  `pool.chunks_mut(xs, size, fn (chunk) { .. })`, `list.split_at_mut(i)` and `mem.split_at_mut(xs, i)`
  (`?([]mut T, []mut T)`, None past the end); one-call forms `thread.par_chunks_mut`, `thread.par_for_each_entry_mut`.
  A pool closure may not keep a parameter past the call: a `&mut` capture, or a captured lock or channel holding
  borrows, is C0005.  A collection's `Allocator` crosses threads by its loan.
* `Mutex(T)` and `RwLock(T)` are disposable when `T` is (`DISPOSABLE = true`) or has a `deinit(self: Self) void`
  and no `DISPOSABLE`: `deinit` releases the value, so a struct holding one gets the derived `deinit` (spec 4.9).
  An explicit `DISPOSABLE = false` in `T` still refuses; take the value with `into_inner()`.

`Send` and `Sync` are not written on a type: the compiler computes them
from its fields (raw pointers and `dyn` views are neither; a linear type of
yours is `Sync` when its fields are, a linear std type only by its declaration), and `T.send` / `T.sync` read them at compile time.  A type that
must stay on one thread is marked `@not_send`.  std types document theirs:
`String`, `List(T)` (if `T` is), `Box(T)`, the sockets and files are
`Send`; `Env` and `mem.Allocator` are `Sync`, so threads can share
`env.allocator()`; a `heap.FixedBuffer` is neither.

`import std.sync` has the primitives:

* `Atomic(T)` for integers up to 64 bits and `bool` (linear: `defer a.deinit()`): `load`, `store`,
  `swap`, `compare_exchange` (`T!T`), `fetch_add` / `sub` / `and` / `or` /
  `xor` / `max` / `min`, each with a constant `Ordering` (`.Relaxed`,
  `.Acquire`, `.Release`, `.AcqRel`, `.SeqCst`); `sync.fence(order)`.
* `Mutex(T)`: `lock()` gives a linear `MutexGuard(T)` (`get`, `get_mut`,
  `unlock`); `try_lock()` an `?MutexGuard(T)`; `m.with(f)` runs the closure
  `f` on `&mut T` under the lock and returns its result (`f` may capture).  For a longer critical section write `var g =
  m.lock()` then
  `defer g.unlock()`.  On a fiber, `fiber.with_lock(T, &m, f)` waits
  as `fiber.lock` does, letting other fibers run:

  ```charmi
  let stats = Mutex(Stats).init(Stats { total: 0 })
  defer stats.deinit()
  let n: u64 = 5                             // `|n|` captures this local
  let total = stats.with(fn |n| (s) {
      s.total = s.total +% n
      s.total
  })
  ```
* `RwLock(T)`: `read()` / `write()` (and `try_` forms) give linear read and
  write guards; waiting writers go before new readers.
* `Channel(T)`: a bounded queue made with `Channel(T).init(alloc, cap)?`.
  `sender()` gives copyable `Sender(T)`s (`send` blocks while full,
  `try_send`, `send_timeout`; a refused value comes back with its error),
  `receiver()` the one linear `Receiver(T)` (`recv`, `try_recv`,
  `recv_timeout`, `close`); `let (tx, var rx) = ch.split()` takes both at
  once (a second `split` gets a receiver closed from the start, never a
  panic).  The usual start:

  ```charmi
  var ch = Channel(Job).init(alloc, 64)?
  defer ch.deinit()
  let (tx, var rx) = ch.split()
  defer rx.close()
  ```  `seal()` ends sending: the receiver gets the
  values left, then `Closed`.  Senders and the receiver borrow the
  channel, so in v1 the threads that share one run in a `thread.Scope` (or
  the channel lives in a `Box` that outlives them).
* `Shared(T)`: an immutable `T` shared by counted handles, on one thread
  or many (Rust's `Arc`).  `Shared(T).init(alloc, x)?` makes the
  first handle (`try_init` hands `x` back on failure), `h.get()` gives `&T`,
  `h.clone()` one more handle to the same value (no copy, cannot fail),
  `h.strong_count()` the number of handles.  Each handle is linear and released
  by `h.deinit()` (or `h.deinit_with(f)` when `T` is not disposable, such as
  `Shared(Channel(linear T))`); the last one destroys the value (`mem.dispose`)
  or passes it to `f` and frees the block, or `h.into_inner()` gives it back
  (`None` while other handles live).  There is no mutable access: share a `Shared(Mutex(T))` to write.
  No `Shared`, `Tx` or `Rx` may hold a `thread.ScopedHandle` (C0005):
  a cycle through a `Mutex` would leak it; join the thread and share its result.
  `Send` and `Sync` iff `T` is both, so a `Shared(List(u8))` made from
  `heap.page()` moves into `thread.spawn` closures: encode a message once,
  `clone()` it per receiver, and each receiver releases its handle.
  Threads of a `thread.Scope` and fibers can borrow `&x` instead; a
  `Shared` is for detached threads and values that outlive their maker.
  A failed spawn hands the closure (and the handle in it) back:
  `Err((_, f)) => { let _ = f() }` runs the work inline, releasing it.

  ```charmi
  let msg = Shared(List(u8)).init(heap.page(), encoded)?
  errdefer msg.deinit()
  let mine = msg.clone()
  match thread.spawn(heap.page(), 64 * 1024, fn |mine| () usize {
      let n = mine.get().len()
      mine.deinit()
      n
  }) {
      Ok(j) => { let _ = j.join() },
      Err((_, f)) => { let _ = f() },
  }
  msg.deinit()
  ```
* `Watch(T)`: the latest value of a copyable `T` that any number of fibers
  and threads wait on for a change (Go's `sync.Cond` with the value, Tokio's
  `watch`).  `Watch(T).init(x)`; `w.set(x)`, `w.update(f)` (in place, under
  its lock), `w.touch()` (a change with no new value) wake every waiter;
  `w.get()`, `w.version()`, `w.seal()` (the end, as a channel's).  A waiter is a copyable view,
  `var sub = w.subscribe()`: `sub.recv()` waits for a change made since it
  last looked and gives the newest value, so changes made while it was busy
  wake it once (it never queues); `try_recv`, `recv_timeout`, `recv_until`,
  `sub.get()` (a look that does not count as seen), `sub.has_changed()`,
  `for v in &mut sub` until `seal`.  A view is a `select` arm:
  `let v = sub.recv() => ..`, `sub.closed() => ..`.  `Notify` is the same
  with no value: `n.notify()` wakes every `n.subscribe()` view (a database
  commit: `sqlite.Conn.commits()`).

  ```charmi
  var count = Watch(u64).init(0)
  defer count.deinit()
  var sub = count.subscribe()
  count.set(1)                       // any fiber or thread
  count.update(fn (n: &mut u64) { *n +%= 1 })
  let now = sub.recv()?              // 2: both changes, one wake-up
  ```

  A server's SSE stream waits on one with `sse.wait(&mut sub)`, which also
  ends at once on shutdown ([HTTP](29-http.md)).
* `Cancel`: a free, copyable "stop now" signal for any number of fibers and
  threads, a view of a `Channel(u8)` that is only sealed: `Cancel.from(&ch)`,
  `c.cancel()`, `c.is_cancelled()`, `c.wait()`, `while c.sleep(d) { .. }`
  (false at once on cancel), a lone `c.closed() => ..` arm in a `select` (it
  waits for the cancel and takes no value), and
  `c.wait_change(&mut sub)` (a watch's next value, or `WaitError.Cancelled`).
  std.http's shutdown signal (`req.stop()`, `http.Stop`) is one.

The locks sleep through std.sys's `futex_wait` / `futex_wake`: on Linux a
parking lot of POSIX mutexes and condition variables (no raw system call), on macOS its address waits;
the process allocator behind `env.allocator()` is thread-safe (the
platform's `malloc`, or under `--leak-check` a Gpa with one heap and lock
per thread, up to 16), so every thread may allocate from it.  See examples/37_threads.charmi and
examples/38_sync_channel.charmi; `Watch` with many waiters and in a `select`:
tests/run/sync_watch.charmi.


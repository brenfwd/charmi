# 27. Threads, Atomic and Mutex

`std.thread` runs code in parallel. `thread.scope` runs a body whose threads may borrow from the current stack
frame; every one of them is joined before the call returns. `std.sync` has `Atomic`, `Mutex`, `RwLock` and `Channel`.

```charmi
import std.io
import std.sync.Atomic
import std.sync.Mutex
import std.thread

fn sum(xs: []u32) u64 {
    var s: u64 = 0
    for x in xs { s +%= x as u64 }
    s
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    var data: [100]u32 = [0u32] ** 100
    for (i, x) in (&mut data).enumerate() { *x = i.truncate(u32) +% 1 }

    let total = Atomic(u64).init(0)
    let log = Mutex(u32).init(0)  // how many threads finished
    thread.scope(env.allocator(), fn |&data, &total, &log| (g) {  // its threads may borrow from this frame
        for q in 0usize..4 {
            let part = data.slice(q * 25, q * 25 + 25) ?? break
            g.spawn(fn |part, &total, &log| () {  // the thread's result is the body's: `void`
                _ = total.fetch_add(sum(part), .Relaxed)
                log.with(fn (n) { *n +%= 1 })  // runs under the lock
            })
        }
    })  // every thread is joined here
    out.println("{} threads summed 1..100: {}", log.into_inner(), total.into_inner())?
    Ok()
}
```

```console
$ charmi run 27-threads.charmi
4 threads summed 1..100: 5050
```

- `g.spawn(closure)` starts a thread of the scope; it cannot fail: a thread that cannot start runs here and now.
  What a thread borrows stays borrowed until the scope ends, so the body cannot change `data` meanwhile (B0002),
  and a thread cannot borrow a local of the body, which is gone before the scope waits (B0101).
- `g.cancel()` asks the scope's threads to stop: each watches `let stop = g.cancel_signal()` with
  `stop.is_cancelled()`, `stop.wait()`, `while stop.sleep(d) { .. }`, or a `stop.closed() => break` arm in a
  `select` beside the work's channel. `fiber.scope` is the same for fibers.
- `thread.Scope` is the lower level: `scope.spawn(stack_size, closure)` returns a linear handle you `join`, and a
  closure that cannot start comes back in the error.
- A loop over a slice needs no scope by hand: `defer let pool = thread.Pool.init(alloc)` (one thread per core,
  started once and parked between calls) runs
  `pool.for_each_mut(&mut chunks, fn (c) { c.tick() })`, `pool.for_each(xs, f)`, `pool.chunks(xs, 64, f)`,
  `pool.parallel_for(n, fn |&total| (i) { .. })` and `let lights = pool.map(xs, fn (c) { c.light() })?` (a `List`,
  in order).  An idle thread steals work from a busy one, and the closure borrows as a scope's threads do;
  `thread.par_map(alloc, xs, f)` and friends are the one-call forms (tests/run/thread_pool_loops.charmi).
  `pool.scope(fn |&world| (s) { for shard in world.shards() { s.spawn(fn |shard| () { tick(shard) }) } })` is
  `thread.scope` on the parked workers: no thread is created per scope, so a game tick can fan out every phase.
- Collections cross threads as their elements do: a `Map`, `List`, `Set` or `Deque` is `Sync` when its keys and
  elements are, so pool tasks read one shared map directly, and change disjoint parts of one through the pool
  (tests/run/sync_collections.charmi):

  ```charmi
  let lens = pool.map(&keys, fn |&regions| (k) { count(&regions, *k) })?   // parallel read of `&Map`
  pool.for_each_entry_mut(&mut regions, fn (k, cells) { tick(cells) })        // one task per entry
  pool.chunks_mut(xs.as_mut_slice(), 64, fn (c) { for i in 0..c.len { c[i] += 1 } })   // disjoint chunks
  let (left, right) = xs.split_at_mut(mid) ?? return                         // two halves, two threads
  thread.par_for_each_entry_mut(alloc, &mut scores, fn (_, v) { *v *= 2 })  // `_`: the key is not used
  ```

  A parameter the closure does not use is written `_`.  The closure gets each part for one call: change data
  through its parameter, not a capture; a `&mut` capture, or a captured lock that could keep a parameter past the
  call, is C0005.  `mem.split_at_mut(xs, i)` splits any `[]mut T`; `thread.par_chunks_mut` and
  `thread.par_for_each_entry_mut` are the one-call forms.

  Two `&mut` of the same list at once do not compile (B0001); a collection of a `@not_sync` type is not `Sync`.
- `.Relaxed` is the memory ordering of the atomic add. A scope's threads get `thread.GROUP_STACK` (1 MiB);
  `g.spawn_sized(stack_size, closure)` picks another, and the compiler checks the closure fits.
- `m.with(fn (x) { .. })` runs a closure while holding the lock. `m.lock()` gives a guard you `unlock()`.
- Data crossing threads must be `Send`/`Sync`; the compiler checks the captures.
- `thread.spawn(alloc, stack_size, closure)` starts a thread that cannot borrow; it returns its result
  through `join`.
- Channels pass values between threads and fibers alike. `sync.channel(T, alloc, cap)` gives a linear sender and
  receiver; each sender is given up with `deinit()`, and the last one ends the receiver's `for` loop, so a
  forgotten sender is a compile error, not a hang (`tests/run/channel_kinds.charmi` has every kind):

  ```charmi
  let (tx, var rx) = sync.channel(u32, alloc, 16)?   // also sync.rendezvous(T, alloc), sync.unbounded(T, alloc)
  defer rx.deinit()
  let mine = tx.clone()                              // one sender per producer
  let h = scope.spawn_or_defer(STACK, fn |mine| () {
      for i in 1u32..11 { let _ = mine.send(i) }     // a failed send hands the value back
      mine.deinit()
  })
  tx.deinit()
  for v in &mut rx { total += v }                    // ends when the last sender is gone
  h.join()
  ```

  `rx.consumer()` shares one receiver among a pool of workers; `sync.oneshot(T, alloc)` is a reply sent exactly
  once (its sender is linear); `recv_until(instant)` and `send_until(x, instant)` wait up to a deadline.

Previous: [Benchmarks](26-benchmarks.md) | [Index](README.md) | Next: [Fibers](28-fibers.md)

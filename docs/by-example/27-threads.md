# 27. Threads, Atomic and Mutex

`std.thread` runs code in parallel. A `thread.Scope` lets threads borrow from the current stack frame, and all
of them are joined before it closes. `std.sync` has `Atomic`, `Mutex`, `RwLock` and `Channel`.

```charmi
import std.collections.List
import std.io
import std.sync.Atomic
import std.sync.Mutex
import std.thread

const STACK: usize = 64 * 1024

fn sum(xs: []u32) u64 {
    var s: u64 = 0
    for x in xs { s = s +% (x as u64) }
    s
}

fn join_all(hs: List(thread.ScopedHandle(void))) void {
    let rest = for h in hs.drain() { h.join() }  // each handle is linear: join every one
    rest.free_empty()
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    var data: [100]u32 = [0u32] ** 100
    for (i, x) in (&mut data).enumerate() { *x = i.truncate(u32) +% 1 }

    let total = Atomic(u64).init(0)
    let log = Mutex(u32).init(0)  // how many threads finished
    var scope = thread.Scope.init(env.allocator())  // scoped threads may borrow from this stack frame
    var hs = List(thread.ScopedHandle(void)).init(env.allocator())
    var q: usize = 0
    while q < 4 {
        let part = data.slice(q * 25, q * 25 + 25) ?? break
        let job = fn |part, &total, &log| () {  // the result is the body's: `void`
            _ = total.fetch_add(sum(part), .Relaxed)
            log.with(fn (n) { *n = *n +% 1 })  // runs under the lock
        }
        match scope.spawn(STACK, job) {
            Ok(h) => { _ = hs.try_push(h).or_else_back(fn (h) { h.join() }) },  // no room: join now
            Err((_, f)) => f(),  // could not start a thread: run the job here
        }
        q += 1
    }
    join_all(hs)
    scope.close()
    out.println("{} threads summed 1..100: {}", log.into_inner(), total.into_inner())?
    Ok()
}
```

```console
$ charmi run 27-threads.charmi
4 threads summed 1..100: 5050
```

- `scope.spawn(stack_size, closure)` returns a linear handle: `join` it. When a thread cannot start, the
  closure comes back in the error, and you can run it yourself.
- A `List` of linear handles is emptied with `for h in hs.drain() { .. }`, which returns the empty list's storage;
  `free_empty()` frees it. `try_push` hands the value back when it cannot allocate, and `or_else_back` handles it.
- `.Relaxed` is the memory ordering of the atomic add. `STACK` is each thread's stack size; the compiler checks the
  closure fits.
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

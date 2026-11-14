# 28. Fibers

`std.fiber` runs many blocking-style tasks on one OS thread. There is no `async`: a fiber parks at
`yield_now()`, `sleep`, `join` or I/O, and another fiber runs. Fibers on one scheduler can share plain borrows.

```charmi
import std.fiber
import std.fiber.Scheduler
import std.io

const STACK: usize = 64 * 1024

// Fibers are cheap tasks on one thread. A fiber switches only where it parks
// (`yield_now`, `sleep`, `join`, a socket read), so fibers may share plain borrows.
fn worker(env: &Env, name: []u8, steps: u32) u32 {
    var out = env.stdout()
    var i: u32 = 0
    while i < steps {
        _ = io.println(&mut out, "{} step {}", name, i)
        fiber.yield_now()  // let the other fibers run
        i += 1
    }
    steps
}

pub fn main(env: Env) !void {
    defer env.finish()
    let sched = Scheduler.init(env.allocator(), env.clock())?
    let a = sched.spawn(STACK, fn |&env| () u32 { worker(&env, "a", 3) })
    let b = sched.spawn(STACK, fn |&env| () u32 { worker(&env, "b", 2) })
    var total: u32 = 0
    match a {
        Ok(h) => { total = total +% h.join() },  // `join` runs the scheduler until that fiber ends
        Err((_, f)) => { total = total +% f() },  // could not start it: run it here
    }
    match b {
        Ok(h) => { total = total +% h.join() },
        Err((_, f)) => { total = total +% f() },
    }
    sched.close()
    var out = env.stdout()
    io.println(&mut out, "{} steps in all", total)?
    Ok()
}
```

```console
$ charmi run 28-fibers.charmi
a step 0
b step 0
a step 1
b step 1
a step 2
5 steps in all
```

- `Scheduler.init(alloc, clock)` makes the scheduler; `close()` runs what is left and frees it.
- `sched.spawn(stack_size, closure)` returns a handle; `join` runs the scheduler until that fiber ends.
- `fiber.Conn` and `fiber.Listener` wrap sockets so that reads and writes park the fiber instead of
  blocking the thread. `examples/44_fibers.charmi` is an echo server written this way.
- Use threads for CPU-heavy work and fibers for many connections.
- `fiber.select` waits on a socket and an `Inbox` at once, like Go's `select` on a channel and a read
  (`rx` is the `var` from `inbox.receiver()`; a whole program is `tests/run/fiber_select.charmi`):

  ```charmi
  loop {
      match fiber.select(Conn, &conn, Cmd, &mut rx)? {
          .Message(cmd) => run(cmd),             // a waiting value wins over a readable socket
          .Readable => handle(conn.read(&mut buf)?),  // the read returns at once
          .Closed => break,                      // the inbox was sealed and is empty
      }
  }
  ```

Previous: [Threads, Atomic and Mutex](27-threads.md) | [Index](README.md) | Next: [Files](29-files.md)

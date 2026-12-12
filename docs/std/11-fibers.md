## Fibers

`import std.fiber` runs many blocking-style tasks on one OS thread, with no
async and no coloured functions.

* `fiber.scope(alloc, fn |&cfg| (g) { .. })`, on a fiber, runs the body and
  parks until every fiber it started with `g.spawn(fn |conn, &cfg| () { ..
  })` has ended: a server's accept loop is `for conn in listener { g.spawn(..) }`
  (finished fibers are joined as new ones start).
  As `thread.scope`: `spawn` cannot fail (off the fibers, or with no room, the
  fiber runs inline), the stack is `fiber.group.GROUP_STACK` (256 KiB), and
  `g.cancel()` / `g.cancel_signal()` is the scope's `sync.Cancel`, whose
  `select_arm()` sits beside a socket's.  `fiber.try_scope(E, alloc, body)`
  is the fallible form, as `thread.try_scope`: fibers return `E!T`, and the
  first error cancels the rest and is the result.
* `fiber.Scheduler.init(alloc, env.clock())?` makes a linear scheduler (one
  per thread at a time: a second is `InitError.Nested`).
  `s.spawn(stack_size, fn |..| () R { .. })` starts a fiber on its own
  stack and gives `(SpawnError, F)!JoinHandle(R)` -- a failed spawn hands
  the closure back unrun.  Unlike a thread's, the closure may borrow
  anything (`&x`, `&mut x`, a `dyn` view), needs no `Send`, and the handle
  keeps those borrows alive until `join`; its result holds no reference.
  `stack_size` is a constant from 32 KiB to 1 GiB, and the closure's
  deepest call must fit it less a 16 KiB reserve (P0202).  `h.join()`
  gives the `R`: on a fiber it parks, off the fibers it runs the scheduler
  until that fiber ends.  `s.run()` runs every fiber to the end;
  `s.live()` (or `fiber.live()` on the thread itself, 0 without a
  scheduler) counts the fibers started and not finished;
  `s.close()` runs the rest and frees the scheduler (every handle must be
  joined first: L0104).  `fiber.spawn(stack_size, f)` starts one from a
  fiber, on its scheduler.
* A fiber switches only where it parks: `fiber.yield_now()`,
  `fiber.sleep(d)` (on the scheduler's clock), `h.join()`, an I/O wait, an
  inbox receive.  Nothing preempts it, and nothing cancels it: stop fibers
  with a message or an `Atomic(bool)` flag, and bound I/O with timeouts.
* `fiber.Conn.from(stream)` makes a non-blocking `net.TcpStream` that parks
  instead of blocking: `read`, `write`, `write_all`, `flush` (an
  `io.Reader` / `io.Writer`), `set_timeout(Some(d))` (`TimedOut` once one wait
  passes: a stalled peer), `set_deadline(clock, Some(t))` (`DeadlineExceeded` once the whole
  operation is past `t`; neither is `WouldBlock`, which keeps meaning "try again"), `readable_now()`
  (has anything arrived? never waits; also `fiber.readable_now(S, &src)`), `shutdown`, `close`.
  `fiber.Listener.bind(env.net(), "127.0.0.1:8080")?`
  (or `fiber.Listener.from(listener)`) and `l.accept()?` give `Conn`s;
  `fiber.connect(env.net(), addr)?` connects, and `fiber.connect_timeout(net, addr, d)?`
  gives up after `d` (`TimedOut`) instead of the kernel's minutes of SYN retries.
  `fiber.wait_readable(S, &src)` / `wait_writable` wait on any
  `event.Source` -- one waiting fiber per descriptor at a time.  With no
  scheduler on the thread a `Conn`'s timeout limits each `poll(2)` (no
  clock to read).
* Handles may be kept in a `List`, `Deque` or `Channel`; the container then
  keeps everything the fibers borrow borrowed (returning it from the
  function that owns a borrowed local is B0102).  A handle taken out of a
  container keeps the container borrowed until it is joined.  A fiber may
  not store a borrow of its closure's own by-value captures outside it
  (B0101): they live on its stack.
* `sync.Channel(T).init(alloc, cap)?` is a queue other threads send to:
  `inbox.sender()` gives copyable senders (`send`, `try_send`, `seal`)
  that borrow the inbox: to keep one in a table that outlives the
  receiving fiber, share the inbox instead (`sync.Shared(Channel(T))`,
  store a `clone()`; a server's doorbell),
  `inbox.receiver()` the one linear receiver whose `recv()` parks the
  fiber until a value arrives (`let (tx, var rx) = inbox.split()` takes both).  `fiber.select(S, &src, T, &mut rx)?`
  waits
  on a socket and an inbox at once: `.Message(x)` (a waiting value wins),
  `.Readable` (read the source now) or `.Closed` (sealed and empty) -- no
  timeout to poll.  From a fiber to a thread, send on a
  `sync.Channel` with `sender.send(x)`, which parks a fiber while it is
  full.  `fiber.lock(T, &mutex)` takes a `Mutex` by yielding until it is
  free.

Fibers vs threads: a thread runs in parallel and needs `Send` / `Sync`
data; a fiber runs on its scheduler's thread only, interleaved at parks,
and may share anything by plain borrows.  A blocking call in a fiber --
`Mutex.lock`, `Channel.recv`, a thread `join`, `Clock.sleep` -- blocks its
whole thread, every fiber included.  Use one thread per CPU-heavy job and
fibers for many connections; the two mix through `Channel` and `Channel`
(a game server: a tick thread and a scheduler thread under a
`thread.Scope`).  See examples/44_fibers.charmi.


### A service with its own state: `actor.Actor(S)`

When a value has its own loop and lifetime (a printer queue, a rate limiter, a cache warmer) and other fibers need
it, give it to an actor.  One fiber of the scope owns the value and runs the closures sent to it one at a time, in
mailbox order, so the value needs no lock and none of its methods overlap.  Shared data that many fibers touch
briefly is still a `Mutex`; an actor is for a service.

Without an actor this takes a `Channel` of job enums, a loop fiber with a `match`, a reply channel per question and a
cancel channel; with one:

```charmi
import std.fiber
import std.sync.actor

const Printer = struct {
    queued: u32,

    fn enqueue(self: &mut Self, job: u32) void { self.queued += 1 }

    fn flush(self: &mut Self) void { self.queued = 0 }
}

fn demo(alloc: Allocator) !void {
    fiber.scope(alloc, fn |alloc| (g) !void {
        var printer = actor.Actor(Printer).start(alloc, g, Printer { queued: 0 })?   // g: the scope's group
        printer.send(7u32, fn (p, job) { p.enqueue(job) })                           // returns at once
        let extra: u32 = 2                                                           // `|extra|` captures this local
        let queued = printer.call(fn |extra| (p) {
            p.enqueue(extra)
            p.queued
        })                                                                           // parks for the result
        let h = printer.handle()                                                     // copyable, for other fibers
        fiber.scope(alloc, fn |h| (clients) {
            clients.spawn(fn |h| () { h.call(fn (p) { p.flush() }) })
        })
        let printer_state: Printer = printer.stop()   // queued requests run, then the state is back
    })
}
```

* `start(alloc, g, state)` (or `start_with(.., cap)`, default `sync.actor.MAILBOX` = 64) gives `(AllocError,
  S)!Actor(S)`;
  a failure hands the state back.  A full mailbox makes `send` and `call` wait for room.
* `call(f)` runs `f(&mut state)` on the actor's fiber and returns its result.  `f` may borrow the caller's frame (the
  caller cannot run before the reply).  The result may not hold a reference into the state (a compile error: return
  an owned copy).  A `call` from the actor's own closures deadlocks: call `S`'s methods directly there.
* `send(arg, f)` returns at once and runs `f(&mut state, arg)` later: `f` is a plain `fn` (no captures, which could
  outlive the caller's frame) and `arg`, moved in, may not hold a reference (compile error; a tuple carries several
  values).  With no memory for its box it waits for its turn as `call` does.
* The actor is linear: `stop()` is how it ends (it is the only way, so a scope never waits on an idle actor).  A
  `handle()` borrows the actor, so `stop` waits for the scope of the borrowers to end first (use a nested
  `fiber.scope` for clients, as above).  Fiber-local: callers are fibers of the actor's thread; nothing needs `Send`.

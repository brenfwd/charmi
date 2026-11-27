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
  (has anything arrived? never waits; also `fiber.readable_now(S, &src)`), `shutdown`, `close`.  `fiber.Listener.bind(env.net(), "127.0.0.1:8080")?`
  (or `fiber.Listener.from(listener)`) and `l.accept()?` give `Conn`s;
  `fiber.connect(env.net(), addr)?` connects, and `fiber.connect_timeout(net, addr, d)?`
  gives up after `d` (`WouldBlock`) instead of the kernel's minutes of SYN retries.
  `fiber.wait_readable(S, &src)` / `wait_writable` wait on any
  `event.Source` -- one waiting fiber per descriptor at a time.  With no
  scheduler on the thread a `Conn`'s timeout limits each `poll(2)` (no
  clock to read).
* Handles may be kept in a `List`, `Deque` or `Inbox`; the container then
  keeps everything the fibers borrow borrowed (returning it from the
  function that owns a borrowed local is B0102).  A handle taken out of a
  container keeps the container borrowed until it is joined.  A fiber may
  not store a borrow of its closure's own by-value captures outside it
  (B0101): they live on its stack.
* `fiber.Inbox(T).init(alloc, cap)?` is a queue other threads send to:
  `inbox.sender()` gives copyable senders (`send`, `try_send`, `seal`)
  that borrow the inbox: to keep one in a table that outlives the
  receiving fiber, share the inbox instead (`sync.Shared(Inbox(T))`,
  store a `clone()`; examples/minecraft's doorbell),
  `inbox.receiver()` the one linear receiver whose `recv()` parks the
  fiber until a value arrives (`let (tx, var rx) = inbox.split()` takes both).  `fiber.select(S, &src, T, &mut rx)?` waits
  on a socket and an inbox at once: `.Message(x)` (a waiting value wins),
  `.Readable` (read the source now) or `.Closed` (sealed and empty) -- no
  timeout to poll.  From a fiber to a thread, send on a
  `sync.Channel` with `fiber.send(T, &sender, x)`, which parks while it is
  full.  `fiber.lock(T, &mutex)` takes a `Mutex` by yielding until it is
  free.

Fibers vs threads: a thread runs in parallel and needs `Send` / `Sync`
data; a fiber runs on its scheduler's thread only, interleaved at parks,
and may share anything by plain borrows.  A blocking call in a fiber --
`Mutex.lock`, `Channel.recv`, a thread `join`, `Clock.sleep` -- blocks its
whole thread, every fiber included.  Use one thread per CPU-heavy job and
fibers for many connections; the two mix through `Inbox` and `Channel`
(the Minecraft server: a tick thread and a scheduler thread under a
`thread.Scope`).  See examples/44_fibers.charmi.


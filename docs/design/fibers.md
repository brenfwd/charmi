# Fibers and concurrency

Spec: 7.4 (concurrency, including std.fiber), 5.5 (stack depth), 4.7 (hand-back of a failed spawn).
Code: `std/fiber.charmi`, `std/thread.charmi`, `std/sync.charmi` (`Channel`, `Select`); the stack switch is the
only compiler piece (`fiber.switch`, `fiber.tls_slot`, in codegen);
stack bounds are checked by P0202 in the call-graph pass.

## The rule

There is **no async/await and no coloured function**.  Concurrency comes in two forms that share one vocabulary:

- **Threads** (`std.thread`).  `thread.spawn(alloc, stack_size, f)` returns a linear `JoinHandle(R)` that must be
  joined (no detached threads in safe code).  A spawn that fails hands the closure back (`(SpawnError, F)`).
  `thread.Scope` runs *scoped* threads whose closures may borrow the spawner's stack; the scope and each
  `ScopedHandle` are linear, and `close` while a handle lives is L0104.  Thread closures must be `Send`.
- **Fibers** (`std.fiber`).  A `fiber.Scheduler` (made from an allocator and a `&time.Clock`) runs stackful fibers
  on **one OS thread**.  A fiber is plain blocking-style code on a stack of its own; a `fiber.Conn` operation that
  would block parks the fiber on the scheduler's poller instead of the thread.  `sched.spawn(F, stack_size, f)`
  has the shape of the thread spawn: linear `JoinHandle(R)`, failed spawn hands `f` back, `spawn_or_defer` cannot fail.

Fibers are **cooperative**: a fiber switches only where it parks (an I/O wait, `yield_now`, `sleep`, `join`, an
`Inbox` receive or `select`).  Nothing is preempted and nothing is cancelled implicitly; shut a fiber down with a
message or an `Atomic(bool)` flag plus timeouts on its waits.  A fiber never migrates between threads.

**Scheduling.**  One FIFO run queue (spawn and yield append); then a `poll` (timeout 0 if fibers are queued, else
until the first timer, else forever); then I/O wake-ups in the kernel's order; then expired timers in (deadline,
spawn order).  A park never allocates: `spawn` reserves the run-queue and timer-heap slots.  The loop runs on the
caller of `run` (or of an off-fiber `join`, or of `close`).  One scheduler per thread; a nested `init` is an error.

**Safety without `Send` for fibers.**  Because fibers of a thread interleave only at parks, a fiber closure needs
no `Send` or `Sync`, and may borrow anything.  Every cross-fiber alias is still a checked loan: the handle is a
linear view of the closure's loans and of the scheduler, so the spawner cannot move or mutate what a live fiber
borrows, and `close` with a live handle is L0104.  A fiber's result may not borrow its closure's captures (they
live on a stack that is reused when the fiber ends).

**Stacks.**  `stack_size` is a comptime parameter, in [32 KiB, 1 GiB] (C0005 outside).  Each fiber is one mapping:
a guard page, the stack, then a 16 KiB reserve holding the fiber's record.  P0202 checks the deepest call path of
the fiber's closure against the stack region at compile time, so an accepted program does not reach the guard page
(a hit would be a SIGSEGV kill: there is no `sigaltstack`).  Freed stacks are cached per scheduler.

**Channels and `select`.**  `sync.Channel(T)` is one type for threads and fibers: a waiting fiber parks, a waiting
thread blocks, and a send from either wakes either.  Kinds: bounded, rendezvous, unbounded.  `Sender` is free to
copy; the receiver is linear (or copyable mpmc `consumer()` views); the owned pair `sync.channel(T, alloc, cap)`
seals when the last `Tx` is given up.  `select { arms }` is an expression like `match`, with receive, send,
`closed()`, `after(d)` / `at(t)` and `else` arms; each round tries the arms in a random order (`select biased`:
written order).  For a fiber that must wait on a socket *and* an inbox, `fiber.select(&src, &mut rx)` returns
`Message(T)`, `Readable` or `Closed`; a waiting message wins over a readable descriptor, so neither starves.

**I/O waits.**  Per descriptor the scheduler keeps a table; a second concurrent waiter in the same direction is
refused (`AlreadyExists`) on every OS, read plus write on one descriptor is allowed.  `Conn.set_timeout` limits each
wait and reports `WouldBlock`.  `fiber.sleep` and timeouts read the scheduler's clock.

**Testing.**  `charmi test --sim [--seed N]` seeds the scheduler's choice of next fiber (`dequeue`), and a manual
clock lets time jump to the first timer, so interleavings replay by seed.  Without a seed the queue is FIFO.

## Why

- **No colour.**  A handler is ordinary code (`conn.read(&mut buf)?`, `errdefer conn.close()`); library functions
  need no async twin and the borrow checker and `defer` work unchanged across a park.
- **One thread per scheduler** makes `Send`/`Sync` unnecessary between fibers and keeps the safety argument to the
  loan model already used for scoped threads.
- **Compiler cost is one primitive.**  The switch saves callee-saved registers and the stack pointer and starts
  fresh stacks; everything else (queue, timers, joins, I/O table) is library code in `std.fiber`.
- **Stack sizes are checked, not guessed**, so small fibers (32 KiB) are usable for many connections.
- **The same channel for both worlds** lets a fiber server talk to a console or tick thread without adapters.
- **Replayable interleavings** follow from "fibers switch only where they park": one seeded choice covers every
  interleaving point.

## Alternatives rejected

- **Async/await in v1.**  The spec leaves it out of v1 (servers use fibers, an event loop or
  thread-per-connection); fibers add no syntax and no coloured functions.  This is a deferral, not a final rejection:
  the roadmap keeps async/await around linear futures open as a later item if event loops prove too painful.
- **`ucontext` for the switch.**  `swapcontext` costs a `sigprocmask` system call per switch; the switch is a few
  saved registers instead.
- **`sigaltstack` for guard-page hits.**  Not provided; P0202 is meant to make the hit unreachable.
- **Inline assembly for the switch** (in the bootstrap compiler): its backend could emit assembly only for the host
  target, so the switch was emitted as machine code in a constant.  The self-hosted compiler may use naked functions.
- **Implicit cancellation.**  Left out; a handle must be joined and shutdown is by message or flag.
- **A `select` macro or per-read helper task** (Go's goroutine feeding a channel, tokio's `select!`): `fiber.select`
  is one call and a three-arm `match` with a fixed documented order.
- **Silent overwrite of a second I/O waiter** (what `kqueue` did, while `epoll` failed): refused uniformly.

## Consequences

- **A blocking call in a fiber blocks the whole thread**: `Mutex.lock`, a thread `join` or a plain
  clock sleep stall every fiber on it.  The fiber-friendly forms are an `Inbox` receive
  (`Inbox(T)` is `sync.Channel(T)`) and `fiber.sleep`, which park, and `fiber.lock(T, m)`, which does not park but
  spins on `try_lock` with `yield_now` (and is a plain `m.lock()` off a fiber).  A guard held
  across a park can deadlock fibers; there is no lint, because parking is a run-time property.
- A fiber that never finishes keeps `run` and `close` from returning; if every fiber waits in `join` with no I/O,
  timer or inbox wait left, `run` blocks forever.
- Fibers do not exist at compile time (C0003).
- Memory-safety of stacks depends on P0202 and on `@stack_hint` of C code; C code that exceeds its hint can hit the
  guard page.  On macOS the measured hints are unverified; give fibers 64 KiB or more there.
- Programs link with every symbol bound at load on Linux so lazy binding does not run on a fiber stack.
- I/O wake-ups have no ordering guarantee; only timer ties and the run queue are ordered (and seeded in `--sim`).
- Timer ties are not randomized under `--sim`; seeds explore run-queue orders only.

## What would change the answer

- **Preemption or multi-threaded schedulers** (fibers migrating between threads) would need `Send`/`Sync` checks on
  fiber closures and a different story for the thread-local scheduler slot.
- **A cheap, sound way to unwind or cancel a fiber** (running its linear captures' cleanup) would allow implicit
  cancellation and remove the "never finishes" caveat.
- **Growable or segmented stacks** would make P0202 sizing and the 32 KiB floor unnecessary.
- **A scheduler-aware `Mutex` or `Channel` blocking path** (detecting a fiber and parking) would remove the
  blocking-call hazard; `Channel` already parks fibers, `Mutex.lock` does not.
- **Mac measurements of extern stack hints** may lower the recommended minimum stack there.
- **Wider use of the `select` statement**: `fiber.select` has no timeout (`fiber.select_timeout` and
  `select_consumer` take one), and the statement is meant to replace these helpers.

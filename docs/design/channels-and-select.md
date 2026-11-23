# Channels and `select`

Spec: 5.1 (linear iterators, `for try`), 7.4 (`Send`).  Library: `std.sync` (`Channel`, `Tx`/`Rx`, `Oneshot`,
`Broadcast`, `Watch`, `Select`), `std.fiber`.  Language: the `select` statement lowers to the `std.sync` runtime.

Goal: concurrent programs that feel like `std.wire` does for protocols: channels and `select` at least as good as
Go's, built from linear values, no data races, error unions, `defer` and `?` with hand-back errors.

## The rule

- **One channel for threads and fibers.**  `sync.Channel(T)` keeps an intrusive FIFO of waiters under its lock; a
  waiter is a thread (parked on its own futex word) or a fiber (parked through its scheduler).  A push wakes one
  receiver, a pop one sender (every sender of a rendezvous), a seal or close everyone.  A woken waiter retries
  before it looks at its deadline, so a wake is never lost to a timeout.  `fiber.Inbox(T)` remains as a one-line function returning `sync.Channel(T)`.
- **Owned pairs.**  `sync.channel(T, alloc, cap)`, `sync.rendezvous(T, alloc)`, `sync.unbounded(T, alloc)` return
  linear `(Tx(T), Rx(T))` handles to one block.  `tx.clone()` adds a sender; dropping the last sender seals;
  dropping the `Rx` closes receiving and disposes the values left (`drain()` hands them out instead).  The block is
  freed by whichever handle is last.  A channel of a non-`Send` `T` cannot cross threads (`@send(T.send)`), and the
  error names the element type.
- **mpmc.**  `receiver()` is the one linear consumer.  `ch.consumer()` hands out copyable `Consumer(T)` views for
  worker pools; a channel has either the `Receiver` or consumers, never both.  Consumers cannot `close`; each value
  goes to exactly one consumer.
- **Hand-back errors.**  A failed send returns `(SendError, T)!void`: a linear value is never lost.  Running out
  of memory in an unbounded send is `SendError.OutOfMemory`, not `Full`.
- **`seal` and `close` are two directions.**  `seal()` (any sender): no more sends; receivers get what is left, then
  `Closed`; values are never dropped by a seal.  `Receiver.close()` (consumes): no more receives; every pending and
  later send hands its value back.
- **Kinds.**  Bounded (`init(alloc, cap)`; a run-time `0` keeps meaning room for one), rendezvous (a send waits
  until a receiver takes it; `try_send` succeeds only while a receiver waits), unbounded, `Oneshot`, `Broadcast`
  (each subscriber has its own cursor and gets `Lagged(n)` once if it falls behind; the element must be free or have
  `clone`, so a large payload is `Shared(X)`), and `Watch` (one latest value).
- **Oneshot.**  `let (reply, answer) = sync.oneshot(T, alloc)?`.  The sender is linear and `send(self, x)` consumes
  it, so "reply exactly once" is checked by the compiler: a forgotten reply is L0001.  `cancel(self)` is the
  explicit "no reply" (the receiver gets `Closed`).  A pair, not borrowed views, because the reply handle travels
  through a channel to another thread.
- **Iteration.**  `for v in &mut rx` ends when the channel is sealed and empty; `for v in rx` consumes a linear
  iterator and closes it at every exit.
- **Deadlines and cancellation** (planned: `Cancelled`, scope `cancel()` and `with_deadline(at)` are a later slice).  A deadline is an `Instant`; every blocking operation has `_until(at)` beside
  `_timeout(d)`, reading the waiting clock (a manual clock in tests).  Cancellation belongs to the scope
  (`thread.Scope`, `fiber.Scheduler`, nested scopes), not to a context value passed by hand: inside a cancelled
  scope every blocking operation returns promptly (`Cancelled`), `?` carries it up, `defer`/`errdefer` clean up, and
  closing the scope joins the children.  In a cancelled scope `next` ends a `for` loop and `rx.cancelled()` reports
  why; code that must distinguish uses `for try v in rx.until_cancelled()`.
- **`select` is a statement**, with arms for `let m = rx.recv()`, `rx.closed()`, `tx.send(v)`, `tx.closed()`,
  `conn.readable()`, `after(d)` / `at(instant)`, `scope.cancelled()` and `else`; it is an expression like `match`.
  - Every receiver needs its `closed()` arm and every sender its `closed()` arm, so the end of a stream is a visible
    decision.  A `closed()` arm that can loop back to the same select on the same receiver warns, since it would be
    chosen again at once.  To go on serving other channels, rebind the closed receiver to `None` (a `?Receiver` arm
    is skipped when `None`).
  - A send arm sends a variable, which is moved only in that arm's body; in every other arm it is still owned, so a
    linear value must be sent again, returned or disposed there.  This is the hand-back without the tuple.
  - At most one timer arm; `else` never waits and cannot be combined with `after`.
  - **Fairness: random** among ready arms, so none starves; `select biased { .. }` takes the first ready arm in
    written order, for priorities such as "shutdown before work".
  - Thread and fiber waiters both work; a thread waits on an eventfd so it can wait on channels and descriptors
    together.  A `select` cannot run at compile time.
  - Runtime (as designed; the first built slice picks the winning arm with a compare-and-swap on the select's leader and the
    waiter value slots below are still to come): each arm is an op of the comptime `Selectable` interface (`try_now`, `enlist`, `delist`).  Try every op
    once in random or written order; with an `else`, run it; otherwise enlist everywhere and park.  The value moves
    at wake time, under the channel's lock, by the waker, with one compare-and-swap on a one-shot waiter slot, so two
    selects never both take one value and a value is never taken by a select that then picks another arm.

## Why

- Go has the best spelling and the worst failure modes (panic on send to a closed channel, a silent zero from a
  closed receive, nil-channel arms that block forever, values lost on a missed send).  Rust has the best failure
  modes and a macro.  Charmi takes Go's statement and Rust's hand-back, and the linearity checker turns Go's runtime
  bugs into compile errors.
- `select` is a language statement because a library form cannot (a) let arm bodies `break`, `continue`, `return`
  and `?` out of the enclosing loop and function, (b) give a send arm's value back to its variable when another arm
  wins, or (c) check exhaustiveness and linearity per arm.  A library `select` returning an enum forces a second
  `match` and a not-sent payload in every variant.  The runtime is plain std.
- Requiring `closed()` arms avoids Go's closed-channel arm that is always ready and spins a `for { select }` loop.
- Cancelling by scope avoids a `ctx` parameter on every function and gives shutdown one spelling: a server's flag,
  doorbell rings and self-connect become `scope.cancel()`.
- Random choice among ready arms is the default of Go, crossbeam and tokio; `biased` is tokio's spelling and
  Kotlin's default.

## Alternatives rejected

- **A separate inbox type for fibers.**  Two channel types for one idea, and a thread channel could not wake a fiber
  (a fiber send on a full channel polled with 1 ms sleeps).
- **`init(alloc, 0)` meaning rendezvous.**  It would silently deadlock a caller whose computed capacity is zero;
  rendezvous has its own constructor.  A compile error on a comptime-known zero was dropped because it would force
  `comptime cap` on every caller.
- **Borrowed `Oneshot` halves.**  The request type would hold a loan of the asker's stack, which a channel element
  crossing threads cannot.
- **A library `select` returning an enum** (the earlier fiber-only `select`: one socket, one inbox, no timeout, no
  send arm).
- **A context value threaded by hand** (Go's `context.Context`).
- **Broadcast of a linear element without `clone`.**  Refused at the type, since each value would go to every
  subscriber.

## Consequences

- `tx.send(a)?` on a disposable linear element is a linearity error (`?` would drop the handed-back value); the
  caller matches the error and disposes it.  Whether `?` should dispose a handed-back disposable value is an open
  question for the linearity rules.
- Adding `Cancelled` to `RecvError` and `SendError` changes every exhaustive match on them.

## What would change the answer

The `?`-on-hand-back friction above is the recorded open point; if `?` came to dispose a handed-back disposable
value, send call sites would shorten.  `biased` already exists for ordered priority.

# 54. Select

`select` waits on several channel operations and timers at once and runs the arm of the first one that can go.
It reads like Go's `select`, and the compiler checks what Go leaves to run time: every channel needs its
`closed()` arm, and a value a send arm did not send is still yours in every other arm.

```charmi
import std.io
import std.sync.Channel
import std.time.Duration

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    var ch = Channel(u32).init(env.allocator(), 8)?
    defer ch.deinit()
    let (tx, rx) = ch.split()
    var inbox = rx
    defer inbox.close()

    var ticks: u32 = 0
    var total: u32 = 0
    var round: u32 = 0
    while round < 3 {
        if round > 0 { tx.send(round *% 10)? }  // a message arrives in rounds 1 and 2
        round += 1
        select {
            let n = inbox.recv() => { total +%= n },
            inbox.closed() => break,  // required: the end of the stream is a decision
            after(Duration.from_millis(5)) => { ticks +%= 1 },  // nothing came in time
        }
    }
    io.println(&mut out, "ticks {}, total {}", ticks, total)?

    tx.seal()
    let job: u32 = 7
    select {
        tx.send(job) => io.println(&mut out, "sent")?,
        tx.closed() => io.println(&mut out, "sealed: job {} is still ours", job)?,
    }
    Ok({})
}
```

```console
$ charmi run 54-select.charmi
ticks 1, total 30
sealed: job 7 is still ours
```

- `let v = rx.recv() => ..` runs when a value arrives; `rx.closed() => ..` when the channel is sealed and empty.
  A `select` without the `closed()` arm of a channel it uses is an error (T071): Go's closed channel would be
  chosen again and again, here the end of the stream is written down.
- `tx.send(v) => ..` runs when `v` was delivered; `v` must be a variable (T072).  In every other arm `v` was not
  sent and is still yours: a linear value must be sent again, returned or disposed there, or the compiler reports
  it (L001).  `tx.closed()` runs when the receiver is gone, with `v` in hand.
- `after(d)` (a `Duration`) or `at(t)` (an `Instant`) fires when nothing else was ready in time; `else => ..`
  runs at once when nothing is ready.  A `select` has at most one of each, and not both (T073).
- `break`, `continue`, `return` and `?` in an arm leave the loop or function around the `select`.
- Among ready arms the choice is unspecified (random once the channels' waiters land, so no arm starves);
  `select biased { .. }` takes the first ready arm in written order, for priorities such as "shutdown before
  work".  `select` is an expression: `let x = select { .. }`.
- A `closed()` arm inside a loop with an empty body would be chosen again at once on every round (W014).
- A channel is written as a variable or field (`rx`, `self.inbox`): it is read again on every round, and arms on
  the same text are one channel.  `after` and `at` read the real monotonic clock in this release (a manual
  test clock does not drive them yet).

Previous: [TLS](53-tls.md) | [Index](README.md) | Next: [Method families](55-method-families.md)

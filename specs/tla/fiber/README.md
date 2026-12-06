# std.fiber select on a descriptor and a channel

`SelectWake.tla` models `fiber.select` / `select_consumer` (std/fiber/waits.charmi `select_on`, `park_selected`,
`take_selected`) beside a thread consumer of the same channel, with the scheduler's two wake paths.

| Spec | Code |
|---|---|
| `FStart` | `select_on`: `take_selected` (`Channel.take_or_enlist`), then `park_selected` parks (`WAIT_SELECT`) |
| `FResume` | `park_selected` after `park`: `ch.delist`, `woke_io` first (Readable), else `take_selected` again |
| `TRecv` | `Channel.recv_by(NEVER)` on a thread |
| `Send` | `put_locked` + `WaitList.wake_one` -> `Waiter.notify` -> `wake_channel_waiter` (enqueues a fiber still parked) |
| `Write`, `IoWake` | the peer's write (level-triggered, std/event.charmi); `drive`'s poll -> `wake_io_fiber` |
| `PassWake` | `Channel.pass_wake` when `park_selected` returns Readable over a channel wake-up |

Checked: deadlock (a thread asleep beside a value), `NoDuplicate`.

Bug found (2026-12-05, lane tla-fix-fiber-select-wake): with `PassWake = FALSE` it deadlocks in 7 steps: the select
and then a thread wait on the channel; the descriptor turns readable and a poll queues the fiber; a send claims the
fiber's waiter (the head) and the value stays queued; the fiber returns Readable and the thread sleeps beside the
value (forever with `recv()`, until its deadline with `recv_timeout`).  Regression:
tests/run/fiber_select_pass_wake.charmi (hangs without the fix).

Result (2026-12-05): `MCSelectWake_fixed` passes (59 distinct states).

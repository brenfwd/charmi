# Fiber park, wake and timers (std.fiber)

`FiberPark.tla`: one scheduler thread; select fibers parked on a channel (optional timer), a local sender fiber and
remote senders that wake through the waker.  Fibers run between switches, so a remote send can land between a
fiber's enlist and its park (wake-before-park).

| Action | Code |
|---|---|
| `Resume`, `Step` take/setup/park/after_* | `drive` -> `resume`; `select_on`, `park_selected` (std/fiber/waits.charmi) |
| `Put(local)` | `Channel.put` + `wake_one` -> `parker_wake` -> `wake_channel_waiter` (queues.charmi) |
| `Put(remote)`, `PollWake` | `parker_wake` from another thread: `waker.wake`; `drive` -> `enqueue_inbox_waiters` |
| `FireTimer` | the timer loop of `drive` (`timer_remove`, `timed_out`, `enqueue`) |

Checked (QueueOnce, TimerOnlyParked, ClaimedWakes, NoLostValue): `MCFiberPark_two` 436 states, `_three` 8,588 states
(depth 39).  A mutant whose remote send sets no wake-up violates ClaimedWakes.  No bug found (sleep, join and I/O
waits are covered by the same enqueue/timer_remove discipline; I/O is in specs/tla/fiber).
Run: `./x tla check specs/tla/fiberpark/MCFiberPark.tla --workers 2 --heap 2g`.

# std.sync Channel and select

`Channel.tla` models `Channel(T)` (std/sync/channels.charmi), its `WaitList` / `Waiter` (std/sync/wait.charmi), and
`select` over receive arms (`Select`, `SelectArm`).  `MCChannel.tla` holds the small worlds; each
`MCChannel_<model>.cfg` picks one.

| Spec | Code |
|---|---|
| one action = one `enter()`..`leave()` | every locked region of a channel |
| `q`, `sealed`, `closed`, `sent`, `taken` | the `Channel` fields of the same names |
| `rl`, `sl` (sequences of entries) | `receivers`, `senders` `WaitList`s |
| `Plain(p)`, `Arm(s, c)` | a `Waiter.here()` of a send/recv; a `SelectArm`'s waiter (`group` = the select) |
| `woken[p]` | `Waiter.woken` (the futex word; a fiber's park is the same flag) |
| `chosen[s]` | the select leader's `chosen` (`Waiter.choose`, `claim`) |
| `WakeOneR`, `WakeAllR` | `WaitList.wake_one` (skips arms of a select that chose another), `wake_all` |
| `SendLocked`, `TryStart`, `SendWake`, `AwaitWake` | `send_by(NEVER)` / `put_locked`, `try_send` (`send_by(NOW)`), `wait`, `await_taken` |
| `RecvLocked`, `Recv`, `RecvWake` | `recv_by(NEVER)` / `take_locked`, `enlist_locked` |
| `SelTry`, `SelBeginEnlist`, `SelEnlist`, `SelWait`, `SelDelist`, `SelChosen` | `Select.turn` phases: trying, enlisting (`select_enlist`), `wait`, `delist_all` (one arm per step, no lock between arms), the chosen arm's `recv_by(NOW)` |
| `Seal`, `Close` | `seal()`, `close_and_take()` |

Checked: deadlock (a waiter no step can wake: a lost wake-up), `NoDuplicate`, `Bounded`, `RendezvousOk` (a
blocking rendezvous send returns Ok only once its value is taken or the closing receiver took it),
`Conservation` (at the end every value was received, handed back or disposed), `ListedOnce`.

Not modelled: timeouts (deadlines), select send arms and `closed()` arms, unbounded channels' `OutOfMemory`,
consumers vs receiver claims.  `Spurious = TRUE` lets a fiber resume early; it hides lost wake-ups from the deadlock
check (a waiter can always "wake"), so the models run with it off.  A mutant whose `seal()` wakes no receiver
deadlocks in 7 states (`MCChannel_bounded`): the check has teeth.

Result (2026-12-05): all six models pass (up to 140k distinct states, 10 s each).

## ChannelEnd: deadlines, select send arms, `closed()` arms, close_and_take

`ChannelEnd.tla` covers what `Channel.tla` leaves out, on one channel; `MCChannelEnd_<model>.cfg` picks a world
(rendezvous or bounded cap 1; timed senders and receivers, a select send arm, a lone `closed()` arm, a seal, a
close).

| Spec | Code |
|---|---|
| `Late(p)` | the deadline of `send_by` / `recv_by` passing (`w.now() >= deadline`, `Waiter.block` returning) |
| `TSend`, `AwaitTaken` | `send_by(x, deadline)` / `put_locked(now_only = false)`, `await_taken` (rendezvous pop-back) |
| `TRecv`, `TakeLocked` | `recv_by(deadline)`, `take_locked` (its `ended` wake of the enders) |
| `SelSendTry`, `SelSendEnlist` | `SelectArm.send` (`send_by(x, NOW)`, the rendezvous hand-over), `select_enlist(as_sender)` |
| `EnderTry`, `EnderEnlist` | `SelectArm.closed` (`has_ended`), `select_enlist_end` (the `enders` list) |
| `SelWait`, `SelDelist` | `Select.wait` (no timer arm: only a choice ends it), `delist_all` |
| `Seal`, `Close` | `seal()`, `close_and_take()` |
| `el` | `enders` |
| `FixEnders` | the `enders.wake_all()` in `await_taken`'s pop-back (TRUE: the code since tla-fix-rendezvous-ender) |

Checked: deadlock (a `closed()` arm waiting on an ended channel, or any waiter nobody wakes), `NoDuplicate`,
`OkNotBack`, `RendezvousOk`, `Bounded`, `Conservation`, `EnderSawEnd`, `ListedOnce`.  A `closed()` arm still waiting
on a channel that has not ended (a value left, nobody to receive it) is a normal end of a run (`AllDone`).

Bug found (2026-12-05, lane tla-fix-rendezvous-ender): with `FixEnders = FALSE` the `end_timeout` model deadlocks in
7 steps: a rendezvous `send_timeout` puts its value; `seal()` sees a value queued and wakes no ender; the deadline
passes and `await_taken` takes the value back, leaving the channel sealed and empty with the `closed()` arm asleep.
Regression: `sealed_then_sender_timed_out` in tests/run/select_runtime.charmi.

Result (2026-12-05): all five models pass (up to 4.3k distinct states, 2 s each).  Not modelled: select timer arms
(they only add an exit), consumers vs receiver claims, unbounded channels.

## PoolScope: the persistent pool's park/unpark and scope join

`PoolScope.tla` models `Pool` (std/thread/parked.charmi): workers that park on one futex word,
`Pool.scope` handing tasks to the queue and helping at its end, `Pool.deinit`.  `MCPoolScope_<model>.cfg`: two
workers with a nesting and a self-spawning task, one worker with every task kind, an idle pool.

| Spec | Code |
|---|---|
| `queue`, `pending[s]`, `epoch`, `sleepers`, `stop` | `Workers.jobs`, a scope's `pending`, `Workers.epoch` / `sleepers` / `stop` |
| `OwnerSpawn`, `TaskBody` (fork, nest) | `submit` (from `Group.spawn_sized`) |
| "loop" frame `Look`/`JoinDone`/`Take`/`WorkerExit`/`ParkInc`/`FutexWait`/`ParkDec` | `worker_main`, `help_until_done`, `park` |
| `BumpEpoch`, `BumpWake` | `bump` |
| `TaskFinish` | `PoolTask(F).run`'s count and last-task bump |
| `OwnerStop`, `OwnerJoinWorkers` | `stop_workers` |

Checked: deadlock (a lost wake-up), `JoinAfterTasks` (no join returns before its scope's tasks end), `NoLostTask`,
`NoWorkerLeak`, `EventuallyDone`.  A mutant whose last task does not bump deadlocks at depth 42 (`one_worker`).

Result (2026-12-06): all three models pass (`two_workers` 1.6M distinct states, 255 s with 2 workers).

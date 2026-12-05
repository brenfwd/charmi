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

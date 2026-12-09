# The build daemon (docs/design/agent-lsp-cli.md "Build daemon")

| Spec | Action | Code |
|---|---|---|
| Lifecycle | Connect, TakeLock, Recheck, Ready | `daemon.client` (connect, start under `<sock>.lock`, wait for the ready line) |
| Lifecycle | Serve, Stop, Shutdown, Crash | `daemon.serve` (answer, stop request, drain and unlink under the lock) |
| Scheduler | Submit, Dispatch, Finish | `daemon.sched` (snapshot, join or queue, admission by slots, interactive first) |
| Scheduler | Leave, Checkpoint, Edit | `daemon.sched` (disconnect cancels a job nobody waits for; an edit is a new version) |

Teeth (checked once, 2026-12-09): a Recheck that spawns without re-connecting violates `OneServing`; a Submit
that joins a stopping job without reviving it violates `NoOrphanWait`.

# TLA+ specs

Model-checked designs of Charmi's concurrent code and of its tooling's state machines (skill `charmi-tla`).
Each area has its own directory and README mapping the spec to the code; `./x tla check <dir>/MC*.tla` (or the
spec) checks every `*_<model>.cfg` next to it.  Toolchain: `./x tla install` (tools/tla/install.sh).

| Area | Spec | Code | Models |
|---|---|---|---|
| `sync/` | `Channel.tla` | std/sync/channels.charmi, std/sync/wait.charmi | bounded, rendezvous, select, close |
| `sync/` | `ChannelEnd.tla` | channels.charmi deadlines, select send arms, `closed()` arms, close_and_take | end_timeout, send_arm, close, bounded, bounded_close |
| `fiber/` | `SelectWake.tla` | std/fiber/waits.charmi `park_selected`, queues.charmi wake paths | fixed |
| `lock/` | `LockWord.tla` | std/sys.charmi `lock_word`, `unlock_word` | three |
| `queue/` | `RedStage.tla` | tools/coord/queue_policy.py, queue_runner.py `settle_red` | 1 lane, 2 lanes |
| `queue/` | `EntryFiles.tla` | queue_runner.py `Entry.move` and its four actors | fixed (2 and 3 lanes), pre-fix |
| `coord/` | `Autopilot.tla` | tools/coord/autopilot.py, tools/master_ci.sh `heavy_wait` | safe, install-gap |
| `build/` | `BuildCache.tla` | charmc/src/build/buildcache.charmi `write_atomic`, `load_in` | procs, threads, threads-torn |

A `<Spec>.<name>.cfg` (a dot, not `_`) is a model that fails by design (a bug before its fix, a known gap); `./x tla
check` skips it unless named with `--cfg`.

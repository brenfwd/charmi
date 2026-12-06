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

## Deep models (idle or overnight runs, not the gate)

Every spec has a `*_deep.cfg`: larger constants (3-4 actors, more values and rounds) and, where meaningful,
liveness under weak fairness (every send settles, every waiter wakes or times out, every run terminates, every
started CI run reaches a verdict).  `./x tla check SPEC` skips them; `--deep` checks only them.  They take minutes
to an hour each, so run them one at a time under the shared lock when the machine is idle:

```
flock ~/.cache/charmi-tla.lock ./x tla check specs/tla/sync/MCChannel.tla --deep --workers 4 --heap 4g --timeout 2400
# the security specs keep their models beside an MC prefix: name the config
flock ~/.cache/charmi-tla.lock ./x tla check specs/tla/security/rpc/RpcPeer.tla --cfg specs/tla/security/rpc/MCRpcPeer_deep.cfg
```

Bounded symbolic runs: `./x tla check SPEC --apalache --length 20 --cfg ...` (Apalache checks invariants, not
liveness).  Results are in each area's README.

### Deep results (2026-12-06, 4 workers, 4g heap)

| model | states (distinct) | time | verdict |
|---|---|---|---|
| sync MCChannel_deep | 224k (84k) | 1 min | pass |
| sync MCChannel_select_deep | >8.7M distinct, queue not drained | >1400 s | TIMEOUT (shrink constants) |
| sync MCChannelEnd_deep | 16.7M (4.0M) | 7.6 min | pass |
| sync MCChannelEnd_bounded_deep | 15.0M (4.4M) | 17 min | pass |
| lock MCLockWord_deep | 25.5M (7.1M) | 5.8 min | pass |
| fiber MCSelectWake_deep | 102 (59) | 1 s | pass |
| queue RedStage_deep | 17.7M (1.1M) | 4.2 min | pass |
| queue EntryFiles_deep | 53k (13k) | 3 s | pass |
| build BuildCache_deep | 7.9k (2.0k) | 1 s | pass |
| coord Autopilot_deep | 2.8M (631k) | 27 s | pass |
| security MCRpcPeer_deep | 299k (95k) | 2 s | pass |
| security MCSessionCookie_deep | 115M (17.8M) | 2 min | pass |

Apalache needs `@type` annotations on every VARIABLE; BuildCache.tla has none yet (not run).

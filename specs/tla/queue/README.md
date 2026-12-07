# The landing queue's red stage

`RedStage.tla` models what the queue runner does with one red stage: `queue_policy.decide` line for line, driven
by `settle` and the runner's `do` (queue_runner.py `settle_red`), with the trunk-red record (`note_trunk_red`,
`drop_green_items`).  The probes are the environment: TLC tries every outcome, constrained only by `trunkRed`, what
is really red on origin/<trunk>.

| Spec | Code |
|---|---|
| `red` | `queue_policy.Red` (`None`/`Yes`/`No` for its `bool | None` fields) |
| `Decide` | `queue_policy.decide` |
| `Step` (one per decision), `steps` | `settle`'s loop and its bound `INFRA_RETRIES + 6` |
| `Retry`, `Rerun`, `ProbeBase`, `Bisect` | `do`'s branches in `settle_red`: `rerun_stage`, `kit.rerun` (incl. bootstrap's stage kit), `base_verdict`, `bisect` |
| `ProbeBase`'s `failing` | `kit.items_of(text) or kit.items` when red |
| `record` | the trunk-red file's items for the stage (`trunk_red()["stages"][stage]`) |

Checked: `Settles`, `BlameAfterBase` and `NoBlameForTrunkRed` (queue_policy invariant 2), `WaiveSound`,
`InfraNotBlamed` (invariant 3), `RecordKept` (a record is dropped only when the trunk is green on its items).

Found (2026-12-05):
- `RecordKept`: a green base probe dropped the stage's whole trunk-red record (8128c5bf1).  Trace: trunk red on
  `a`, recorded; a lane red on its own `b`; the base runs `b` green; record `{a}` -> `{}`.  Fixed in lane
  `queue-trunk-red-record` (`drop_green_items`: only the items the probe ran green leave the record); this spec
  models the fix.
- `InfraNotBlamed` as the docstring stated it ("until the same stage passes on the base") does not hold: a lane
  whose timed-out stage names a target the base passes (or lacks) while the base is red on another is held.  That is
  `decide`'s intent; the docstring was changed to say so, and the invariant checks the stated rule.

# The lane records

`EntryFiles.tla` models the lane files (one JSON per lane in one state directory) and the four actors that move
them at once, each through an `Entry` it read earlier: the gated thread, the fast-lane thread, the precheck thread
and `./x queue rm`.  `Fixed` selects the code as fixed in lane `tla-fix-entry-move`.

| Spec | Code |
|---|---|
| `loc`, `Move` | the state directories; `Entry.move` (queue_runner.py) under `entry_lock` |
| `GList`, `GWalk`, `GWalked` | `next_train`: `pending()`, then "already on master" / `pick_batch` + `start_train` |
| `GLand` | `run_batch`: `land`, then `e.move("landed", merge=...)` |
| `FPush`, `FRecord` | `fast_lane.land`: the push under `push_lock`, then `entry.move("landed", merge=...)` |
| `FRelease` | `release_moved` (needs-author -> pending) |
| `PStart`, `PExists`, `PHold` | `fast_lane.precheck`: the check, `os.path.exists(entry.path)`, `hold` -> `hold_for_author` |
| `CliList`, `CliRm` | `cmd_rm` |

Checked (`_fixed`, `_fixed3`): `OneState` (no lane lost or in two states), `LandOnce`, `LandedHasMerge` (a lane the
queue pushed records its merge: `fast_lane.revert_culprit` finds it by that).

Found (2026-12-05), `EntryFiles.pre-fix.cfg` (run it with `--cfg`; it fails by design):
- `LandedHasMerge`: `next_train` listed a fast lane; the fast thread pushed and recorded it with its merge; the
  stale listing then saw its tip on master and `Entry.move` (the file gone: "record it all the same") rewrote
  `landed/<lane>.json` as "already on master", without the merge: master-ci's RED could no longer revert it.
- `OneState`: `queue rm` (or the precheck's hold) of a lane another actor moved meanwhile wrote a second file: the
  lane sat in `landed` and `removed` (or `train` and `needs-author`).
- Fixed in `tla-fix-entry-move`: `Entry.move` moves nothing (returns False) when its file has left; `start_train`,
  `join_priority`, `hold_for_author` and `cmd_rm` act on that; `next_train` leaves fast and optimistic lanes to the
  fast path.  Tests: tests/unit/test_queue_v2.py `test_a_stale_entry_*`, `test_a_precheck_hold_*`,
  `test_a_lane_the_precheck_held_first_*`, `test_next_train_leaves_a_fast_lane_*`.

# The lane lifecycle

`QueueLife.tla` models a lane from `add` to `landed`: the gated batch (preflight, regen and bootstrap fold into
`Spot` and `Smoke`, which behave alike), evict/hold/split, the trunk push, the fast-lane thread racing it, the two
callers of `release_moved`, a runner crash and its resume, and authors pushing at any time.  The lanes' faults are
chosen in `Init` (`spotBad`, `smokeBad`; version `MaxV` is always the author's good fix); `NeedsAB` makes lane a's
tests pass only with b's work.  Switches select old or fixed code (header of the spec).

| Spec | Code |
|---|---|
| `Pick` | `next_train` -> `pick_batch`, `start_train`, `merge_train` (`record_merged_tips`) |
| `Resume`, `ResumeLanded` | `next_train`'s train/ branch: RESUMED when integ is not on the trunk, else re-batched |
| `Spot`, `prog`, `ReuseOK` | `Steps.spot`, `spot_progress`, `spot-progress.json` (written only when a chunk ran green) |
| `Smoke`, `dev` | `Steps.smoke`, `ensure_dev_charmc` (`DEV_STAMP`), `probe_smoke`; base via `base_verdict` |
| `Evict(l, next)` | `evict_lane` (`hold_for_author` at `merged_tip`, `merge_train` of the rest), `resume_at = stage` |
| split branch of `Smoke` | `Action.SPLIT` -> `back_to_pending(quiet=True)` |
| `Land`, `Record` | `land()` (push under `push_lock`; master moved -> merge it, spot again), `run_batch`'s `e.move("landed")` |
| `FPrepare`, `FCheck`, `FPush`, `FRecord` | `fast_lane.land`: `prepare`, `check`, push, `entry.move("landed")` |
| `RList(r, l)`, `RMove(r, l)` | `release_moved` from `release_loop` ("thread") and `run_pass` ("pass") |
| `Crash` | systemd restart: thread memory lost; files, origin, build/dev and (if `ProgressPersist`) the record stay |

Invariants: `TrunkGreen`, `NoHiddenRed`, `NoRepeatRun`, `HeldAtChecked`, `NoInnocentHold`, `LandedHasMerge`,
`ReleaseOnMove`, `LandedOnTrunk`; liveness (`_fixed`, weak fairness on every runner action, none on pushes and
crashes): `Released` (a held lane whose branch moved leaves needs-author), `BatchEnds`, `Decided`.

| Model | Result |
|---|---|
| `_fixed` (2 gated lanes, all fixes, liveness) | green, 77k states, depth 27 |
| `_fast` (+ a fast lane) | green, 4.4M states, depth 36 |
| `_subset` (today's spot_progress, independent lanes) | green |
| `_hold-now`, `_stale-dev`, `_no-progress` | today's earlier bugs, reachable: `HeldAtChecked` (e5cb08670), `NoInnocentHold` (fc619ba7e), `NoRepeatRun` (39a2f8818) |
| `_moved-tip` | `TrunkGreen`: bug `queue-evict-remerge-moved-tip`; `_moved-tip-fixed` re-merges at the tested tips |
| `_crash-record` | `LandedHasMerge`: bug `queue-crash-between-push-and-record` |
| `_release-listed` | `ReleaseOnMove`: bug `queue-release-stale-entry-aba` |
| `_needs` | `NoHiddenRed`: design limit, see below |

Found (2026-12-06):
- `_moved-tip`: an eviction (also a STALE re-merge) merges the rest at their branches' tips now, but resumes after
  the red stage; a tip pushed during the run lands without the earlier stages.  Trace: batch {a1, b1}, spot green,
  a pushes a2, smoke red, b evicted, `merge_train` records a2, resume at smoke, a2 lands, its tests never ran.
- `_crash-record`: a restart between the trunk push and the landed record re-batches the lanes (integ is on the
  trunk, so not RESUMED) and records them with no merge: master-ci cannot revert them.
- `_release-listed`: two `release_moved` callers; one releases, the lane is held again at its new tip, the other's
  stale Entry (held_at of before) releases it again although the branch did not move.
- Design limit, not filed: a lane whose tests pass only with another lane of the batch (`NeedsAB`) lands without
  it after that lane's eviction (`resume_at` skips the earlier stages; spot progress carries over).  `spot_progress`
  also carries over after SPLIT, REQUEUE and DEFERRED, not only the eviction its docstring names (`_subset` vs a
  scope "evict").  master-ci's full tier is the backstop the docstring cites.

## Waves (2026-12-07)

`Wave=TRUE` models `queue_runner.WAVE`: every pending lane rides the batch (no precheck), nothing runs smoke before
the push, and `MasterCI` reverts a smoke-breaking lane after the landing.  `Clash` names lane versions that conflict
with other lanes' work: `Dispatch` (`dispatch_resolver`, one bug queue entry per wave) and `Resolve` (the resolver's
push) replace the hold for the author; `Guard` is `land()`'s `unresolved_conflicts` check.  `TrunkGreen` (an
invariant of the gated cfgs) becomes `EventuallyGreen` (a red trunk is eventually green), plus `NoConflictedPush`
and `ConflictLands`.  `QueueLife_wave.cfg`: green with liveness (48,659 states).  `QueueLife_wave-noguard.cfg`:
`NoConflictedPush` fails (two clashing lanes merged in one wave, pushed), which the guard prevents.

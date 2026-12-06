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

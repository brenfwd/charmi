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

"""The landing queue's decisions, as pure functions (no git, no processes): the lane state machine and what the
runner does with a red stage.  tools/coord/queue_runner.py and fast_lane.py act on them; the unit tests drive them
against simulated trunks and lanes (tests/unit/test_queue_policy.py).

Invariants this module holds by construction:

1. No action waits for a person.  `Action` has no "wait for a fixer" member: every red stage ends in the stage
   counting as green (FLAKE, WAIVE), the candidate changing (EVICT, HOLD, SPLIT) or a bounded retry (RERUN, RETRY,
   REQUEUE).  A fix is a lane like any other (`./x queue add --priority`); nobody pushes integ or the trunk by hand.
2. A lane is blamed (EVICT, HOLD) only after the failing items were run on the base alone (`base_red is not None`):
   what is red on the base is never a lane's.  A base that is red the same way waives the stage (WAIVE): a red
   trunk blocks neither its fix nor the lanes behind it.
3. Infrastructure (a timeout, a kill, a compiler that did not build) is never a lane's failure until its failing
   items ran on the base alone without an infrastructure failure, and the candidate fails one the base does not
   (or one the base does not have).  specs/tla/queue/RedStage.tla checks 2 and 3 against `decide`.
4. A candidate of several lanes whose red is not pinned on one of them is split (each lane rides alone, where 2
   decides): one broken lane costs the others one batch, never a wait.
"""

from __future__ import annotations

import re
from typing import NamedTuple

# --- lane states (one directory of the queue each) and the legal moves between them -------------------------------

PENDING = "pending"  # queued: waits for its check (fast, optimistic) or a batch (gated)
TRAIN = "train"  # in the gated batch in flight
HELD = "needs-author"  # held at a tip until the branch moves (or, for INFRA, until a deadline)
LANDED = "landed"
REMOVED = "removed"

TRANSITIONS: dict[str, tuple[str, ...]] = {
    PENDING: (PENDING, TRAIN, HELD, LANDED, REMOVED),  # pending -> pending: reclassified, checked, backed off
    TRAIN: (TRAIN, PENDING, HELD, LANDED, REMOVED),  # train -> pending: split, deferred, the runner restarted
    HELD: (PENDING, REMOVED),  # the branch moved (RETRY)
    LANDED: (HELD,),  # master-ci named its merge: reverted on the trunk
    REMOVED: (),
}
# Who ends each state without a person acting on the queue: the proof that no lane is stuck (HELD waits for its
# author's push, which is the author's work on the lane, not an operation on the queue).
EXITS = {PENDING: "the runner's next pass", TRAIN: "the batch's verdict", HELD: "the lane's branch moving"}


def legal(old: str, new: str) -> bool:
    return new in TRANSITIONS.get(old, ())


# --- a red stage -----------------------------------------------------------------------------------------------------

INFRA_RETRIES = 1  # runs of a stage again after an infrastructure failure before the base is asked
REQUEUE_SECONDS = 600  # a candidate whose stage fails for infrastructure on the base too waits this long
INFRA_MARKERS = re.compile(r"no result in \d+ s|dev build failed|exit(?: status|-code)? 137|\bexit-124\b|"
                           r"Out of memory|oom-kill|Cannot allocate memory|No space left on device|"
                           r"git fetch origin failed")


def is_infra(out: str) -> bool:
    """Whether a stage's output shows a failure of the machine, not of the code: a timeout, a memory kill, a full
    disk, the network.  (2026-11-28: fast lanes went FAST-RED on preflight's 900 s timeout under load.)"""
    return bool(INFRA_MARKERS.search(out))


MISSING_TARGET = re.compile(r"no (?:unittest )?test matched")  # `x test` output for a target the tree lacks


def names_missing_target(out: str) -> bool:
    """`out` says a test target matches nothing: on the base, a lane's own new test, so the base's red proves nothing."""
    return bool(MISSING_TARGET.search(out))


class Action:
    RERUN = "rerun"  # run the failing items again on the candidate (the flake filter)
    FLAKE = "flake"  # green when run again: the stage counts as green
    RETRY = "retry"  # infrastructure: the same stage again
    PROBE_BASE = "probe-base"  # run the failing items on the base alone
    WAIVE = "waive"  # red on the base the same way: the stage counts as green for this candidate
    REQUEUE = "requeue"  # infrastructure on the base too: the lanes go back to pending and are tried later
    BISECT = "bisect"  # several lanes, a new failure: find the lane
    EVICT = "evict"  # the bisect named a lane: it is held, the rest go on
    SPLIT = "split"  # several lanes, no lane named: each rides alone
    HOLD = "hold"  # one lane, a failure the base does not have: it is held

    TERMINAL = (FLAKE, WAIVE, REQUEUE, EVICT, SPLIT, HOLD)
    BLAMES = (EVICT, HOLD)


class Red(NamedTuple):
    """What is known about a candidate's red stage; `decide` names the next step, the runner fills in a field."""
    lanes: int  # lanes in the candidate (1 on the fast path)
    items: frozenset  # what failed: test targets, smoke checks, preflight files; {stage} when nothing is named
    infra: bool = False  # the output is an infrastructure failure (is_infra)
    tries: int = 0  # times the stage was run again for infrastructure
    rerun_red: bool | None = None  # the items run again on the candidate: still red?  None: not run (yet)
    can_rerun: bool = True  # the items can be run again alone, cheaply
    base_red: bool | None = None  # the items on the base alone: red?  None: not probed yet
    base_infra: bool = False  # ... and that run was an infrastructure failure
    base_items: frozenset = frozenset()  # what failed on the base
    base_unmatched: bool = False  # the base's run named a target that matches no test there (it does not exist on the base)
    culprit: bool | None = None  # the bisect named a lane?  None: not bisected yet

    @property
    def new_items(self) -> frozenset:
        """The failures the base does not have."""
        return self.items - self.base_items if self.base_red else self.items


def decide(red: Red) -> str:
    """The next step for a red stage.  Total: every Red has an action, and every chain of actions ends in a
    terminal one after at most INFRA_RETRIES + 4 steps (each non-terminal action fills a field in for good)."""
    if red.infra and red.tries < INFRA_RETRIES:
        return Action.RETRY
    if not red.infra and red.can_rerun and red.rerun_red is None:
        return Action.RERUN
    if red.rerun_red is False:
        return Action.FLAKE
    if red.base_red is None:
        return Action.PROBE_BASE
    if red.base_infra:
        return Action.REQUEUE
    if red.base_red and not red.new_items and not red.base_unmatched:  # a missing target is no evidence
        return Action.WAIVE
    if red.lanes <= 1:
        return Action.HOLD
    if red.infra:  # a timeout the base does not have: probing prefixes would each cost the timeout
        return Action.SPLIT
    if red.culprit is None:
        return Action.BISECT
    return Action.EVICT if red.culprit else Action.SPLIT


def settle(red: Red, do) -> tuple[str, Red]:
    """Drive `decide` to a terminal action: `do(action, red)` carries out a non-terminal one and returns the Red
    with what it learned.  The terminal action and the final Red."""
    for _ in range(INFRA_RETRIES + 6):
        action = decide(red)
        if action in Action.TERMINAL:
            return action, red
        red = do(action, red)
    raise AssertionError(f"decide did not settle: {red}")  # unreachable: see decide's bound

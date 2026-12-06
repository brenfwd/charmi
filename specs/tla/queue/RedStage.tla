------------------------------ MODULE RedStage ------------------------------
(***************************************************************************)
(* The landing queue's handling of one red stage: queue_policy.decide /    *)
(* settle (tools/coord/queue_policy.py) driven by the runner's `do`        *)
(* (queue_runner.py settle_red), with the trunk-red record                 *)
(* (note_trunk_red / clear_trunk_red) that `./x queue list` shows.         *)
(*                                                                         *)
(* The runner's probes are the environment: TLC tries every outcome a run  *)
(* can have, constrained only by what is true of the trunk (`TrunkRed`:    *)
(* the items red on origin/<trunk> alone).  See README.md for the mapping. *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS
    Items,          \* test targets / checks a stage can name; includes Stage
    Stage,          \* the item a stage that names nothing reports (stage_kit)
    LaneNew,        \* targets only the candidate has (its new tests): "no test matched" on the base
    Lanes,          \* lanes in the candidate (1: the fast path)
    InfraRetries    \* queue_policy.INFRA_RETRIES

None == "none"   \* Red's `bool | None` fields are None, Yes or No
Yes == "yes"
No == "no"
YN(b) == IF b THEN Yes ELSE No
Terminal == {"flake", "waive", "requeue", "evict", "split", "hold"}
Blames == {"evict", "hold"}

VARIABLES
    red,        \* queue_policy.Red
    action,     \* the last action decided ("" before the first)
    steps,      \* do() calls so far (settle allows InfraRetries + 6)
    trunkRed,   \* what is red on the trunk alone (fixed for one settlement)
    record,     \* the trunk-red record's items for this stage ({} when none)
    lostRed     \* history: a record was dropped while the trunk was still red on its items

vars == <<red, action, steps, trunkRed, record, lostRed>>

RedRec(items, infra, canRerun) ==
    [lanes |-> Lanes, items |-> items, infra |-> infra, tries |-> 0, rerun_red |-> None, can_rerun |-> canRerun,
     base_red |-> None, base_infra |-> FALSE, base_items |-> {}, base_unmatched |-> FALSE, culprit |-> None]

NonEmpty == (SUBSET Items) \ {{}}

NewItems(r) == IF r.base_red = Yes THEN r.items \ r.base_items ELSE r.items

\* queue_policy.decide, line for line.
Decide(r) ==
    IF r.infra /\ r.tries < InfraRetries THEN "retry"
    ELSE IF ~r.infra /\ r.can_rerun /\ r.rerun_red = None THEN "rerun"
    ELSE IF r.rerun_red = No THEN "flake"
    ELSE IF r.base_red = None THEN "probe-base"
    ELSE IF r.base_infra THEN "requeue"
    ELSE IF r.base_red = Yes /\ NewItems(r) = {} /\ ~r.base_unmatched THEN "waive"
    ELSE IF r.lanes <= 1 THEN "hold"
    ELSE IF r.infra THEN "split"
    ELSE IF r.culprit = None THEN "bisect"
    ELSE IF r.culprit = Yes THEN "evict" ELSE "split"

Init ==
    /\ trunkRed \in SUBSET (Items \ LaneNew)
    /\ record \in SUBSET (Items \ LaneNew)   \* whatever earlier batches recorded, true or stale
    /\ \E items \in NonEmpty, infra \in BOOLEAN, canRerun \in BOOLEAN : red = RedRec(items, infra, canRerun)
    /\ action = ""
    /\ steps = 0
    /\ lostRed = FALSE

\* settle_red's do(action, red): one non-terminal action carried out, its outcome chosen by the environment.
Retry ==   \* rerun_stage(): green, or red again (a new kit from the new output)
    \/ red' = [red EXCEPT !.infra = FALSE, !.rerun_red = No, !.tries = @ + 1]
    \/ \E items \in NonEmpty, infra \in BOOLEAN, canRerun \in BOOLEAN :
           red' = [red EXCEPT !.items = items, !.infra = infra, !.tries = @ + 1, !.can_rerun = canRerun]

Rerun ==   \* kit.rerun(): the failing items again on the candidate (bootstrap green: only the stage can tell)
    \/ red' = [red EXCEPT !.rerun_red = Yes]
    \/ red' = [red EXCEPT !.rerun_red = No]
    \/ red' = [red EXCEPT !.items = {Stage}, !.can_rerun = FALSE]

\* base_verdict: the items on the trunk alone.  Red iff one of them is red there, or one is the lane's own new
\* target ("no test matched"), or the machine failed.  failing = items_of(text) or kit.items.
ProbeBase ==
    \E baseInfra \in BOOLEAN :
        LET unmatched == red.items \cap LaneNew # {}
            named == red.items \cap trunkRed
            baseRed == baseInfra \/ named # {} \/ unmatched
            failing == IF ~baseRed THEN {} ELSE IF named # {} THEN named ELSE red.items
            \* queue_runner.py do(PROBE_BASE): the record loses the items this probe ran green on the base
            \* (2026-12-05 fix; it dropped the whole stage on any green or unmatched probe, losing a red it
            \* never ran: this spec's first counterexample)
            drop == IF baseInfra THEN {} ELSE record \cap (red.items \ failing)
        IN /\ red' = [red EXCEPT !.base_red = YN(baseRed), !.base_infra = baseInfra, !.base_items = failing,
                                 !.base_unmatched = unmatched]
           /\ record' = record \ drop
           /\ lostRed' = (lostRed \/ drop \cap trunkRed # {})

Bisect == \E found \in BOOLEAN : red' = [red EXCEPT !.culprit = YN(found)]

Step ==
    /\ action \notin Terminal
    /\ LET a == Decide(red) IN
       /\ action' = a
       /\ IF a \in Terminal THEN
              /\ UNCHANGED <<red, steps, lostRed>>
              \* note_trunk_red: a waived stage is recorded with the base's failing items
              /\ record' = IF a = "waive" THEN red.base_items ELSE record
          ELSE
              /\ steps' = steps + 1
              /\ \/ a = "retry" /\ Retry /\ UNCHANGED <<record, lostRed>>
                 \/ a = "rerun" /\ Rerun /\ UNCHANGED <<record, lostRed>>
                 \/ a = "probe-base" /\ ProbeBase
                 \/ a = "bisect" /\ Bisect /\ UNCHANGED <<record, lostRed>>
    /\ UNCHANGED trunkRed

Done == action \in Terminal /\ UNCHANGED vars

Next == Step \/ Done
Spec == Init /\ [][Next]_vars

\* Liveness (the _deep model): settle_red always ends in a terminal action.
LiveSpec == Spec /\ WF_vars(Step)
Terminates == <>(action \in Terminal)

-----------------------------------------------------------------------------
(* Properties: queue_policy's docstring invariants, and the record's.       *)

\* settle's loop bound: a terminal action within InfraRetries + 6 decisions (else AssertionError).
Settles == action \notin Terminal => steps < InfraRetries + 6

\* 2. A lane is blamed only after the failing items ran on the base alone.
BlameAfterBase == action \in Blames => red.base_red # None

\* 2. What is red on the base is never a lane's: no blame when every failure is red on the trunk.
NoBlameForTrunkRed == action \in Blames => ~(red.items \subseteq trunkRed)

\* A stage is waived only for failures the trunk really has.
WaiveSound == action = "waive" => red.items \subseteq trunkRed

\* 3. Infrastructure is never a lane's failure until its failing items ran on the base alone without an
\* infrastructure failure, and the candidate fails one the base does not.  (The docstring said "until the
\* same stage passes on the base"; TLC showed decide also holds a lane whose timed-out stage names a target
\* the base passes or does not have while the base is red on another: the docstring now says what decide does.)
InfraNotBlamed == (action \in Blames /\ red.infra) =>
    (red.base_red # None /\ ~red.base_infra /\ (NewItems(red) # {} \/ red.base_unmatched))

\* The trunk-red record is dropped only when the trunk is green on what it names.
RecordKept == ~lostRed
=============================================================================

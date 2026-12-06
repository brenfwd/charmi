----------------------------- MODULE EntryFiles -----------------------------
(***************************************************************************)
(* The landing queue's lane records: one JSON file per lane in one state  *)
(* directory (pending, train, needs-author, landed, removed), moved by    *)
(* `Entry.move` (tools/coord/queue_runner.py) under entries.lock, by four *)
(* actors that run at once:                                                *)
(*   - the gated thread (`next_train`, `run_batch`): lists pending, then   *)
(*     walks the list ("already on master" -> landed; a batch -> train;   *)
(*     a green batch pushes the trunk and records landed with its merge); *)
(*   - the fast-lane thread (`fast_lane.land`, `release_moved`): pushes a *)
(*     fast lane, then records it landed with its merge;                  *)
(*   - the precheck thread (`fast_lane.precheck`): a red check holds the  *)
(*     gated lane it listed, after an `os.path.exists` look;              *)
(*   - the CLI (`./x queue rm`): moves a pending lane to removed.         *)
(* Each actor holds an `Entry` read earlier: its `path` can be stale.     *)
(* `Fixed` switches Entry.move and next_train to the fixed code.          *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS Lanes, FastLanes, Fixed

Dirs == {"pending", "train", "needs-author", "landed", "removed"}
GatedLanes == Lanes \ FastLanes

VARIABLES
    loc,        \* lane -> the set of state directories holding a file of it (the queue is right iff one)
    merge,      \* lane -> whether its landed file records its merge commit (fast_lane.revert_culprit needs it)
    pushed,     \* lane -> times its work was pushed to the trunk
    onTrunk,    \* lanes whose tip is an ancestor of origin/<trunk>
    gList,      \* next_train's pending() snapshot still to walk
    gPc,        \* "idle" | "walk" | "batch"
    batch,      \* the lanes the gated batch holds
    fPc, fLane, \* fast thread: "idle" | "pushed" (lane pushed, not yet recorded)
    pPc, pLane, \* precheck thread: "idle" | "checking" | "seen" (exists() was true)
    cliLane     \* `queue rm`: the lane it listed in pending ("" when idle)

vars == <<loc, merge, pushed, onTrunk, gList, gPc, batch, fPc, fLane, pPc, pLane, cliLane>>

(* Entry.move(dst) of an Entry whose path is `src`, atomically under entries.lock.  The code before the fix   *)
(* writes the target even when `src` is gone (another actor moved the lane), keeping both files; the fix     *)
(* moves nothing then.                                                                                       *)
Move(l, src, dst, withMerge) ==
    IF Fixed /\ src \notin loc[l]
    THEN UNCHANGED <<loc, merge>>
    ELSE /\ loc' = [loc EXCEPT ![l] = (@ \ {src}) \cup {dst}]
         /\ merge' = IF dst = "landed" THEN [merge EXCEPT ![l] = withMerge] ELSE merge

Init ==
    /\ loc = [l \in Lanes |-> {"pending"}]
    /\ merge = [l \in Lanes |-> FALSE]
    /\ pushed = [l \in Lanes |-> 0]
    /\ onTrunk = {}
    /\ gList = {} /\ gPc = "idle" /\ batch = {}
    /\ fPc = "idle" /\ fLane = ""
    /\ pPc = "idle" /\ pLane = ""
    /\ cliLane = ""

---------------------------------------------------------------------------
(* next_train: `for e in pending()` (the snapshot), then each entry in turn. *)
GList ==
    /\ gPc = "idle"
    /\ gList' = {l \in Lanes : "pending" \in loc[l] /\ (Fixed => l \in GatedLanes)}
    /\ gPc' = "walk"
    /\ UNCHANGED <<loc, merge, pushed, onTrunk, batch, fPc, fLane, pPc, pLane, cliLane>>

GWalk ==
    /\ gPc = "walk"
    /\ \E l \in gList :
        /\ gList' = gList \ {l}
        /\ IF l \in onTrunk
           THEN /\ Move(l, "pending", "landed", FALSE)        \* LANDED (already on master)
                /\ UNCHANGED batch
           ELSE IF l \in GatedLanes
           THEN /\ Move(l, "pending", "train", FALSE)         \* pick_batch + start_train
                /\ batch' = IF Fixed /\ "pending" \notin loc[l] THEN batch ELSE batch \cup {l}  \* start_train drops a lane it could not move
           ELSE UNCHANGED <<loc, merge, batch>>
    /\ UNCHANGED <<pushed, onTrunk, gPc, fPc, fLane, pPc, pLane, cliLane>>

GWalked ==
    /\ gPc = "walk" /\ gList = {}
    /\ gPc' = IF batch = {} THEN "idle" ELSE "batch"
    /\ UNCHANGED <<loc, merge, pushed, onTrunk, gList, batch, fPc, fLane, pPc, pLane, cliLane>>

(* run_batch: the green batch lands (push under push.lock), then each lane is recorded landed. *)
GLand ==
    /\ gPc = "batch"
    /\ pushed' = [l \in Lanes |-> IF l \in batch THEN pushed[l] + 1 ELSE pushed[l]]
    /\ onTrunk' = onTrunk \cup batch
    /\ loc' = [l \in Lanes |-> IF l \in batch /\ (~Fixed \/ "train" \in loc[l])
                               THEN (loc[l] \ {"train"}) \cup {"landed"} ELSE loc[l]]
    /\ merge' = [l \in Lanes |-> IF l \in batch /\ (~Fixed \/ "train" \in loc[l]) THEN TRUE ELSE merge[l]]
    /\ batch' = {} /\ gPc' = "idle"
    /\ UNCHANGED <<gList, fPc, fLane, pPc, pLane, cliLane>>

---------------------------------------------------------------------------
(* fast_lane.land: its `landable` entry is pushed, then moved to landed with the merge. *)
FPush ==
    /\ fPc = "idle"
    /\ \E l \in FastLanes :
        /\ "pending" \in loc[l] /\ l \notin onTrunk
        /\ pushed' = [pushed EXCEPT ![l] = @ + 1]
        /\ onTrunk' = onTrunk \cup {l}
        /\ fPc' = "pushed" /\ fLane' = l
    /\ UNCHANGED <<loc, merge, gList, gPc, batch, pPc, pLane, cliLane>>

FRecord ==
    /\ fPc = "pushed"
    /\ Move(fLane, "pending", "landed", TRUE)
    /\ fPc' = "idle" /\ fLane' = ""
    /\ UNCHANGED <<pushed, onTrunk, gList, gPc, batch, pPc, pLane, cliLane>>

(* release_moved: a held lane whose branch moved goes back to pending (the push is the environment). *)
FRelease ==
    /\ \E l \in Lanes :
        /\ "needs-author" \in loc[l]
        /\ Move(l, "needs-author", "pending", FALSE)
    /\ UNCHANGED <<pushed, onTrunk, gList, gPc, batch, fPc, fLane, pPc, pLane, cliLane>>

---------------------------------------------------------------------------
(* precheck_one / precheck: the check runs, `os.path.exists(entry.path)`, then hold() on red. *)
PStart ==
    /\ pPc = "idle"
    /\ \E l \in GatedLanes : "pending" \in loc[l] /\ l \notin onTrunk /\ pPc' = "checking" /\ pLane' = l
    /\ UNCHANGED <<loc, merge, pushed, onTrunk, gList, gPc, batch, fPc, fLane, cliLane>>

PExists ==
    /\ pPc = "checking"
    /\ IF "pending" \in loc[pLane] THEN pPc' = "seen" /\ pLane' = pLane ELSE pPc' = "idle" /\ pLane' = ""
    /\ UNCHANGED <<loc, merge, pushed, onTrunk, gList, gPc, batch, fPc, fLane, cliLane>>

PHold ==   \* red: hold_for_author (green: update_entry, which raises when the file moved: harmless)
    /\ pPc = "seen"
    /\ Move(pLane, "pending", "needs-author", FALSE)
    /\ pPc' = "idle" /\ pLane' = ""
    /\ UNCHANGED <<pushed, onTrunk, gList, gPc, batch, fPc, fLane, cliLane>>

---------------------------------------------------------------------------
(* cmd_rm: `for e in pending() + needing_author()`, then e.move("removed"). *)
CliList ==
    /\ cliLane = ""
    /\ \E l \in Lanes : "pending" \in loc[l] /\ cliLane' = l
    /\ UNCHANGED <<loc, merge, pushed, onTrunk, gList, gPc, batch, fPc, fLane, pPc, pLane>>

CliRm ==
    /\ cliLane \in Lanes
    /\ Move(cliLane, "pending", "removed", FALSE)
    /\ cliLane' = "-"     \* one `rm` per run: keeps the model finite
    /\ UNCHANGED <<pushed, onTrunk, gList, gPc, batch, fPc, fLane, pPc, pLane>>

Next == GList \/ GWalk \/ GWalked \/ GLand \/ FPush \/ FRecord \/ FRelease \/ PStart \/ PExists \/ PHold
        \/ CliList \/ CliRm

Spec == Init /\ [][Next]_vars

\* Liveness (the _deep model): the gated and fast threads are weakly fair; the precheck, release_moved and
\* the CLI are the environment (a lane may be held and released for ever).
LiveSpec == Spec /\ WF_vars(GList) /\ WF_vars(GWalk) /\ WF_vars(GWalked) /\ WF_vars(GLand)
            /\ WF_vars(FPush) /\ WF_vars(FRecord)
LeavesPending == \A l \in Lanes : ("pending" \in loc[l]) ~> ("pending" \notin loc[l])
TrainLands == \A l \in Lanes : ("train" \in loc[l]) ~> ("train" \notin loc[l])
PushRecorded == (fPc = "pushed") ~> (fPc = "idle")

---------------------------------------------------------------------------
TypeOK == \A l \in Lanes : loc[l] \subseteq Dirs

OneState == \A l \in Lanes : Cardinality(loc[l]) = 1         \* no lane lost, none in two states
LandOnce == \A l \in Lanes : pushed[l] <= 1                   \* no lane lands twice
LandedHasMerge ==                                             \* a lane the queue pushed records its merge
    \A l \in Lanes : ("landed" \in loc[l] /\ pushed[l] = 1 /\ ~(fPc = "pushed" /\ fLane = l)) => merge[l]
=============================================================================

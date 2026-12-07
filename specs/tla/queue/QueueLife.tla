------------------------------ MODULE QueueLife ------------------------------
(***************************************************************************)
(* The queue runner's whole lane lifecycle (tools/coord/queue_runner.py,  *)
(* fast_lane.py): a gated batch through spot checks, smoke and the push   *)
(* (preflight, regen and bootstrap are folded into them: they behave the  *)
(* same way here), evict/hold/split, the fast-lane thread racing the      *)
(* batch for trunk pushes, the release thread (release_loop), the runner  *)
(* crashing and resuming (spot-progress.json, the train files, integ),    *)
(* and the master move during landing.  Authors push their branches at    *)
(* any time.  The lanes' faults are the environment, fixed in Init:       *)
(*   SpotBad   lane versions whose own tests fail                          *)
(*   SmokeBad  lane versions that break the smoke stage                    *)
(*   NeedsAB   lane "a"'s tests pass only with lane "b"'s work in the tree *)
(* Version MaxV of a lane is always good: its author's fix.               *)
(* A tree is a set of <<lane, version>> pairs (the trunk is one too).     *)
(*                                                                         *)
(* Switches (TRUE = today's code unless the README says otherwise):        *)
(*   SpotScope   "subset": spot_progress as it is (same tree, or same     *)
(*               trunk base and lane tips a subset of the record's);      *)
(*               "evict": the subset rule only within one batch's run;    *)
(*               "tree": identical tree only                               *)
(*   HoldAtChecked   a hold is at the tip that was checked (e5cb08670,    *)
(*               99c975d76); FALSE: at the branch's tip at hold time      *)
(*   DevStamp    the dev charmc is rebuilt when HEAD:charmc changes       *)
(*               (fc619ba7e); FALSE: built once and kept (stale)          *)
(*   ProgressPersist   spot-progress.json survives a restart (39a2f8818)  *)
(*   ReleaseRecheck    release_moved compares the tip with the held_at    *)
(*               of the file it moves; FALSE: of the Entry it listed      *)
(*   EvictKeepsTips   an eviction merges the rest at the tips the batch  *)
(*               tested; FALSE: the code: at their branches' tips now     *)
(*   RecordAtomic      the push and the landed record are one step        *)
(*               (FALSE: the code: a crash can fall between them)         *)
(*   Wave        queue_runner.WAVE (2026-12-07): every pending lane rides *)
(*               the batch, no precheck and no smoke before the push;     *)
(*               master-ci after the landing reverts a smoke-breaking     *)
(*               lane (MasterCI); a lane that conflicts gets a resolver   *)
(*               (Resolve), it is never held for its author               *)
(*   Guard       land() refuses a conflicted tree (unresolved_conflicts)  *)
(* Conflicts: Clash holds lane versions that conflict with any other      *)
(* lane's work (the trunk's or the batch's).                              *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS Lanes, FastLanes, MaxV, MaxCrash, MaxSplit, NeedsAB,
          SpotScope, HoldAtChecked, EvictKeepsTips, DevStamp, ProgressPersist, ReleaseRecheck, RecordAtomic,
          Wave, Guard, Clash

Gated == Lanes \ FastLanes
Releasers == {"thread", "pass"}   \* fast_lane.release_loop; fast_lane.run_pass
Versions == 1..MaxV
Locs == {"pending", "train", "na", "landed"}
NoProg == [tree |-> {}, base |-> {}, lanes |-> {}, run |-> 0, done |-> {}]

VARIABLES
    spotBad, smokeBad,      \* the environment's faults (rigid)
    tip,        \* lane -> its branch's version on origin
    loc,        \* lane -> its entry's state directory
    heldAt,     \* lane -> held_at of its needs-author file (0: none)
    checkedV,   \* lane -> the version the check that held it ran on (ghost)
    trunk,      \* origin/<trunk>'s tree
    B, mt, bbase, bpc, landing, runId,   \* the batch: lanes, merged_tip, trunk it merged on, stage
    prog,       \* spot-progress.json
    dev,        \* the tree build/dev/charmc was built from ({} = none built)
    fpc, fl, fv, fbase,     \* the fast-lane thread: stage, lane, tip, trunk it merged on
    rs,         \* release_moved's two callers (release_loop's thread, the fast pass): lane -> held_at of the Entry it listed (0: none)
    crashes, splits,
    hiddenRed,  \* ghost: a spot chunk red on the tree was skipped as green earlier
    rerunGreen, \* ghost: a chunk green on this very tree ran again
    lastGreen,  \* ghost: <<tree, lane>> chunks of the last spot run that ran green (what the record held)
    innocent,   \* ghost: a lane held for smoke at a version that breaks nothing
    noMerge,    \* ghost: lanes recorded landed without their merge (revert_culprit cannot find them)
    badRelease, \* ghost: a lane released while its branch is still at its held_at
    resolving,  \* lane -> a resolver was dispatched for its conflict (dispatch_resolver)
    conflictPushed  \* ghost: the trunk was pushed with a conflict in it

vars == <<spotBad, smokeBad, tip, loc, heldAt, checkedV, trunk, B, mt, bbase, bpc, landing, runId,
          prog, dev, fpc, fl, fv, fbase, rs, crashes, splits, hiddenRed, rerunGreen, lastGreen,
          innocent, noMerge, badRelease, resolving, conflictPushed>>

Pairs(S, f) == {<<l, f[l]>> : l \in S}
LanesOf(T) == {p[1] : p \in T}
Needs(l) == IF NeedsAB /\ l = "a" THEN {"b"} ELSE {}
\* lane l's spot chunk on tree T (red when its version fails or a lane it needs is missing)
ChunkRed(l, T) == \E p \in T : p[1] = l /\ (p \in spotBad \/ ~(Needs(l) \subseteq LanesOf(T)))
TreeRed(T) == \E l \in LanesOf(T) : ChunkRed(l, T)
SmokeRed(T) == T \cap smokeBad # {}
Tree == bbase \cup Pairs(B, mt)
NoClash == {}
ClashA == {<<"a", 1>>}   \* lane a's first version conflicts with any other lane's work
\* merging the lane versions `new` onto tree T conflicts: a clashing version meets another lane's work (its
\* resolver's next version does not clash)
Conflicted(T, new) == \E p \in new \cap Clash : \E q \in T \cup new : q[1] # p[1]

Init ==
    /\ spotBad \in SUBSET {<<l, v>> : l \in Lanes, v \in 1..(MaxV - 1)}
    /\ smokeBad \in SUBSET {<<l, v>> : l \in Lanes, v \in 1..(MaxV - 1)}
    /\ tip = [l \in Lanes |-> 1]
    /\ loc = [l \in Lanes |-> "pending"]
    /\ heldAt = [l \in Lanes |-> 0]
    /\ checkedV = [l \in Lanes |-> 0]
    /\ trunk = {}
    /\ B = {} /\ mt = [l \in Lanes |-> 0] /\ bbase = {} /\ bpc = "idle" /\ landing = FALSE /\ runId = 0
    /\ prog = NoProg /\ dev = {}
    /\ fpc = "idle" /\ fl = (CHOOSE l \in Lanes : TRUE) /\ fv = 0 /\ fbase = {}
    /\ rs = [r \in Releasers |-> [l \in Lanes |-> 0]]
    /\ crashes = 0 /\ splits = 0
    /\ hiddenRed = FALSE /\ rerunGreen = FALSE /\ lastGreen = {} /\ innocent = FALSE
    /\ noMerge = {} /\ badRelease = FALSE
    /\ resolving = [l \in Lanes |-> FALSE] /\ conflictPushed = FALSE

Rigid == UNCHANGED <<spotBad, smokeBad>>
Ghosts == UNCHANGED <<hiddenRed, rerunGreen, lastGreen, innocent, noMerge, badRelease, resolving, conflictPushed>>
BatchVars == <<B, mt, bbase, bpc, landing, runId, prog, dev>>
FastVars == <<fpc, fl, fv, fbase>>

\* hold_for_author: needs-author, held at the checked version (or at the tip now: the old code)
Hold(l, v) ==
    /\ loc' = [loc EXCEPT ![l] = "na"]
    /\ heldAt' = [heldAt EXCEPT ![l] = IF HoldAtChecked THEN v ELSE tip[l]]
    /\ checkedV' = [checkedV EXCEPT ![l] = v]

(* An author pushes a new version of the branch (not fair: may never come). *)
Push(l) ==
    /\ loc[l] # "landed" /\ tip[l] < MaxV
    /\ tip' = [tip EXCEPT ![l] = @ + 1]
    /\ resolving' = [resolving EXCEPT ![l] = FALSE]   \* a new tip: its own resolution, or a new dispatch (resolver_due)
    /\ UNCHANGED <<loc, heldAt, checkedV, trunk, rs, crashes, splits>> /\ UNCHANGED BatchVars
    /\ UNCHANGED FastVars /\ Rigid
    /\ UNCHANGED <<hiddenRed, rerunGreen, lastGreen, innocent, noMerge, badRelease, conflictPushed>>

(* A pending lane that conflicts with the trunk gets the wave's one resolver (dispatch_resolver: a bug queue
   entry); it stays pending.  The resolver pushes the resolution (Resolve, fair: the dispatcher re-sends it after
   RESOLVE_SECONDS) and the lane rides a later wave. *)
Dispatch(l) ==
    /\ Wave /\ loc[l] = "pending" /\ ~resolving[l] /\ Conflicted(trunk, {<<l, tip[l]>>})
    /\ resolving' = [resolving EXCEPT ![l] = TRUE]
    /\ UNCHANGED <<tip, loc, heldAt, checkedV, trunk, rs, crashes, splits>> /\ UNCHANGED BatchVars
    /\ UNCHANGED FastVars /\ Rigid
    /\ UNCHANGED <<hiddenRed, rerunGreen, lastGreen, innocent, noMerge, badRelease, conflictPushed>>

Resolve(l) ==
    /\ resolving[l] /\ tip[l] < MaxV
    /\ tip' = [tip EXCEPT ![l] = @ + 1] /\ resolving' = [resolving EXCEPT ![l] = FALSE]
    /\ UNCHANGED <<loc, heldAt, checkedV, trunk, rs, crashes, splits>> /\ UNCHANGED BatchVars
    /\ UNCHANGED FastVars /\ Rigid
    /\ UNCHANGED <<hiddenRed, rerunGreen, lastGreen, innocent, noMerge, badRelease, conflictPushed>>

(* master-ci after a landing (Wave: nothing ran smoke before the push): a smoke-breaking lane on the trunk is
   reverted and held for its author (fast_lane.act_on_verdict, revert_culprit; the bug queue's fixer). *)
MasterCI ==
    /\ Wave
    /\ \E p \in trunk \cap smokeBad :
        /\ loc[p[1]] = "landed"
        /\ trunk' = trunk \ {p}
        /\ loc' = [loc EXCEPT ![p[1]] = "na"]
        /\ heldAt' = [heldAt EXCEPT ![p[1]] = p[2]]
        /\ checkedV' = [checkedV EXCEPT ![p[1]] = p[2]]
    /\ UNCHANGED <<tip, rs, crashes, splits>> /\ UNCHANGED BatchVars
    /\ UNCHANGED FastVars /\ Rigid /\ Ghosts

(* fast_lane.precheck: a pending gated lane alone on the trunk (preflight, its tests, its smoke): green sets
   checkedV to its tip (`checked_at`); a lane-local failure holds it for its author now.  Concurrent with the batch. *)
Precheck(l) ==
    /\ ~Wave /\ l \in Gated /\ loc[l] = "pending" /\ checkedV[l] # tip[l]
    /\ IF <<l, tip[l]>> \in spotBad \cup smokeBad
          THEN Hold(l, tip[l])
          ELSE checkedV' = [checkedV EXCEPT ![l] = tip[l]] /\ UNCHANGED <<loc, heldAt>>
    /\ UNCHANGED <<tip, trunk, rs, crashes, splits>> /\ UNCHANGED BatchVars
    /\ UNCHANGED FastVars /\ Rigid /\ Ghosts

(* next_train + start_train + merge_train (record_merged_tips): a batch of pending gated lanes, all prechecked at
   their tips (`Prechecked`: next_train drops the others). *)
Pick ==
    /\ bpc = "idle" /\ \A l \in Lanes : loc[l] # "train"
    /\ \E S \in SUBSET {l \in Gated : loc[l] = "pending" /\ (Wave \/ checkedV[l] = tip[l]) /\ <<l, tip[l]>> \notin trunk
                                     /\ ~(Wave /\ Conflicted(trunk, {<<l, tip[l]>>}))} :   \* wave_premerge
        /\ S # {}
        /\ B' = S /\ mt' = [l \in Lanes |-> IF l \in S THEN tip[l] ELSE mt[l]]
        /\ loc' = [l \in Lanes |-> IF l \in S THEN "train" ELSE loc[l]]
        /\ bbase' = trunk /\ bpc' = "spot" /\ landing' = FALSE /\ runId' = (runId + 1) % 3
    /\ UNCHANGED <<tip, heldAt, checkedV, trunk, prog, dev, rs, crashes, splits>>
    /\ UNCHANGED FastVars /\ Rigid /\ Ghosts

(* next_train after a restart: lanes in train/ and origin/integ not on the trunk -> RESUMED from preflight. *)
Resume ==
    /\ bpc = "idle"
    /\ LET T == {l \in Lanes : loc[l] = "train"} IN
        /\ T # {} /\ ~(Pairs(T, mt) \subseteq trunk)
        /\ B' = T /\ bpc' = "spot" /\ landing' = FALSE
    /\ UNCHANGED <<tip, loc, heldAt, checkedV, trunk, mt, bbase, runId, prog, dev, rs, crashes, splits>>
    /\ UNCHANGED FastVars /\ Rigid /\ Ghosts

(* next_train after a crash between land()'s push and run_batch's e.move("landed"): integ is on the trunk, so
   the lanes in train/ are batched again with no-op merges and recorded landed with merge_of() == "". *)
ResumeLanded ==
    /\ bpc = "idle"
    /\ LET T == {l \in Lanes : loc[l] = "train"} IN
        /\ T # {} /\ Pairs(T, mt) \subseteq trunk
        /\ loc' = [l \in Lanes |-> IF l \in T THEN "landed" ELSE loc[l]]
        /\ noMerge' = noMerge \cup T
    /\ UNCHANGED <<tip, heldAt, checkedV, trunk, rs, crashes, splits>> /\ UNCHANGED BatchVars
    /\ UNCHANGED FastVars /\ Rigid
    /\ UNCHANGED <<hiddenRed, rerunGreen, lastGreen, innocent, badRelease, resolving, conflictPushed>>

ReuseOK ==
    \/ prog.tree = Tree
    \/ SpotScope = "subset" /\ prog.base = bbase /\ Pairs(B, mt) \subseteq prog.lanes
    \/ SpotScope = "evict" /\ prog.run = runId /\ prog.base = bbase /\ Pairs(B, mt) \subseteq prog.lanes

\* evict_lane: hold the culprit at its merged tip, merge the rest again on the trunk now (record_merged_tips)
Evict(l, next) ==
    /\ Hold(l, mt[l])
    /\ B' = B \ {l}
    /\ mt' = [m \in Lanes |-> IF m \in B \ {l} /\ ~EvictKeepsTips THEN tip[m] ELSE mt[m]]
    /\ bbase' = trunk /\ bpc' = next /\ landing' = FALSE

(* Steps.spot: every lane's chunk, skipping those spot_progress says are green; then settle_red. *)
Spot ==
    /\ bpc = "spot"
    /\ LET reused == IF ReuseOK THEN B \cap prog.done ELSE {}
           ran == B \ reused
           red == {l \in ran : ChunkRed(l, Tree)}
           green == ran \ red
       IN /\ hiddenRed' = (hiddenRed \/ \E l \in reused : ChunkRed(l, Tree))
          /\ rerunGreen' = (rerunGreen \/ \E l \in ran : <<Tree, l>> \in lastGreen)
          /\ lastGreen' = IF green = {} THEN lastGreen ELSE {<<Tree, l>> : l \in reused \cup green}
          \* the record is written only when a chunk ran green (`if ok and tree`)
          /\ prog' = IF green = {} THEN prog
                     ELSE [tree |-> Tree, base |-> bbase, lanes |-> Pairs(B, mt), run |-> runId,
                           done |-> reused \cup green]
          /\ IF red = {}
               THEN /\ bpc' = IF landing \/ Wave THEN "land" ELSE "smoke"
                    /\ UNCHANGED <<loc, heldAt, checkedV, B, mt, bbase, landing>>
             ELSE IF Cardinality(B) = 1
               THEN /\ Hold(CHOOSE l \in B : TRUE, mt[CHOOSE l \in B : TRUE])
                    /\ B' = {} /\ bpc' = "idle" /\ landing' = FALSE /\ UNCHANGED <<mt, bbase>>
             ELSE \E l \in red : Evict(l, "spot")
    /\ UNCHANGED <<tip, trunk, runId, dev, rs, crashes, splits>>
    /\ UNCHANGED FastVars /\ Rigid /\ UNCHANGED <<innocent, noMerge, badRelease, resolving, conflictPushed>>

(* Steps.smoke on ensure_dev_charmc's compiler; red -> base probe, hold, bisect (probe_smoke) or split. *)
Smoke ==
    /\ bpc = "smoke"
    /\ LET used == IF DevStamp \/ dev = {} THEN Tree ELSE dev
           probe(S) == IF DevStamp THEN SmokeRed(bbase \cup Pairs(S, mt)) ELSE SmokeRed(used)
           guilty(l) == <<l, mt[l]>> \in smokeBad
       IN /\ dev' = used
          /\ IF ~SmokeRed(used)
               THEN /\ bpc' = "land" /\ UNCHANGED <<loc, heldAt, checkedV, B, mt, bbase, landing, splits, innocent>>
             ELSE IF SmokeRed(bbase)    \* WAIVE: red on the trunk alone (base_verdict: its own build)
               THEN /\ bpc' = "land" /\ UNCHANGED <<loc, heldAt, checkedV, B, mt, bbase, landing, splits, innocent>>
             ELSE IF Cardinality(B) = 1
               THEN /\ Hold(CHOOSE l \in B : TRUE, mt[CHOOSE l \in B : TRUE])
                    /\ innocent' = (innocent \/ ~guilty(CHOOSE l \in B : TRUE))
                    /\ B' = {} /\ bpc' = "idle" /\ landing' = FALSE /\ UNCHANGED <<mt, bbase, splits>>
             ELSE \/ \* bisect: a lane whose probe is red
                     \E l \in B : /\ probe({l})
                                  /\ innocent' = (innocent \/ ~guilty(l))
                                  /\ Evict(l, "smoke") /\ UNCHANGED splits
                  \/ \* a timeout the base does not have (policy SPLIT): each lane rides alone
                     /\ splits < MaxSplit /\ splits' = splits + 1
                     /\ loc' = [l \in Lanes |-> IF l \in B THEN "pending" ELSE loc[l]]
                     /\ B' = {} /\ bpc' = "idle" /\ landing' = FALSE
                     /\ UNCHANGED <<heldAt, checkedV, mt, bbase, innocent>>
    /\ UNCHANGED <<tip, trunk, runId, prog, rs, crashes>>
    /\ UNCHANGED FastVars /\ Rigid /\ UNCHANGED <<hiddenRed, rerunGreen, lastGreen, noMerge, badRelease, resolving, conflictPushed>>

(* land(): push under push_lock when the trunk has not moved; else merge the trunk in, spot checks again. *)
Land ==
    /\ bpc = "land"
    /\ IF trunk # bbase
         THEN /\ bbase' = trunk /\ bpc' = "spot" /\ landing' = TRUE
              /\ UNCHANGED <<trunk, loc, B, conflictPushed, resolving>>
       ELSE IF Guard /\ Conflicted(bbase, Pairs(B, mt))   \* unresolved_conflicts: merged again; the clashing lanes get a resolver
         THEN LET out == {l \in B : <<l, mt[l]>> \in Clash} IN
              /\ B' = B \ out /\ bpc' = IF B \ out = {} THEN "idle" ELSE "spot"
              /\ loc' = [l \in Lanes |-> IF l \in out THEN "pending" ELSE loc[l]]
              /\ resolving' = [l \in Lanes |-> resolving[l] \/ (l \in out /\ tip[l] = mt[l])]   \* a lane pushed meanwhile is merged afresh
              /\ UNCHANGED <<trunk, bbase, landing, conflictPushed>>
       ELSE /\ trunk' = Tree
            /\ conflictPushed' = (conflictPushed \/ Conflicted(bbase, Pairs(B, mt)))
            /\ IF RecordAtomic
                 THEN /\ loc' = [l \in Lanes |-> IF l \in B THEN "landed" ELSE loc[l]]
                      /\ B' = {} /\ bpc' = "idle"
                 ELSE /\ bpc' = "record" /\ UNCHANGED <<loc, B>>
            /\ UNCHANGED <<bbase, landing, resolving>>
    /\ UNCHANGED <<tip, heldAt, checkedV, mt, runId, prog, dev, rs, crashes, splits>>
    /\ UNCHANGED FastVars /\ Rigid
    /\ UNCHANGED <<hiddenRed, rerunGreen, lastGreen, innocent, noMerge, badRelease>>

(* run_batch's last loop: e.move("landed", merge=merge_of(...)). *)
Record ==
    /\ bpc = "record"
    /\ loc' = [l \in Lanes |-> IF l \in B THEN "landed" ELSE loc[l]]
    /\ B' = {} /\ bpc' = "idle"
    /\ UNCHANGED <<tip, heldAt, checkedV, trunk, mt, bbase, landing, runId, prog, dev, rs, crashes, splits>>
    /\ UNCHANGED FastVars /\ Rigid /\ Ghosts

(* fast_lane.land: prepare (merge on the trunk now), check, push under push_lock, record. *)
FPrepare(l) ==
    /\ fpc = "idle" /\ l \in FastLanes /\ loc[l] = "pending" /\ <<l, tip[l]>> \notin trunk
    /\ fpc' = "check" /\ fl' = l /\ fv' = tip[l] /\ fbase' = trunk
    /\ UNCHANGED <<tip, loc, heldAt, checkedV, trunk, rs, crashes, splits>> /\ UNCHANGED BatchVars
    /\ Rigid /\ Ghosts

FCheck ==
    /\ fpc = "check"
    /\ LET T == fbase \cup {<<fl, fv>>} IN
        IF ChunkRed(fl, T) \/ SmokeRed(T)
          THEN /\ Hold(fl, fv) /\ fpc' = "idle"
          ELSE /\ fpc' = "push" /\ UNCHANGED <<loc, heldAt, checkedV>>
    /\ UNCHANGED <<tip, trunk, fl, fv, fbase, rs, crashes, splits>> /\ UNCHANGED BatchVars
    /\ Rigid /\ Ghosts

FPush ==
    /\ fpc = "push"
    /\ IF trunk = fbase
         THEN /\ trunk' = fbase \cup {<<fl, fv>>} /\ fpc' = "record" /\ UNCHANGED fbase
         ELSE /\ fbase' = trunk /\ fpc' = "check" /\ UNCHANGED trunk   \* merged again, checked again
    /\ UNCHANGED <<tip, loc, heldAt, checkedV, fl, fv, rs, crashes, splits>> /\ UNCHANGED BatchVars
    /\ Rigid /\ Ghosts

FRecord ==
    /\ fpc = "record"
    /\ loc' = IF loc[fl] = "pending" THEN [loc EXCEPT ![fl] = "landed"] ELSE loc   \* Entry.move: False if moved
    /\ fpc' = "idle"
    /\ UNCHANGED <<tip, heldAt, checkedV, trunk, fl, fv, fbase, rs, crashes, splits>> /\ UNCHANGED BatchVars
    /\ Rigid /\ Ghosts

(* release_moved: needing_author() lists the entries (their held_at), then moves each whose branch moved. *)
RList(r, l) ==
    /\ loc[l] = "na" /\ rs[r][l] = 0
    /\ rs' = [rs EXCEPT ![r][l] = heldAt[l]]
    /\ UNCHANGED <<tip, loc, heldAt, checkedV, trunk, crashes, splits>> /\ UNCHANGED BatchVars
    /\ UNCHANGED FastVars /\ Rigid /\ Ghosts

RMove(r, l) ==
    /\ rs[r][l] # 0
    /\ LET seen == IF ReleaseRecheck THEN heldAt[l] ELSE rs[r][l] IN
        IF loc[l] = "na" /\ tip[l] # seen     \* Entry.move succeeds while a file is at the listed path
          THEN /\ loc' = [loc EXCEPT ![l] = "pending"]
               /\ badRelease' = (badRelease \/ tip[l] = heldAt[l])
          ELSE UNCHANGED <<loc, badRelease>>
    /\ rs' = [rs EXCEPT ![r][l] = 0]
    /\ UNCHANGED <<tip, heldAt, checkedV, trunk, crashes, splits>> /\ UNCHANGED BatchVars
    /\ UNCHANGED FastVars /\ Rigid
    /\ UNCHANGED <<hiddenRed, rerunGreen, lastGreen, innocent, noMerge, resolving, conflictPushed>>

(* The runner dies (systemd restarts it): threads' memory lost; files, origin and build/dev stay. *)
Crash ==
    /\ crashes < MaxCrash /\ crashes' = crashes + 1
    /\ bpc' = "idle" /\ B' = {} /\ landing' = FALSE
    /\ prog' = IF ProgressPersist THEN prog ELSE NoProg
    /\ fpc' = "idle" /\ rs' = [r \in Releasers |-> [l \in Lanes |-> 0]]
    /\ UNCHANGED <<tip, loc, heldAt, checkedV, trunk, mt, bbase, runId, dev, fl, fv, fbase, splits>>
    /\ Rigid /\ Ghosts

Runner == Pick \/ (\E l \in Lanes : Precheck(l)) \/ Resume \/ ResumeLanded \/ Spot \/ Smoke \/ Land \/ Record
          \/ (\E l \in Lanes : FPrepare(l)) \/ FCheck \/ FPush \/ FRecord
          \/ (\E r \in Releasers, l \in Lanes : RList(r, l) \/ RMove(r, l))
          \/ MasterCI \/ (\E l \in Lanes : Dispatch(l) \/ Resolve(l))

Next == Runner \/ Crash \/ \E l \in Lanes : Push(l)

Fairness ==
    /\ WF_vars(Pick) /\ WF_vars(Resume) /\ WF_vars(ResumeLanded) /\ WF_vars(Spot) /\ WF_vars(Smoke)
    /\ WF_vars(Land) /\ WF_vars(Record) /\ WF_vars(FCheck) /\ WF_vars(FPush) /\ WF_vars(FRecord)
    /\ \A l \in Lanes : WF_vars(FPrepare(l)) /\ WF_vars(Precheck(l))
    /\ \A r \in Releasers, l \in Lanes : WF_vars(RList(r, l)) /\ WF_vars(RMove(r, l))
    /\ WF_vars(MasterCI) /\ \A l \in Lanes : WF_vars(Dispatch(l)) /\ WF_vars(Resolve(l))

Spec == Init /\ [][Next]_vars /\ Fairness

-----------------------------------------------------------------------------
TypeOK ==
    /\ tip \in [Lanes -> Versions] /\ loc \in [Lanes -> Locs]
    /\ heldAt \in [Lanes -> 0..MaxV] /\ bpc \in {"idle", "spot", "smoke", "land", "record"}
    /\ fpc \in {"idle", "check", "push", "record"} /\ B \subseteq Gated /\ resolving \in [Lanes -> BOOLEAN]

\* The trunk only fast-forwards to trees whose checks the code ran: it is never red on a lane's tests.
\* (Before the waves; Wave cfgs check EventuallyGreen instead.)
TrunkGreen == ~TreeRed(trunk)
\* A red trunk (a lane's tests, or the smoke nothing ran before a wave's push) is eventually green again.
TrunkRed == TreeRed(trunk) \/ SmokeRed(trunk)
EventuallyGreen == TrunkRed ~> ~TrunkRed
\* land() never pushes a tree with an unresolved conflict
NoConflictedPush == ~conflictPushed
\* a wave never sends a conflicting lane to its author: it is resolved and lands
ConflictLands == \A l \in Lanes : resolving[l] ~> ~resolving[l]
\* spot progress stands in for a run only where the run would be green
NoHiddenRed == ~hiddenRed
\* a chunk the record shows green on this exact tree never runs again (a restart keeps the record)
NoRepeatRun == ~rerunGreen
\* a hold is at the version its check ran on, so a later push releases it
HeldAtChecked == \A l \in Lanes : loc[l] = "na" => heldAt[l] = checkedV[l]
\* the smoke stage holds only a lane that breaks it
NoInnocentHold == ~innocent
\* every landed lane records its merge
LandedHasMerge == noMerge = {}
\* a hold is released only by a push after it
ReleaseOnMove == ~badRelease
\* a lane is landed only once its version is on the trunk
LandedOnTrunk == \A l \in Lanes : loc[l] = "landed" => \E v \in Versions : <<l, v>> \in trunk

\* Liveness: a held lane whose branch moved leaves needs-author; a batch ends; a pending lane is decided.
Released == \A l \in Lanes : (loc[l] = "na" /\ tip[l] # heldAt[l]) ~> loc[l] # "na"
BatchEnds == (bpc # "idle") ~> (bpc = "idle")
Decided == \A l \in Lanes : (loc[l] = "pending") ~> (loc[l] \in {"landed", "na"})
=============================================================================

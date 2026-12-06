---- MODULE DevBuild ----
\* build/dev/charmc and its stamp build/dev/charmc.src (tools/coord/devbuild.sh) against the freshness test
\* `stale_source` (tools/xcli/common.py) that ./x test, ./x try and the queue use to decide whether to rebuild.
EXTENDS Naturals
CONSTANTS Runs,          \* concurrent devbuild.sh runs in one worktree
          MaxVer,        \* bound on worktree versions (edits + checkouts)
          MtimeAtStart   \* TRUE: model a fix that dates the binary at the run's start, not at its link

VARIABLES clock,  \* the file-system clock (mtimes)
          wt,     \* the content version of charmc/src in the working tree
          idx,    \* the version the git index names (source_key hashes `git ls-files -s`, the index)
          fileM,  \* newest mtime under charmc/src
          bin,    \* build/dev/charmc: [src |-> version compiled, m |-> mtime]
          stamp,  \* the `src` word of build/dev/charmc.src (an index version)
          run     \* run[r]: [pc, key, src, t0]
vars == <<clock, wt, idx, fileM, bin, stamp, run>>

Init == /\ clock = 1 /\ wt = 0 /\ idx = 0 /\ fileM = 0
        /\ bin = [src |-> 0, m |-> 1] /\ stamp = 0
        /\ run = [r \in Runs |-> [pc |-> "idle", key |-> 0, src |-> 0, t0 |-> 0]]

\* An uncommitted edit (an agent's edit tool): new content and mtime, the index unchanged.
Edit == /\ wt < MaxVer /\ wt' = wt + 1 /\ fileM' = clock + 1 /\ clock' = clock + 1
        /\ UNCHANGED <<idx, bin, stamp, run>>
\* A checkout / reset (a queue worktree moved to another batch's merge): content, index and mtimes move.
Checkout == /\ wt < MaxVer /\ wt' = wt + 1 /\ idx' = wt + 1 /\ fileM' = clock + 1 /\ clock' = clock + 1
            /\ UNCHANGED <<bin, stamp, run>>

\* devbuild.sh:16 src_key=$(git ls-files -s -- charmc/src | sha256sum)
Start(r) == /\ run[r].pc = "idle"
            /\ run' = [run EXCEPT ![r] = [pc |-> "compile", key |-> idx, src |-> 0, t0 |-> clock]]
            /\ UNCHANGED <<clock, wt, idx, fileM, bin, stamp>>
\* devbuild.sh:60 charmc.prev build src/main.charmi: the compiler reads the tree
Read(r) == /\ run[r].pc = "compile"
           /\ run' = [run EXCEPT ![r].pc = "link", ![r].src = wt]
           /\ UNCHANGED <<clock, wt, idx, fileM, bin, stamp>>
\* devbuild.sh:63 mv -f charmc.new build/dev/charmc (mv keeps the link-time mtime)
MvBin(r) == /\ run[r].pc = "link"
            /\ clock' = clock + 1
            /\ bin' = [src |-> run[r].src, m |-> IF MtimeAtStart THEN run[r].t0 ELSE clock + 1]
            /\ run' = [run EXCEPT ![r].pc = "stamp"]
            /\ UNCHANGED <<wt, idx, fileM, stamp>>
\* devbuild.sh:64 mv -f charmc.src build/dev/charmc.src
MvStamp(r) == /\ run[r].pc = "stamp"
              /\ stamp' = run[r].key
              /\ run' = [run EXCEPT ![r].pc = "done"]
              /\ UNCHANGED <<clock, wt, idx, fileM, bin>>
\* A kill (timeout 1800, OOM, ^C) anywhere: the trap removes the run directory only.
Crash(r) == /\ run[r].pc \in {"compile", "link", "stamp"}
            /\ run' = [run EXCEPT ![r].pc = "done"]
            /\ UNCHANGED <<clock, wt, idx, fileM, bin, stamp>>

Next == UNCHANGED vars \/ Edit \/ Checkout \/ \E r \in Runs : Start(r) \/ Read(r) \/ MvBin(r) \/ MvStamp(r) \/ Crash(r)
Spec == Init /\ [][Next]_vars

\* common.py stale_source: current iff the stamp names the index's key and no file is newer than the binary.
Current == stamp = idx /\ ~(fileM > bin.m)
\* What ./x test relies on: a compiler judged current was built from the tree as it is.
CurrentIsFresh == Current => bin.src = wt
TypeOK == clock \in Nat
====

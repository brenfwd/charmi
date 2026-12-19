------------------------------ MODULE PkgExtract ------------------------------
\* The package cache (`charmi fetch`, docs/tooling.md; compiler/ does not
\* extract packages yet): extracting a tree and installing it, run by concurrent
\* charmi processes for the same package and commit, and a running charmi
\* reading the installed tree.  The line numbers below are of the retired
\* compiler's deps/trees.charmi, which the protocol was taken from.
\*   "marker":  read_marker(final) + marker_is (984-993): a whole tree -> Ok
\*   "exists":  inputs.exists(final) (997-1005) -> Fail "not this package's checkout"
\*   "build":   create_dir(.tmp-NAME-PID-N), make_tree, marker into tmp (1007-1044, 940-950)
\*   "install": rename(tmp, final) (951) or, when final exists, adopt it if its marker matches (955-960)
EXTENDS Naturals

CONSTANTS Procs, FixedCheck  \* FixedCheck: re-read the marker when final appeared (the fix)

VARIABLES pc, final, reads

vars == <<pc, final, reads>>

\* final: "none" | "whole" (a renamed tmp dir: tree + marker, read-only)
Init == /\ pc = [p \in Procs |-> "marker"] /\ final = "none" /\ reads = {}

Marker(p) == /\ pc[p] = "marker"
             /\ pc' = [pc EXCEPT ![p] = IF final = "whole" THEN "ok" ELSE "exists"]
             /\ UNCHANGED <<final, reads>>

Exists(p) == /\ pc[p] = "exists"
             /\ pc' = [pc EXCEPT ![p] =
                    IF final = "none" THEN "build"
                    ELSE IF FixedCheck THEN "marker" ELSE "fail"]
             /\ UNCHANGED <<final, reads>>

Build(p) == /\ pc[p] = "build" /\ pc' = [pc EXCEPT ![p] = "install"] /\ UNCHANGED <<final, reads>>

Install(p) == /\ pc[p] = "install"
              /\ IF final = "none"
                 THEN final' = "whole"         \* rename(tmp, final)
                 ELSE UNCHANGED final           \* rename fails: adopt the winner's tree
              /\ pc' = [pc EXCEPT ![p] = "ok"]
              /\ UNCHANGED reads

\* a running charmi reads the package from final
Read == /\ final # "none" /\ reads' = reads \cup {final} /\ UNCHANGED <<pc, final>>

Next == \/ \E p \in Procs : Marker(p) \/ Exists(p) \/ Build(p) \/ Install(p)
        \/ Read
Spec == Init /\ [][Next]_vars /\ \A p \in Procs : WF_vars(Marker(p) \/ Exists(p) \/ Build(p) \/ Install(p))

ReadsWhole == reads \subseteq {"whole"}
NoSpuriousFail == \A p \in Procs : pc[p] # "fail"
AllFinish == <>(\A p \in Procs : pc[p] = "ok")
=============================================================================

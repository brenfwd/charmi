----------------------------- MODULE Autopilot -----------------------------
(***************************************************************************)
(* The autopilot's install and seed passes (tools/coord/autopilot.py)     *)
(* against master-ci (tools/master_ci.sh) and the queue's heavy marker.   *)
(* The trunk grows by landings; each commit is really red or green (the   *)
(* environment); master-ci writes `latest` for one commit at a time,      *)
(* yielding to the queue's heavy stage for a bounded time (heavy_wait).   *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS MaxCommits, HeavyWaitMax

VARIABLES
    trunk,      \* sequence of commits; a commit is [red |-> BOOLEAN]
    latest,     \* master-ci `latest`: [sha |-> index, green |-> BOOLEAN], sha 0 = none yet
    ciPc,       \* master-ci: "idle" | "wait" (heavy_wait) | "run"
    ciSha, waited,
    heavy,      \* the queue runner's heavy marker (a gated batch's spot checks or smoke)
    installed,  \* the commit index build/bin/charmc was built from (0 = none)
    seeded      \* commit indices a seed was cut on

vars == <<trunk, latest, ciPc, ciSha, waited, heavy, installed, seeded>>

Init ==
    /\ trunk = <<>> /\ latest = [sha |-> 0, green |-> FALSE]
    /\ ciPc = "idle" /\ ciSha = 0 /\ waited = 0 /\ heavy = FALSE
    /\ installed = 0 /\ seeded = {}

Land ==   \* the queue pushes a commit (red or green: a fast lane's master-ci is its gate)
    /\ Len(trunk) < MaxCommits
    /\ \E r \in BOOLEAN : trunk' = Append(trunk, [red |-> r])
    /\ UNCHANGED <<latest, ciPc, ciSha, waited, heavy, installed, seeded>>

Heavy == heavy' = ~heavy /\ UNCHANGED <<trunk, latest, ciPc, ciSha, waited, installed, seeded>>

CiStart ==   \* newest(); skip_run when it has a verdict
    /\ ciPc = "idle" /\ Len(trunk) > 0 /\ latest.sha # Len(trunk)
    /\ ciPc' = "wait" /\ ciSha' = Len(trunk) /\ waited' = 0
    /\ UNCHANGED <<trunk, latest, heavy, installed, seeded>>

CiWait ==    \* heavy_wait: one 30 s tick while the marker is set, at most HeavyWaitMax
    /\ ciPc = "wait" /\ heavy /\ waited < HeavyWaitMax
    /\ waited' = waited + 1
    /\ UNCHANGED <<trunk, latest, ciPc, ciSha, heavy, installed, seeded>>

CiRun ==
    /\ ciPc = "wait" /\ (~heavy \/ waited = HeavyWaitMax)
    /\ ciPc' = "run"
    /\ UNCHANGED <<trunk, latest, ciSha, waited, heavy, installed, seeded>>

CiVerdict ==
    /\ ciPc = "run"
    /\ latest' = [sha |-> ciSha, green |-> ~trunk[ciSha].red]
    /\ ciPc' = "idle"
    /\ UNCHANGED <<trunk, ciSha, waited, heavy, installed, seeded>>

(* install_pass: origin/<trunk> moved under charmc/std/pkg -> pull, publish_o2, bootstrap, smoke.  The smoke    *)
(* catches a compiler that cannot build hello-world, not a red test suite: a red commit with a working smoke  *)
(* installs (`smokeOk`).                                                                                       *)
Install ==
    /\ Len(trunk) > 0 /\ installed # Len(trunk)
    /\ \E smokeOk \in BOOLEAN :
        installed' = IF smokeOk \/ ~trunk[Len(trunk)].red THEN Len(trunk) ELSE installed
    /\ UNCHANGED <<trunk, latest, ciPc, ciSha, waited, heavy, seeded>>

Seed ==      \* seed_pass: master-ci's `latest` is GREEN on a commit the seed's base precedes
    /\ latest.sha > 0 /\ latest.green /\ latest.sha \notin seeded
    /\ seeded' = seeded \cup {latest.sha}
    /\ UNCHANGED <<trunk, latest, ciPc, ciSha, waited, heavy, installed>>

Next == Land \/ Heavy \/ CiStart \/ CiWait \/ CiRun \/ CiVerdict \/ Install \/ Seed
Spec == Init /\ [][Next]_vars /\ WF_vars(CiStart) /\ WF_vars(CiWait) /\ SF_vars(CiRun) /\ WF_vars(CiVerdict)

SeedOnlyGreen == \A s \in seeded : ~trunk[s].red
InstallTested ==    \* the design question: install only what master-ci called GREEN
    installed > 0 => ~trunk[installed].red
(* master-ci never waits on the queue for ever: every started run reaches its verdict (with heavy flipping). *)
(* The trunk stops growing (MaxCommits), so master-ci ends with a verdict on its tip (the _deep model). *)
TipJudged == <>[](latest.sha = Len(trunk))
CiProgress == (ciPc = "wait") ~> (ciPc = "idle")
=============================================================================

---- MODULE Scheduler ----
\* The build daemon's job store and scheduler (docs/design/agent-lsp-cli.md "Concurrency: many clients, one
\* scheduler"; charmc/src/daemon/sched.charmi).  A request snapshots the file's version, needs the job for that
\* (key, version), and joins it if it is queued or running (single-flight).  Jobs start only within the memory
\* slots (admission); interactive jobs start before batch jobs.  A client may disconnect: a job nobody waits for
\* is cancelled (queued: dropped; running: stopped at its next checkpoint).  An edit makes a new version; it never
\* changes a job or value of an older one.
EXTENDS Naturals, FiniteSets

CONSTANTS Requests, Class, Keys, MaxVer, Slots

VARIABLES
    ver,      \* the file version on disk, per key
    pc,       \* request state: "new", "wait", "done", "gone"
    want,     \* request -> <<key, version>> snapshot (or <<>>)
    job,      \* <<key, version>> -> "none" | "queued" | "running" | "ready"
    stopping, \* running jobs whose waiters all left: they stop at the next checkpoint
    runs,     \* <<key, version>> -> completed computations
    got       \* request -> the version it was answered from (0: none)

vars == <<ver, pc, want, job, stopping, runs, got>>
KV == Keys \X (1..MaxVer)

Init ==
    /\ ver = [k \in Keys |-> 1] /\ pc = [r \in Requests |-> "new"] /\ want = [r \in Requests |-> <<>>]
    /\ job = [kv \in KV |-> "none"] /\ stopping = {} /\ runs = [kv \in KV |-> 0]
    /\ got = [r \in Requests |-> 0]

Waiters(kv) == {r \in Requests : pc[r] = "wait" /\ want[r] = kv}
Running == {kv \in KV : job[kv] = "running"}

\* submit(): snapshot, then join the job in flight, reuse a ready value, or queue a new job.
Submit(r, k) ==
    /\ pc[r] = "new"
    /\ LET kv == <<k, ver[k]>> IN
       /\ want' = [want EXCEPT ![r] = kv]
       /\ IF job[kv] = "ready"
          THEN pc' = [pc EXCEPT ![r] = "done"] /\ got' = [got EXCEPT ![r] = ver[k]] /\ UNCHANGED <<job, stopping>>
          ELSE /\ pc' = [pc EXCEPT ![r] = "wait"] /\ UNCHANGED got
               /\ job' = IF job[kv] = "none" THEN [job EXCEPT ![kv] = "queued"] ELSE job
               \* a joiner revives a job that was about to stop
               /\ stopping' = stopping \ {kv}
    /\ UNCHANGED <<ver, runs>>

\* dispatch(): a queued job starts within the slots; a batch job only when no interactive job is queued.
Dispatch(kv) ==
    /\ job[kv] = "queued" /\ Cardinality(Running) < Slots
    /\ (\A w \in Waiters(kv) : Class[w] = "b") =>
         ~\E o \in KV : job[o] = "queued" /\ \E w \in Waiters(o) : Class[w] = "i"
    /\ job' = [job EXCEPT ![kv] = "running"]
    /\ UNCHANGED <<ver, pc, want, stopping, runs, got>>

\* publish(): the value becomes ready; every waiter is answered from it.
Finish(kv) ==
    /\ job[kv] = "running" /\ kv \notin stopping
    /\ job' = [job EXCEPT ![kv] = "ready"] /\ runs' = [runs EXCEPT ![kv] = @ + 1]
    /\ pc' = [r \in Requests |-> IF r \in Waiters(kv) THEN "done" ELSE pc[r]]
    /\ got' = [r \in Requests |-> IF r \in Waiters(kv) THEN kv[2] ELSE got[r]]
    /\ UNCHANGED <<ver, want, stopping>>

\* The checkpoint of a job nobody waits for: it stops, its slot is free, the key is absent again.
Checkpoint(kv) ==
    /\ kv \in stopping /\ job[kv] = "running"
    /\ job' = [job EXCEPT ![kv] = "none"] /\ stopping' = stopping \ {kv}
    /\ UNCHANGED <<ver, pc, want, runs, got>>

\* A client disconnects (or its input changed): it leaves; the last waiter's leaving cancels the job.
Leave(r) ==
    /\ pc[r] = "wait"
    /\ pc' = [pc EXCEPT ![r] = "gone"]
    /\ LET kv == want[r] IN
       IF Waiters(kv) = {r}
       THEN IF job[kv] = "queued"
            THEN job' = [job EXCEPT ![kv] = "none"] /\ UNCHANGED stopping
            ELSE stopping' = stopping \cup {kv} /\ UNCHANGED job
       ELSE UNCHANGED <<job, stopping>>
    /\ UNCHANGED <<ver, want, runs, got>>

Edit(k) ==
    /\ ver[k] < MaxVer
    /\ ver' = [ver EXCEPT ![k] = @ + 1]
    /\ UNCHANGED <<pc, want, job, stopping, runs, got>>

Done == /\ \A r \in Requests : pc[r] \in {"done", "gone"} /\ UNCHANGED vars

Next ==
    \/ \E r \in Requests, k \in Keys : Submit(r, k)
    \/ \E kv \in KV : Dispatch(kv) \/ Finish(kv) \/ Checkpoint(kv)
    \/ \E r \in Requests : Leave(r)
    \/ \E k \in Keys : Edit(k)
    \/ Done

Spec == Init /\ [][Next]_vars

\* Single-flight: no (key, version) is computed twice.
SingleFlight == \A kv \in KV : runs[kv] <= 1
\* Admission: never more running jobs than memory slots.
Budget == Cardinality(Running) <= Slots
\* Snapshot: an answer is from the version the request snapshotted.
Consistent == \A r \in Requests : pc[r] = "done" => got[r] = want[r][2]
\* Nobody waits on a job that is neither queued nor running nor stopping-but-revivable.
NoOrphanWait == \A r \in Requests : pc[r] = "wait" => job[want[r]] \in {"queued", "running"}
====

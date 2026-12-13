---------------------------- MODULE WaitProtocol ----------------------------
(* The wait protocol of charmc2/src/driver/jobs/pool.charmi: threads run    *)
(* jobs while they hold one of Budget running slots; a job's body is a      *)
(* sequence of steps (spawn a child, wait for a job); a waiter runs the     *)
(* job it waits for when that is queued, else a queued job of that job's    *)
(* subtree (a promise's: the subtree of the job computing it), else      *)
(* reports a cycle when the chain of sleeping threads leads   *)
(* back to it, else gives its slot back and sleeps until the job is done.   *)
(* Each action is one hold of the pool's lock.                              *)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Threads, Jobs, Promises, Budget, Roots, Body, Parent, None

\* A job's ancestors through its spawning parents.
RECURSIVE Ancestors(_)
Ancestors(j) == IF Parent[j] = None THEN {} ELSE {Parent[j]} \cup Ancestors(Parent[j])
Subtree(p) == {q \in Jobs : p \in Ancestors(q)}
\* A promise's waiters help with the subtree of the job that made it (its parent).
HelpRoot(p) == IF p \in Promises THEN Parent[p] ELSE p

VARIABLES js, pc, owner, stack, ts, on, free, cycles

vars == <<js, pc, owner, stack, ts, on, free, cycles>>

Init ==
    /\ js = [j \in Jobs |-> IF j \in Roots THEN "queued" ELSE "none"]
    /\ pc = [j \in Jobs |-> 1]
    /\ owner = [j \in Jobs |-> None]
    /\ stack = [t \in Threads |-> <<>>]
    /\ ts = [t \in Threads |-> "idle"]
    /\ on = [t \in Threads |-> None]
    /\ free = Budget
    /\ cycles = {}

Top(t) == stack[t][Len(stack[t])]
Pop(s) == SubSeq(s, 1, Len(s) - 1)
Running == {t \in Threads : ts[t] = "run"}

\* An idle thread takes a slot and a queued job (`worker_loop`, `take_job`).
Grab(t) ==
    /\ ts[t] = "idle" /\ free > 0
    /\ \E j \in Jobs :
        /\ js[j] = "queued"
        /\ js' = [js EXCEPT ![j] = "running"]
        /\ owner' = [owner EXCEPT ![j] = t]
        /\ stack' = [stack EXCEPT ![t] = <<j>>]
    /\ ts' = [ts EXCEPT ![t] = "run"]
    /\ free' = free - 1
    /\ UNCHANGED <<pc, on, cycles>>

\* A woken waiter takes a slot back (`resume`).
Resume(t) ==
    /\ ts[t] = "ready" /\ free > 0
    /\ ts' = [ts EXCEPT ![t] = "run"]
    /\ free' = free - 1
    /\ UNCHANGED <<js, pc, owner, stack, on, cycles>>

\* The top job ends: done, its sleepers become ready (`finish_job`).
Finish(t) ==
    LET j == Top(t) IN
    /\ ts[t] = "run" /\ pc[j] > Len(Body[j])
    /\ js' = [js EXCEPT ![j] = "done"]
    /\ owner' = [owner EXCEPT ![j] = None]
    /\ stack' = [stack EXCEPT ![t] = Pop(stack[t])]
    /\ on' = [u \in Threads |-> IF on[u] = j THEN None ELSE on[u]]
    /\ ts' = [u \in Threads |->
                IF u = t THEN (IF Len(stack[t]) = 1 THEN "idle" ELSE "run")
                ELSE IF on[u] = j THEN "ready" ELSE ts[u]]
    /\ free' = IF Len(stack[t]) = 1 THEN free + 1 ELSE free
    /\ UNCHANGED <<pc, cycles>>

\* `Job.promise`: the promise is running from the start, owned by the thread of the job making it.
MakePromise(t) ==
    LET j == Top(t) IN
    /\ ts[t] = "run" /\ pc[j] <= Len(Body[j]) /\ Body[j][pc[j]][1] = "promise"
    /\ js' = [js EXCEPT ![Body[j][pc[j]][2]] = "running"]
    /\ owner' = [owner EXCEPT ![Body[j][pc[j]][2]] = t]
    /\ pc' = [pc EXCEPT ![j] = pc[j] + 1]
    /\ UNCHANGED <<stack, ts, on, free, cycles>>

\* `Promise.fulfil` (`Core.settle`): done, its sleepers become ready.
Fulfil(t) ==
    LET j == Top(t)
        p == Body[j][pc[j]][2] IN
    /\ ts[t] = "run" /\ pc[j] <= Len(Body[j]) /\ Body[j][pc[j]][1] = "fulfil"
    /\ js' = [js EXCEPT ![p] = "done"]
    /\ owner' = [owner EXCEPT ![p] = None]
    /\ on' = [u \in Threads |-> IF on[u] = p THEN None ELSE on[u]]
    /\ ts' = [u \in Threads |-> IF on[u] = p THEN "ready" ELSE ts[u]]
    /\ pc' = [pc EXCEPT ![j] = pc[j] + 1]
    /\ UNCHANGED <<stack, free, cycles>>

Spawn(t) ==
    LET j == Top(t) IN
    /\ ts[t] = "run" /\ pc[j] <= Len(Body[j]) /\ Body[j][pc[j]][1] = "spawn"
    /\ js' = [js EXCEPT ![Body[j][pc[j]][2]] = "queued"]
    /\ pc' = [pc EXCEPT ![j] = pc[j] + 1]
    /\ UNCHANGED <<owner, stack, ts, on, free, cycles>>

\* The chain from the job `p` a thread waits for: the thread running it, the job that thread sleeps on, and so on.
\* It comes back to `t` (a cycle) within |Threads| links or not at all.
RECURSIVE Leads(_, _, _)
Leads(p, t, n) ==
    /\ n > 0 /\ owner[p] # None
    /\ \/ owner[p] = t
       \/ /\ ts[owner[p]] = "sleep"
          /\ Leads(on[owner[p]], t, n - 1)

Waiting(t) == ts[t] = "run" /\ pc[Top(t)] <= Len(Body[Top(t)]) /\ Body[Top(t)][pc[Top(t)]][1] = "wait"
Target(t) == Body[Top(t)][pc[Top(t)]][2]

\* `wait`: done, run it, help its subtree, report a cycle, or sleep.
WaitDone(t) ==
    /\ Waiting(t) /\ js[Target(t)] = "done"
    /\ pc' = [pc EXCEPT ![Top(t)] = pc[Top(t)] + 1]
    /\ UNCHANGED <<js, owner, stack, ts, on, free, cycles>>

RunInline(t, q) ==
    /\ js' = [js EXCEPT ![q] = "running"]
    /\ owner' = [owner EXCEPT ![q] = t]
    /\ stack' = [stack EXCEPT ![t] = Append(stack[t], q)]
    /\ UNCHANGED <<pc, ts, on, free, cycles>>

WaitRun(t) ==
    /\ Waiting(t) /\ js[Target(t)] = "queued"
    /\ RunInline(t, Target(t))

Helpable(t) == {q \in Subtree(HelpRoot(Target(t))) : js[q] = "queued" /\ q \notin Promises}

WaitHelp(t) ==
    /\ Waiting(t) /\ js[Target(t)] = "running"
    /\ \E q \in Helpable(t) : RunInline(t, q)

WaitCycle(t) ==
    /\ Waiting(t) /\ js[Target(t)] = "running" /\ Helpable(t) = {}
    /\ Leads(Target(t), t, Cardinality(Threads))
    /\ cycles' = cycles \cup {<<Top(t), Target(t)>>}
    /\ pc' = [pc EXCEPT ![Top(t)] = pc[Top(t)] + 1]
    /\ UNCHANGED <<js, owner, stack, ts, on, free>>

WaitSleep(t) ==
    /\ Waiting(t) /\ js[Target(t)] = "running" /\ Helpable(t) = {}
    /\ ~Leads(Target(t), t, Cardinality(Threads))
    /\ ts' = [ts EXCEPT ![t] = "sleep"]
    /\ on' = [on EXCEPT ![t] = Target(t)]
    /\ free' = free + 1
    /\ UNCHANGED <<js, pc, owner, stack, cycles>>

AllDone == \A j \in Jobs : js[j] \in {"none", "done"}
Ended == AllDone /\ \A t \in Threads : ts[t] = "idle"

Next ==
    \/ \E t \in Threads :
        \/ Grab(t) \/ Resume(t) \/ Finish(t) \/ Spawn(t) \/ MakePromise(t) \/ Fulfil(t)
        \/ WaitDone(t) \/ WaitRun(t) \/ WaitHelp(t) \/ WaitCycle(t) \/ WaitSleep(t)
    \/ (Ended /\ UNCHANGED vars)

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

\* The one budget: running threads plus free slots is the budget, never more running than it.
SlotBudget == free >= 0 /\ free + Cardinality(Running) = Budget
\* A sleeper holds no slot and waits for a job that is not done.
SleepersWait == \A t \in Threads : ts[t] = "sleep" => on[t] # None /\ js[on[t]] # "done"
\* A job runs on exactly the thread that owns it.
OwnedOnce == \A j \in Jobs \ Promises : js[j] = "running" <=> \E t \in Threads : j \in {stack[t][i] : i \in 1..Len(stack[t])}
NoCycle == cycles = {}
EventuallyEnded == <>Ended
==========================================================================

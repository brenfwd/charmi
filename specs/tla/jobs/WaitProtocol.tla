---------------------------- MODULE WaitProtocol ----------------------------
(* The wait protocol of charmc2/src/jobs/pool.charmi.  Threads run jobs     *)
(* while they hold one of Budget running slots; a job's body is a sequence  *)
(* of steps.  A waiter runs the job it waits for when that is queued, else  *)
(* a queued job of that job's subtree, else reports a cycle when the chain  *)
(* of sleeping threads leads back to it, else gives its slot back and       *)
(* sleeps until the job is done.  A cell (`Job.future_for`) is a future     *)
(* with no job behind it: made lazily by a waiter for a value a running job *)
(* (its producer) computes; its waiters help with the producer's subtree    *)
(* and its chain goes through the producer's thread.  The query engine's    *)
(* side is modelled too: the waiter installs the cell and re-checks the     *)
(* query's state; the producer marks the query done, then completes every   *)
(* installed cell.  Each action is one hold of the pool's lock (or, for the *)
(* engine's steps, one atomic operation on the query's state word).         *)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Threads, Jobs, Cells, Budget, Roots, Body, Parent, None

Items == Jobs \cup Cells

\* A job's ancestors through its spawning parents.
RECURSIVE Ancestors(_)
Ancestors(j) == IF Parent[j] = None THEN {} ELSE {Parent[j]} \cup Ancestors(Parent[j])
Subtree(p) == {q \in Jobs : p \in Ancestors(q)}

VARIABLES js, pc, owner, stack, ts, on, free, cycles, producer, installed, qdone

vars == <<js, pc, owner, stack, ts, on, free, cycles, producer, installed, qdone>>

Init ==
    /\ js = [j \in Items |-> IF j \in Roots THEN "queued" ELSE "none"]
    /\ pc = [j \in Jobs |-> 1]
    /\ owner = [j \in Jobs |-> None]
    /\ stack = [t \in Threads |-> <<>>]
    /\ ts = [t \in Threads |-> "idle"]
    /\ on = [t \in Threads |-> None]
    /\ free = Budget
    /\ cycles = {}
    /\ producer = [c \in Cells |-> None]
    /\ installed = [j \in Jobs |-> {}]
    /\ qdone = [j \in Jobs |-> FALSE]

Top(t) == stack[t][Len(stack[t])]
Pop(s) == SubSeq(s, 1, Len(s) - 1)
Running == {t \in Threads : ts[t] = "run"}
Step(t) == Body[Top(t)][pc[Top(t)]]
At(t, kind) == ts[t] = "run" /\ pc[Top(t)] <= Len(Body[Top(t)]) /\ Step(t)[1] = kind
Next1(t) == pc' = [pc EXCEPT ![Top(t)] = pc[Top(t)] + 1]

\* The thread running `p` (`running_on`): a job's owner; a cell's producer's while it runs.
RunningOn(p) ==
    IF p \in Jobs THEN owner[p]
    ELSE IF producer[p] # None /\ js[producer[p]] = "running" THEN owner[producer[p]] ELSE None
\* The record whose subtree a waiter of `p` helps with (`help_root`).
HelpRoot(p) == IF p \in Jobs THEN p ELSE producer[p]

\* Done: its sleepers become ready (`finish`, `settle`).
Wake(p) ==
    /\ on' = [u \in Threads |-> IF on[u] = p THEN None ELSE on[u]]
    /\ ts' = [u \in Threads |-> IF on[u] = p THEN "ready" ELSE ts[u]]

\* An idle thread takes a slot and a queued job (`worker_main`, `take_job`).
Grab(t) ==
    /\ ts[t] = "idle" /\ free > 0
    /\ \E j \in Jobs :
        /\ js[j] = "queued"
        /\ js' = [js EXCEPT ![j] = "running"]
        /\ owner' = [owner EXCEPT ![j] = t]
        /\ stack' = [stack EXCEPT ![t] = <<j>>]
    /\ ts' = [ts EXCEPT ![t] = "run"]
    /\ free' = free - 1
    /\ UNCHANGED <<pc, on, cycles, producer, installed, qdone>>

\* A woken waiter takes a slot back (`grant`, `await_slot`).
Resume(t) ==
    /\ ts[t] = "ready" /\ free > 0
    /\ ts' = [ts EXCEPT ![t] = "run"]
    /\ free' = free - 1
    /\ UNCHANGED <<js, pc, owner, stack, on, cycles, producer, installed, qdone>>

\* The top job ends (`finish`).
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
    /\ UNCHANGED <<pc, cycles, producer, installed, qdone>>

Spawn(t) ==
    /\ At(t, "spawn")
    /\ js' = [js EXCEPT ![Step(t)[2]] = "queued"]
    /\ Next1(t)
    /\ UNCHANGED <<owner, stack, ts, on, free, cycles, producer, installed, qdone>>

\* `Job.future_for(T, q, tag)`: a running cell whose producer is `q` if `q` still runs (`lookup`).
Lazy(t) ==
    LET c == Step(t)[2]
        q == Step(t)[3] IN
    /\ At(t, "lazy")
    /\ js' = [js EXCEPT ![c] = "running"]
    /\ producer' = [producer EXCEPT ![c] = IF js[q] = "running" THEN q ELSE None]
    /\ Next1(t)
    /\ UNCHANGED <<owner, stack, ts, on, free, cycles, installed, qdone>>

\* The engine: the waiter installs the cell in the query's state word.
Install(t) ==
    /\ At(t, "install")
    /\ installed' = [installed EXCEPT ![Step(t)[3]] = @ \cup {Step(t)[2]}]
    /\ Next1(t)
    /\ UNCHANGED <<js, owner, stack, ts, on, free, cycles, producer, qdone>>

\* `Future.complete`, once: a cell not done yet becomes done and wakes its sleepers.
CompleteCells(cs) ==
    LET open == {c \in cs : js[c] = "running"} IN
    /\ js' = [x \in Items |-> IF x \in open THEN "done" ELSE js[x]]
    /\ on' = [u \in Threads |-> IF on[u] \in open THEN None ELSE on[u]]
    /\ ts' = [u \in Threads |-> IF on[u] \in open THEN "ready" ELSE ts[u]]

\* The engine: after installing, the waiter re-checks the query; done means it completes the cell.
Recheck(t) ==
    /\ At(t, "recheck")
    /\ IF qdone[Step(t)[3]] THEN CompleteCells({Step(t)[2]}) ELSE UNCHANGED <<js, on, ts>>
    /\ Next1(t)
    /\ UNCHANGED <<owner, stack, free, cycles, producer, installed, qdone>>

\* The engine: the producer marks its query done ...
SetDone(t) ==
    /\ At(t, "setdone")
    /\ qdone' = [qdone EXCEPT ![Top(t)] = TRUE]
    /\ Next1(t)
    /\ UNCHANGED <<js, owner, stack, ts, on, free, cycles, producer, installed>>

\* ... then completes every cell installed for it.
CompleteAll(t) ==
    /\ At(t, "completeall")
    /\ CompleteCells(installed[Top(t)])
    /\ Next1(t)
    /\ UNCHANGED <<owner, stack, free, cycles, producer, installed, qdone>>

\* The chain from `p`: the thread running it, the item that thread sleeps on, and so on.
RECURSIVE Leads(_, _, _)
Leads(p, t, n) ==
    /\ n > 0 /\ js[p] # "done" /\ RunningOn(p) # None
    /\ \/ RunningOn(p) = t
       \/ /\ ts[RunningOn(p)] = "sleep"
          /\ Leads(on[RunningOn(p)], t, n - 1)

Waiting(t) == At(t, "wait")
Target(t) == Step(t)[2]

WaitDone(t) ==
    /\ Waiting(t) /\ js[Target(t)] = "done"
    /\ Next1(t)
    /\ UNCHANGED <<js, owner, stack, ts, on, free, cycles, producer, installed, qdone>>

RunInline(t, q) ==
    /\ js' = [js EXCEPT ![q] = "running"]
    /\ owner' = [owner EXCEPT ![q] = t]
    /\ stack' = [stack EXCEPT ![t] = Append(stack[t], q)]
    /\ UNCHANGED <<pc, ts, on, free, cycles, producer, installed, qdone>>

WaitRun(t) ==
    /\ Waiting(t) /\ Target(t) \in Jobs /\ js[Target(t)] = "queued"
    /\ RunInline(t, Target(t))

Helpable(t) ==
    IF HelpRoot(Target(t)) = None THEN {}
    ELSE {q \in Subtree(HelpRoot(Target(t))) : js[q] = "queued"}

Blocked(t) == Waiting(t) /\ js[Target(t)] \in {"running", "queued"} /\ Helpable(t) = {}
              /\ ~(Target(t) \in Jobs /\ js[Target(t)] = "queued")

WaitHelp(t) ==
    /\ Waiting(t) /\ js[Target(t)] = "running"
    /\ \E q \in Helpable(t) : RunInline(t, q)

WaitCycle(t) ==
    /\ Blocked(t)
    /\ Leads(Target(t), t, Cardinality(Threads))
    /\ cycles' = cycles \cup {<<Top(t), Target(t)>>}
    /\ Next1(t)
    /\ UNCHANGED <<js, owner, stack, ts, on, free, producer, installed, qdone>>

WaitSleep(t) ==
    /\ Blocked(t)
    /\ ~Leads(Target(t), t, Cardinality(Threads))
    /\ ts' = [ts EXCEPT ![t] = "sleep"]
    /\ on' = [on EXCEPT ![t] = Target(t)]
    /\ free' = free + 1
    /\ UNCHANGED <<js, pc, owner, stack, cycles, producer, installed, qdone>>

AllDone == \A j \in Items : js[j] \in {"none", "done"}
Ended == AllDone /\ \A t \in Threads : ts[t] = "idle"

Next ==
    \/ \E t \in Threads :
        \/ Grab(t) \/ Resume(t) \/ Finish(t) \/ Spawn(t)
        \/ Lazy(t) \/ Install(t) \/ Recheck(t) \/ SetDone(t) \/ CompleteAll(t)
        \/ WaitDone(t) \/ WaitRun(t) \/ WaitHelp(t) \/ WaitCycle(t) \/ WaitSleep(t)
    \/ (Ended /\ UNCHANGED vars)

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

\* The one budget: running threads plus free slots is the budget, never more running than it.
SlotBudget == free >= 0 /\ free + Cardinality(Running) = Budget
\* A sleeper holds no slot and waits for something that is not done.
SleepersWait == \A t \in Threads : ts[t] = "sleep" => on[t] # None /\ js[on[t]] # "done"
\* A job runs on exactly the thread that owns it.
OwnedOnce == \A j \in Jobs : js[j] = "running" <=> \E t \in Threads : j \in {stack[t][i] : i \in 1..Len(stack[t])}
NoCycle == cycles = {}
EventuallyEnded == <>Ended
==========================================================================

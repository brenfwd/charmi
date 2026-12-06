---------------------------- MODULE PoolScope ----------------------------
(* The persistent thread pool of std/thread.charmi: `Pool.init_threads`   *)
(* starts workers that park on one futex word (`epoch`); `Pool.scope`     *)
(* hands tasks to the queue and, at its end, helps run queued jobs until  *)
(* its count (`pending`) is 0; `Pool.deinit` sets `stop` and joins them.  *)
(*                                                                        *)
(* Each thread runs a stack of frames, top last:                          *)
(*   "body"  the owner's `scope_on` body, then `deinit`                   *)
(*   "loop"  `worker_main` (mode "worker") / `help_until_done` ("join")   *)
(*   "task"  `PoolTask(F).run`: a leaf, a task that spawns a leaf into    *)
(*           its own scope ("fork"), or one that opens a scope ("nest")   *)
(*   "bump"  `bump`: epoch + 1, then wake every sleeper if `sleepers`>0   *)
(* Every access is SeqCst, so one atomic step per access.                 *)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Owner, Workers, RootKinds, MaxScopes

Threads == {Owner} \cup Workers

VARIABLES queue, pending, created, done, nextTask, nextScope,
          epoch, sleepers, stop, st, badJoin

vars == <<queue, pending, created, done, nextTask, nextScope,
          epoch, sleepers, stop, st, badJoin>>

Scopes == 0..MaxScopes

LoopFrame(mode, s) == [k |-> "loop", mode |-> mode, scope |-> s, pc |-> "look", seen |-> 0]
BumpFrame == [k |-> "bump", pc |-> "e"]
TaskFrame(t) == [k |-> "task", task |-> t, pc |-> "body", inner |-> 0]

Init ==
    /\ queue = <<>>
    /\ pending = [s \in Scopes |-> 0]
    /\ created = {}
    /\ done = {}
    /\ nextTask = 1
    /\ nextScope = 1
    /\ epoch = 0
    /\ sleepers = 0
    /\ stop = FALSE
    /\ st = [t \in Threads |->
                IF t = Owner THEN << [k |-> "body", pc |-> "spawn", i |-> 1] >>
                ELSE << LoopFrame("worker", 0) >>]
    /\ badJoin = FALSE

Top(t) == st[t][Len(st[t])]
SetTop(t, f) == st' = [st EXCEPT ![t] = Append(SubSeq(st[t], 1, Len(st[t]) - 1), f)]
\* Replace the top frame with `f`, then push `g` above it.
SetTopPush(t, f, g) ==
    st' = [st EXCEPT ![t] = Append(Append(SubSeq(st[t], 1, Len(st[t]) - 1), f), g)]
Pop(t) == st' = [st EXCEPT ![t] = SubSeq(st[t], 1, Len(st[t]) - 1)]
Live(t) == Len(st[t]) > 0

\* `submit`: count the task in its scope, queue it (under the lock); the caller then bumps.
SubmitVars(s, kind) ==
    /\ pending' = [pending EXCEPT ![s] = @ + 1]
    /\ queue' = Append(queue, [id |-> nextTask, scope |-> s, kind |-> kind])
    /\ created' = created \cup {[id |-> nextTask, scope |-> s]}
    /\ nextTask' = nextTask + 1

\* ---- the owner: `scope_on` body, its join, then `Pool.deinit` ----
OwnerSpawn ==
    LET f == Top(Owner) IN
    /\ Live(Owner) /\ f.k = "body" /\ f.pc = "spawn" /\ f.i <= Len(RootKinds)
    /\ SubmitVars(0, RootKinds[f.i])
    /\ SetTopPush(Owner, [f EXCEPT !.i = @ + 1], BumpFrame)
    /\ UNCHANGED <<done, nextScope, epoch, sleepers, stop, badJoin>>

OwnerJoin ==
    LET f == Top(Owner) IN
    /\ Live(Owner) /\ f.k = "body" /\ f.pc = "spawn" /\ f.i > Len(RootKinds)
    /\ SetTopPush(Owner, [f EXCEPT !.pc = "stop"], LoopFrame("join", 0))
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, epoch, sleepers, stop, badJoin>>

\* `stop_workers`: set `stop`, bump, then `pthread_join` each worker.
OwnerStop ==
    LET f == Top(Owner) IN
    /\ Live(Owner) /\ f.k = "body" /\ f.pc = "stop"
    /\ stop' = TRUE
    /\ SetTopPush(Owner, [f EXCEPT !.pc = "joinw"], BumpFrame)
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, epoch, sleepers, badJoin>>

OwnerJoinWorkers ==
    LET f == Top(Owner) IN
    /\ Live(Owner) /\ f.k = "body" /\ f.pc = "joinw"
    /\ \A w \in Workers : ~Live(w)
    /\ Pop(Owner)
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, epoch, sleepers, stop, badJoin>>

\* ---- `worker_main` / `help_until_done` ----
Look(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "loop" /\ f.pc = "look"
    /\ SetTop(t, [f EXCEPT !.pc = "check", !.seen = epoch])
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, epoch, sleepers, stop, badJoin>>

\* A join whose count is 0 returns.
JoinDone(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "loop" /\ f.pc = "check" /\ f.mode = "join"
    /\ pending[f.scope] = 0
    /\ badJoin' = (badJoin \/ \E c \in created : c.scope = f.scope /\ c.id \notin done)
    /\ Pop(t)
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, epoch, sleepers, stop>>

\* `take_job` (the newest) and `run_job`.
Take(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "loop" /\ f.pc = "check"
    /\ (f.mode = "worker" \/ pending[f.scope] # 0)
    /\ queue # <<>>
    /\ queue' = SubSeq(queue, 1, Len(queue) - 1)
    /\ SetTopPush(t, [f EXCEPT !.pc = "look"], TaskFrame(queue[Len(queue)]))
    /\ UNCHANGED <<pending, created, done, nextTask, nextScope, epoch, sleepers, stop, badJoin>>

WorkerExit(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "loop" /\ f.pc = "check" /\ f.mode = "worker"
    /\ queue = <<>> /\ stop
    /\ Pop(t)
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, epoch, sleepers, stop, badJoin>>

\* `park`: sleepers + 1; futex_wait(epoch, seen); sleepers - 1.
ParkInc(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "loop" /\ f.pc = "check"
    /\ queue = <<>>
    /\ IF f.mode = "worker" THEN ~stop ELSE pending[f.scope] # 0
    /\ sleepers' = sleepers + 1
    /\ SetTop(t, [f EXCEPT !.pc = "fwait"])
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, epoch, stop, badJoin>>

FutexWait(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "loop" /\ f.pc = "fwait"
    /\ SetTop(t, [f EXCEPT !.pc = IF epoch # f.seen THEN "dec" ELSE "asleep"])
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, epoch, sleepers, stop, badJoin>>

ParkDec(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "loop" /\ f.pc = "dec"
    /\ sleepers' = sleepers - 1
    /\ SetTop(t, [f EXCEPT !.pc = "look"])
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, epoch, stop, badJoin>>

\* ---- `bump` ----
BumpEpoch(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "bump" /\ f.pc = "e"
    /\ epoch' = epoch + 1
    /\ SetTop(t, [f EXCEPT !.pc = "w"])
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, sleepers, stop, badJoin>>

Asleep(u) == Live(u) /\ Top(u).k = "loop" /\ Top(u).pc = "asleep"

\* `futex_wake(epoch, WAKE_ALL)` when a sleeper is counted; it returns to the caller.
BumpWake(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "bump" /\ f.pc = "w"
    /\ st' = [u \in Threads |->
                IF u = t THEN SubSeq(st[t], 1, Len(st[t]) - 1)
                ELSE IF sleepers > 0 /\ Asleep(u)
                     THEN [st[u] EXCEPT ![Len(st[u])] = [Top(u) EXCEPT !.pc = "dec"]]
                     ELSE st[u]]
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, epoch, sleepers, stop, badJoin>>

\* ---- `PoolTask(F).run` ----
TaskBody(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "task" /\ f.pc = "body"
    /\ \/ /\ f.task.kind = "leaf"
          /\ SetTop(t, [f EXCEPT !.pc = "finish"])
          /\ UNCHANGED <<queue, pending, created, nextTask, nextScope>>
       \/ /\ f.task.kind = "fork"
          /\ SubmitVars(f.task.scope, "leaf")
          /\ SetTopPush(t, [f EXCEPT !.pc = "finish"], BumpFrame)
          /\ UNCHANGED nextScope
       \/ /\ f.task.kind = "nest" /\ nextScope <= MaxScopes
          /\ SubmitVars(nextScope, "leaf")
          /\ nextScope' = nextScope + 1
          /\ SetTopPush(t, [f EXCEPT !.pc = "njoin", !.inner = nextScope], BumpFrame)
    /\ UNCHANGED <<done, epoch, sleepers, stop, badJoin>>

NestJoin(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "task" /\ f.pc = "njoin"
    /\ SetTopPush(t, [f EXCEPT !.pc = "finish"], LoopFrame("join", f.inner))
    /\ UNCHANGED <<queue, pending, created, done, nextTask, nextScope, epoch, sleepers, stop, badJoin>>

\* The count's `atomic_sub`; the scope's last task bumps.
TaskFinish(t) ==
    LET f == Top(t) IN
    /\ Live(t) /\ f.k = "task" /\ f.pc = "finish"
    /\ pending' = [pending EXCEPT ![f.task.scope] = @ - 1]
    /\ done' = done \cup {f.task.id}
    /\ IF pending[f.task.scope] = 1
       THEN st' = [st EXCEPT ![t] = Append(SubSeq(st[t], 1, Len(st[t]) - 1), BumpFrame)]
       ELSE Pop(t)
    /\ UNCHANGED <<queue, created, nextTask, nextScope, epoch, sleepers, stop, badJoin>>

Terminated == \A t \in Threads : ~Live(t)

Next ==
    \/ OwnerSpawn \/ OwnerJoin \/ OwnerStop \/ OwnerJoinWorkers
    \/ \E t \in Threads :
        \/ Look(t) \/ JoinDone(t) \/ Take(t) \/ WorkerExit(t)
        \/ ParkInc(t) \/ FutexWait(t) \/ ParkDec(t)
        \/ BumpEpoch(t) \/ BumpWake(t)
        \/ TaskBody(t) \/ NestJoin(t) \/ TaskFinish(t)
    \/ (Terminated /\ UNCHANGED vars)

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

\* ---- properties ----
\* No join returns before every task of its scope has ended.
JoinAfterTasks == ~badJoin
\* At the end: every task ran, the queue is empty, every worker ended (no leak).
NoLostTask == Terminated => ({c.id : c \in created} = done /\ queue = <<>>)
NoWorkerLeak == (Live(Owner) = FALSE) => \A w \in Workers : ~Live(w)
Counts == sleepers \in 0..Cardinality(Threads) /\ \A s \in Scopes : pending[s] >= 0
\* Liveness: the run ends (no deadlock is also checked: a lost wake-up leaves a thread asleep forever).
EventuallyDone == <>Terminated
==========================================================================

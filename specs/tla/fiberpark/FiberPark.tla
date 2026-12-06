---- MODULE FiberPark ----
\* One std.fiber scheduler thread: select fibers parked on a channel with an optional timer, a local sender
\* fiber, and remote threads that send (wake through the waker).  Models park_selected, wake_channel_waiter,
\* enqueue_inbox_waiters and the timer loop of `drive`.
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Sel, Deadline, RemoteSends, LocalSends   \* Sel: selector fibers; Deadline: subset with a timer
S == "sender"
Fibers == Sel \cup {S}

VARIABLES pc, wait, queue, cur, inTimer, listed, timedOut,
          val, wl, woken, wakePending, remoteLeft, localLeft, got

vars == <<pc, wait, queue, cur, inTimer, listed, timedOut, val, wl, woken, wakePending, remoteLeft, localLeft, got>>

SetToSeq(s) == CHOOSE q \in [1..Cardinality(s) -> s] : \A i, j \in DOMAIN q : i # j => q[i] # q[j]

TypeOK == /\ wait \in [Fibers -> {"QUEUED", "RUN", "SELECT", "DONE"}]
          /\ val \in 0..(RemoteSends + LocalSends)

Init == /\ pc = [f \in Fibers |-> "take"]
        /\ wait = [f \in Fibers |-> "QUEUED"]
        /\ queue \in {q \in [1..Cardinality(Fibers) -> Fibers] : \A i, j \in DOMAIN q : i # j => q[i] # q[j]}
        /\ cur = "none" /\ inTimer = [f \in Fibers |-> FALSE] /\ listed = [f \in Fibers |-> FALSE]
        /\ timedOut = [f \in Fibers |-> FALSE]
        /\ val = 0 /\ wl = <<>> /\ woken = [f \in Fibers |-> FALSE] /\ wakePending = FALSE
        /\ remoteLeft = RemoteSends /\ localLeft = LocalSends /\ got = [f \in Fibers |-> "no"]

InWl(f) == \E i \in DOMAIN wl : wl[i] = f
DelWl(f) == SelectSeq(wl, LAMBDA x : x # f)

\* enqueue: wait = QUEUED, appended once (the code has no guard; the invariant checks it).
Enq(f) == /\ queue' = Append(queue, f) /\ wait' = [wait EXCEPT ![f] = "QUEUED"]
\* wake_channel_waiter(f): only when f is in the inbox waiter list.
WakeChannelWaiter(f) ==
    IF listed[f]
    THEN /\ listed' = [listed EXCEPT ![f] = FALSE]
         /\ IF wait[f] = "SELECT"
            THEN /\ inTimer' = [inTimer EXCEPT ![f] = FALSE] /\ Enq(f)
            ELSE UNCHANGED <<inTimer, queue, wait>>
    ELSE UNCHANGED <<listed, inTimer, queue, wait>>

\* Channel.put + wake_one: the head waiter is claimed (taken off the list); same thread -> wake_channel_waiter,
\* another thread -> the waker.
Put(local) ==
    /\ val' = val + 1
    /\ IF wl = <<>>
       THEN UNCHANGED <<wl, woken, wakePending, listed, inTimer, queue, wait>>
       ELSE /\ wl' = Tail(wl) /\ woken' = [woken EXCEPT ![Head(wl)] = TRUE]
            /\ IF local THEN /\ WakeChannelWaiter(Head(wl)) /\ UNCHANGED wakePending
                        ELSE /\ wakePending' = TRUE /\ UNCHANGED <<listed, inTimer, queue, wait>>

Resume == /\ cur = "none" /\ queue # <<>>
          /\ LET f == Head(queue) IN
             /\ cur' = f /\ queue' = Tail(queue) /\ wait' = [wait EXCEPT ![f] = "RUN"]
             /\ pc' = [pc EXCEPT ![f] = IF pc[f] = "parked" THEN "after_a" ELSE pc[f]]
          /\ UNCHANGED <<inTimer, listed, timedOut, val, wl, woken, wakePending, remoteLeft, localLeft, got>>

\* take_selected: a value, else enlist `w`.
TakeOrEnlist(f, next) ==
    IF val > 0 THEN /\ val' = val - 1 /\ pc' = [pc EXCEPT ![f] = "done"] /\ got' = [got EXCEPT ![f] = "val"]
                    /\ UNCHANGED wl
    ELSE /\ wl' = (IF InWl(f) THEN wl ELSE Append(wl, f)) /\ pc' = [pc EXCEPT ![f] = next]
         /\ UNCHANGED <<val, got>>

Step(f) ==
    /\ cur = f
    /\ \/ /\ f \in Sel /\ pc[f] \in {"take", "after_b"}
          /\ TakeOrEnlist(f, IF pc[f] = "take" THEN "setup" ELSE "after_c")
          /\ UNCHANGED <<wait, queue, cur, inTimer, listed, timedOut, woken, wakePending, remoteLeft, localLeft>>
       \* park_selected: reset flags, wait = SELECT, waiters_add, timer_add
       \/ /\ pc[f] = "setup"
          /\ timedOut' = [timedOut EXCEPT ![f] = FALSE] /\ wait' = [wait EXCEPT ![f] = "SELECT"]
          /\ listed' = [listed EXCEPT ![f] = TRUE]
          /\ inTimer' = [inTimer EXCEPT ![f] = f \in Deadline]
          /\ pc' = [pc EXCEPT ![f] = "park"]
          /\ UNCHANGED <<queue, cur, val, wl, woken, wakePending, remoteLeft, localLeft, got>>
       \* park(): switch to the loop
       \/ /\ pc[f] = "park" /\ cur' = "none" /\ pc' = [pc EXCEPT ![f] = "parked"]
          /\ UNCHANGED <<wait, queue, inTimer, listed, timedOut, val, wl, woken, wakePending, remoteLeft, localLeft, got>>
       \* after park: waiters_remove, timer_remove, ch.delist(w)
       \/ /\ pc[f] = "after_a"
          /\ listed' = [listed EXCEPT ![f] = FALSE] /\ inTimer' = [inTimer EXCEPT ![f] = FALSE]
          /\ wl' = DelWl(f) /\ pc' = [pc EXCEPT ![f] = "after_b"]
          /\ UNCHANGED <<wait, queue, cur, timedOut, val, woken, wakePending, remoteLeft, localLeft, got>>
       \* timed_out: delist w and return None; else loop to the park
       \/ /\ pc[f] = "after_c"
          /\ IF timedOut[f]
             THEN /\ wl' = DelWl(f) /\ timedOut' = [timedOut EXCEPT ![f] = FALSE]
                  /\ pc' = [pc EXCEPT ![f] = "done"] /\ got' = [got EXCEPT ![f] = "none"]
             ELSE /\ pc' = [pc EXCEPT ![f] = "setup"] /\ UNCHANGED <<wl, timedOut, got>>
          /\ UNCHANGED <<wait, queue, cur, inTimer, listed, val, woken, wakePending, remoteLeft, localLeft>>
       \* the sender fiber's send, then it ends
       \/ /\ f = S /\ pc[f] = "take" /\ localLeft > 0
          /\ Put(TRUE) /\ localLeft' = localLeft - 1 /\ pc' = [pc EXCEPT ![f] = "done"]
          /\ UNCHANGED <<timedOut, cur, remoteLeft, got>>
       \/ /\ pc[f] = "done" /\ cur' = "none" /\ wait' = [wait EXCEPT ![f] = "DONE"]
          /\ UNCHANGED <<pc, queue, inTimer, listed, timedOut, val, wl, woken, wakePending, remoteLeft, localLeft, got>>

\* A thread outside the scheduler sends at any time (also while a fiber runs).
RemoteSend == /\ remoteLeft > 0 /\ remoteLeft' = remoteLeft - 1 /\ Put(FALSE)
              /\ UNCHANGED <<pc, cur, timedOut, localLeft, got>>

\* drive: the poll returns the waker's event: reset, enqueue every parked channel/select waiter.
PollWake == /\ cur = "none" /\ wakePending
            /\ wakePending' = FALSE
            /\ LET W == {f \in Sel : listed[f] /\ wait[f] = "SELECT"} IN
               /\ listed' = [f \in Fibers |-> IF f \in W THEN FALSE ELSE listed[f]]
               /\ inTimer' = [f \in Fibers |-> IF f \in W THEN FALSE ELSE inTimer[f]]
               /\ wait' = [f \in Fibers |-> IF f \in W THEN "QUEUED" ELSE wait[f]]
               /\ queue' = queue \o SetToSeq(W)
            /\ UNCHANGED <<pc, cur, timedOut, val, wl, woken, remoteLeft, localLeft, got>>

\* drive: a deadline passed: timer_remove, timed_out = true, enqueue (the fiber stays listed and registered).
FireTimer == /\ cur = "none" /\ \E f \in Sel :
                 /\ inTimer[f] /\ inTimer' = [inTimer EXCEPT ![f] = FALSE]
                 /\ timedOut' = [timedOut EXCEPT ![f] = TRUE] /\ Enq(f)
             /\ UNCHANGED <<pc, cur, listed, val, wl, woken, wakePending, remoteLeft, localLeft, got>>

Next == Resume \/ RemoteSend \/ PollWake \/ FireTimer \/ \E f \in Fibers : Step(f)
Spec == Init /\ [][Next]_vars /\ WF_vars(Resume) /\ WF_vars(PollWake) /\ WF_vars(FireTimer)

\* A fiber is queued at most once.
QueueOnce == \A f \in Fibers : Cardinality({i \in DOMAIN queue : queue[i] = f}) <= 1
\* The timer heap holds only parked select fibers.
TimerOnlyParked == \A f \in Fibers : inTimer[f] => wait[f] = "SELECT"
\* A claimed waiter parked without a queue entry has a wake coming.
ClaimedWakes == \A f \in Sel : (~InWl(f) /\ wait[f] = "SELECT" /\ listed[f]) => wakePending
\* A value never sits with a parked untimed select, an empty queue and no wake coming.
NoLostValue == ~(val > 0 /\ cur = "none" /\ queue = <<>> /\ ~wakePending
                 /\ \E f \in Sel : wait[f] = "SELECT" /\ ~inTimer[f])
====

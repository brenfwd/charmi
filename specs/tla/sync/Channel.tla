------------------------------- MODULE Channel -------------------------------
(***************************************************************************)
(* std.sync Channel (std/sync/channels.charmi) and its wait lists          *)
(* (std/sync/wait.charmi WaitList, Waiter), with `select` receivers        *)
(* (channels.charmi Select, SelectArm).  See README.md for the mapping.    *)
(*                                                                         *)
(* Granularity: everything a Charmi function does between `enter()` and    *)
(* `leave()` of one channel is one atomic step here.  Lock-free steps      *)
(* (a waiter blocking, a select's `delist_all` visiting one arm) are       *)
(* separate steps, so TLC interleaves them with every other process.      *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets, TLC

CONSTANTS
    Chans,        \* channel ids
    Cap,          \* room of a bounded channel (ignored by a rendezvous)
    Rendezvous,   \* TRUE: every channel is a rendezvous (Go's make(chan T))
    SendersOf,    \* [Chans -> SUBSET Procs]: each sends one value, its own id
    ReceiversOf,  \* [Chans -> SUBSET Procs]: each recv()s in a loop until Closed
    Selectors,    \* procs that `select` over one recv arm per channel, until all are Closed
    TrySend,      \* TRUE: a sender may try_send first (rendezvous hand-over), then send
    Spurious,     \* TRUE: a waiting fiber may resume early (Waiter.block's contract)
    CloseChans    \* channels whose receiving side closes (close_and_take) once

Senders == UNION {SendersOf[c] : c \in Chans}
Receivers == UNION {ReceiversOf[c] : c \in Chans}
Procs == Senders \cup Receivers \cup Selectors
ChanOf(p) == CHOOSE c \in Chans : p \in SendersOf[c] \/ p \in ReceiversOf[c]

\* A wait-list entry: a plain waiter (a thread or fiber in send/recv) or a select's arm waiter.
Plain(p) == [k |-> "plain", p |-> p]
Arm(s, c) == [k |-> "arm", p |-> s, c |-> c]

VARIABLES
    q, sealed, closed, sent, taken,   \* Channel fields
    rl, sl,                           \* receivers / senders WaitLists (sequences of entries)
    woken,                            \* Waiter.woken of each process's own waiter (select: the leader)
    chosen,                           \* a select leader's chosen arm (0: none)
    pc, ticket,                       \* program counter; a rendezvous sender's value number
    tried, live, linked,              \* a select: arms tried this pass, arms not yet Closed, arms listed
    got, returned, disposed           \* <<receiver, value>> received; values handed back; values a close took

vars == <<q, sealed, closed, sent, taken, rl, sl, woken, chosen, pc, ticket, tried, live, linked,
          got, returned, disposed>>

-----------------------------------------------------------------------------
(* WaitList.wake_one: take the head out; a plain waiter is woken; a select  *)
(* arm wakes its select only if it chooses this arm (Waiter.claim), else    *)
(* the next entry is tried.  Returns the list left, the chosen map, the    *)
(* woken set, and whether someone took the wake-up.                        *)
RECURSIVE WakeOneR(_, _, _)
WakeOneR(l, ch, wk) ==
    IF l = <<>> THEN [l |-> l, ch |-> ch, wk |-> wk, ok |-> FALSE]
    ELSE LET w == Head(l) IN
         IF w.k = "plain" THEN [l |-> Tail(l), ch |-> ch, wk |-> wk \cup {w.p}, ok |-> TRUE]
         ELSE IF ch[w.p] = 0
              THEN [l |-> Tail(l), ch |-> [ch EXCEPT ![w.p] = w.c], wk |-> wk \cup {w.p}, ok |-> TRUE]
              ELSE WakeOneR(Tail(l), ch, wk)

RECURSIVE WakeAllR(_, _, _)
WakeAllR(l, ch, wk) ==
    LET r == WakeOneR(l, ch, wk) IN IF r.ok THEN WakeAllR(r.l, r.ch, r.wk) ELSE r

\* Apply a wake to the receivers or senders list of channel c, updating chosen and woken.
WokenSet == {p \in Procs : woken[p]}
WakeVars(r) == /\ chosen' = r.ch
               /\ woken' = [p \in Procs |-> p \in r.wk]

Remove(l, w) == SelectSeq(l, LAMBDA e : e # w)

HasRoom(c, nowOnly) ==
    IF Rendezvous THEN q[c] = <<>> /\ (~nowOnly \/ rl[c] # <<>>)
    ELSE Len(q[c]) < Cap

-----------------------------------------------------------------------------
Init ==
    /\ q = [c \in Chans |-> <<>>]
    /\ sealed = [c \in Chans |-> FALSE]
    /\ closed = [c \in Chans |-> FALSE]
    /\ sent = [c \in Chans |-> 0]
    /\ taken = [c \in Chans |-> 0]
    /\ rl = [c \in Chans |-> <<>>]
    /\ sl = [c \in Chans |-> <<>>]
    /\ woken = [p \in Procs |-> FALSE]
    /\ chosen = [p \in Procs |-> 0]
    /\ pc = [p \in Procs |-> IF p \in Senders THEN (IF TrySend THEN "try" ELSE "send")
                             ELSE IF p \in Receivers THEN "recv" ELSE "trying"]
    /\ ticket = [p \in Procs |-> 0]
    /\ tried = [p \in Procs |-> {}]
    /\ live = [p \in Procs |-> IF p \in Selectors THEN Chans ELSE {}]
    /\ linked = [p \in Procs |-> {}]
    /\ got = {}
    /\ returned = {}
    /\ disposed = {}

-----------------------------------------------------------------------------
(* Senders: send_by(x, NEVER), or try_send (send_by(x, NOW)) first.         *)

\* put_locked(x, now_only) succeeded: x queued, a receiver woken unless it was a hand-over.
Push(s, c, listSelf) ==
    LET r == WakeOneR(rl[c], chosen, WokenSet) IN
    /\ q' = [q EXCEPT ![c] = Append(@, s)]
    /\ sent' = [sent EXCEPT ![c] = @ + 1]
    /\ rl' = [rl EXCEPT ![c] = r.l]
    /\ chosen' = r.ch
    \* listSelf: the sender lists itself next (WaitList.push resets its woken word)
    /\ woken' = [x \in Procs |-> IF listSelf /\ x = s THEN FALSE ELSE x \in r.wk]

\* The locked part of send_by(x, NEVER) from the top of its loop.
SendLocked(s, c) ==
    IF sealed[c] \/ closed[c] THEN
        /\ pc' = [pc EXCEPT ![s] = "done"] /\ returned' = returned \cup {s}
        /\ UNCHANGED <<q, sent, rl, sl, woken, chosen, ticket>>
    ELSE IF ~HasRoom(c, FALSE) THEN   \* Full: wait() lists it among the senders
        /\ sl' = [sl EXCEPT ![c] = Append(@, Plain(s))]
        /\ woken' = [woken EXCEPT ![s] = FALSE]
        /\ pc' = [pc EXCEPT ![s] = "sendwait"]
        /\ UNCHANGED <<q, sent, rl, chosen, ticket, returned>>
    ELSE IF ~Rendezvous THEN
        /\ Push(s, c, FALSE) /\ pc' = [pc EXCEPT ![s] = "done"]
        /\ UNCHANGED <<sl, ticket, returned>>
    ELSE  \* await_taken: our value is not taken yet and not closed, so it waits at once
        /\ Push(s, c, TRUE)
        /\ ticket' = [ticket EXCEPT ![s] = sent[c] + 1]
        /\ sl' = [sl EXCEPT ![c] = Append(@, Plain(s))]
        /\ pc' = [pc EXCEPT ![s] = "awaitwait"]
        /\ UNCHANGED returned

SendStart(s) ==
    /\ pc[s] = "send"
    /\ SendLocked(s, ChanOf(s))
    /\ UNCHANGED <<sealed, closed, taken, tried, live, linked, got, disposed>>

TryStart(s) ==
    /\ pc[s] = "try"
    /\ LET c == ChanOf(s) IN
       IF sealed[c] \/ closed[c] THEN
           /\ pc' = [pc EXCEPT ![s] = "done"] /\ returned' = returned \cup {s}
           /\ UNCHANGED <<q, sent, rl, woken, chosen>>
       ELSE IF ~HasRoom(c, TRUE) THEN   \* Full: fall back to a blocking send
           /\ pc' = [pc EXCEPT ![s] = "send"]
           /\ UNCHANGED <<q, sent, rl, woken, chosen, returned>>
       ELSE IF Rendezvous THEN          \* hand-over: a receiver must take the wake-up first
           LET r == WakeOneR(rl[c], chosen, WokenSet) IN
           IF ~r.ok THEN
               /\ rl' = [rl EXCEPT ![c] = r.l] /\ WakeVars(r)  \* skipped stale select arms are gone
               /\ pc' = [pc EXCEPT ![s] = "send"]
               /\ UNCHANGED <<q, sent, returned>>
           ELSE
               /\ q' = [q EXCEPT ![c] = Append(@, s)]
               /\ sent' = [sent EXCEPT ![c] = @ + 1]
               /\ rl' = [rl EXCEPT ![c] = r.l] /\ WakeVars(r)
               /\ pc' = [pc EXCEPT ![s] = "done"]
               /\ UNCHANGED returned
       ELSE
           /\ Push(s, c, FALSE) /\ pc' = [pc EXCEPT ![s] = "done"]
           /\ UNCHANGED <<returned>>
    /\ UNCHANGED <<sealed, closed, taken, sl, ticket, tried, live, linked, got, disposed>>

\* wait() returns (woken, or a fiber resumed early): enter(), remove itself, look again.
SendWake(s) ==
    /\ pc[s] = "sendwait"
    /\ woken[s] \/ Spurious
    /\ LET c == ChanOf(s) IN
       /\ sl' = [sl EXCEPT ![c] = Remove(@, Plain(s))]
       /\ pc' = [pc EXCEPT ![s] = "send"]
    /\ UNCHANGED <<q, sealed, closed, sent, taken, rl, woken, chosen, ticket, tried, live, linked,
                   got, returned, disposed>>

\* await_taken's loop after a wake: taken >= ticket -> Ok; closed -> take the value back; else wait.
AwaitWake(s) ==
    /\ pc[s] = "awaitwait"
    /\ woken[s] \/ Spurious
    /\ LET c == ChanOf(s)
           l == Remove(sl[c], Plain(s))
       IN IF taken[c] >= ticket[s] THEN
              /\ sl' = [sl EXCEPT ![c] = l] /\ pc' = [pc EXCEPT ![s] = "done"]
              /\ UNCHANGED <<q, sent, rl, woken, chosen, returned>>
          ELSE IF closed[c] THEN
              IF q[c] = <<>> THEN  \* the closing receiver took it out: Ok
                  /\ sl' = [sl EXCEPT ![c] = l] /\ pc' = [pc EXCEPT ![s] = "done"]
                  /\ UNCHANGED <<q, sent, rl, woken, chosen, returned>>
              ELSE
                  LET r == WakeAllR(l, chosen, WokenSet) IN
                  /\ returned' = returned \cup {q[c][Len(q[c])]}
                  /\ q' = [q EXCEPT ![c] = SubSeq(@, 1, Len(@) - 1)]
                  /\ sent' = [sent EXCEPT ![c] = @ - 1]
                  /\ sl' = [sl EXCEPT ![c] = r.l] /\ WakeVars(r)
                  /\ pc' = [pc EXCEPT ![s] = "done"]
                  /\ UNCHANGED rl
          ELSE  \* wait again
              /\ sl' = [sl EXCEPT ![c] = Append(l, Plain(s))]
              /\ woken' = [woken EXCEPT ![s] = FALSE]
              /\ UNCHANGED <<q, sent, rl, chosen, pc, returned>>
    /\ UNCHANGED <<sealed, closed, taken, ticket, tried, live, linked, got, disposed>>

-----------------------------------------------------------------------------
(* take_locked: one value (waking a sender: every sender of a rendezvous),  *)
(* else Closed / Empty.  `Take(p, c, after)` is the taking step; the caller *)
(* says what happens on Closed and Empty.                                   *)
TakeVars(p, c) ==
    LET r == IF Rendezvous THEN WakeAllR(sl[c], chosen, WokenSet) ELSE WakeOneR(sl[c], chosen, WokenSet) IN
    /\ got' = got \cup {<<p, Head(q[c])>>}
    /\ q' = [q EXCEPT ![c] = Tail(@)]
    /\ taken' = [taken EXCEPT ![c] = @ + 1]
    /\ sl' = [sl EXCEPT ![c] = r.l]
    /\ WakeVars(r)

\* recv_by(NEVER) from the top of its loop (under the lock).
RecvLocked(p, c, l) ==   \* l: the receivers list after removing p's own entry
    IF q[c] # <<>> THEN
        /\ TakeVars(p, c) /\ rl' = [rl EXCEPT ![c] = l] /\ pc' = [pc EXCEPT ![p] = "recv"]
    ELSE IF sealed[c] \/ closed[c] THEN
        /\ rl' = [rl EXCEPT ![c] = l] /\ pc' = [pc EXCEPT ![p] = "done"]
        /\ UNCHANGED <<q, taken, sl, woken, chosen, got>>
    ELSE  \* wait(): enlist_locked (a rendezvous also wakes one sender), leave, block
        LET r == IF Rendezvous THEN WakeOneR(sl[c], chosen, WokenSet)
                 ELSE [l |-> sl[c], ch |-> chosen, wk |-> WokenSet]
        IN /\ rl' = [rl EXCEPT ![c] = Append(l, Plain(p))]
           /\ sl' = [sl EXCEPT ![c] = r.l]
           /\ chosen' = r.ch
           /\ woken' = [x \in Procs |-> IF x = p THEN FALSE ELSE x \in r.wk]
           /\ pc' = [pc EXCEPT ![p] = "recvwait"]
           /\ UNCHANGED <<q, taken, got>>

Recv(p) ==
    /\ pc[p] = "recv"
    /\ RecvLocked(p, ChanOf(p), rl[ChanOf(p)])
    /\ UNCHANGED <<sealed, closed, sent, ticket, tried, live, linked, returned, disposed>>

RecvWake(p) ==
    /\ pc[p] = "recvwait"
    /\ woken[p] \/ Spurious
    /\ RecvLocked(p, ChanOf(p), Remove(rl[ChanOf(p)], Plain(p)))
    /\ UNCHANGED <<sealed, closed, sent, ticket, tried, live, linked, returned, disposed>>

-----------------------------------------------------------------------------
(* A select over one recv arm per live channel (Select.turn).               *)
(*   trying:   each arm once, recv_by(NOW), any order (random)              *)
(*   enlisting: each arm select_enlist, until all listed or one chosen      *)
(*   waiting:  until chosen; then delist_all one arm per step               *)
(*   chosen:   recv_by(NOW) on the chosen arm; Empty -> a new round         *)
SelUnchanged == UNCHANGED <<sealed, closed, sent, ticket, returned, disposed>>

\* The arm body ran (a value, or Closed); the select statement is done; the program loops to the next one.
NextSelect(s, drop) ==
    /\ live' = [live EXCEPT ![s] = @ \ drop]
    /\ tried' = [tried EXCEPT ![s] = {}]
    /\ pc' = [pc EXCEPT ![s] = IF live[s] \ drop = {} THEN "done" ELSE "trying"]

SelTry(s) ==
    /\ pc[s] = "trying"
    /\ \E c \in live[s] \ tried[s] :
        IF q[c] # <<>> THEN
            /\ TakeVars(s, c) /\ NextSelect(s, {}) /\ UNCHANGED <<rl, linked>>
        ELSE IF sealed[c] \/ closed[c] THEN
            /\ NextSelect(s, {c}) /\ UNCHANGED <<q, taken, rl, sl, woken, chosen, linked, got>>
        ELSE
            /\ tried' = [tried EXCEPT ![s] = @ \cup {c}]
            /\ UNCHANGED <<q, taken, rl, sl, woken, chosen, pc, live, linked, got>>
    /\ SelUnchanged

\* Every arm tried and empty: begin enlisting (chosen, woken and link reset; nothing is listed now).
SelBeginEnlist(s) ==
    /\ pc[s] = "trying" /\ live[s] \subseteq tried[s]
    /\ pc' = [pc EXCEPT ![s] = "enlisting"]
    /\ tried' = [tried EXCEPT ![s] = {}]
    /\ chosen' = [chosen EXCEPT ![s] = 0]
    /\ woken' = [woken EXCEPT ![s] = FALSE]
    /\ linked' = [linked EXCEPT ![s] = {}]
    /\ UNCHANGED <<q, taken, rl, sl, live, got>>
    /\ SelUnchanged

SelEnlist(s) ==
    /\ pc[s] = "enlisting" /\ chosen[s] = 0
    /\ \E c \in live[s] \ tried[s] :
        /\ tried' = [tried EXCEPT ![s] = @ \cup {c}]
        /\ IF sealed[c] \/ closed[c] \/ q[c] # <<>> THEN  \* ready: choose_now
               /\ chosen' = [chosen EXCEPT ![s] = c]
               /\ UNCHANGED <<rl, sl, woken, linked>>
           ELSE
               LET r == IF Rendezvous THEN WakeOneR(sl[c], chosen, WokenSet)
                        ELSE [l |-> sl[c], ch |-> chosen, wk |-> WokenSet]
               IN /\ rl' = [rl EXCEPT ![c] = Append(@, Arm(s, c))]
                  /\ sl' = [sl EXCEPT ![c] = r.l]
                  /\ WakeVars(r)
                  /\ linked' = [linked EXCEPT ![s] = @ \cup {c}]
    /\ UNCHANGED <<q, taken, pc, live, got>>
    /\ SelUnchanged

\* Select.wait: returns once chosen (no timer arm in this model).
SelWait(s) ==
    /\ pc[s] = "enlisting"
    /\ chosen[s] # 0
    /\ pc' = [pc EXCEPT ![s] = "delisting"]
    /\ UNCHANGED <<q, taken, rl, sl, woken, chosen, tried, live, linked, got>>
    /\ SelUnchanged

SelDelist(s) ==
    /\ pc[s] = "delisting"
    /\ IF linked[s] = {} THEN
           /\ pc' = [pc EXCEPT ![s] = "chosen"]
           /\ UNCHANGED <<rl, linked>>
       ELSE \E c \in linked[s] :
           /\ rl' = [rl EXCEPT ![c] = Remove(@, Arm(s, c))]
           /\ linked' = [linked EXCEPT ![s] = @ \ {c}]
           /\ UNCHANGED pc
    /\ UNCHANGED <<q, taken, sl, woken, chosen, tried, live, got>>
    /\ SelUnchanged

SelChosen(s) ==
    /\ pc[s] = "chosen"
    /\ LET c == chosen[s] IN
       IF q[c] # <<>> THEN
           /\ TakeVars(s, c) /\ NextSelect(s, {}) /\ UNCHANGED <<rl, linked>>
       ELSE IF sealed[c] \/ closed[c] THEN
           /\ NextSelect(s, {c}) /\ UNCHANGED <<q, taken, rl, sl, woken, chosen, linked, got>>
       ELSE  \* another receiver came first: a new round of the same select
           /\ pc' = [pc EXCEPT ![s] = "trying"] /\ tried' = [tried EXCEPT ![s] = {}]
           /\ UNCHANGED <<q, taken, rl, sl, woken, chosen, live, linked, got>>
    /\ SelUnchanged

-----------------------------------------------------------------------------
(* seal() and close_and_take().                                            *)
Seal(c) ==
    /\ ~sealed[c]
    /\ LET r1 == WakeAllR(rl[c], chosen, WokenSet)
           r2 == WakeAllR(sl[c], r1.ch, r1.wk)
       IN /\ rl' = [rl EXCEPT ![c] = r1.l]
          /\ sl' = [sl EXCEPT ![c] = r2.l]
          /\ WakeVars(r2)
    /\ sealed' = [sealed EXCEPT ![c] = TRUE]
    /\ UNCHANGED <<q, closed, sent, taken, pc, ticket, tried, live, linked, got, returned, disposed>>

Close(c) ==
    /\ c \in CloseChans /\ ~closed[c]
    /\ LET r1 == WakeAllR(sl[c], chosen, WokenSet)
           r2 == WakeAllR(rl[c], r1.ch, r1.wk)
       IN /\ sl' = [sl EXCEPT ![c] = r1.l]
          /\ rl' = [rl EXCEPT ![c] = r2.l]
          /\ WakeVars(r2)
    /\ closed' = [closed EXCEPT ![c] = TRUE]
    /\ disposed' = disposed \cup {q[c][i] : i \in 1..Len(q[c])}
    /\ q' = [q EXCEPT ![c] = <<>>]
    /\ UNCHANGED <<sealed, sent, taken, pc, ticket, tried, live, linked, got, returned>>

Terminated == \A p \in Procs : pc[p] = "done"

Next ==
    \/ \E p \in Senders : TryStart(p) \/ SendStart(p) \/ SendWake(p) \/ AwaitWake(p)
    \/ \E p \in Receivers : Recv(p) \/ RecvWake(p)
    \/ \E p \in Selectors : SelTry(p) \/ SelBeginEnlist(p) \/ SelEnlist(p) \/ SelWait(p) \/ SelDelist(p) \/ SelChosen(p)
    \/ \E c \in Chans : Seal(c) \/ Close(c)
    \/ (Terminated /\ UNCHANGED vars)   \* done: not a deadlock

Spec == Init /\ [][Next]_vars

\* Liveness (the _deep models): every process and every seal/close is weakly fair.  Then every run
\* terminates (every send returns, every receiver and select sees Closed), and every value sent is
\* received, handed back or disposed.
SenderStep(p) == TryStart(p) \/ SendStart(p) \/ SendWake(p) \/ AwaitWake(p)
ReceiverStep(p) == Recv(p) \/ RecvWake(p)
SelectStep(p) == SelTry(p) \/ SelBeginEnlist(p) \/ SelEnlist(p) \/ SelWait(p) \/ SelDelist(p) \/ SelChosen(p)
LiveSpec == /\ Spec
            /\ \A p \in Senders : WF_vars(SenderStep(p))
            /\ \A p \in Receivers : WF_vars(ReceiverStep(p))
            /\ \A p \in Selectors : WF_vars(SelectStep(p))
            /\ \A c \in Chans : WF_vars(Seal(c)) /\ WF_vars(Close(c))
EventuallyTerminated == <>Terminated
EverySendSettles == \A s \in Senders : <>(s \in {g[2] : g \in got} \cup returned \cup disposed)

-----------------------------------------------------------------------------
(* Properties.  Deadlock (TLC's default check) is the lost wake-up: some    *)
(* process still waits and no step can wake it.                            *)
Received == {g[2] : g \in got}

\* No value is received twice, or both received and handed back or disposed.
NoDuplicate ==
    /\ \A g1, g2 \in got : g1[2] = g2[2] => g1 = g2
    /\ Received \cap returned = {}
    /\ Received \cap disposed = {}
    /\ returned \cap disposed = {}

\* A bounded channel never holds more than Cap; a rendezvous never more than one.
Bounded == \A c \in Chans : Len(q[c]) <= IF Rendezvous THEN 1 ELSE Cap

\* A blocking rendezvous `send` that returned Ok had its value taken (or disposed by the closing
\* receiver); a try_send hand-over (ticket 0) is Ok once queued.
RendezvousOk ==
    \A s \in Senders : (pc[s] = "done" /\ ticket[s] # 0 /\ s \notin returned) => s \in Received \cup disposed

\* At the end every value is accounted for, once.
Conservation ==
    Terminated => \A s \in Senders : s \in Received \cup returned \cup disposed

\* A plain waiter is listed at most once (WaitList.push of a listed record would corrupt the list).
ListedOnce ==
    \A c \in Chans : \A w \in {rl[c][i] : i \in 1..Len(rl[c])} \cup {sl[c][i] : i \in 1..Len(sl[c])} :
        Cardinality({i \in 1..Len(rl[c]) : rl[c][i] = w}) + Cardinality({i \in 1..Len(sl[c]) : sl[c][i] = w}) = 1
=============================================================================

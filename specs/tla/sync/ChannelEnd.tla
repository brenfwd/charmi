------------------------------ MODULE ChannelEnd ------------------------------
(***************************************************************************)
(* The parts of std.sync Channel (std/sync/channels.charmi) that          *)
(* Channel.tla leaves out: deadlines racing a send or a receive, a        *)
(* select's send arm, a lone `closed()` arm (the `enders` list), and      *)
(* close_and_take with waiters in flight.  One channel, one value per     *)
(* sender (its own id).  See README.md for the mapping to code.           *)
(*                                                                         *)
(* One action = one enter()..leave(); a waiter's return from block() is   *)
(* folded into the locked step after it (it reads only its own flags).    *)
(* A deadline passing is `Late(p)`: any time, once.  Selects have no      *)
(* timer arm, so a select nobody wakes is a deadlock (a lost wake-up).    *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets, TLC

CONSTANTS
    Cap,          \* room of a bounded channel
    Rendezvous,   \* TRUE: a rendezvous channel (Cap ignored)
    TSenders,     \* send_timeout: send_by(x, deadline)
    SelSenders,   \* select { tx.send(x) => .. } (one send arm, no timer)
    TReceivers,   \* recv_timeout: recv_by(deadline), once
    Enders,       \* select { rx.closed() => .. } (a lone closed() arm, no timer)
    Sealer,       \* TRUE: one seal() in the run
    Closer,       \* TRUE: one close_and_take() in the run
    FixEnders     \* TRUE: await_taken wakes the enders when its pop-back ends a sealed channel

Senders == TSenders \cup SelSenders
Selects == SelSenders \cup Enders
Timed == TSenders \cup TReceivers
Procs == Senders \cup TReceivers \cup Enders \cup {"seal", "close"}
Actors == Senders \cup TReceivers \cup Enders

VARIABLES
    q, sealed, closed, sent, taken,   \* Channel fields
    rl, sl, el,                       \* receivers, senders, enders WaitLists (sequences of procs)
    woken,                            \* set of procs whose Waiter.woken is 1
    chosen,                           \* set of selects whose leader has chosen (one arm each)
    late,                             \* set of timed procs whose deadline has passed
    pc, ticket, again,                \* program counter; a rendezvous sender's number; a select's CHOSEN pass
    got, back, disposed, okSent       \* values received; handed back; taken by the close; sends that returned Ok

vars == <<q, sealed, closed, sent, taken, rl, sl, el, woken, chosen, late, pc, ticket, again,
          got, back, disposed, okSent>>

-----------------------------------------------------------------------------
(* WaitList.wake_one: the head is taken out; a plain waiter is woken; a    *)
(* select arm wakes its select only if it chooses this arm (Waiter.claim). *)
RECURSIVE WakeOneR(_, _, _)
WakeOneR(l, wk, ch) ==
    IF l = <<>> THEN [l |-> l, wk |-> wk, ch |-> ch, ok |-> FALSE]
    ELSE LET w == Head(l) IN
         IF w \in Selects /\ w \in ch THEN WakeOneR(Tail(l), wk, ch)
         ELSE [l |-> Tail(l), wk |-> wk \cup {w},
               ch |-> IF w \in Selects THEN ch \cup {w} ELSE ch, ok |-> TRUE]

RECURSIVE WakeAllR(_, _, _)
WakeAllR(l, wk, ch) ==
    LET r == WakeOneR(l, wk, ch) IN
    IF r.ok THEN WakeAllR(r.l, r.wk, r.ch) ELSE r

Remove(l, p) == SelectSeq(l, LAMBDA x : x # p)
Ended == closed \/ (sealed /\ q = <<>>)
HasRoom(nowOnly) ==
    IF Rendezvous THEN q = <<>> /\ (~nowOnly \/ rl # <<>>) ELSE Len(q) < Cap

Init ==
    /\ q = <<>> /\ sealed = FALSE /\ closed = FALSE /\ sent = 0 /\ taken = 0
    /\ rl = <<>> /\ sl = <<>> /\ el = <<>> /\ woken = {} /\ chosen = {} /\ late = {}
    /\ pc = [p \in Procs |->
               IF p = "seal" THEN (IF Sealer THEN "run" ELSE "done")
               ELSE IF p = "close" THEN (IF Closer THEN "run" ELSE "done")
               ELSE "start"]
    /\ ticket = [p \in Senders |-> 0] /\ again = [p \in Selects |-> FALSE]
    /\ got = {} /\ back = {} /\ disposed = {} /\ okSent = {}

\* A waiter blocked in Waiter.block returns once woken or past its deadline.
Unblocked(p) == p \in woken \/ p \in late

\* A deadline passes (the clock of a timed send/receive).
Late(p) == /\ p \in Timed /\ p \notin late /\ pc[p] # "done"
           /\ late' = late \cup {p}
           /\ UNCHANGED <<q, sealed, closed, sent, taken, rl, sl, el, woken, chosen, pc, ticket, again,
                          got, back, disposed, okSent>>

-----------------------------------------------------------------------------
(* send_by(x, deadline) of a timed sender: the loop of put_locked (blocking *)
(* form) plus, on a rendezvous, await_taken.  `start`: first try, or back  *)
(* from wait() (senders.remove first).                                      *)
TSend(p) ==
    /\ p \in TSenders
    /\ \/ pc[p] = "start"
       \/ pc[p] = "blockS" /\ Unblocked(p)
    /\ LET l0 == Remove(sl, p) IN
       IF sealed \/ closed THEN
           /\ back' = back \cup {p} /\ pc' = [pc EXCEPT ![p] = "done"] /\ sl' = l0
           /\ UNCHANGED <<q, sent, rl, woken, chosen, ticket, okSent>>
       ELSE IF ~HasRoom(FALSE) THEN
           IF p \in late THEN
               /\ back' = back \cup {p} /\ pc' = [pc EXCEPT ![p] = "done"] /\ sl' = l0
               /\ UNCHANGED <<q, sent, rl, woken, chosen, ticket, okSent>>
           ELSE
               \* wait(): enlist_locked as a sender (push clears woken)
               /\ sl' = Append(l0, p) /\ woken' = woken \ {p} /\ pc' = [pc EXCEPT ![p] = "blockS"]
               /\ UNCHANGED <<q, sent, rl, chosen, ticket, back, okSent>>
       ELSE
           \* put_locked: queued, one receiver woken
           LET r == WakeOneR(rl, woken, chosen) IN
           /\ q' = Append(q, p) /\ sent' = sent + 1 /\ sl' = l0
           /\ rl' = r.l /\ woken' = r.wk /\ chosen' = r.ch
           /\ IF Rendezvous
              THEN /\ ticket' = [ticket EXCEPT ![p] = sent + 1] /\ pc' = [pc EXCEPT ![p] = "await"]
                   /\ UNCHANGED okSent
              ELSE /\ okSent' = okSent \cup {p} /\ pc' = [pc EXCEPT ![p] = "done"]
                   /\ UNCHANGED ticket
           /\ UNCHANGED back
    /\ UNCHANGED <<sealed, closed, taken, el, late, again, got, disposed>>

\* await_taken: one pass of its loop (`await`: first, or back from wait()).
AwaitTaken(p) ==
    /\ p \in TSenders
    /\ \/ pc[p] = "await"
       \/ pc[p] = "blockA" /\ Unblocked(p)
    /\ LET l0 == Remove(sl, p) IN
       IF taken >= ticket[p] THEN
           /\ okSent' = okSent \cup {p} /\ pc' = [pc EXCEPT ![p] = "done"] /\ sl' = l0
           /\ UNCHANGED <<q, sent, rl, el, woken, chosen, back>>
       ELSE IF closed \/ p \in late THEN
           IF q = <<>> THEN
               \* the closing receiver took it: Ok
               /\ okSent' = okSent \cup {p} /\ pc' = [pc EXCEPT ![p] = "done"] /\ sl' = l0
               /\ UNCHANGED <<q, sent, rl, el, woken, chosen, back>>
           ELSE
               \* pop_back: ours, handed back; senders.wake_all (+ enders when that ends the channel)
               LET v == q[Len(q)]
                   q1 == SubSeq(q, 1, Len(q) - 1)
                   s == WakeAllR(l0, woken, chosen)
                   e == IF FixEnders /\ sealed /\ q1 = <<>>
                        THEN WakeAllR(el, s.wk, s.ch) ELSE [l |-> el, wk |-> s.wk, ch |-> s.ch]
               IN
               /\ q' = q1 /\ sent' = sent - 1 /\ back' = back \cup {v}
               /\ sl' = s.l /\ el' = e.l /\ woken' = e.wk /\ chosen' = e.ch
               /\ pc' = [pc EXCEPT ![p] = "done"]
               /\ UNCHANGED <<rl, okSent>>
       ELSE
           /\ sl' = Append(l0, p) /\ woken' = woken \ {p} /\ pc' = [pc EXCEPT ![p] = "blockA"]
           /\ UNCHANGED <<q, sent, rl, el, chosen, back, okSent>>
    /\ UNCHANGED <<sealed, closed, taken, late, ticket, again, got, disposed>>

-----------------------------------------------------------------------------
(* take_locked: the value, taken; senders woken (all on a rendezvous, one   *)
(* otherwise); enders woken when it was a sealed channel's last value.     *)
TakeLocked(lsl, lwk, lch) ==
    LET ended == sealed /\ Len(q) = 1
        s == IF Rendezvous THEN WakeAllR(lsl, lwk, lch) ELSE WakeOneR(lsl, lwk, lch)
        e == IF ended THEN WakeAllR(el, s.wk, s.ch) ELSE [l |-> el, wk |-> s.wk, ch |-> s.ch]
    IN [v |-> Head(q), sl |-> s.l, el |-> e.l, wk |-> e.wk, ch |-> e.ch]

\* recv_by(deadline): one pass of its loop (`start`, or back from wait()).
TRecv(p) ==
    /\ p \in TReceivers
    /\ \/ pc[p] = "start"
       \/ pc[p] = "blockR" /\ Unblocked(p)
    /\ LET l0 == Remove(rl, p) IN
       IF q # <<>> THEN
           LET t == TakeLocked(sl, woken, chosen) IN
           /\ got' = got \cup {t.v} /\ q' = Tail(q) /\ taken' = taken + 1
           /\ sl' = t.sl /\ el' = t.el /\ woken' = t.wk /\ chosen' = t.ch /\ rl' = l0
           /\ pc' = [pc EXCEPT ![p] = "done"]
       ELSE IF sealed \/ closed \/ p \in late THEN
           /\ rl' = l0 /\ pc' = [pc EXCEPT ![p] = "done"]
           /\ UNCHANGED <<q, taken, sl, el, woken, chosen, got>>
       ELSE
           \* wait(): enlist_locked as a receiver; a rendezvous wakes a sender
           LET s == IF Rendezvous THEN WakeOneR(sl, woken \ {p}, chosen)
                    ELSE [l |-> sl, wk |-> woken \ {p}, ch |-> chosen]
           IN
           /\ rl' = Append(l0, p) /\ sl' = s.l /\ woken' = s.wk /\ chosen' = s.ch
           /\ pc' = [pc EXCEPT ![p] = "blockR"]
           /\ UNCHANGED <<q, taken, el, got>>
    /\ UNCHANGED <<sealed, closed, sent, late, ticket, again, back, disposed, okSent>>

-----------------------------------------------------------------------------
(* A select with one send arm: SelectArm.send in the TRYING (or CHOSEN)    *)
(* pass is send_by(x, NOW): put_locked(now_only) (a rendezvous hands over  *)
(* only to a receiver that takes the wake-up).  Full: enlist next (or a    *)
(* new round after CHOSEN).                                                *)
SelSendTry(p) ==
    /\ p \in SelSenders /\ pc[p] = "start"
    /\ IF sealed \/ closed THEN
           /\ back' = back \cup {p} /\ pc' = [pc EXCEPT ![p] = "done"]
           /\ UNCHANGED <<q, sent, rl, woken, chosen, okSent, again>>
       ELSE IF ~HasRoom(TRUE) THEN
           \* Full: SEL_TRYING -> SEL_ENLISTING (chosen and woken cleared); after CHOSEN: restart
           /\ pc' = [pc EXCEPT ![p] = IF again[p] THEN "start" ELSE "enlist"]
           /\ again' = [again EXCEPT ![p] = FALSE]
           /\ chosen' = IF again[p] THEN chosen ELSE chosen \ {p}
           /\ woken' = IF again[p] THEN woken ELSE woken \ {p}
           /\ UNCHANGED <<q, sent, rl, back, okSent>>
       ELSE IF Rendezvous THEN
           LET r == WakeOneR(rl, woken, chosen) IN
           IF ~r.ok THEN
               /\ pc' = [pc EXCEPT ![p] = IF again[p] THEN "start" ELSE "enlist"]
               /\ again' = [again EXCEPT ![p] = FALSE]
               /\ chosen' = IF again[p] THEN chosen ELSE chosen \ {p}
               /\ woken' = IF again[p] THEN woken ELSE woken \ {p}
               /\ UNCHANGED <<q, sent, rl, back, okSent>>
           ELSE
               /\ rl' = r.l /\ woken' = r.wk /\ chosen' = r.ch
               /\ q' = Append(q, p) /\ sent' = sent + 1 /\ okSent' = okSent \cup {p}
               /\ pc' = [pc EXCEPT ![p] = "done"]
               /\ UNCHANGED <<back, again>>
       ELSE
           LET r == WakeOneR(rl, woken, chosen) IN
           /\ rl' = r.l /\ woken' = r.wk /\ chosen' = r.ch
           /\ q' = Append(q, p) /\ sent' = sent + 1 /\ okSent' = okSent \cup {p}
           /\ pc' = [pc EXCEPT ![p] = "done"]
           /\ UNCHANGED <<back, again>>
    /\ UNCHANGED <<sealed, closed, taken, sl, el, late, ticket, got, disposed>>

\* select_enlist(as_sender): ready (choose_now) or listed among the senders.
SelSendEnlist(p) ==
    /\ p \in SelSenders /\ pc[p] = "enlist"
    /\ IF sealed \/ closed \/ HasRoom(TRUE)
       THEN /\ chosen' = chosen \cup {p} /\ UNCHANGED sl
       ELSE /\ sl' = Append(sl, p) /\ UNCHANGED chosen
    /\ woken' = woken \ {p}
    /\ pc' = [pc EXCEPT ![p] = "wait"]
    /\ UNCHANGED <<q, sealed, closed, sent, taken, rl, el, late, ticket, again, got, back, disposed, okSent>>

\* select_enlist_end (a lone closed() arm): ready, or listed among the enders.
EnderEnlist(p) ==
    /\ p \in Enders /\ pc[p] = "enlist"
    /\ IF Ended
       THEN /\ chosen' = chosen \cup {p} /\ UNCHANGED el
       ELSE /\ el' = Append(el, p) /\ UNCHANGED chosen
    /\ woken' = woken \ {p}
    /\ pc' = [pc EXCEPT ![p] = "wait"]
    /\ UNCHANGED <<q, sealed, closed, sent, taken, rl, sl, late, ticket, again, got, back, disposed, okSent>>

\* SelectArm.closed in TRYING / CHOSEN: has_ended.
EnderTry(p) ==
    /\ p \in Enders /\ pc[p] = "start"
    /\ IF Ended THEN pc' = [pc EXCEPT ![p] = "done"]
       ELSE pc' = [pc EXCEPT ![p] = IF again[p] THEN "start" ELSE "enlist"]
    /\ again' = [again EXCEPT ![p] = FALSE]
    /\ chosen' = IF ~Ended /\ ~again[p] THEN chosen \ {p} ELSE chosen
    /\ UNCHANGED <<q, sealed, closed, sent, taken, rl, sl, el, woken, late, ticket, got, back, disposed, okSent>>

\* Select.wait (no timer: only a choice ends it), then delist_all under the
\* channel lock, then the chosen arm in a CHOSEN pass.
SelWait(p) ==
    /\ p \in Selects /\ pc[p] = "wait" /\ p \in chosen
    /\ pc' = [pc EXCEPT ![p] = "delist"]
    /\ UNCHANGED <<q, sealed, closed, sent, taken, rl, sl, el, woken, chosen, late, ticket, again,
                   got, back, disposed, okSent>>

SelDelist(p) ==
    /\ p \in Selects /\ pc[p] = "delist"
    /\ sl' = Remove(sl, p) /\ el' = Remove(el, p)
    /\ pc' = [pc EXCEPT ![p] = "start"] /\ again' = [again EXCEPT ![p] = TRUE]
    /\ UNCHANGED <<q, sealed, closed, sent, taken, rl, woken, chosen, late, ticket, got, back, disposed, okSent>>

-----------------------------------------------------------------------------
Seal ==
    /\ pc["seal"] = "run"
    /\ LET r == WakeAllR(rl, woken, chosen)
           s == WakeAllR(sl, r.wk, r.ch)
           e == IF q = <<>> THEN WakeAllR(el, s.wk, s.ch) ELSE [l |-> el, wk |-> s.wk, ch |-> s.ch]
       IN /\ sealed' = TRUE /\ rl' = r.l /\ sl' = s.l /\ el' = e.l /\ woken' = e.wk /\ chosen' = e.ch
    /\ pc' = [pc EXCEPT !["seal"] = "done"]
    /\ UNCHANGED <<q, closed, sent, taken, late, ticket, again, got, back, disposed, okSent>>

\* close_and_take: closed, every list woken, the values left taken out.
Close ==
    /\ pc["close"] = "run"
    /\ LET s == WakeAllR(sl, woken, chosen)
           r == WakeAllR(rl, s.wk, s.ch)
           e == WakeAllR(el, r.wk, r.ch)
       IN /\ closed' = TRUE /\ sl' = s.l /\ rl' = r.l /\ el' = e.l /\ woken' = e.wk /\ chosen' = e.ch
    /\ disposed' = disposed \cup {q[i] : i \in DOMAIN q} /\ q' = <<>>
    /\ pc' = [pc EXCEPT !["close"] = "done"]
    /\ UNCHANGED <<sealed, sent, taken, late, ticket, again, got, back, okSent>>

\* The end of a run: every actor returned, except closed() arms still waiting
\* on a channel that has not ended (values left, nobody to receive them).
\* A closed() arm waiting on an ended channel is a deadlock: a lost wake-up.
AllDone == /\ \A p \in Procs \ Enders : pc[p] = "done"
           /\ \A p \in Enders : pc[p] = "done" \/ (pc[p] = "wait" /\ ~Ended)
           /\ UNCHANGED vars

Next ==
    \/ \E p \in Timed : Late(p)
    \/ \E p \in TSenders : TSend(p) \/ AwaitTaken(p)
    \/ \E p \in TReceivers : TRecv(p)
    \/ \E p \in SelSenders : SelSendTry(p) \/ SelSendEnlist(p)
    \/ \E p \in Enders : EnderEnlist(p) \/ EnderTry(p)
    \/ \E p \in Selects : SelWait(p) \/ SelDelist(p)
    \/ Seal \/ Close \/ AllDone

Spec == Init /\ [][Next]_vars

\* Liveness (the _deep models): every actor is weakly fair and every deadline passes eventually
\* (Late is fair).  Then every run reaches AllDone's end state: no waiter is left for ever.
LiveSpec == /\ Spec
            /\ \A p \in Timed : WF_vars(Late(p))
            /\ \A p \in TSenders : WF_vars(TSend(p) \/ AwaitTaken(p))
            /\ \A p \in TReceivers : WF_vars(TRecv(p))
            /\ \A p \in SelSenders : WF_vars(SelSendTry(p) \/ SelSendEnlist(p))
            /\ \A p \in Enders : WF_vars(EnderEnlist(p) \/ EnderTry(p))
            /\ \A p \in Selects : WF_vars(SelWait(p) \/ SelDelist(p))
            /\ WF_vars(Seal) /\ WF_vars(Close)
EndState == /\ \A p \in Procs \ Enders : pc[p] = "done"
            /\ \A p \in Enders : pc[p] = "done" \/ (pc[p] = "wait" /\ ~Ended)
EventuallyEnds == <>EndState

-----------------------------------------------------------------------------
QVals == {q[i] : i \in DOMAIN q}
\* No value in two places at once, and none queued twice.
NoDuplicate ==
    /\ Len(q) = Cardinality(QVals)
    /\ QVals \cap (got \cup back \cup disposed) = {}
    /\ got \cap back = {} /\ got \cap disposed = {} /\ back \cap disposed = {}
\* A send that returned Ok gave its value away (queued, received or taken by the close).
OkNotBack == okSent \cap back = {}
\* A rendezvous send returns Ok only once its value was taken (or the close took it).
RendezvousOk == Rendezvous => \A p \in okSent \cap TSenders : p \in got \cup disposed
Bounded == ~Rendezvous => Len(q) <= Cap
\* At the end every sent value was received, handed back, disposed, or is still queued.
Conservation ==
    (\A p \in Procs : pc[p] = "done") => Senders = got \cup back \cup disposed \cup QVals
\* A lone closed() arm that returned saw the end.
EnderSawEnd == \A p \in Enders : pc[p] = "done" => Ended
ListedOnce == \A l \in {rl, sl, el} : \A i, j \in DOMAIN l : i # j => l[i] # l[j]
=============================================================================

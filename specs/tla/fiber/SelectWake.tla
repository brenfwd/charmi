------------------------------ MODULE SelectWake ------------------------------
(***************************************************************************)
(* std.fiber select on a descriptor and a channel (std/fiber/waits.charmi *)
(* select_on, park_selected, take_selected) beside a thread consumer of   *)
(* the same channel (Channel.recv_by), and the scheduler's two wake paths *)
(* (std/fiber/queues.charmi wake_io_fiber, wake_channel_waiter).  One     *)
(* value, one select that returns after its first wake-up (Readable: it  *)
(* reads, the peer closed, the connection ends).  See README.md.          *)
(***************************************************************************)
EXTENDS Naturals, Sequences

CONSTANTS PassWake   \* TRUE: park_selected hands on a channel wake-up it returns Readable over

VARIABLES
    q,          \* values queued in the channel
    rl,         \* the channel's receivers WaitList: "F" (the select's waiter), "T" (the thread)
    woken,      \* Waiter.woken of F's waiter and T's waiter
    fwait,      \* the fiber's Fiber.wait: "select" (parked, on the scheduler's waiters list) or "queued"
    wokeIo,     \* Fiber.woke_io
    pcF, pcT,   \* program counters
    sent, io,   \* the environment did its one send, its one write
    gotF, gotT  \* what each took

vars == <<q, rl, woken, fwait, wokeIo, pcF, pcT, sent, io, gotF, gotT>>

Remove(l, p) == SelectSeq(l, LAMBDA x : x # p)

Init ==
    /\ q = 0 /\ rl = <<>> /\ woken = [w \in {"F", "T"} |-> FALSE]
    /\ fwait = "none" /\ wokeIo = FALSE
    /\ pcF = "start" /\ pcT = "start" /\ sent = FALSE /\ io = FALSE
    /\ gotF = FALSE /\ gotT = FALSE

\* select_on: take_selected (take_or_enlist) then park_selected parks (wait = WAIT_SELECT).
FStart == /\ pcF = "start"
          /\ IF q > 0 THEN /\ q' = q - 1 /\ gotF' = TRUE /\ pcF' = "done" /\ UNCHANGED <<rl, woken, fwait>>
             ELSE /\ rl' = Append(rl, "F") /\ woken' = [woken EXCEPT !["F"] = FALSE]
                  /\ fwait' = "select" /\ pcF' = "parked" /\ UNCHANGED <<q, gotF>>
          /\ UNCHANGED <<wokeIo, pcT, sent, io, gotT>>

\* Resumed: waiters_remove, timer_remove, ch.delist; woke_io first, then take_selected.
FResume == /\ pcF = "parked" /\ fwait = "queued"
           /\ LET l == Remove(rl, "F") IN
              IF wokeIo THEN
                 \* Readable: returns; with the fix, passes on a wake-up the channel gave it
                 LET pass == PassWake /\ woken["F"] /\ q > 0 /\ l # <<>> IN
                 /\ rl' = IF pass THEN Tail(l) ELSE l
                 /\ woken' = IF pass THEN [woken EXCEPT ![Head(l)] = TRUE] ELSE woken
                 /\ pcF' = "done" /\ UNCHANGED <<q, gotF, fwait>>
              ELSE IF q > 0 THEN
                 /\ q' = q - 1 /\ gotF' = TRUE /\ pcF' = "done" /\ rl' = l /\ UNCHANGED <<woken, fwait>>
              ELSE
                 /\ rl' = Append(l, "F") /\ woken' = [woken EXCEPT !["F"] = FALSE] /\ fwait' = "select"
                 /\ UNCHANGED <<q, gotF, pcF>>
           /\ wokeIo' = FALSE
           /\ UNCHANGED <<pcT, sent, io, gotT>>

\* recv_by(NEVER) on a thread: take, or list and block until woken (then look again).
TRecv == /\ \/ pcT = "start"
            \/ pcT = "blocked" /\ woken["T"]
         /\ LET l == Remove(rl, "T") IN
            IF q > 0 THEN /\ q' = q - 1 /\ gotT' = TRUE /\ pcT' = "done" /\ rl' = l /\ UNCHANGED woken
            ELSE /\ rl' = Append(l, "T") /\ woken' = [woken EXCEPT !["T"] = FALSE] /\ pcT' = "blocked"
                 /\ UNCHANGED <<q, gotT>>
         /\ UNCHANGED <<fwait, wokeIo, pcF, sent, io, gotF>>

\* put_locked + wake_one: the head waiter is taken out and notified; a fiber is
\* enqueued only if it is still on the scheduler's waiters list (wake_channel_waiter).
Send == /\ ~sent /\ sent' = TRUE /\ q' = q + 1
        /\ IF rl = <<>> THEN UNCHANGED <<rl, woken, fwait>>
           ELSE LET w == Head(rl) IN
                /\ rl' = Tail(rl) /\ woken' = [woken EXCEPT ![w] = TRUE]
                /\ fwait' = IF w = "F" /\ fwait = "select" THEN "queued" ELSE fwait
        /\ UNCHANGED <<wokeIo, pcF, pcT, io, gotF, gotT>>

\* The peer writes: the descriptor is readable from now on (level-triggered:
\* std/event.charmi, a handle stays ready until it is read).
Write == /\ ~io /\ io' = TRUE
         /\ UNCHANGED <<q, rl, woken, fwait, wokeIo, pcF, pcT, sent, gotF, gotT>>

\* A poll reports it: wake_io_fiber acts only on a fiber parked in select
\* (a queued one is left alone; the next poll reports the level again).
IoWake == /\ io /\ fwait = "select" /\ pcF = "parked"
          /\ wokeIo' = TRUE /\ fwait' = "queued"
          /\ UNCHANGED <<q, rl, woken, pcF, pcT, sent, io, gotF, gotT>>

\* The end: the select returned, and the thread took the value or waits with none left (a thread
\* waiting beside a value is a deadlock: a lost wake-up).
Done == /\ pcF = "done" /\ sent /\ io /\ (pcT = "done" \/ (pcT = "blocked" /\ q = 0))
        /\ UNCHANGED vars

Next == FStart \/ FResume \/ TRecv \/ Send \/ Write \/ IoWake \/ Done
Spec == Init /\ [][Next]_vars

\* Liveness (the _deep model): the environment sends and writes; every actor is weakly fair.
\* The select always returns, and the thread never waits for ever beside a value.
LiveSpec == Spec /\ WF_vars(FStart) /\ WF_vars(FResume) /\ WF_vars(TRecv) /\ WF_vars(Send)
            /\ WF_vars(Write) /\ WF_vars(IoWake)
SelectReturns == <>(pcF = "done")
ValueTaken == <>[](sent => (q = 0 \/ pcT = "done"))
ThreadSettles == <>[](pcT = "done" \/ (pcT = "blocked" /\ q = 0))

\* The one value is taken once.
NoDuplicate == ~(gotF /\ gotT) /\ (q > 0 => ~gotF /\ ~gotT)
=============================================================================

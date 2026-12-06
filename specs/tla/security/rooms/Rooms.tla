---------------------------- MODULE Rooms ----------------------------
\* pkg/web/src/sockets.charmi `Rooms` / `Seat`: member slots reused across
\* users, a per-slot frame queue and bell, broadcasts, queue-overflow drops
\* and `shut`.  Security question: can a frame queued for one user reach the
\* next user of the same slot, and is a queued frame ever stranded (lost
\* wake-up)?  Action names follow the functions; README maps them to lines.
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Members, Slots, MaxMsgs, MaxJoins, QueueCap

None == "none"

VARIABLES
    owner,      \* slot -> member seated in it, or None (Slot.room = NO_ROOM)
    queue,      \* slot -> Seq of message ids (Slot.queue)
    dropped,    \* slot -> Slot.dropped
    bell,       \* slot -> 0..1 (Signals.bell, capacity 1)
    closed,     \* Table.closed (shut)
    pc,         \* member -> "out" | "drain" | "recv" | "wait" | "closing"
    seat,       \* member -> its slot while seated
    intended,   \* message id -> members it was queued for
    delivered,  \* set of <<member, message>> written to that member's socket
    owed,       \* <<member, message>> queued for a member's current seat, not yet written
    nmsgs, joins

vars == <<owner, queue, dropped, bell, closed, pc, seat, intended, delivered, owed, nmsgs, joins>>

Init ==
    /\ owner = [s \in Slots |-> None]
    /\ queue = [s \in Slots |-> <<>>]
    /\ dropped = [s \in Slots |-> FALSE]
    /\ bell = [s \in Slots |-> 0]
    /\ closed = FALSE
    /\ pc = [m \in Members |-> "out"]
    /\ seat = [m \in Members |-> None]
    /\ intended = [i \in 1..MaxMsgs |-> {}]
    /\ delivered = {}
    /\ owed = {}
    /\ nmsgs = 0
    /\ joins = 0

\* Rooms.join -> take_slot (one lock hold): free_slot, reset the slot.
TakeSlot(m) ==
    /\ pc[m] = "out" /\ ~closed /\ joins < MaxJoins
    /\ \E s \in Slots :
        /\ owner[s] = None
        /\ owner' = [owner EXCEPT ![s] = m]
        /\ dropped' = [dropped EXCEPT ![s] = FALSE]
        /\ queue' = [queue EXCEPT ![s] = <<>>]
        /\ seat' = [seat EXCEPT ![m] = s]
    /\ pc' = [pc EXCEPT ![m] = "drain"]
    /\ joins' = joins + 1
    /\ UNCHANGED <<bell, closed, intended, delivered, owed, nmsgs>>

\* Rooms.join after the lock: drain(&sig.bell) (outside the lock).
Drain(m) ==
    /\ pc[m] = "drain"
    /\ bell' = [bell EXCEPT ![seat[m]] = 0]
    /\ pc' = [pc EXCEPT ![m] = "recv"]
    /\ UNCHANGED <<owner, queue, dropped, closed, seat, intended, delivered, owed, nmsgs, joins>>

\* Seat.recv -> write_queued -> take_queue (lock), then write_frames.
WriteQueued(m) ==
    /\ pc[m] = "recv"
    /\ LET s == seat[m] IN
        IF dropped[s]
        THEN /\ pc' = [pc EXCEPT ![m] = "closing"]
             /\ UNCHANGED <<queue, delivered, owed>>
        ELSE /\ delivered' = delivered \cup {<<m, queue[s][i]>> : i \in 1..Len(queue[s])}
             /\ queue' = [queue EXCEPT ![s] = <<>>]
             /\ owed' = owed \ {<<m, queue[s][i]>> : i \in 1..Len(queue[s])}
             /\ pc' = [pc EXCEPT ![m] = "wait"]
    /\ UNCHANGED <<owner, dropped, bell, closed, seat, intended, nmsgs, joins>>

\* Seat.recv -> Socket.next(Some(bell)): wakes on .Rung (disabled otherwise).
Rung(m) ==
    /\ pc[m] = "wait" /\ bell[seat[m]] = 1
    /\ bell' = [bell EXCEPT ![seat[m]] = 0]
    /\ pc' = [pc EXCEPT ![m] = "recv"]
    /\ UNCHANGED <<owner, queue, dropped, closed, seat, intended, delivered, owed, nmsgs, joins>>

\* The client closes, or the handler stops reading: Seat.leave follows.
ClientGone(m) ==
    /\ pc[m] \in {"recv", "wait"}
    /\ pc' = [pc EXCEPT ![m] = "closing"]
    /\ UNCHANGED <<owner, queue, dropped, bell, closed, seat, intended, delivered, owed, nmsgs, joins>>

\* Seat.leave: signal_leave, join relay, leave_slot -> Table.leave (lock).
Leave(m) ==
    /\ pc[m] = "closing"
    /\ owner' = [owner EXCEPT ![seat[m]] = None]
    /\ queue' = [queue EXCEPT ![seat[m]] = <<>>]
    /\ seat' = [seat EXCEPT ![m] = None]
    /\ pc' = [pc EXCEPT ![m] = "out"]
    /\ owed' = {d \in owed : d[1] # m}
    /\ UNCHANGED <<dropped, bell, closed, intended, delivered, nmsgs, joins>>

\* Rooms.broadcast / broadcast_from -> queue_message (one lock hold).
Live(s) == owner[s] # None /\ ~dropped[s]
Broadcast ==
    /\ nmsgs < MaxMsgs
    /\ LET id == nmsgs + 1
           targets == {s \in Slots : Live(s)}
       IN /\ intended' = [intended EXCEPT ![id] = {owner[s] : s \in targets}]
          /\ \E overflow \in SUBSET targets :
               /\ \A s \in targets : Len(queue[s]) >= QueueCap => s \in overflow
               /\ queue' = [s \in Slots |->
                     IF s \in overflow THEN <<>>
                     ELSE IF s \in targets THEN Append(queue[s], id) ELSE queue[s]]
               /\ dropped' = [s \in Slots |-> dropped[s] \/ s \in overflow]
               /\ owed' = (owed \ {d \in owed : seat[d[1]] \in overflow})
                          \cup {<<owner[s], id>> : s \in targets \ overflow}
          /\ bell' = [s \in Slots |-> IF s \in targets THEN 1 ELSE bell[s]]
          /\ nmsgs' = id
    /\ UNCHANGED <<owner, closed, pc, seat, delivered, joins>>

\* Rooms.shut
Shut ==
    /\ ~closed
    /\ closed' = TRUE
    /\ dropped' = [s \in Slots |-> dropped[s] \/ owner[s] # None]
    /\ bell' = [s \in Slots |-> IF owner[s] # None THEN 1 ELSE bell[s]]
    /\ UNCHANGED <<owner, queue, pc, seat, intended, delivered, owed, nmsgs, joins>>

Member(m) == TakeSlot(m) \/ Drain(m) \/ WriteQueued(m) \/ Rung(m) \/ Leave(m)

Next == (\E m \in Members : Member(m) \/ ClientGone(m)) \/ Broadcast \/ Shut

Spec == Init /\ [][Next]_vars

FairSpec == Spec /\ \A m \in Members : WF_vars(Member(m))

\* A frame reaches only a member it was queued for (no bleed across slot reuse).
NoCrossDelivery == \A d \in delivered : d[1] \in intended[d[2]]

\* A frame queued for a member's current seat is written, or that seat ends
\* (leave, overflow drop, shut).  `owed` is per seat, so a rejoin does not
\* inherit the old seat's frames.
NoStrandedFrame ==
    \A m \in Members, i \in 1..MaxMsgs : (<<m, i>> \in owed) ~> (<<m, i>> \notin owed)
=============================================================================

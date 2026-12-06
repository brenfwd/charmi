------------------------------ MODULE RpcStream ------------------------------
\* std.rpc client over one Conn: calls are sequential (Client.call takes
\* &mut self), each with a fresh id (client.charmi:313-314, next_id +%= 1).
\* A call whose scope ends sends a cancel frame and returns
\* (read_matching_reply 541-545); the server may still answer it.  The next
\* call skips replies whose id is not its own (552-555).  The wire is FIFO.
EXTENDS Naturals, Sequences

CONSTANTS MaxCalls, CheckId   \* CheckId = FALSE: buggy mode without the id filter

VARIABLES
    next_id,
    cur,       \* id of the call in flight, 0 = none
    toSrv,     \* requests not yet answered by the server (ids)
    toCli,     \* replies on the wire (ids)
    got,       \* set of [call, reply] the caller accepted
    cancelled  \* ids the client gave up on

vars == <<next_id, cur, toSrv, toCli, got, cancelled>>

Init == /\ next_id = 1 /\ cur = 0 /\ toSrv = <<>> /\ toCli = <<>>
        /\ got = {} /\ cancelled = {}

Call == /\ cur = 0 /\ next_id <= MaxCalls
        /\ cur' = next_id /\ next_id' = next_id + 1
        /\ toSrv' = Append(toSrv, next_id)
        /\ UNCHANGED <<toCli, got, cancelled>>

\* serve_conn answers in order; a cancel that arrives late does not stop the reply.
Serve == /\ toSrv # <<>>
         /\ toCli' = Append(toCli, Head(toSrv)) /\ toSrv' = Tail(toSrv)
         /\ UNCHANGED <<next_id, cur, got, cancelled>>

\* the server drops a request whose cancel it saw first
ServeCancelled == /\ toSrv # <<>> /\ Head(toSrv) \in cancelled
                  /\ toSrv' = Tail(toSrv)
                  /\ UNCHANGED <<next_id, cur, toCli, got, cancelled>>

Cancel == /\ cur # 0 /\ cancelled' = cancelled \cup {cur} /\ cur' = 0
          /\ UNCHANGED <<next_id, toSrv, toCli, got>>

Read == /\ cur # 0 /\ toCli # <<>>
        /\ toCli' = Tail(toCli)
        /\ IF CheckId /\ Head(toCli) # cur
           THEN UNCHANGED <<cur, got>>                         \* stale: skipped
           ELSE /\ got' = got \cup {[call |-> cur, reply |-> Head(toCli)]}
                /\ cur' = 0
        /\ UNCHANGED <<next_id, toSrv, cancelled>>

Next == Call \/ Serve \/ ServeCancelled \/ Cancel \/ Read
Spec == Init /\ [][Next]_vars /\ WF_vars(Serve) /\ WF_vars(Read)

OwnReply == \A g \in got : g.call = g.reply
IdsUnique == \A i \in DOMAIN toSrv, j \in DOMAIN toSrv : i # j => toSrv[i] # toSrv[j]
\* a call not cancelled gets its reply
CallsFinish == cur # 0 ~> cur = 0
=============================================================================

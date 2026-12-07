---- MODULE HttpConn ----
\* std.http.server connection lifecycle and graceful shutdown: `Server.run_with_task` (accept loop, stop_all seal, join
\* of every connection), `serve_conn` / `serve_one` (keep-alive and pipelining), `Response.stream` (a handler that waits for the stop).
\* A client opens each connection with `Reqs` pipelined requests; a handler either answers at once or streams until
\* the stop is sealed.  `SpawnFails` lets `fiber.spawn` (or keeping its handle) fail; `TurnAway` is the fix: such a
\* connection gets 503 and is closed at once (`wire.turn_away`) instead of being served inline by the accept loop.
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS Conns, Reqs, SpawnFails, TurnAway,  \* Conns: connection ids; Reqs: pipelined requests per connection
          FirstServed  \* the fix: a connection's first request is read even after the seal (serve_conn `first`)
VARIABLES acc,       \* accept loop: "loop" | "inline" | "joining" | "done"
          stopSig,   \* the server's stop signal arrived (`stops` receiver)
          sealed,    \* stop_all sealed (broadcast to every connection and the task)
          cst,       \* per connection: "none" | "queued" (arrived, not accepted) | "idle" | "serving" | "streaming" | "closed"
          next,      \* per connection: the next request (1-based) the server will answer
          log,       \* per connection: the responses sent: <<request, closeToken>>
          inl        \* the connection served inline by the accept loop ("none" if none)
vars == <<acc, stopSig, sealed, cst, next, log, inl>>

Init == /\ acc = "loop" /\ stopSig = FALSE /\ sealed = FALSE /\ cst = [c \in Conns |-> "none"]
        /\ next = [c \in Conns |-> 1] /\ log = [c \in Conns |-> <<>>] /\ inl = "none"

Stop == /\ ~stopSig /\ stopSig' = TRUE /\ UNCHANGED <<acc, sealed, cst, next, log, inl>>
Arrive(c) == /\ cst[c] = "none" /\ cst' = [cst EXCEPT ![c] = "queued"] /\ UNCHANGED <<acc, stopSig, sealed, next, log, inl>>

\* The loop's select: the stop wins -> break and seal; else accept a queued connection.
Seal == /\ acc = "loop" /\ stopSig /\ acc' = "joining" /\ sealed' = TRUE /\ UNCHANGED <<stopSig, cst, next, log, inl>>
Accept(c) == /\ acc = "loop" /\ cst[c] = "queued"
    /\ \/ /\ cst' = [cst EXCEPT ![c] = "idle"] /\ UNCHANGED <<acc, inl>>        \* spawned on its own fiber
       \/ /\ SpawnFails /\ ~TurnAway /\ cst' = [cst EXCEPT ![c] = "idle"] /\ acc' = "inline" /\ inl' = c  \* served inline: the loop is busy
       \/ /\ SpawnFails /\ TurnAway /\ cst' = [cst EXCEPT ![c] = "closed"] /\ UNCHANGED <<acc, inl>>  \* 503, closed
    /\ UNCHANGED <<stopSig, sealed, next, log>>

\* wait_request: a readable connection (a request waits) is served; a sealed stop closes it; an idle timeout closes it.
\* With FirstServed the first request is not waited for there: a client that connected has sent it (a socket-activated
\* restart accepted it just before the stop), so it cannot be closed unanswered.
ConnStart(c) == /\ cst[c] = "idle" /\ next[c] <= Reqs /\ cst' = [cst EXCEPT ![c] = "serving"]
                /\ UNCHANGED <<acc, stopSig, sealed, next, log, inl>>
ConnClose(c) == /\ cst[c] = "idle" /\ (sealed \/ TRUE) /\ (next[c] > 1 \/ ~FirstServed)
                /\ cst' = [cst EXCEPT ![c] = "closed"]
                /\ UNCHANGED <<acc, stopSig, sealed, next, log, inl>>
\* The handler answers at once, or starts a stream.  keep_alive is fixed when the response is built: not stopped then.
Respond(c) == /\ cst[c] = "serving"
    /\ \/ /\ log' = [log EXCEPT ![c] = Append(@, <<next[c], sealed>>)]
          /\ next' = [next EXCEPT ![c] = @ + 1]
          /\ cst' = [cst EXCEPT ![c] = IF sealed \/ next[c] = Reqs THEN "closed" ELSE "idle"]
       \/ /\ cst' = [cst EXCEPT ![c] = "streaming"] /\ UNCHANGED <<log, next>>
    /\ UNCHANGED <<acc, stopSig, sealed, inl>>
\* A stream ends when it sees the sealed stop (req.stop() / the write fails); the connection then closes.
StreamEnd(c) == /\ cst[c] = "streaming" /\ sealed
    /\ cst' = [cst EXCEPT ![c] = "closed"] /\ log' = [log EXCEPT ![c] = Append(@, <<next[c], TRUE>>)]
    /\ next' = [next EXCEPT ![c] = @ + 1] /\ UNCHANGED <<acc, stopSig, sealed, inl>>
\* The inline connection returned: the loop goes on.
InlineDone == /\ acc = "inline" /\ cst[inl] = "closed" /\ acc' = "loop" /\ inl' = "none"
              /\ UNCHANGED <<stopSig, sealed, cst, next, log>>
\* join of every connection after the seal, then the end.
Joined == /\ acc = "joining" /\ \A c \in Conns : cst[c] \in {"none", "queued", "closed"}
          /\ acc' = "done" /\ UNCHANGED <<stopSig, sealed, cst, next, log, inl>>
Finished == acc = "done" /\ UNCHANGED vars

Next == Stop \/ Seal \/ InlineDone \/ Joined \/ Finished \/ \E c \in Conns :
          Arrive(c) \/ Accept(c) \/ ConnStart(c) \/ ConnClose(c) \/ Respond(c) \/ StreamEnd(c)
Spec == Init /\ [][Next]_vars /\ WF_vars(Seal) /\ WF_vars(Joined) /\ WF_vars(InlineDone)
        /\ \A c \in Conns : WF_vars(Arrive(c)) /\ WF_vars(Accept(c)) /\ WF_vars(ConnStart(c)) /\ WF_vars(Respond(c))
           /\ WF_vars(StreamEnd(c))

\* Responses go out in request order, once each.
InOrder == \A c \in Conns : \A i \in DOMAIN log[c] : log[c][i][1] = i
\* Every accepted connection (spawned) gets its first request answered, shutdown or not: a restart drops no request.
FirstAnswered == ~SpawnFails => \A c \in Conns : cst[c] = "closed" => next[c] > 1
\* The shutdown ends once it is asked for.
ShutdownEnds == stopSig ~> acc = "done"
====

------------------------------- MODULE RpcPeer -------------------------------
\* std.rpc server: transport.charmi Listener.secure (handshake, peer_identity)
\* then server.charmi serve_accepted (roles_of snapshot) and serve_conn/invoke.
\* Actors: clients opening connections and sending calls (an attacker may send
\* bytes before the handshake ends), and an operator who revokes a grant.
EXTENDS Naturals, FiniteSets

CONSTANTS Conns, MaxCalls,
    PeerCheck   \* TRUE: ServerOptions.peer_check asked before each call (sec-web); FALSE: roles fixed at accept

VARIABLES
    phase,    \* conn -> "idle" | "handshake" | "open" | "closed"
    early,    \* conn -> frames sent before the handshake finished
    roles,    \* conn -> the role set captured at accept (TRUE: has the role)
    granted,  \* the operator's current grant for the client identity
    served,   \* calls invoke() ran: set of [c, ok, granted]
    ncalls

vars == <<phase, early, roles, granted, served, ncalls>>

Init ==
    /\ phase = [c \in Conns |-> "idle"] /\ early = [c \in Conns |-> 0]
    /\ roles = [c \in Conns |-> FALSE] /\ granted = TRUE
    /\ served = {} /\ ncalls = 0

Accept(c) ==   \* Listener accepts the raw stream; TLS handshake starts
    /\ phase[c] = "idle" /\ phase' = [phase EXCEPT ![c] = "handshake"]
    /\ UNCHANGED <<early, roles, granted, served, ncalls>>

EarlyFrame(c) == \* attacker bytes before handshake: only the Budgeted stream reads them
    /\ phase[c] = "handshake" /\ early[c] = 0
    /\ early' = [early EXCEPT ![c] = 1]
    /\ UNCHANGED <<phase, roles, granted, served, ncalls>>

HandshakeOk(c) == \* secure(): handshake, peer_identity, Conn.open; serve_accepted: roles_of
    /\ phase[c] = "handshake"
    /\ phase' = [phase EXCEPT ![c] = "open"]
    /\ roles' = [roles EXCEPT ![c] = granted]
    /\ UNCHANGED <<early, granted, served, ncalls>>

\* serve_conn -> invoke: role check against the Peer captured at accept.  With PeerCheck, may_call asks
\* the operator's current grant first; a no closes the connection (Error.Unauthenticated) unserved.
Call(c) ==
    /\ phase[c] = "open" /\ ncalls < MaxCalls
    /\ ncalls' = ncalls + 1
    /\ IF PeerCheck /\ ~granted
         THEN /\ phase' = [phase EXCEPT ![c] = "closed"] /\ UNCHANGED served
         ELSE /\ served' = served \cup {[c |-> c, ok |-> roles[c], granted |-> granted, early |-> early[c]]}
              /\ UNCHANGED phase
    /\ UNCHANGED <<early, roles, granted>>

Revoke ==   \* operator removes the grant (or the client's cert is revoked)
    /\ granted /\ granted' = FALSE
    /\ UNCHANGED <<phase, early, roles, served, ncalls>>

Close(c) ==
    /\ phase[c] \in {"handshake", "open"} /\ phase' = [phase EXCEPT ![c] = "closed"]
    /\ UNCHANGED <<early, roles, granted, served, ncalls>>

Next == Revoke \/ \E c \in Conns : Accept(c) \/ EarlyFrame(c) \/ HandshakeOk(c) \/ Call(c) \/ Close(c)
Spec == Init /\ [][Next]_vars

\* Only an open (authenticated) connection reaches invoke(); an early frame
\* is never dispatched (it is handshake input, not a call).
NoCallBeforeAuth == \A s \in served : phase[s.c] \in {"open", "closed"}

\* Roles never leak between connections: each call is judged by its own conn.
NoCrossConnAuth == \A s \in served : s.ok => roles[s.c]

\* A call succeeds only while its identity is still granted.
NoActionAfterRevoke == \A s \in served : s.ok => s.granted
==============================================================================

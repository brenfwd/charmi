------------------------------- MODULE WsAuth -------------------------------
\* pkg/web sockets over std/http/server: keep-alive requests on one connection
\* (each gets a fresh Request/Response: server.charmi build_req/build_res,
\* exchange 1433-1434), then a WebSocket upgrade whose handler owns the
\* connection (sockets.charmi SocketRoute.serve 520-572) and reads messages
\* (Socket.next 341-377 -> take_message -> websocket.charmi Session.process).
\* The app checks the session cookie in the handler at the upgrade; with Watch the handler
\* also calls Socket.watch(sessions.watch(..)), and take_message checks the watch before every message
\* (guard_ended: revoked or expired closes with 1008).
EXTENDS Naturals

CONSTANTS Users, MaxReq, ReuseCtx,  \* ReuseCtx: buggy mode, auth ctx kept per connection
    Watch   \* TRUE: the socket watches its session (sec-web); FALSE: checked at the upgrade only

VARIABLES
    ctx,      \* the auth context the handler sees ("none" or a user)
    sender,   \* the user whose cookie the current request carries
    nreq,
    phase,    \* "http" | "ws" | "closed"  (Session.phase Closed is set by close/abandon at once)
    valid,    \* user -> the session is still valid (not expired)
    wsuser,   \* the user the socket was authorised as
    bad       \* a violation seen: handled with another user's ctx / a message after close / after expiry

vars == <<ctx, sender, nreq, phase, valid, wsuser, bad>>

Init == /\ ctx = "none" /\ sender = "none" /\ nreq = 0 /\ phase = "http"
        /\ valid = [u \in Users |-> TRUE] /\ wsuser = "none" /\ bad = {}

\* A keep-alive request (a proxy may multiplex users onto one upstream conn).
Request(u) ==
    /\ phase = "http" /\ nreq < MaxReq
    /\ sender' = u /\ nreq' = nreq + 1
    /\ LET c == IF ReuseCtx /\ ctx # "none" THEN ctx ELSE (IF valid[u] THEN u ELSE "none")
       IN /\ ctx' = c
          /\ bad' = IF c # "none" /\ c # u THEN bad \cup {"bleed"} ELSE bad
    /\ UNCHANGED <<phase, valid, wsuser>>

Upgrade(u) ==   \* handler checks the cookie, then loops on recv
    /\ phase = "http" /\ valid[u]
    /\ phase' = "ws" /\ wsuser' = u /\ sender' = u
    /\ ctx' = IF ReuseCtx /\ ctx # "none" THEN ctx ELSE u
    /\ UNCHANGED <<nreq, valid, bad>>

\* Session.process returns a message only while phase # Closed (websocket.charmi:419).  A watched socket
\* whose session ended closes (1008) instead of handing the message over.
Msg ==
    /\ phase = "ws"
    /\ IF Watch /\ ~valid[wsuser]
         THEN /\ phase' = "closed" /\ UNCHANGED bad
         ELSE /\ bad' = IF ~valid[wsuser] THEN bad \cup {"expired"} ELSE bad
              /\ UNCHANGED phase
    /\ UNCHANGED <<ctx, sender, nreq, valid, wsuser>>

MsgAfterClose ==   \* frames buffered behind a close: process breaks at Closed
    /\ phase = "closed"
    /\ UNCHANGED vars

Close == /\ phase = "ws" /\ phase' = "closed" /\ UNCHANGED <<ctx, sender, nreq, valid, wsuser, bad>>

\* The session expires, or is revoked (logout, logout_everywhere).
Expire(u) == /\ valid[u] /\ valid' = [valid EXCEPT ![u] = FALSE]
             /\ UNCHANGED <<ctx, sender, nreq, phase, wsuser, bad>>

Next == \/ \E u \in Users : Request(u) \/ Upgrade(u) \/ Expire(u)
        \/ Msg \/ MsgAfterClose \/ Close

Spec == Init /\ [][Next]_vars

NoAuthBleed == "bleed" \notin bad
NoMsgAfterExpiry == "expired" \notin bad
=============================================================================

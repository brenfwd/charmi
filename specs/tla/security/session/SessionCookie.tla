---------------------------- MODULE SessionCookie ----------------------------
\* pkg/web session.charmi (HMAC cookie + server-side revocation) + oidc.charmi finish_login.
\* Actors: the browser (login, request, logout), the network (in-flight
\* requests, reordered), an attacker that copies any token it saw in flight
\* and replays it, and the IdP (single-use codes).
EXTENDS Naturals, FiniteSets

CONSTANTS MaxTime, TTL, MaxReq,
    ServerRevoke   \* TRUE: logout revokes the token in the RevocationStore (sec-web); FALSE: the old stateless cookie

VARIABLES
    now,        \* wall clock seconds (SessionCookie.verify(now))
    issued,     \* [tok |-> exp]: tokens issue_token signed (no server table)
    cookie,     \* the browser's cookie: a token or 0
    loggedOut,  \* tokens the user logged out of (clear() was sent)
    inflight,   \* requests sent, not yet verified: set of [id, tok]
    stolen,     \* tokens the attacker copied off the wire / a shared device
    acted,      \* requests verify() accepted: set of [tok, at]
    codes,      \* IdP codes not yet redeemed
    sessionsOf, \* code -> number of sessions finish_login made from it
    nreq

vars == <<now, issued, cookie, loggedOut, inflight, stolen, acted, codes, sessionsOf, nreq>>
Toks == 1..2
Codes == 1..2

Init ==
    /\ now = 0 /\ issued = [t \in Toks |-> 0] /\ cookie = 0
    /\ loggedOut = {} /\ inflight = {} /\ stolen = {} /\ acted = {}
    /\ codes = Codes /\ sessionsOf = [c \in Codes |-> 0] /\ nreq = 0

\* decode_session: exp > now; verify_token: not revoked (with ServerRevoke a logged-out token is in the store)
Valid(t) == t # 0 /\ issued[t] > now /\ ~(ServerRevoke /\ t \in loggedOut)

\* oidc.finish_login: flow cookie verified (stateless, replayable), then
\* exchange_code at the IdP, which redeems a code once (RFC 6749 4.1.2).
\* The token index is the code: one fresh token per successful exchange.
FinishLogin(c) ==
    /\ sessionsOf[c] < 2              \* the attacker may replay the callback
    /\ IF c \in codes
         THEN /\ codes' = codes \ {c}
              /\ issued' = [issued EXCEPT ![c] = now + TTL]   \* issue_token: exp = now + ttl
              /\ cookie' = c                                  \* set()
              /\ sessionsOf' = [sessionsOf EXCEPT ![c] = @ + 1]
         ELSE UNCHANGED <<codes, issued, cookie, sessionsOf>> \* exchange_code fails
    /\ UNCHANGED <<now, loggedOut, inflight, stolen, acted, nreq>>

\* The browser sends a request carrying its cookie (http.Request.cookie).
Send ==
    /\ cookie # 0 /\ nreq < MaxReq
    /\ inflight' = inflight \cup {[id |-> nreq, tok |-> cookie]}
    /\ nreq' = nreq + 1
    /\ UNCHANGED <<now, issued, cookie, loggedOut, stolen, acted, codes, sessionsOf>>

\* The attacker sees a request in flight and keeps its token.
Steal(r) ==
    /\ r \in inflight
    /\ stolen' = stolen \cup {r.tok}
    /\ UNCHANGED <<now, issued, cookie, loggedOut, inflight, acted, codes, sessionsOf, nreq>>

\* SessionCookie.logout: revoke(id, exp) in the store (ServerRevoke), then clear(): Max-Age=0 on the browser.
Logout ==
    /\ cookie # 0
    /\ loggedOut' = loggedOut \cup {cookie}
    /\ cookie' = 0
    /\ UNCHANGED <<now, issued, inflight, stolen, acted, codes, sessionsOf, nreq>>

\* SessionCookie.verify on a delivered request (any order).
Verify(r) ==
    /\ r \in inflight
    /\ inflight' = inflight \ {r}
    /\ acted' = IF Valid(r.tok)
                THEN acted \cup {[tok |-> r.tok, at |-> now, replay |-> FALSE, revoked |-> r.tok \in loggedOut]}
                ELSE acted
    /\ UNCHANGED <<now, issued, cookie, loggedOut, stolen, codes, sessionsOf, nreq>>

\* The attacker replays a stolen token in a request of its own.
Replay(t) ==
    /\ t \in stolen /\ Valid(t)
    /\ acted' = acted \cup {[tok |-> t, at |-> now, replay |-> TRUE, revoked |-> t \in loggedOut]}
    /\ UNCHANGED <<now, issued, cookie, loggedOut, inflight, stolen, codes, sessionsOf, nreq>>

Tick ==
    /\ now < MaxTime /\ now' = now + 1
    /\ UNCHANGED <<issued, cookie, loggedOut, inflight, stolen, acted, codes, sessionsOf, nreq>>

Next ==
    \/ \E c \in Codes : FinishLogin(c)
    \/ Send \/ Logout \/ Tick
    \/ \E r \in inflight : Steal(r) \/ Verify(r)
    \/ \E t \in stolen : Replay(t)

Spec == Init /\ [][Next]_vars

\* A code yields at most one session even when the callback is replayed.
OneSessionPerCode == \A c \in Codes : sessionsOf[c] <= 1

\* No token is accepted once its user logged out of it (in flight or replayed).
NoActionAfterRevoke == \A a \in acted : ~a.revoked

\* A token is accepted only before its exp.
NoActionAfterExpiry == \A a \in acted : a.at < issued[a.tok]
==============================================================================

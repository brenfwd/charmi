------------------------------- MODULE OidcFlow -------------------------------
\* pkg/web oidc.charmi login flow.  start_login (261-300) puts state, nonce and
\* the PKCE verifier in a signed, stateless flow cookie (SameSite=Lax, HttpOnly)
\* and redirects to the provider.  finish_login (304-344) clears the cookie,
\* checks the query state against the cookie's (327), exchanges the code with
\* the cookie's verifier (331-336; the provider checks the PKCE challenge and
\* uses each code once), then checks the id_token nonce.
\* Actors: the victim's browser V and an attacker A (own browser, own account).
\* The attacker can make V open any URL (a callback with A's code and state:
\* login CSRF) and can replay any callback or cookie it holds.  It cannot read
\* or write V's cookies (HttpOnly, our origin).
EXTENDS Naturals, FiniteSets

CONSTANTS MaxFlows, Browsers, StatelessCookie

VARIABLES
    nflow,
    jar,       \* browser -> flow id in its flow cookie, 0 = none
    issued,    \* set of flow ids that ever were cookies, and whose
    owner,     \* flow -> browser that started it
    codes,     \* set of [flow, user]: provider codes (bound to the flow's PKCE challenge)
    used,      \* codes redeemed
    leaked,    \* callback URLs the attacker holds: set of codes
    logins     \* set of [browser, user]

vars == <<nflow, jar, issued, owner, codes, used, leaked, logins>>

Init == /\ nflow = 0 /\ jar = [b \in Browsers |-> 0] /\ issued = {}
        /\ owner = [f \in 1..MaxFlows |-> "none"] /\ codes = {} /\ used = {}
        /\ leaked = {} /\ logins = {}

Start(b) == /\ nflow < MaxFlows
            /\ nflow' = nflow + 1 /\ jar' = [jar EXCEPT ![b] = nflow + 1]
            /\ issued' = issued \cup {nflow + 1} /\ owner' = [owner EXCEPT ![nflow + 1] = b]
            /\ UNCHANGED <<codes, used, leaked, logins>>

\* the user in browser b signs in at the provider for b's current flow;
\* the callback URL goes to b, and the attacker learns its own (and may learn V's via logs or Referer)
Authorize(b) == /\ jar[b] # 0
                /\ codes' = codes \cup {[flow |-> jar[b], user |-> b]}
                /\ leaked' = leaked \cup {[flow |-> jar[b], user |-> b]}   \* worst case: every callback URL leaks
                /\ UNCHANGED <<nflow, jar, issued, owner, used, logins>>

\* a callback with code c arrives in browser b (its own, a CSRF link, a replay, a double click)
Callback(b, c) ==
    /\ c \in codes /\ (b = c.user \/ c \in leaked)
    /\ LET f == jar[b] IN
       /\ jar' = [jar EXCEPT ![b] = 0]                        \* clear_cookie (310)
       /\ IF f # 0 /\ f = c.flow /\ c \notin used             \* state (327), PKCE + one use (provider)
          THEN /\ used' = used \cup {c}
               /\ logins' = logins \cup {[browser |-> b, user |-> c.user]}
          ELSE UNCHANGED <<used, logins>>
    /\ UNCHANGED <<nflow, issued, owner, codes, leaked>>

\* the attacker resends a flow cookie it once had (the cookie is stateless: valid until exp)
Replay(f) == /\ f \in issued /\ owner[f] = "A" /\ StatelessCookie
             /\ jar' = [jar EXCEPT !["A"] = f]
             /\ UNCHANGED <<nflow, issued, owner, codes, used, leaked, logins>>

Next == \/ \E b \in Browsers : Start(b) \/ Authorize(b)
        \/ \E b \in Browsers, c \in codes : Callback(b, c)
        \/ \E f \in issued : Replay(f)

Spec == Init /\ [][Next]_vars

\* no browser ends up signed in as someone else (no login CSRF, no takeover)
LoginBound == \A l \in logins : l.browser = l.user
\* a code signs in at most once
OneLoginPerCode == Cardinality(used) <= Cardinality(codes)
=============================================================================

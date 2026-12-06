# Session cookie and OIDC login (security)

`SessionCookie.tla` models `pkg/web/src/session.charmi` (stateless HMAC cookie) and
`pkg/web/src/oidc.charmi` `finish_login`, with an attacker that copies tokens off in-flight
requests, replays them, and replays the OIDC callback.

| Spec action | Code |
|---|---|
| `FinishLogin(c)` | `oidc.charmi:304-344` `finish_login` (flow cookie is stateless; the IdP redeems a code once), then `session.charmi:148-166` `set` |
| `Send`, `Verify(r)` | `session.charmi:182-191` `verify` / `verify_token` (HMAC + `exp > now`, `decode_session` 251-279) |
| `Logout` | `session.charmi:169-179` `clear` (Max-Age=0 on the browser only); `oidc.charmi:1096` `e2e_logout` |
| `Steal`, `Replay` | the attacker (token seen in a log, proxy, shared device, or a request still in flight) |

| Model | Invariants | Result |
|---|---|---|
| `MCSessionCookie_login.cfg` | `OneSessionPerCode`, `NoActionAfterExpiry` | hold (45,864 states) |
| `MCSessionCookie_revoke.cfg` | `NoActionAfterRevoke` | **violated**, depth 5: login, send, logout, the in-flight request is accepted |

`NoActionAfterRevoke` fails by design: the cookie is stateless, so logout cannot revoke a token
already sent or copied; it stays valid until `exp` (default TTL 7 days).  Confirmed at
`session.charmi:169-191`.  Severity: needs a copied token (no remote exploit alone); the window is
the TTL.  Closing it needs server state (a per-user session generation or deny list checked in
`verify`), a feature slice, not a fix here.  `OneSessionPerCode` relies on the IdP's single-use
codes: the flow cookie itself is replayable within its TTL.

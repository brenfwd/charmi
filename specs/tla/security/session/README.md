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
| `MCSessionCookie_login.cfg` | `OneSessionPerCode`, `NoActionAfterExpiry` | hold (46,880 states) |
| `MCSessionCookie_revoke.cfg` | `NoActionAfterRevoke` | holds (46,880 states): `ServerRevoke = TRUE` |
| `SessionCookie.stateless-bug.cfg` | `NoActionAfterRevoke` | fails by design: the cookie before lane sec-web |

Fixed by lane sec-web (D-3555): `SessionCookie.logout` revokes the session's id in a `RevocationStore`
(in memory by default, `use_store` for a shared one) and `verify_token` refuses it; `logout_everywhere` bumps the
user's generation.  `OneSessionPerCode` relies on the IdP's single-use codes: the flow cookie itself is replayable
within its TTL.

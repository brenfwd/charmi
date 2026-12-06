# OIDC login flow replay (security)

`OidcFlow.tla`: the victim's browser V and an attacker A; the attacker learns every callback URL, can make V open
any URL (login CSRF), and replays its own stateless flow cookies.  Provider codes are single-use and bound to the
flow's PKCE challenge.

| Spec action | Code |
|---|---|
| `Start(b)` | `pkg/web/src/oidc.charmi` `start_login` 261-300 (signed flow cookie: state, nonce, verifier) |
| `Authorize(b)` | the provider issuing a code for the flow's challenge |
| `Callback(b, c)` | `finish_login` 304-344: clear cookie 310, state check 327, code exchange with the cookie's verifier 331 |
| `Replay(f)` | resending a flow cookie: `decode_flow` 359-391 accepts it until `exp` (no server-side single use) |

| Model | Result |
|---|---|
| `OidcFlow_replay.cfg` | `LoginBound`, `OneLoginPerCode` hold (876 states, depth 11) |

The flow cookie is reusable until `exp`, but a login needs a fresh single-use code for that cookie's challenge,
so replay gains nothing.  Session refresh: `session.charmi` has no refresh or server-side session state (tokens
are independent signed cookies, revocation is the `../session` design limit), so "two valid tokens from one
refresh" has no code to model.

# Who is asking, and what each route requires (web.auth)

One mechanism for every route, WebSocket and operator page.  The server state has a field `auth: web.Auth`: an
ordered chain of identity providers.  The route tuple says what each route requires.

```charmi
import std.http
import web

const App = struct { pub auth: web.Auth }

fn health(req: &http.Request, res: &mut http.Response) !void { res.text("ok") }

// Takes the principal: only ever called with one (401 otherwise).
fn me(app: &App, who: &web.Principal, req: &http.Request, res: &mut http.Response) !void { res.text(who.name()) }

fn statusz(req: &http.Request, res: &mut http.Response) !void { res.text("up") }

const ROUTES = web.secure((                                      // deny by default
    web.public(http.get("/healthz", health)),
    web.get("/api/me", me),
    web.require(web.OPERATOR, http.get("/statusz", statusz)),
))

// at startup
let app = App { auth: web.Auth.chain(&[.Tailscale, .Localhost]).operators(&["ada@example.com"]) }
```

## Providers (`web.Provider`), tried in order

| Provider | Principal | Trusted when |
|---|---|---|
| `.Tailscale` | `id` = Tailscale login, `display`, `pic`; `caps` from `Auth.caps`; a tagged device by its cap | loopback peer and a `*.ts.net` Host (proxy-identity.md) |
| `.Session` | `id` = the session's email | the cookie of `Auth.sessions(&cookie, clock)` verifies (web.session) |
| `.Bearer` | the `ApiToken`'s `id`, `display`, `attrs` | `Authorization: Bearer` equals a token of `Auth.tokens` (constant time) |
| `.Localhost` | `localhost` | loopback peer, loopback Host, no `Forwarded`/`X-Forwarded-*`/`X-Real-IP` header |
| `.Fixed(p)` | `p` | always (single-user tools; tests use `web.as_principal(p)`) |

`principal.provider` names which one answered.

## Requirements

- `web.secure(routes)`: every route needs a principal unless a `web.public` or `web.require` around it, or its
  handler taking the principal, says otherwise.  Wrap the whole route tuple once.
- `web.public(routes)`: no principal needed (inside `secure`).
- `web.require(need, routes)`: `web.AUTHENTICATED`, `web.OPERATOR` (localhost or `Auth.operators`),
  `web.any_of(&["id", ..])`, `web.via("token")`, `web.cap(name)` (optionally `.with("role", "admin")`), or a predicate
`fn(p: &web.Principal) bool`.  Nested requirements
  all apply.  No principal: 401; one that falls short: 403.
- `web.get/post/put/patch/delete(pattern, h)`: `h` takes `who: &web.Principal` after the state.
- `web.socket(pattern, h)` with `h(app, who: &web.Principal, req, ws)`: identified before the upgrade (401), and the
  principal lives as long as the connection.

`web.route_table(ROUTES)` is the policy as text, one route per line (`GET /statusz  operator`): pin it in a test
so a review sees every change.

## Devices and capability grants

A tagged device (a TV, a kiosk iPad, homebridge) has no user, so `tailscale serve` sends it no `Tailscale-User-*`
header.  Grant it an app capability in the tailnet policy instead, and let `tailscale serve` forward it:

```json
"grants": [
  {
    "src": ["tag:tv", "tag:kiosk"],
    "dst": ["tag:board"],
    "app": { "example.com/cap/board": [{ "id": "kitchen-devices", "role": "viewer" }] }
  },
  {
    "src": ["group:family"],
    "dst": ["tag:board"],
    "app": { "example.com/cap/board": [{ "role": "admin" }] }
  }
]
```

```sh
tailscale serve --bg --accept-app-caps=example.com/cap/board 8080
```

`tailscale serve` then sends `Tailscale-App-Capabilities: {"example.com/cap/board":[{"role":"viewer"}]}` (JSON,
RFC 2047-encoded when it is not ASCII) for users and tagged devices alike.  The app names the capabilities it reads,
and requires them per route:

```charmi
const BOARD: []u8 = "example.com/cap/board"

let app = App {
    auth: web.Auth.chain(&[.Tailscale, .Localhost])
        .caps(&[BOARD])                                      // the same names as --accept-app-caps
        .operator_caps(&[web.cap(BOARD).with("role", "admin")]),
}

const ROUTES = web.secure((
    web.require(web.cap(BOARD), web.get("/api/board", board)),
    web.require(web.cap(BOARD).with("role", "admin"), http.post("/api/reset", reset)),
    web.require(web.OPERATOR, http.get("/statusz", statusz)),   // localhost, or a cap admin
))

fn board(app: &App, who: &web.Principal, req: &http.Request, res: &mut http.Response) !void {
    let role = who.caps.attr(BOARD, "role") ?? "viewer"
    ...
}
```

- A request with no login but an accepted capability is a principal: `provider` `"tailscale"`, `id` its grant's
  `"id"` fact if it has one, else the capability's name (serve names no device, so give each device class its own
  `"id"` in the grant).  A user's request keeps its login as `id` and carries its grants in `caps`.
- Capabilities `Auth.caps` does not name are ignored; the header is believed only under the login headers' rule
  (a loopback peer and a `*.ts.net` Host), so a client on the network cannot send it.
- `Principal.caps` is generic: another provider (or a test, `web.Caps.from_list(&[web.Cap { .. }])`) fills it the
  same way, and `web.cap` checks any provider's grants.  `who.caps.has(name)`, `who.caps.attr(name, fact)` and
  `for g in who.caps.grants()` read them.

Sources: https://tailscale.com/kb/1312/serve (the `--accept-app-caps` flag and the `Tailscale-App-Capabilities`
header, Tailscale v1.92+; identity headers are not set for tagged devices),
https://tailscale.com/kb/1537/grants-app-capabilities (the `app` section of a grant).

## Cross-site requests (CSRF)

On by default, nothing to write.  std.http refuses a POST, PUT, PATCH or DELETE that a browser says another site
sent (403 with the reason) before the provider chain runs, for every route:

1. `Sec-Fetch-Site` when present: `same-origin` or `none` pass, anything else is refused.
2. Else `Origin` must name the request's `Host` (`https://` always; `http://` only for localhost, IP literals or a
   name in `Options.hosts`).
3. Else `Referer`'s origin must (old browsers).
4. None of them (curl, another server): passes, since a browser always sends one.

Exempt: safe methods (GET, HEAD, OPTIONS), and a request with `Authorization: Bearer` and no `Cookie` (no page can
forge it), so a bearer-token API needs nothing.  Session cookies are `HttpOnly`, `Secure` and `SameSite=Lax`.

| Need | Write |
|---|---|
| a webhook with its own signature | `http.post("/hooks/x", hook).cross_origin()` (or `web.post(..).cross_origin()`) |
| a front end on another origin that calls with cookies | `http.Options.default().trust_origins(&["https://admin.example.com"])` |
| a public cross-site API | `Options.default().cross_origin()` |
| defense in depth for a form | `sessions.csrf_field(req)` in the template, `sessions.csrf_valid(req, submitted)` in the handler |

The token is session-bound: `base64url(HMAC-SHA256(session key, "csrf-v1:" + cookie value))` (aws-lc through
`std.crypto`), compared in constant time (`Tag.verify`).  It changes with every login; the page puts it in the form
(`csrf_field` yields `<input type="hidden" name="csrf_token" value="..">`) or in an `X-CSRF-Token` header
(`web.CSRF_FIELD`, `web.CSRF_HEADER`), and the handler checks it.  Apps need it only for what the headers cannot
cover; the default already stops a cross-site form post.

Compared with other frameworks:

| | Default | Mechanism | Per-route opt-out |
|---|---|---|---|
| Charmi web | on, zero config | `Sec-Fetch-Site`, `Origin`, `Referer` vs `Host`; optional session-bound token | `.cross_origin()` |
| Go 1.25 `CrossOriginProtection` | opt in (wrap the mux) | `Sec-Fetch-Site`, then `Origin` vs `Host`; no token | `AddInsecureBypassPattern` |
| Rails | on (`protect_from_forgery`) | per-session token in every form and header; `Sec-Fetch-Site` since 8 | `skip_forgery_protection` |
| Django | on (`CsrfViewMiddleware`) | token cookie plus form field or header; `Origin`/`Referer` check on HTTPS | `@csrf_exempt` |

Unlike Rails and Django, no token is needed in forms or `fetch` calls: the browser's own headers decide, and the
token is an extra.  Unlike Go's, it is on without wrapping the server.  Sockets check `Origin` before the upgrade.
README "Security" has a summary.

## Audit fields

Pass `who.id` to the ORM (`actor = $who.id`, `created_by = $who.id`).

## Testing (`web.testing`)

`web.testing.serve(env, &app, ROUTES, steps)` serves the routes on 127.0.0.1 and runs `steps(&client)` beside them;
the client sends one request per call (`get`, `get_as(path, headers)`, `post`, `request`) and returns a free
`web.testing.Reply` (`status`, `text()`).  `steps` returns what the test checks:

```charmi
const TOKENS = [web.ApiToken { token: "ci-token", id: "ci" }]

test "a route that takes the principal needs a login" (env: &Env) {
    let app = App { auth: web.Auth.chain(&[.Bearer]).tokens(&TOKENS) }
    let (anon, ci) = web.testing.serve(env, &app, ROUTES, fn || (c: &web.testing.Client) (u16, u16) {
        (c.get("/api/me").status, c.get_as("/api/me", &[("Authorization", "Bearer ci-token")]).status)
    })?
    testing.expect_eq(u16, 401, anon)?
    testing.expect_eq(u16, 200, ci)?
}
```

`auth: web.as_principal(web.Principal { id: "ada", provider: "test", caps: .. })` calls every route as Ada;
`web.testing.serve_with(env, http.Options.default().host("*.ts.net"), &app, ROUTES, steps)` with a
`("Host", "x.tail1.ts.net")` header and the Tailscale headers tests the `.Tailscale` provider end to end.

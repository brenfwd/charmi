# web.auth: one auth mechanism for routes, sockets and operator surfaces

Status: implemented in pkg/web (`pkg/web/src/auth.charmi`, docs `pkg/web/docs/auth.md`).  Decision note:
`docs/decisions/unassigned/web-auth.md`.

## Problem

Apps call `web.tailscale_login(req)` in each handler and turn `None` into 401 by hand (Fridgie: 9 handlers call
`login(req)`, and `person(req)` is `login(req) ?? return Err(ApiError.Unauthorized)`).  A new route is public unless
its author remembers the check; nothing lists which routes are protected; sessions (web.session), API tokens and
the operator console each need their own ad-hoc check.

## API

```charmi
const App = struct { pub auth: web.Auth, ... }          // the identity chain lives in the server's state

app.auth = web.Auth.chain(&[.Tailscale, .Session, .Bearer, .Localhost])
    .sessions(&cookie, env.clock())                  // web.SessionCookie, verified at wall time
    .tokens(&API_TOKENS)                             // []web.ApiToken, compared in constant time
    .operators(&["ada@example.com"])                 // `web.OPERATOR` besides localhost

fn items(app: &App, who: &web.Principal, req: &http.Request, res: &mut http.Response) !void { ... }

const ROUTES = web.secure((                          // deny by default
    web.public(http.get("/healthz", health)),
    web.get("/api/items", items),                    // the handler takes the principal: never called without one
    web.require(web.OPERATOR, http.get("/statusz", statusz)),
    web.require(web.any_of(&["ada@example.com"]), http.post("/api/admin/reset", reset)),
    web.require(is_staff, (http.get("/staff", staff), web.socket("/ws/staff", staff_ws))),   // fn(&web.Principal) bool
    web.socket("/ws", play),                         // fn(app, who: &web.Principal, req, ws) gets the principal too
    web.public(web.spa(DIST)),
))

const _ = web.route_table(ROUTES)                    // "GET /statusz  operator\n..." for review and tests
```

- `web.Principal { id, display, provider, pic, attrs }`; `who.name()` is display-or-id; `who.attr("team")`.
- Providers (`web.Provider`): `.Tailscale` (pkg/web only; std stays vendor-neutral), `.Session`, `.Bearer`,
  `.Localhost` (a loopback peer, a loopback Host, and none of the proxy forwarding headers), `.Fixed(p)`.
- Requirements: `web.AUTHENTICATED`, `web.OPERATOR`, `web.any_of(ids)`, `web.via(provider)`, or any
  `fn(p: &web.Principal) bool`.  Nested requirements all apply; `web.public` only lifts `web.secure`'s default.
  No principal: 401; a principal that falls short: 403.
- Tests: `App { auth: web.as_principal(web.Principal { id: "ada", provider: "test" }) }`.
- Mechanism: std.http's route guards now also take a struct whose `check(comptime S, state, req, res)` is generic
  in the server state (as route handlers already could); `http.server.matches` tells a guard which route a request
  reaches.  Everything else is pkg/web.

## Before / after (Fridgie, `~/projects/fridgie/src`)

Before (`store.charmi`, `api.charmi`, `main.charmi`):

```charmi
pub fn login(req: &http.Request) ?[]u8 { web.tailscale_login(req) }
pub fn person(req: &http.Request) ApiError![]u8 { Ok(login(req) ?? return Err(ApiError.Unauthorized)) }

pub fn add_items(app: &App, req: &Req, res: &mut Res) ApiError!void {
    defer let n = req.json(wire.NewItem)?
    let who = login(req)                 // repeated in 9 handlers; a forgotten one is a public route
    ...
const ROUTES = (http.get("/api/items", api.items), http.post("/api/items", api.add_items), ...)
```

After:

```charmi
pub fn add_items(app: &App, who: &web.Principal, req: &Req, res: &mut Res) ApiError!void {
    defer let n = req.json(wire.NewItem)?
    ...  actor = $who.id                 // the ORM audit field gets the same principal
const ROUTES = web.secure((web.get("/api/items", api.items), web.post("/api/items", api.add_items), ...))
```

`login`/`person` and every `let who = login(req)` go; a route added later is protected without anyone thinking of
it, and `web.route_table(ROUTES)` shows the operator routes.  (Scannie, `~/projects/scannie`, has no auth calls
today; it would start at rung 1 below.)

## Scaling ladder

1. Hobby, one machine: `web.Auth.chain(&[.Localhost])`, or `.Tailscale` behind `tailscale serve`: no login page.
2. A small team: `.Session` with web.oidc's Google login; `web.secure` on the route tuple.
3. Machines too: `.Bearer` with `ApiToken`s from the environment; `web.via("token")` for machine-only routes.
4. Enterprise: `.Session` with a shared `RevocationStore`, operator lists from config, `web.require(predicate)`
   over `attrs` (groups from the IdP), `web.route_table` pinned by a test so a review sees every requirement change.

## Other frameworks

- **Axum**: extractors (`AuthUser` in the handler signature) give the typed principal, but deny-by-default is a
  `route_layer` the author must remember, and no route table shows requirements.  Charmi's principal parameter is
  the same idea, checked at compile time, with `secure` for the default.
- **Django**: `@login_required` / `LoginRequiredMiddleware` (5.1) with `@login_not_required` is the same
  deny-by-default shape; `request.user` is always present but may be anonymous (`is_authenticated` checks remain).
- **Rails**: `before_action :authenticate_user!` with `skip_before_action` per controller; `current_user` nil-able.
- **Phoenix**: plugs in pipelines (`pipe_through [:browser, :require_authenticated_user]`) per scope: groups like
  `web.require(need, (...))`; `conn.assigns.current_user` is untyped.
- Charmi: the requirement is part of the route value (comptime), the handler's parameter list says it needs a
  principal (so it can never see none), and `route_table` makes the policy auditable as text.

## Not in this slice

- mTLS: std.http's server does not expose a TLS peer certificate yet; `Provider` gets a `.ClientCert` arm when it does.
- std.rpc: rpc runs over its own transport (TLS/Noise, `std.rpc.transport`), not std.http, so there is no HTTP
  request for `web.Auth` to identify; its handlers already take the peer's proof (`auth: Auth(Roles, level)`).  A
  principal in rpc handlers needs rpc over HTTP first (its own slice).
- `/statusz` itself (its own lane) uses `web.require(web.OPERATOR, ..)`.

## web-auth-2: capability grants, the principal in push routes, `web.testing`

- **Capability grants (devices without a login).**  `tailscale serve --accept-app-caps=<cap>,..` (Tailscale v1.92+)
  forwards the caller's app capabilities as JSON in `Tailscale-App-Capabilities`, RFC 2047-encoded when not ASCII
  (`=?utf-8?q?{"example.com/cap/monitoring":[{"role":"=F0=9F=90=BF=EF=B8=8F"}]}?=`), for users and tagged devices
  alike; tagged devices get no `Tailscale-User-*` headers and serve sends no node name
  (https://tailscale.com/kb/1312/serve).  The grant is an ACL `grants` entry with an `app` map from the capability
  name to a list of JSON objects (https://tailscale.com/kb/1537/grants-app-capabilities).  `Auth.caps(&[names])`
  names what the app reads (the same list as the flag); a request with no login and an accepted capability is a
  principal whose id is the grant's `"id"` fact, else the capability name.  Trusted under the login headers' rule.
- **Generic in the principal.**  `Principal.caps: web.Caps` (a list from any provider or a test, or the packed
  grants of a request), `web.cap(name).with(fact, value)` as a `Need`, and `Auth.operator_caps(&[needs])` for the
  operator role.  Shape chosen over a predicate per app: the route table prints it (`cap(name, role=admin)`).
- **`web.Push(A).routes(prefix, audience_of)`** takes `audience_of(who: &web.Principal)` (or `(app, who)`): the
  routes identify the request themselves (401), as principal routes do, and None is 403.  `web.tailscale_login`
  and `web.tailscale_user` are gone (the provider is the one way to read the headers).
- **`web.testing.serve(&env, &app, ROUTES, steps)`** (and `serve_with(.., opts, ..)`): the routes on 127.0.0.1 and a
  raw HTTP/1.1 client; replies are free values a test's steps can return.
- `web.route_table` returns `Str` (std's UTF-8 view; the table is checked UTF-8 at compile time).

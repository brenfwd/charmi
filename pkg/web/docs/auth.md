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
| `.Tailscale` | `id` = Tailscale login, `display`, `pic` | loopback peer and a `*.ts.net` Host (proxy-identity.md) |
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
  `web.any_of(&["id", ..])`, `web.via("token")`, or a predicate `fn(p: &web.Principal) bool`.  Nested requirements
  all apply.  No principal: 401; one that falls short: 403.
- `web.get/post/put/patch/delete(pattern, h)`: `h` takes `who: &web.Principal` after the state.
- `web.socket(pattern, h)` with `h(app, who: &web.Principal, req, ws)`: identified before the upgrade (401), and the
  principal lives as long as the connection.

`web.route_table(ROUTES)` is the policy as text, one route per line (`GET /statusz  operator`): pin it in a test
so a review sees every change.

## Cross-site requests (CSRF)

Nothing to write: std.http refuses a POST, PUT, PATCH or DELETE that a browser says another site sent (403 with
the reason) before the provider chain runs.  Cookie principals (`Provider.Session`, and the proxy and localhost
ones a browser reaches) are covered by it; `Provider.Bearer` requests without a cookie are exempt, since no page
can forge the header.  A webhook route opts out with `.cross_origin()`; sockets check `Origin` before the upgrade.
README "Security" and docs/decisions/unassigned/csrf-default.md have the details.

## Audit fields and tests

Pass `who.id` to the ORM (`actor = $who.id`, `created_by = $who.id`).  A test gives its state
`auth: web.as_principal(web.Principal { id: "ada", provider: "test" })` and calls protected routes as Ada.

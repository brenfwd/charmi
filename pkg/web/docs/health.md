# Health and status: `/healthz` and `/statusz`

Every app that serves `web.spa` (or `web.pwa`) answers two operator endpoints before its fallback, so a monitor
never gets the page's HTML with a 200:

| Path | Who | Answer |
|---|---|---|
| `GET /healthz` | anyone | `ok` (200), or 503 with the failing checks' names, one per line |
| `GET /statusz` | operators (`web.OPERATOR`) | an HTML page; `?format=json` for JSON |

```charmi
const App = struct {
    pub auth: web.Auth,
    pub db: Db,                                                  // an orm.Database: checked and shown by itself
    pub ops: web.Ops,                                            // start time, per-route metrics, open sockets

    pub fn health(self: &App, h: &mut web.Health) void { h.check("printer", self.printer.answers()) }
    pub fn status(self: &App, s: &mut web.Status) void { _ = s.section("Printer").number("queue", self.queued()) }
}

var app = App { auth: .., db: .., ops: web.Ops.init(&env) }
```

Nothing is registered: the endpoints find their parts in the server's state by type.

## `/healthz`

- One check per `orm.Database` in the state (`SELECT 1`), named after its field (`db` when the state is the
  database itself).
- The state's `health(self, h: &mut web.Health)` method, when it has one: `h.check(name, ok)`, or
  `h.check_within(name, timeout, ok)`.  A check fails when `ok` is false, or, with a `web.Ops` in the state, when it
  took longer than its timeout (`web.health.CHECK_TIMEOUT`, 2 s), measured from the end of the previous check (the
  argument is evaluated just before the call).  A check cannot be interrupted: give I/O its own timeout too.
- Public, and it says up or down only: the names of the failing checks, nothing else.

## `/statusz`

Operators only: with an `auth: web.Auth` field, what `web.OPERATOR` allows (localhost not relayed by a proxy, or
`Auth.operators`); without one, only a request made on this machine.  It shows:

- `routes`: per route (`METHOD /pattern`), the request count, 5xx errors and p50/p90/p99 latency in ms (the upper
  bound of a fixed bucket: 1, 2.5, 5, 10, 25, 50, 100, 250, 500 ms, 1, 2.5, 10 s).  Needs a `web.Ops` field.
- `process`: program, version, build profile, fibers on the serving thread; with `web.Ops` also the start time
  (`started_unix`), `uptime_s` and the open WebSockets (`web.socket` routes).
- One section per `orm.Database`: `migration_level` (`PRAGMA user_version`) and `size_bytes`.
- The state's `status(self, s: &mut web.Status)` sections: `s.section(name)`, then `.text(key, value)` and
  `.number(key, n)`.

The JSON shape: `{"routes":[{"route":"GET /api/x","count":2,"errors":0,"p50_ms":1,"p90_ms":1,"p99_ms":1}],
"process":{...},"db":{...},"Printer":{"queue":3}}`.

## Paths and opting out

```charmi
web.spa_with(DIST, web.SpaOptions.default().ops_at(web.OpsPaths { health: "/-/up", status: "/-/status" }))
web.spa_with(DIST, web.SpaOptions.default().without_ops())     // the fallback answers them as any other path
web.ops_routes(web.OpsPaths.default())                         // an app without web.spa
```

A route of the app's own at `/healthz` comes first in the tuple and wins.

## Cost

The metrics are std.http's request observer (`http.server.observer_field`): a state field whose type declares
`HTTP_OBSERVER` hears `began()` and `ended(method, pattern, status, began)` around each routed request.  `web.Ops`
finds the route's slot by a hash without a lock (a lock only the first time a route is seen, up to 64 routes) and
bumps relaxed atomic counters.  Requests a guard refuses (401/403) or no route takes (404) are not counted.

## Not yet

- Readiness: `std.service.ready(env)` (sd_notify `READY=1`) is the app's call after it binds; tying it to the first
  green `/healthz` is left for later.
- Memory: std has no portable resident-size query yet; `/statusz` leaves it out.
- Jobs: std has no jobs queue yet; when it does, its depth and failures join `/statusz` and its liveness `/healthz`
  the way `orm.Database` does.

## HTTP: `std.http`

`import std.http` serves and fetches HTTP/1.1 (the design: docs/proposals/std-http.md).  Routes are a comptime
tuple; the dispatcher is generated at compile time, and a malformed pattern or a handler of the wrong shape is a
compile error naming the route.  A fetch of a URL someone else supplied goes under an address policy, and a
self-signed device is trusted by a pin; a fetch reaches public addresses only, reads 16 MiB and takes 60 s unless
`allow`, `body_limit` and `deadline` say otherwise: see [URLs: `std.url`](32-urls.md) (`Fetch.allow`, `Fetch.redirects`, `Fetch.pin`).

```charmi
fn hello(req: &http.Request, res: &mut http.Response) !void {
    res.text("hello\n")
}

pub fn main(env: &Env) !void {
    http.serve(&env, "127.0.0.1:8080", (http.get("/", hello),))
}
```

* Routes: `http.get` / `post` / `put` / `patch` / `delete` / `any(pattern, handler)`.  A pattern is literal
  segments, `{name}` (`req.param("name")`, or `req.param_as(i64, "id")?` for a typed parse with 400 on
  invalid/missing values) and a final `{*rest}`.
* Responses: `res.text(s)`, `res.html(s)`, `res.bytes(type, data)` and `res.json(&val)` all return
  `HttpError!void`: one is a handler's last line as it is, or takes `?` mid-body.  `res.json` infers the type
  (including `orm.Rows(T)`); an empty `?T` or `orm.OneRow(T)` is `HttpError.NotFound`, a 404.
* Requests: `req.body()` is the whole body (the client's `ClientResponse.body()` has the same form);
  `req.json(T)?` decodes it (400 when it is not a `T`), `req.param`, `req.query`, `req.header`, `req.cookie`.
* Handlers: `fn(req, res) E!void`, or with the server's state first, `fn(state: &S, req, res)`
  (`http.serve_with(&env, addr, &state, routes)`).  The error picks the status: `HttpError`, or any error type
  with `http_status()`; 500 otherwise.
* One fiber per connection: a handler is plain blocking code, and a handler that waits parks only its connection.
  `serve` and `serve_with` stop on SIGINT or SIGTERM, letting live requests finish, and notify systemd
  (`std.service.ready` after binding, `std.service.stopping` on shutdown; a no-op outside systemd).
* Every request passes the request guard before its handler: a Host the server does not answer to is 421, and a
  write another site's page sent is 403 ("Host names and cross-origin writes" below).
* Every answer carries `X-Content-Type-Options: nosniff` (once; a handler's own value for the field is kept), so a
  browser never reinterprets a JSON or file answer as HTML.

### A database in the handlers

An `orm.Database` is shared through `&`: put it in the server's state and every handler queries it as is.  Each
statement takes the connection's lock while it runs (a transaction holds it from `transaction()` to `commit()`),
so concurrent requests take turns on one SQLite connection:

```charmi
const Todo = struct { pub id: i64, pub title: String }
const Db = orm.Database(struct { pub todos: Todo }, sqlite.Driver)
const App = struct { db: Db }

fn show(app: &App, req: &http.Request, res: &mut http.Response) !void {
    let id = req.param_as(i64, "id")?
    let todo = app.db.first { SELECT * FROM todos WHERE id = $id }?
    res.json(&todo)                              // 404 when there is no such row
}

pub fn main(env: Env) !void {
    defer env.finish()
    defer var app = App { db: Db.open(env.alloc(), "app.db")? }
    app.db.create_tables()?
    http.serve_with(&env, "127.0.0.1:8080", &app, (http.get("/todos/{id}", show),))
}
```

`charmi new --template web` starts from this shape.

### Live updates and shutdown

A Server-Sent Events stream (`res.sse()`) that pushes a value whenever it changes waits on a `sync.Watch` (or a
`sync.Notify`, [Threads and synchronization](10-threads-and-synchronization.md)) in the server's state.
`sse.wait(&mut sub)` returns the next value, or `StreamError.Stopping` at once when the server shuts down, and
every `send` fails with `Stopping` from then on, so `?` ends the handler and SIGTERM never waits on an open
stream:

```charmi
fn live(app: &App, req: &http.Request, res: &mut http.Response) !void {
    var sse = res.sse()?
    var sub = app.count.subscribe()            // app.count: Watch(u64)
    var n = sub.get()
    loop {
        sse.send_json("count", u64, &n)?
        n = sse.wait(&mut sub)?                 // the next change (several at once: one), or `Stopping`
    }
}
```

`sse.wait_timeout(&mut sub, d)` gives None after `d`: the moment for a keep-alive `sse.comment("")`.  A handler
that is not a stream (a long poll) has the same signal as `req.stop()`, a `sync.Cancel` (`http.Stop`):
`req.stop().wait_change(&mut sub)?` (`Cancelled` before the response started is 503), or the arms
`let _ = stop.recv() => {}, stop.closed() => ..` in a `select` of its own.  A background task (`serve_with_task`) gets it as its `stop` parameter.

A periodic job is `http.every(period, tick)` as that task: `tick(&state)` runs every `period` until the server
stops, an `Err` from it is printed to stderr (the next tick still comes), and the server waits for a running tick
before it returns.

```charmi
fn send_due(app: &App) !void { .. }                 // once a minute: whatever is due

http.serve_with_task(&env, addr, &app, ROUTES, http.every(Duration.from_secs(60), send_due))?
```

Several tasks are one with `http.tasks((..))`: each runs on a fiber of its own, all see the same stop, and the
server waits for every one.  A `web.Live` channel that follows the database is such a task
([Web front ends](../../pkg/web/docs/front-ends.md)):

```charmi
http.serve_with_task(&env, addr, &app, ROUTES, http.tasks((
    http.every(Duration.from_secs(60), send_due),
    app.live.follow(&app.commits, board),
)))?
```

A stream written with `res.stream(..)` and `res.write(..)` (NDJSON, a log tail) ends the same way: `write` fails
with `IoError.BrokenPipe` once the server stops, even in a loop that never looks at `req.stop()`.

A database change wakes the stream with no polling: `sqlite.Conn.commits()` is a `Shared(Notify)` the connection
wakes on each commit ([Databases](15-databases.md)).  examples/52_live_counter.charmi is a whole program.

### Body limits

A request body is held to 1 MiB (`Options.limits.body`); a bigger one is 413 before it is read.  One route takes
more with `max_body`; the whole server with `serve_with_options`:

```charmi
const ROUTES = (
    http.get("/", index),
    http.post("/upload", upload).max_body(16 * mem.MiB),
)

var opts = http.Options.default()
opts.limits.body = 4 * mem.MiB
http.serve_with_options(&env, addr, opts, &app, ROUTES, http.NoTask(App).run)?
```

`.max_body(0)` is a route that takes no body: any is 413.  Leave `max_body` out for the server's limit.

A chunked body is held to its limit on the wire too: its framing (chunk lines, line ends) may add 4 KiB plus an
eighth of the limit, so a body of one-byte chunks with long extensions is 413 instead of 65 times its size in
memory.

### Connections, streams and timeouts

`Options.default()` suits a small app on the open internet; each limit is a field to raise for a big server:

| Field | Default | Past it |
|---|---|---|
| `max_connections` | 512 | 503 with `Retry-After: 5`, closed before the request is read |
| `max_streams` | 256 | an SSE stream: 200 with `retry: 5000` and no event (an `EventSource` reconnects; it gives up for good on a 503); any other stream: 503 |
| `head_timeout` | 20 s | the whole request head, from its first byte: 408 and closed (slowloris) |
| `read_timeout` | 30 s | between two bytes of a request, or for the socket to take a response |
| `idle_timeout` | 60 s | a kept-alive connection with no next request is closed |

Every stream counts against `max_streams`: `res.stream`, `res.sse`, `web.Live` (whose own `max_clients` turns
clients away the same way) and `web.spa`'s `/_web/reload`.  Keep `max_streams` under `max_connections`, so
ordinary requests still get in while the streams are full, and `max_connections` under the process's file limit
(`ulimit -n`).

```charmi
var opts = http.Options.default()
opts.max_connections = 20000            // with `ulimit -n 65536`
opts.max_streams = 16000
```

### Cookies, redirects and route-group guards

* **Cookies.** `req.cookie("sid")` scans every `Cookie` header field (both `;`-separated HTTP/1 lists and repeated
  HTTP/2 `cookie` headers) and returns `?[]u8`.  `res.set_cookie(http.Cookie { name: "sid", value: tok })` defaults
  to `Path=/; Secure; HttpOnly; SameSite=Lax` (with `SameSite.Strict`, `.Lax`, `.None`, optional `domain` and
  `max_age`), and rejects CR/LF/NUL/`;`/control injection in any attribute (answering 500 rather than emitting a
  corrupt header).  `res.clear_cookie("sid", secure)` sets `Max-Age=0`.
* **Redirects.** `res.redirect("/app")` answers `303 See Other`; `res.redirect_with(302, loc)` accepts any 3xx
  status.  Both reject empty locations and CR/LF/control injection.
* **Failure reporters.** A field of the server's state whose type declares `pub const HTTP_FAILURES: bool = true`
  and `failed(self: &Self, req: &http.Request, method: []u8, pattern: []u8, status: u16) void` hears of every
  request a route took that ended in 5xx, after its handler, with the request still readable (the package `errors`
  records it with the request's id headers).  Any number of fields may be one.
* **Route-group guards.** `http.guard(check, routes)` wraps a single `Route` or an arbitrarily nested tuple of
  routes (including nested guards and struct-dispatched routes such as `web.Live.stream`) at compile time without
  middleware trait boilerplate:

```charmi
fn require_user(app: &App, req: &http.Request) HttpError!void {
    _ = app.user(req) ?? return Err(HttpError.Unauthorized)
    Ok()
}

const ROUTES = (
    http.get("/login", login),
    http.guard(require_user, API_ROUTES),
)
```

`check` may take `(req)`, `(state, req)`, `(req, res)`, or `(state, req, res)`.  Returning `Err(e)` stops dispatch
with `status_of(&e)`; writing a response (such as `res.redirect("/login")`) and returning `Ok()` also stops
dispatch.

### Who is asking: a local reverse proxy

A reverse proxy on the same machine (Caddy, nginx) can authenticate users and pass their identity on in request
headers.  Trust those headers only when `req.peer()` is a loopback address, so a client that reaches the port over
the network and sends the headers itself is ignored.  Trusting loopback trusts every process on the machine as much
as the proxy: listen on 127.0.0.1, so the only way in from the network is through it.  Packages build on this
(`pkg/web` has ready-made identity helpers).

### Host names and cross-origin writes

Every server checks two things before any handler runs, so that no handler can forget them:

* **The Host** (DNS rebinding: a page on the attacker's name, re-pointed at 127.0.0.1 or a LAN address, reaches
  the server under that name).  IP literals, `localhost` and `*.localhost` pass; any other name is 421, and the
  first refusal prints a line with the fix on stderr.  `Options.hosts` adds the app's names: exact ones and
  `*.suffix` patterns, any port, case ignored.  A request without a Host (HTTP/1.0) passes: a browser always sends
  one.
* **Cross-origin writes** (CSRF).  A method other than GET, HEAD and OPTIONS is 403 when `Sec-Fetch-Site` is
  `cross-site` or `same-site`; a browser too old to send it is held to its `Origin`, which must name the
  request's Host.  A request with neither header is not a browser's cross-site request (curl, another server,
  a CLI) and passes, as in Go's `http.CrossOriginProtection`.  A request whose credential is a bearer token
  (`Authorization: Bearer`, no `Cookie`) passes too: no browser attaches one by itself.  The 403 names the reason
  (`Forbidden: cross-origin request refused (Origin does not match Host)`), and the first one prints a hint on
  stderr.  There are no CSRF tokens to thread through forms: every supported browser sends these headers.

```charmi
let opts = http.Options.default().host("*.example.com").hosts(settings.hosts)   // each call adds names
http.serve_with_options(&env, "0.0.0.0:8737", opts, &app, ROUTES, http.NoTask(App).run)?

const ROUTES = (
    http.post("/api/items", add_item),                    // a form of another site gets 403
    http.post("/hooks/github", github_hook).cross_origin(),  // a webhook takes them; it checks its signature
)
```

`Options.any_host()` and `Options.cross_origin()` turn either check off for the whole server.  Behind a reverse
proxy, list the public names: the proxy passes the browser's Host on (Caddy does; nginx needs
`proxy_set_header Host $host`).  `X-Forwarded-Host` is never read: anyone can send it.

Before, every app wrote this guard itself and every handler had to call it (fridgie's `check`, about 40 lines):

```charmi
pub fn lock(self: &Self, req: &http.Request) ApiError!MutexGuard(Db) {
    check(self, req)?                  // forget it in one handler and that handler is open
    Ok(fiber.lock(&self.db))
}
```

After, the server does it once, and `lock` is only `fiber.lock(&self.db)`.

`http.Server` (`bind`, `run`, `run_with_task`) is the same machinery on a scheduler and stop inbox of your own.
tests/run/http_server.charmi, tests/run/http_live.charmi and tests/run/http_request_guard.charmi exercise all of it
on loopback.

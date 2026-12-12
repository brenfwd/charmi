# Web apps in Charmi: a 5-minute quickstart

A Charmi web app is `std.http` (routes and handlers), `std.db.orm` (a database checked at compile time) and a
page.  The package `web` (this directory; `charmi add web`, `web = "toolchain"`) adds the larger pieces on top: a
front-end site with live reload, PWA and push notifications, WebSockets, sessions, OIDC login, and an optional
Tailscale identity integration.  It uses `unsafe` internally, so a project with `[audit] deny_unsafe = true` (the
`charmi new` default) lists it: `allow_unsafe = ["web"]`.  The app below needs only std.

## 1. Make the app (1 minute)

```sh
charmi new todo --template web
cd todo
charmi run          # serving http://127.0.0.1:8080
```

Open http://127.0.0.1:8080, add a todo, and reload: it is stored in `app.db` (SQLite).  `charmi test` runs the
app's tests on an in-memory database; `charmi watch run` restarts the server on every save.

## 2. Read what it made (2 minutes)

`src/main.charmi` is the whole app:

```charmi
const Todo = struct {
    @orm.primary_key pub id: i64,
    pub title: String,
    pub done: bool,
}

const Db = orm.Database(struct { pub todos: Todo }, sqlite.Driver)

fn show(db: &Db, req: &http.Request, res: &mut http.Response) !void {
    let id = req.param_as(i64, "id")?                                      // 400 when not a number
    defer let todo = db.first_as(Todo, { SELECT * FROM todos WHERE id = $id })?
    res.json(&todo)                                                        // 404 when there is no row
}
```

- **The table is the struct.**  `db.create_tables()` makes `todos` from `Todo`; the SQL inside `{ }` is checked
  against it when the app compiles (a misspelled column is a compile error at that token).
- **Handlers share the database through `&Db`.**  `http.serve_with(env, addr, &db, ROUTES)` hands the state to
  every handler; statements on a shared `&Db` take the connection's lock while they run, so concurrent requests
  take turns and nothing needs a `Mutex` of yours.  More state: a struct with a `db: Db` field.
- **Responses.**  `res.text(s)`, `res.html(s)`, `res.bytes(type, data)` and `res.json(&v)` return `HttpError!void`:
  write one as the handler's last line, or with `?` before more code.  `res.status(201).json(&v)` sets the status.
- **Requests.**  `req.json(T)?` decodes the body (400 when it is not a `T`), `req.body()` is the raw bytes,
  `req.param_as(T, "name")?`, `req.query("name")`, `req.header("name")`, `req.cookie("name")`.
- **Errors pick the status.**  `?` on an `HttpError` answers its status (`NotFound` 404, `BadRequest` 400); any
  other error is 500.
- **The page** is `src/page.html`, compiled into the binary with `@embed_file`.

## 3. Change it (2 minutes)

Add a route that marks a todo done:

```charmi
fn finish(db: &Db, req: &http.Request, res: &mut http.Response) !void {
    let id = req.param_as(i64, "id")?
    let changed = db.exec { UPDATE todos SET done = true WHERE id = $id }?
    if changed == 0 { return Err(http.HttpError.NotFound) }
    res.status(204)
    Ok()
}
```

and list it in `ROUTES`: `http.post("/api/todos/{id}/done", finish)`.

## Security

- **CSRF is refused by default**, by std.http's server for every route: a POST, PUT, PATCH or DELETE that the
  browser says came from another site (`Sec-Fetch-Site`, or `Origin` against `Host`) gets 403 before your handler
  runs.  Your own pages, forms and `fetch` calls pass with no token.  A route that must take cross-site posts (a
  webhook, a signed callback): `web.post("/hooks/x", hook).cross_origin()`.  A request authenticated by
  `Authorization: Bearer` alone (no cookie) is never refused: another site's page cannot send one, so a bearer API
  needs nothing.  The 403 names its reason and the first one logs a hint on stderr.  WebSocket upgrades check
  `Origin` (cross-site WebSocket hijacking; `SocketOptions.origins` adds others).  Session cookies are
  `HttpOnly`, `Secure` and `SameSite=Lax` by default.  Referer is the fallback without both headers;
  `Options.trust_origins(..)` admits another front end; `sessions.csrf_field(req)` and `csrf_valid` add a
  session-bound token (pkg/web/docs/auth.md, "Cross-site requests", with a comparison to Rails, Django and Go 1.25).
- **Logout revokes.**  `sessions.logout(req, res, now)` revokes the session server-side (a copied cookie gets 401)
  and clears it; `sessions.logout_everywhere(email)` ends every session of a user (a
  password change).  Revocations live in memory by
  default; several processes share a `RevocationStore` (an SQL table: `is_revoked`, `revoke`, `generation`, `bump`
  on two indexed tables) given to `sessions.use_store(dyn web.RevocationStore(&store))`.
- **Sockets end with their session.**  In the socket handler, after checking the cookie:
  `sock.watch(app.sessions.watch(&session, env.clock()))`.  On logout or expiry the socket closes with 1008
  (`"session revoked"`, `"session expired"`); `SocketOptions.max_age` bounds it.  std.rpc servers:
  `ServerOptions { peer_check: Some(rpc.peer_check(T, &check)), max_conn_age: Some(..) }`.

## Next

- [docs/std/29-http.md](../../docs/std/29-http.md): routes, guards, cookies, Server-Sent Events, shutdown.
- [docs/std/30-typed-sql.md](../../docs/std/30-typed-sql.md): the ORM's statements, rows, transactions and migrations.
- [docs/front-ends.md](docs/front-ends.md): a TypeScript or bundled front end served by `web.Site`;
  [push.md](docs/push.md) and [sockets.md](docs/sockets.md) for push notifications and WebSockets.
- [docs/health.md](docs/health.md): `/healthz` and `/statusz`, the app's checks and status sections.
- `charmi package` makes a release archive (`charmi new` writes the `version` it needs);
  [docs/deploying.md](docs/deploying.md): zero-downtime redeploys under systemd.

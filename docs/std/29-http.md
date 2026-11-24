## HTTP: `std.http`

`import std.http` serves and fetches HTTP/1.1 (the design: docs/proposals/std-http.md).  Routes are a comptime
tuple; the dispatcher is generated at compile time, and a malformed pattern or a handler of the wrong shape is a
compile error naming the route.  A fetch of a URL someone else supplied goes under an address policy, and a
self-signed device is trusted by a pin: see [URLs: `std.url`](30-urls.md) (`Fetch.allow`, `Fetch.redirects`, `Fetch.pin`).

```charmi
fn hello(req: &http.Request, res: &mut http.Response) !void {
    res.text("hello\n")
    Ok()
}

pub fn main(env: Env) !void {
    defer env.finish()
    http.serve(&env, "127.0.0.1:8080", (http.get("/", hello),))
}
```

* Routes: `http.get` / `post` / `put` / `patch` / `delete` / `any(pattern, handler)`.  A pattern is literal
  segments, `{name}` (`req.param("name")`) and a final `{*rest}`.
* Handlers: `fn(req, res) E!void`, or with the server's state first, `fn(state: &S, req, res)`
  (`http.serve_with(&env, addr, &state, routes)`).  The error picks the status: `HttpError`, or any error type
  with `http_status()`; 500 otherwise.
* One fiber per connection: a handler is plain blocking code, and a handler that waits parks only its connection.
  `serve` and `serve_with` stop on SIGINT or SIGTERM, letting live requests finish.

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

`http.Server` (`bind`, `run`, `run_with_task`) is the same machinery on a scheduler and stop inbox of your own.
tests/run/http_server.charmi and tests/run/http_live.charmi exercise all of it on loopback.

# std.http: an HTTP/1.1 server and client

Status: first release (lanes std-http and std-http-2, wave 23).  Checklist: `docs/checklists/w23-std-http.md`.

## Why

`examples/http` is a bounded, sans-io request parser and a single-threaded loopback demo; `examples/45_static_site`
hand-writes a response head.  A real program (agentio: a phone UI over an agent server) needs concurrent
connections, routing, JSON in and out, streaming responses (Server-Sent Events), long-poll handlers, embedded static
files, bearer tokens, graceful shutdown, and an HTTPS client for Web Push.  None of that should be written again in
each program.

## What it reuses

| Need | Reused |
|---|---|
| Concurrency | `std.fiber`: one fiber per connection on a `Scheduler`; blocking-style code, parks on I/O |
| Sockets | `fiber.Listener` / `fiber.Conn` (non-blocking `std.net`), `fiber.connect` (works on and off fibers) |
| Shutdown | `std.os.signal.listen` into an `Inbox(Signal)`, `fiber.select` on listener + inbox (example 46's shape); a sealed `sync.Channel` as the broadcast to connections and the background task (`fiber.select_consumer`, with the idle timeout as its deadline) |
| Request parsing | `examples/http/src/http/parse.charmi` (the example's limits and statuses), moved to `std/http/parse.charmi`; `examples/http` now imports it |
| JSON | `json.encode` (reflection) for responses, `json.decode_text` for request bodies |
| Static files | `@embed_dir` / `std.embed.Entry` (sha256 computed by the compiler = ETag) |
| TLS client | `std.crypto.tls.ClientConfig` (aws-lc; system roots, SNI, host check) over a `fiber.Conn` |

## Before and after

Before (examples/45_static_site, abridged): a hand-written head reader, header scanner, target parser, status lines
in string literals, a 2048-byte head limit, one request per connection, no keep-alive, no bodies:

```charmi
fn handle(conn: Conn) IoError!void {
    var c = conn
    defer c.close()
    var buf: [2048]u8 = [0u8] ** 2048
    let n = read_head(&mut c, &mut buf)?            // 14 lines elsewhere
    ...
    match target(head) {                            // 8 lines elsewhere
        None => { c.print("HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")? },
        Some(path) => match SITE.entry(path) { ... 20 lines of status lines and ETag handling ... },
    }
    Ok()
}
```

After:

```charmi
import std.http

const SITE = @embed_dir("site")

fn hello(req: &http.Request, res: &mut http.Response) !void {
    res.text("hello\n")
    Ok()
}

fn site(req: &http.Request, res: &mut http.Response) !void {
    res.file(req, SITE.entry(req.param("path") ?? ""))  // 404, 304 on a matching If-None-Match, or the bytes
    Ok()
}

pub fn main(env: Env) !void {
    defer env.finish()
    http.serve(&env, "127.0.0.1:8080", (http.get("/hello", hello), http.get("/{*path}", site)))
}
```

`serve` runs until SIGINT or SIGTERM, then stops accepting and lets live requests finish; a kept-alive connection
waiting for its next request is woken by the stop at once and closes (no polling tick).

Work beside the server (a notifier, a cache refresh) is a task, not a copy of `serve_with`:

```charmi
fn notifier(app: &App, stop: http.Stop) void {
    while stop.sleep(Duration.from_secs(5)) {        // false at once on SIGINT / SIGTERM
        app.push_new()
    }
}

http.serve_with_task(&env, addr, &app, routes, notifier)
```

A JSON API with state (handlers with three parameters get `&S` first; mutation goes through `Cell`/`fiber.lock`
since every connection's fiber holds the same `&S`):

```charmi
const Todo = struct { id: u64, title: String }

fn add(app: &App, req: &http.Request, res: &mut http.Response) !void {
    let user = req.bearer()?                       // 401 without `Authorization: Bearer ...`
    let todo = req.json(NewTodo)?                  // 400 on a bad body
    res.status(201).json(&app.insert(user, todo)?)
    Ok()
}

http.serve_with(&env, addr, &app, (
    http.get("/todos/{id}", get_todo),
    http.post("/todos", add),
))
```

A Server-Sent Events endpoint (a long poll is the same handler waiting on an `Inbox` before it answers):

```charmi
fn events(app: &App, req: &http.Request, res: &mut http.Response) !void {
    var sse = res.sse()?                           // 200, text/event-stream, chunked, no-cache
    var rx = app.subscribe()
    defer rx.close()
    while rx.recv() is Ok(ev) {                    // parks this fiber only
        sse.send("update", ev.text())?             // multi-line data is split into `data:` lines
    }
    Ok()
}
```

Client (Web Push: one HTTPS POST with headers and a body):

```charmi
let r = http.fetch(&env, endpoint, http.Fetch {
    method: "POST",
    headers: &[("TTL", "60"), ("Authorization", vapid), ("Content-Encoding", "aes128gcm")],
    body: payload,
})?
defer r.deinit()
if r.status != 201 { ... r.text() ... }
```

## Errors

A handler returns `E!void` for any error enum `E`.  When `E` has a method `http_status(&self) u16` (as
`http.HttpError` has), that status is sent; otherwise 500.  `req.bearer()` fails with `HttpError.Unauthorized`,
`req.json(T)` with `HttpError.BadRequest`, so `?` gives the right status.  A route that matches the path but not
the method is 405 with `Allow`; no match is 404.  A response already streaming when the error comes is cut short
(the chunked body is never terminated, so the client sees a truncated message, as RFC 9112 7.1 intends).

## Hostile input

Every limit the example settled holds (`Limits`: request line 8 KiB, 64 fields, 16 KiB header section, 1 MiB body): 414,
431, 413 as soon as the limit's bytes have arrived.  Content-Length with Transfer-Encoding, two different
Content-Lengths, a repeated Transfer-Encoding, any coding but `chunked`, Transfer-Encoding in HTTP/1.0, a bare LF
or CR, whitespace before a colon, an obsolete line fold, a missing or repeated Host: 400 (501 for an unknown
coding) and the connection closes.  The chunked body is scanned incrementally (state kept between reads, so a
1-byte drip costs linear time); a head that never ends a line is rejected once it is past the limits (414 or 431),
not buffered without bound.  A target holding `#` is 400; an `Expect` other than `100-continue` is 417, and an
HTTP/1.0 client's `Expect` is ignored.  Each read wait has a timeout (`Options.read_timeout`, 30 s), so a slow-loris
client holds one fiber at most that long between bytes (a deadline for a whole head is a later slice, below).
Field names and methods the program sends (`res.header`, `Fetch.headers`, `Fetch.method`) must be tokens and values
free of CR, LF and NUL (`parse.valid_field`), so neither side can split a message.  The client follows at most 8
interim (1xx) responses.

Reviewed adversarially (checklist item 13): the parser held against smuggling (CL+TE, duplicate or differing
Content-Length, TE not exactly `chunked`, obs-fold, bare CR/LF, space before a colon), length and chunk-size
overflow, and out-of-bounds slicing; the findings fixed are those of the paragraph above, the others are recorded in
the limits below.

## Comparison

| | Hello world | Routing | Streaming | Concurrency |
|---|---|---|---|---|
| Go net/http | `http.HandleFunc("/", h); http.ListenAndServe(":8080", nil)` | `ServeMux` with `{id}` patterns (1.22) | `Flusher`, hand-written SSE | goroutine per connection |
| Rust axum | ~10 lines + tokio main macro | `Router::new().route("/", get(h))`, extractors | `Sse<Stream>` | async tasks on tokio |
| Zig std.http | ~25 lines (accept loop, `receiveHead`, `respond`) | none | `respondStreaming` | user's choice |
| Charmi std.http | 5 lines | comptime tuple, `{param}`, `{*rest}`, 404/405 derived | `res.sse()`, `res.stream()` | fiber per connection (blocking style, no colouring) |

Charmi's routes are a comptime tuple: the dispatcher is generated, each handler keeps its own error type, and a
handler of the wrong shape is a compile error naming the route, not a run-time panic.  As in Go, handler code is
plain blocking code (fibers), with none of axum's async colouring; unlike Go there is no global mux.

## Scaling ladder (progressive disclosure)

1. `http.serve(&env, addr, routes)`: hobby; Ctrl-C stops it.
2. `http.serve_with(&env, addr, &state, routes)`: state, JSON, auth.
3. `http.serve_with_task(&env, addr, &state, routes, task)`: a background job beside the server, stopped with it.
4. `http.Server.bind(&env, addr, options)` + `srv.run(&state, routes, &mut stops)` (or `run_with_task`) on your own
   `Scheduler`: tests, several servers in one program, a stop message instead of a signal, `Options` (limits,
   timeouts).
5. Later slices: TLS server (`Options.tls`), one scheduler per core over `SO_REUSEPORT`, middleware tuples
   (logging, metrics through std.metrics, CORS), HTTP/2 behind the same `Request`/`Response`, connection pooling
   and redirects in `http.Client`.

## Limits of the first release

- No server TLS (put it behind a proxy, or a later release).  The client speaks TLS 1.2+ with system roots.
- One scheduler thread per `Server`.
- A streaming handler learns of shutdown only when its next write fails or its own inbox closes.
- The client sends `Connection: close` (no pooling) and does not follow redirects.  `ClientResponse.into_body()`
  hands the body over without a copy.
- No deadline for a whole head or body (only `read_timeout` between bytes) and no cap on concurrent connections;
  when no fiber can be spawned the accept loop serves that connection itself.  Both are for the slice with
  per-core schedulers.
- Paths and parameters are raw: no percent-decoding, no `..` or `//` normalisation (`res.file` only looks the
  name up in an embedded tree, so it cannot leave it).  A handler that maps `{*rest}` to a file system must check it.
- Trailer fields of a chunked body are bounded by `header_bytes` and dropped unvalidated.

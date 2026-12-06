# std.web: a web front end from one static binary

Status: SPA serving, reload, the live channel, TypeScript types and the PWA files are implemented in lane std-web-1;
Web Push (`std.web.push`) in lane std-web-4.  User guide: pkg/web/docs/front-ends.md.

The bar is MAGICAL (charmi-language-feature): a Charmi program that has a browser front end ships it inside its own
static binary, and the right thing (cache headers, SPA fallback, reload on deploy, live updates, one source of truth
for the API's types, an installable app) is one line each.

## Why `std.web`, not `std.app`

`@cli.app` already means "the program's settings" in std.cli (`docs/std/22-command-lines.md`), and an "app" is the
whole program.  This module is the browser-facing side of a program: its pages, their reloads, their live data, their
install.  std.http stays the protocol (routes, requests, responses, SSE framing); std.web is what a front end needs on
top of it, and depends on std.http, never the other way.

## Before and after: agentio

agentio (`~/projects/agentio`) is a Charmi std.http server with a PWA board, in daily use.  It hand-rolls each piece.

Static files and the page (`src/server/app.charmi:169-177`, plus routes `/` and `/{*path}`):

```charmi
// before: no cache policy, no SPA fallback (/threads/7 is a 404), and /api/typo answers with a 404 page only
// because nothing falls back
fn page(req: &http.Request, res: &mut http.Response) !void {
    res.file(req, WEB.entry("index.html"))
    Ok()
}
fn static_file(req: &http.Request, res: &mut http.Response) !void {
    res.file(req, WEB.entry(req.param("path") ?? ""))
    Ok()
}
    http.get("/", page),
    ...
    http.get("/{*path}", static_file),
```

```charmi
// after: ETag/304, immutable fingerprinted assets, no-cache index, SPA fallback that never answers /api/* with HTML,
// the manifest and a generated, versioned service worker
    web.pwa(WEB, MANIFEST),
```

Reload on a new build (`app.charmi:111-139` build_id and hex32, `:197-201`, `index.html:1020-1033`): a CRC of
`/proc/self/exe`, an `X-Agentio-Build` header, a `build` event and 14 lines of page script.  After: nothing; the
injected client compares `web.build_id(WEB)` on every (re)connect.

Live board (`app.charmi:196-224`): each `/events` client polls the store every `POLL_MS`, renders the whole state,
compares it with its own last copy and sends it, so N open tabs render N times per tick:

```charmi
// before
fn events(app: &App, req: &http.Request, res: &mut http.Response) http.HttpError!void {
    app.check(req)?
    var sse = res.sse().map_err(internal_io)?
    if sse.send("build", app.build).is_err() { return Ok() }
    var last = List(u8).init(app.store.alloc)
    defer last.deinit()
    while send_changes(app, &mut sse, &mut last).is_ok() and req.stop.sleep(Duration.from_millis(POLL_MS)) {}
    Ok()
}
fn send_changes(app: &App, sse: &mut http.Sse, last: &mut List(u8)) !void { .. 14 lines .. }
```

```charmi
// after: one watcher (the server's background task) publishes a change once; every tab gets it, a reconnect
// resumes from Last-Event-ID, a shutdown ends the streams at once
fn events(app: &App, req: &http.Request, res: &mut http.Response) !void {
    app.check(req)?
    app.live.stream(req, res)
}
fn watch_store(app: &App, stop: http.Stop) void {
    while stop.sleep(Duration.from_millis(POLL_MS)) {
        if app.store.changed() { let _ = app.live.publish(&state.snapshot(app.store)) }
    }
}
```

The page: `es = new EventSource(..); es.addEventListener("build", ..); es.onmessage = ..` becomes
`charmi.live("/events" + keyQuery(), render)`.

Shared types: agentio's board JSON is written by hand in `state.render` (a `json.Writer` walk) and read by
`index.html` with no types.  After: `const API_TS = web.typescript(&[State])`, written to the front end with
`--emit-ts`, and a test that the checked-in file is current (examples/web_spa does exactly this).

Line counts for the port are measured in lane std-web-port (agentio's own repository).

## API (as shipped)

| Name | What |
|---|---|
| `web.spa(DIST)` | the catch-all route serving an `@embed_dir` as a single-page app (put it last) |
| `web.spa_with(DIST, opts)`, `web.SpaOptions` | the index page, the API prefix (`api/`), the assets dir (`assets/`), client injection, a manifest |
| `web.pwa(DIST, manifest)` | `spa` plus `/manifest.webmanifest` and a generated `/sw.js` |
| `web.Manifest.named(n).short_name(..).description(..).theme_color(..).background_color(..).display(..).start_url(..).icon(..)` | the manifest, built at compile time |
| `web.Icon.png(path, px)`, `.maskable(path, px)`, `.svg(path)` | icons; a path not in the tree is a compile error at the call |
| `web.build_id(DIST)` | 16 hex digits over the tree's paths and sha256s |
| `web.Live(T).init(alloc, DIST)`, `.init_with(alloc, ?Dir, LiveOptions)` | a typed live channel |
| `live.publish(&v) PublishError!u64` | encode once, keep in the history, wake every stream |
| `live.stream(req, res)` | an SSE route's whole handler |
| `live.clients()`, `live.shut()`, `live.deinit()` | |
| `web.typescript(&[T, ..]) []u8` | comptime: the `.ts` text for every struct and enum reachable from the types |
| `web.write_typescript(&env, path, text) IoError!bool` | write it if it changed |
| client: `charmi.live(url, onMessage, onResync)`, `charmi.beforeReload`, `charmi.build` | `/_web/client.js`, injected |

std.http gained what std.web needed and other handlers want too: `req.stop()` (the server's shutdown, a `select`
arm via `.channel()`), `Sse.send_with_id`, `Sse.retry`, `Response.not_modified()`, and `NoState.init()` (which also
fixes `http.serve`, whose `NoState {}` did not compile outside std.http).

## Scaling ladder

1. Hobby: `web.spa(DIST)` as the last route.  Files, caching, fallback, reload: done.
2. Live page: `web.Live(T)`, `publish` from handlers; the page calls `charmi.live`.
3. Typed front end: `web.typescript(&[..])` + `--emit-ts` + the "file is current" test in CI.
4. Installable app: `web.pwa(DIST, MANIFEST)`; Web Push with `std.web.push` (lane std-web-4).
5. Many clients: `LiveOptions { history, max_clients, keepalive }`; one publisher per change, no per-client polling;
   a channel per topic (`Live(Board)`, `Live(Chat)`).
6. Several servers behind a load balancer: the history is per process, so a client that reconnects to another
   instance gets `resync` and the newest message (correct, if not minimal).  The seam for a shared bus is
   `publish`: a background task that reads a broker (std.db notifications, Redis, NATS) and publishes locally.
   Fingerprinted assets are immutable on every instance; `build_id` is the same on every instance of one build.
7. CDN in front: the cache headers already say the right thing (immutable assets, revalidated pages, `no-cache`
   streams and service worker).

## Compared

| | Go `embed` + `net/http` | Rust axum + tower-http + rust-embed | Next.js | Charmi `std.web` |
|---|---|---|---|---|
| embed the build | `//go:embed dist` | `#[derive(RustEmbed)]` | n/a (Node server) | `@embed_dir("dist")` |
| SPA fallback | hand-written handler | `ServeDir::fallback(ServeFile)` | built in | built in, never for `/api/*` or a missing asset |
| ETag / immutable assets | none / hand-written | `ServeDir` ETag? no (Last-Modified); cache layer by hand | built in | sha256 ETag (compile time), immutable by fingerprint |
| reload on deploy | none | none | dev only (HMR) | build id over SSE, dev and prod |
| live updates | hand-written SSE | `axum::response::Sse` + broadcast channel by hand | none (route handlers / websockets by hand) | `Live(T)`: typed, history, Last-Event-ID, resync |
| shared TS types | `tygo` (separate tool) | `ts-rs` / `specta` derive | it is TypeScript | `web.typescript(&[T])` at compile time, no annotations |
| PWA | by hand | by hand | `next-pwa` plugin | `web.pwa(DIST, manifest)`, SW versioned with the build |
| errors | run time | compile time (derive) | type checker | compile time at the user's token (icon path, untyped field) |

Charmi's spelling is the shortest of the four for each row, and the only one where the service worker's cache
version, the page's reload and the asset ETags all come from one compile-time hash.

## Slices

1. **SPA, reload, live channel** (done): `std/web.charmi`, `std/web/site.charmi`, `std/web/live.charmi`;
   tests: `std.web.site`, `tests/run/web_site.charmi`.
2. **TypeScript types** (done): `std/web/ts.charmi`; tests: `std.web.ts`, `tests/reject/c0005_web_typescript_no_json`,
   examples/web_spa's "api.ts is current" test.
3. **PWA** (done): `std/web/pwa.charmi`, `web.pwa`; tests: `std.web.pwa`, `tests/run/web_pwa.charmi`,
   `tests/reject/c0005_web_pwa_icon_missing`.
4. **Web Push** (lane std-web-4): `std.web.push`, RFC 8291 + RFC 8292 over std.crypto (aws-lc).
5. **Later**: precompressed assets (gzip/brotli at compile time, `Accept-Encoding`); `web.typescript` for route
   tables once magic-plan item 8 (typed handlers, OpenAPI) lands: the same reflection writes a typed `fetch` client
   per route; `Live` over std.sync.Watch/Notify once lane std-serve-live lands (the wake channels inside `Live` are
   the seam; the API does not change); a `charmi web` subcommand that runs `--emit-ts` and the front end's build.

## Decisions

- **Name `std.web`** (above).
- **One catch-all route, not a router object.**  `web.spa(DIST)` is an ordinary `http.get("/{*path}", ..)` route:
  it composes with any route tuple and with `serve_with`'s state, and earlier routes win.
- **Fallback rule**: no file and no extension → index; `api/` prefix or an extension → 404.  Serving HTML for
  `/api/typo` or `/logo.png` is the classic SPA-fallback bug (a JSON client gets `<!doctype`).
- **Fingerprint rule**: below `assets/` (Vite, Parcel), or a last `-`/`.` part of 8-64 letters and digits with a
  digit (webpack, esbuild, Rollup).  Anything else is revalidated: a wrong guess costs one 304, never a stale app.
- **Build id = hash of the embedded tree**, not of the executable: deterministic, the same on every instance and
  target of one build, and it does not reload pages for server-only changes that do not touch the API.  A server
  change that alters the API changes the shared types and so (in a typed front end) the bundle and the id.  The hash
  is FxHash over the sha256s the compiler already computed: a change detector, not a security boundary (no crypto
  is implemented here).
- **The client is injected** into `index.html` (before the head's first script) rather than asking the user to add a
  tag: the reload works with no front-end change, the ETag marks the injected form.  `inject_client = false` opts
  out.
- **The build id rides the live stream** when there is one (one connection per tab, not two: browsers allow six
  HTTP/1.1 connections per origin); `/_web/reload` exists for pages with no live channel.
- **Live history in SSE framing**: each message is encoded and framed once at publish; a stream copies bytes under
  the lock and writes unlocked (no lock across a park).  Wake-ups are one-slot channels per stream (a full slot is
  "already rung"), selected with the server's stop and a keep-alive timer: no polling.  This is the seam for
  std.sync.Notify when it lands.
- **Resync, not silent loss**: a client whose `Last-Event-ID` is older than the history, or from another run,
  gets `event: resync` and the newest message, so a log-style page can refetch.
- **TypeScript at compile time as a string**, written by the program (`--emit-ts`) rather than by a compiler
  plugin: no new build-step machinery; CI checks the checked-in file with an `@embed_file` test.  Option fields
  are `T | null` (std.json writes `null`), not optional properties.
- **The service worker is generated** from the tree (precache list and version from the same build id) with the
  push and notification-click handlers agentio's hand-written one has; a `sw.js` in the tree replaces it and a
  `sw-extra.js` extends it.

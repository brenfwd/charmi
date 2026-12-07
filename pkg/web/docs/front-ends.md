## Web front ends: `web`

`web` ships a browser front end inside the one static binary that serves its API (design:
docs/proposals/std-web.md).  It sits on std.http's routes and fibers and adds four things, each one line in the
common case:

```charmi
import std.http
import web

const DIST = @embed_dir("../web/dist")            // the front end's build output, compiled in

const Board = struct { pub title: []u8, pub cards: []Card }
const Card = struct { pub id: u32, pub text: []u8 }

const App = struct { live: web.Live(Board) }

fn events(app: &App, req: &http.Request, res: &mut http.Response) !void { app.live.stream(req, res) }

const ROUTES = (
    http.get("/api/events", events),
    web.spa(DIST),                                // last: every GET the API routes did not take
)

/// The TypeScript the front end imports (`web/src/api.ts`), from the same types.
const API_TS: []u8 = web.typescript(&[Board])
```

A whole program (state shared by handlers, `main`, the `--emit-ts` flag, a self-test) is `examples/web_spa`.
Handlers get `&App`: shared mutable state goes behind `std.sync.Atomic` (a counter, as in the example) or a
`std.sync.Mutex` taken with `fiber.lock`; a request body decoded with `req.json(T)` uses `std.str.String` for its
text fields (a `[]u8` cannot own decoded text), while a type that is only sent may use `[]u8`.

### Serving the single-page app: `web.spa(DIST)`

One catch-all route.  For a request it did not leave to an earlier route it answers:

| Request | Answer |
|---|---|
| a file of the tree | its bytes, `Content-Type` from the extension, the sha256 `ETag`, 304 on `If-None-Match` |
| a fingerprinted file (`assets/..`, or a hash-shaped name part: `app-3f9a1c2e.js`, `index-Di3rgTda.js`; never `.html`, a date or a word with a number) | as above with `Cache-Control: public, max-age=31536000, immutable` |
| any other file, `index.html` | `Cache-Control: no-cache` (kept, revalidated before each use) |
| `/threads/42` (no file, no extension) | `index.html`, for the front end's router |
| `/api/...`, `/missing.png`, `//api/..` or `/.well-known/..` with no file | 404: an API client, a missing asset or an ACME challenge never gets HTML |
| `/sw.js` with no file (`web.spa`, no manifest) | a service worker that clears its caches and unregisters itself, so dropping `web.pwa` cleans up |
| `/_web/client.js` | the client snippet (below) |
| `/_web/reload` | an SSE stream: the build id, then keep-alives until the server stops |

Every answer carries `X-Content-Type-Options: nosniff`.

`index.html` gets `<script src="/_web/client.js">` (not deferred, so an inline script may call `charmi` at once) before its first script, under its own ETag.  `web.spa_with(DIST,
opts)` changes the index page, the API prefix, the assets directory or the injection (`web.SpaOptions.default()`
and the fields to change).

**With your own service worker** (vite-plugin-pwa, workbox), put the tag in your source `index.html`: a precaching
worker serves the raw file, never the injected one.  A page that already has `src="/_web/client.js"` (a query is
fine) is served as is, and the client ignores a second load (`window.charmi` exists).  Workbox config:

```js
VitePWA({
  workbox: {
    navigateFallbackDenylist: [/^\/_web\//],   // client.js and the reload stream are the server's, not the app shell
    importScripts: ["/_web/push-sw.js"],       // push, if the app uses charmi.push
  },
})
```

### Reloading on a new build

`web.build_id(DIST)` is 16 hex digits hashed over every file's path and sha256: it changes with any byte of the
front end.  The client snippet remembers the first id it sees and reloads the page when a reconnect brings another
one, so a deploy (or `charmc run` after an edit) reloads every open tab.  Set `charmi.beforeReload = () => ..` in the
page to keep a draft or a scroll position.  Under a controlling service worker a plain reload would load the old
precached app, so the client first asks the registration to `update()`, then reloads on `controllerchange` (the new
worker must `skipWaiting` and claim its clients: `web.pwa`'s does, workbox needs `skipWaiting: true, clientsClaim:
true`), or after four seconds anyway (a fallback for a worker that never takes control, not a setting); it reloads at most once.  An app with state a reload would lose chooses
the moment itself: `Manifest.update(web.Update.Prompt)` (below).

### A live channel: `web.Live(T)`

```charmi
var app = App { live: web.Live(Board).init(&env, DIST)? }   // DIST: its streams carry the build id
defer app.deinit()          // App's own deinit destructures it: `let App { live } = self; live.deinit()`
...
app.live.publish(&board)?        // from any handler, background task, fiber or thread
```

and in the page:

```js
charmi.live("/api/events", (board) => render(board), () => refetchEverything());
```

Each message is encoded once as JSON and sent to every open stream with an event id.  A new client gets the newest
message first (state sync: the page renders at once; `LiveOptions.greet = false` turns it off).  A browser that
reconnects sends `Last-Event-ID` and gets what it missed from the last `history` (64) messages; one that missed more,
or saw ids of another run, gets `event: resync` and the newest message.  An event id is `<epoch>-<n>`, the epoch
random per channel, so a restarted server never mistakes an old run's id for its own.  `publish` returns `n`;
`InvalidValue` is a value with no JSON form (a NaN), and `live.Hub.publish_json` refuses text with a CR or LF (it
would forge SSE fields).  Streams end at once when the server
stops (`req.stop()`) or the channel closes (`live.shut()`).  `web.LiveOptions` sets the history, the client limit
(past it a client gets `retry:` and no event, so its `EventSource` reconnects 5 s later; a 503 would end it for good), the keep-alive and the greeting; `Live(T).init_with(&env, None, opts)` makes a channel with no build id.

#### Following the database: `live.follow(&source, f)`

When the state lives in a database that many handlers change, publishing after each of them is easy to forget.
The channel can follow the database instead: `app.live.follow(&app.commits, board)` is a server task
(`http.serve_with_task`, or one of `http.tasks((..))`) that publishes `board(&app)` at start and after each
commit, until the server stops.

```charmi
const App = struct { commits: Shared(Notify), live: web.Live(Board), .. }   // commits: conn.commits()

fn board(app: &App) !Board { .. }                // read the current state

http.serve_with_task(&env, addr, &app, ROUTES, app.live.follow(&app.commits, board))?
```

The source is a `sync.Notify` (a `Shared(Notify)` such as `sqlite.Conn.commits()`) or a `sync.Watch`.  Commits
made while `board` runs or the message goes out coalesce: a burst of a hundred commits gives one publish of the
newest state, never a queue.  An `Err` from `board` (a busy database) is printed to stderr and the channel goes on
following; the next commit tries again.  The task ends when the server stops or the source is sealed.

A bundled app (no `web.spa`) imports the client from the module `web.write_client` writes:
`import { live } from "./lib/charmi"`, then `live<Board>("/api/events", render)`.

### Shared types: `web.typescript`

`web.typescript(&[Board, Message])` is, at compile time, the text of a `.ts` file declaring every struct and enum
reachable from the listed types, in the shapes std.json writes: an `interface` per struct (`@json.field` renames and
skips applied, an option `T | null`), a string union per plain enum, `{ Variant: payload }` members for variants with
a payload, `number`, `boolean`, `string`, `T[]`, tuples and `Record<string, V>`.  A 64-bit integer (`u64`, `i64`)
anywhere in a field is a compile error at the field: `JSON.parse` rounds it past 2^53, so an id would silently name
another row.  Send it as text (a `String` field) or narrow it to `u32` or `i32`; `usize` stays `number`.  `web.write_typescript(&env, path,
API_TS)?` writes it only when it changed; call it from a flag of the program (`--emit-ts web/src/api.ts`) and check the
file in, so a CI step `app --emit-ts web/src/api.ts && git diff --exit-code` catches a front end out of date.  A field
with no JSON form is a compile error naming the type and the field path.

### An installable app: `web.pwa(DIST, manifest)`

```charmi
const APP = web.Manifest.named("notes")
    .theme_color("#0b0d12").background_color("#0b0d12")
    .icon(web.Icon.png("icon-192.png", 192))
    .icon(web.Icon.maskable("icon-512.png", 512))

const ROUTES = (http.get("/api/events", events), web.pwa(DIST, APP))
```

`web.pwa` is `web.spa` plus `/manifest.webmanifest` (`application/manifest+json`) and `/sw.js`, a generated service
worker that precaches every file of the tree under the build id: a new build installs a new cache and deletes the
old one, in step with the page's reload.  It answers assets from the cache and pages from the network (the cached
`index.html` when offline), never touches `/api/` or `/_web/`, and shows Web Push messages (`{"title", "body", "url",
"tag", "icon"}`) with a tap that focuses the app.  A `sw-extra.js` in the tree is imported into it; a `sw.js` of your
own replaces it.  `sw.js` is served `no-cache` with `Service-Worker-Allowed: /`.  An icon that is not in the tree is a
compile error at the `web.Icon.png(..)` that names it.

By default a new build's worker takes over at once and the page reloads (`web.Update.Reload`).  An app with state a
reload would lose (an editor, a form in progress) sets `.update(web.Update.Prompt)`: the new worker installs but waits, the page
never reloads by itself, and tells the app instead:

```ts
addEventListener("charmi:update-ready", () => showToast("New version", () => charmi.update()));
if (charmi.updateReady) { /* the event fired before this script ran */ }
```

`charmi.update()` activates the waiting worker (resolves `false` when none waits) and the page reloads once, when the
worker controls it; save state first.  `web.Update.Manual` waits the same way and announces nothing: the browser's
own behavior, for an app that drives the service worker registration itself.  The client tag carries the policy's name
(`data-update="prompt"`), so a page that writes its own tag copies it.  The page can also `postMessage({type: "skip-waiting"})` to the waiting worker
(`navigator.serviceWorker.getRegistration()`) in a client of its own.  For an install button of your own, cancel the
`charmi:install-ready` event (the browser's `beforeinstallprompt`) and call `charmi.install()` from the click:

```ts
addEventListener("charmi:install-ready", (e) => { e.preventDefault(); installButton.hidden = false; });
installButton.onclick = () => charmi.install();   // "accepted" | "dismissed" | "unavailable"
addEventListener("charmi:installed", () => { installButton.hidden = true; });   // the browser's `appinstalled`
```

The manifest follows the W3C fields: `.id(..)`, `.scope(..)`, `.lang(..)`, `.dir(..)`, `.display_override(&[..])`,
`.category(..)`, `.shortcut(web.Shortcut.to("New note", "/new"))` and `.screenshot(web.Screenshot.png("shot.png", 1280,
720).wide())` (a screenshot not in the tree is a compile error, like an icon).

### Authentication: Tailscale, signed sessions and OIDC

One mechanism ties these together (auth.md): `auth: web.Auth.chain(&[.Tailscale, .Session, .Bearer, .Localhost])`
in the server's state, `web.secure(ROUTES)` to deny by default, and handlers that take `who: &web.Principal`.  The
pieces below are what the providers use.

* **Tailscale (`web.tailscale_user`, `web.tailscale_login`).** Behind `tailscale serve`, `web.tailscale_user(req)`
  returns `?web.TailscaleUser { login, name, pic }` from `Tailscale-User-Login`, `Tailscale-User-Name`, and
  `Tailscale-User-Profile-Pic` only when `req.peer()` is a loopback address.
* **Signed session cookies (`web.SessionCookie`, `web.User`, `web.Session`).** Stateless HMAC-SHA256 cookies
  (`std.crypto.mac` with constant-time `Tag.verify`, `base64.Alphabet.UrlNoPad`, key >= 32 bytes stored in
  `SecretBytes`) issuing `HttpOnly; SameSite=Lax` cookies (`secure = true` by default; pass `secure: false` in
  `SessionOptions` for local `http://127.0.0.1` dev/smoke tests) preserving `email`, optional `name`, and optional
  avatar `pic`:

```charmi
defer let sessions = web.SessionCookie.init(alloc, secret_key)?
sessions.set(req.allocator(), res, web.User { email: "ada@example.com", name: Some("Ada"), pic: Some(url) }, env.clock().wall())?
defer let sess = sessions.verify(req, env.clock().wall()) ?? return Err(http.HttpError.Unauthorized)
sessions.clear(res)
```

* **OpenID Connect (`web.Oidc`).** Authorization Code + PKCE (`S256`) with a short-lived HMAC-signed flow cookie
  (10-minute default TTL, cleared on callback, open-redirect-safe `return_to`).  Use `web.Oidc.google(alloc, key,
  GoogleOptions { .. })` for Google (`openid email profile`, `Policy.public_only()`, accepts both
  `https://accounts.google.com` and `accounts.google.com`) or `web.Oidc.custom(alloc, key, OidcConfig { .. })` for
  any other provider or a loopback mock server (`allow: Policy.loopback_only()`) in tests:

```charmi
fn login(app: &App, req: &http.Request, res: &mut http.Response) !void {
    app.oidc.start_login(app.env, res, req.query("next"))
}

fn callback(app: &App, req: &http.Request, res: &mut http.Response) !void {
    defer let login = app.oidc.finish_login(app.env, req, res)?
    app.sessions.set(req.allocator(), res, login.user(), app.env.clock().wall())?
    res.redirect(login.return_to.as_bytes())
    Ok()
}
```


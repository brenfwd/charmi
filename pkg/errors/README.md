# errors: an error reporter for `web` apps

Browser errors and server 5xx, grouped by a normalized-stack fingerprint, kept in SQLite (its own `errors.db`),
read by operators.  Useful alone; a session recorder links to it by the visit id.

**Before** (five edits: `charmi.toml`, a field, an open call with a path setting, the routes, the page script):

```charmi
const App = struct {
    pub auth: web.Auth,
    pub errors: errors.Store,        // errors.Store.open(&env, opts.errors_db, errors.Options {})?
}

const ROUTES = web.secure((
    ...,
    errors.routes(),
    web.public(web.spa_with(WEB, web.SpaOptions.default().with(errors.client()))),
))
```

**After** (`errors = "toolchain"` in `charmi.toml`, `charmi add errors`, and one field; a web extension, pkg/web/docs/extensions.md):

```charmi
const App = struct {
    pub auth: web.Auth,
    pub mut errors: errors.Ext = errors.Ext {},      // routes, page script, errors.db beside the app's database
}

const ROUTES = web.secure((..., web.extensions(App), web.spa(WEB)))      // once per app, whatever it installs
// main: defer let _open = web.open_extensions(App, &env, &mut app, web.data_dir(opts.db))?   // once per app
```

Settings are the type: `errors.ExtWith(errors.Config { client: errors.Client { release: BUILD }, file: "e.db" })`; a
`Client.release` defaults to the build id of the tree `web.spa` serves (so `errors.Ext {}` stamps each report with
its build); set it only to name the release yourself.  A
flag's path is `app.errors.path = opts.errors_db`.  `pkg/replay` installs the same way.

* **Routes**: `GET /_errors/client.js` and `POST /_errors/report` are public; `GET /_errors/groups` and
  `/_errors/groups/{id}` need `web.OPERATOR` (localhost, or `Auth.operators`).  `web.route_table` shows it.
* **Browser**: `window.onerror`, `unhandledrejection`, and breadcrumbs of navigations, failed fetches and
  `console.error`s; batched, a beacon on page hide.  `charmi.errors.capture(e)`, `charmi.errors.crumb(kind, text)`.
* **Safety**: same-origin posts only (a cross-site one is 403; no token is needed, a beacon carries `Origin`), 64 KiB
  per body, 25 reports per batch, a global token bucket (`Options.reports_per_sec`, `burst`, 429 with `Retry-After`),
  and the script sends at most `Client.per_page` errors per page load.  Query strings, fragments, URL credentials,
  cookies, authorization headers, e-mail addresses and token-shaped words are removed before storage (`scrub`).
* **Grouping**: kind, message with numbers removed, top six frames without origin, position, query or content hash.
* **Server failures**: the `Store` field of the state hears every 5xx (std.http `HTTP_FAILURES`) and records
  `METHOD /route -> 500` with `X-Request-Id` and `X-Charmi-Session` (`Store.record_server` for a handled one).
* **Retention**: `Options.retention`: `days` (30), `max_events` (100000), `per_group` (50).

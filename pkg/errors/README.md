# errors: an error reporter for `web` apps

Browser errors and server 5xx, grouped by a normalized-stack fingerprint, kept in SQLite (its own `errors.db`),
read by operators.  Useful alone; a session recorder links to it by the visit id.

```charmi
import errors

const App = struct {
    pub auth: web.Auth,
    pub errors: errors.Store,        // errors.Store.open(&env, "errors.db", errors.Options {})?
    ...
}

const ROUTES = web.secure((
    ...,
    errors.routes(),
    web.public(web.spa_with(WEB, web.SpaOptions.default().with(errors.client()))),
))
```

Two lines of the route tuple and one field (`errors.client_with(errors.Client { release: BUILD })` sets the build); `errors = "toolchain"` in `charmi.toml` (`charmi add errors`).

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

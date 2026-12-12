# Extensions: installing a package into a web app

A first-party or third-party package that brings routes, a snippet for the page, and a store of its own installs
with **one field of the app's state**:

```charmi
import errors

pub const App = struct {
    pub auth: web.Auth,
    pub mut errors: errors.Ext = errors.Ext {},      // the install: routes, page script, store, lifecycle
}
```

and nothing else per package (plus `errors = "toolchain"` in `charmi.toml`).  The app wires **all** its extensions
once:

```charmi
const ROUTES = web.secure((
    http.get("/api/items", items),
    web.extensions(App),                         // the routes of every extension field, one tuple
    web.spa(WEB),                                // adds every extension's <head> snippet to the page
))

fn run(env: &Env, opts: &Options) !void {
    ...
    var app = App { auth: web.Auth.chain(&[.Localhost]) }
    defer let _open = web.open_extensions(App, env, &mut app, web.data_dir(opts.db))?   // closes them when dropped
    http.serve_with(env, opts.listen, &app, ROUTES)
}
```

Without extensions each package costs five edits: a `charmi.toml` dependency, a state field, opening its store with a
database path, its routes in the route tuple, and its snippet in `web.SpaOptions`.  With them, the toml dependency and
one field.

## What the app decides

* **Configuration is a type.**  `errors.Ext` is the defaults; `errors.ExtWith(errors.Config { client: errors.Client {
  release: BUILD } })` sets the page script and the store's retention at compile time.  Nothing is looked up by name
  at run time; the page snippet and the route table are compile-time values.
* **The page's build.**  An extension may declare `pub fn head(comptime ctx: web.ExtContext) []u8` instead of
  `HEAD`; `ctx.build_id` is the build id of the tree `web.spa` serves (`web.build_id`).  `errors.Ext` uses it as the
  client's `data-release` unless `Client.release` is set, so the release needs no name from the app.  The id is part
  of the injected head, so the page's ETag and the client.js loader carry it too.
* **The file.**  An extension keeps its files in the directory `open_extensions` is given (`web.data_dir(db_path)`
  is the directory of the app's own database; `""` is the working directory), under a name the extension picks
  (`Config.file`).  A flag overrides one: `app.errors.path = opts.errors_db` (an `?[]u8` field of the extension).
* **Order and failure.**  Extensions open in field order; one that fails closes those already open and returns its
  error.  The guard `open_extensions` returns closes all of them when dropped, in the same scope as the app.
* **Guards and authority** stay the extension's: its routes say `web.public(..)` or `web.Needing(web.OPERATOR, ..)`
  themselves, so `web.secure` neither opens nor closes them, and `web.route_table(ROUTES)` lists them.

## An installable app (PWA): the cached shell

A PWA's `index.html` names the client itself (`<script src="/_web/client.js" data-sw="/sw.js"></script>`, the
recommended pattern), and its service worker serves that shell from the cache, so the server never sees the page.
Two things keep the extensions loaded:

* **Online.**  When the page already references `/_web/client.js`, `web.spa` still adds the extensions' tags; it only
  leaves out the client's own.  The index's ETag includes a digest of what it adds.
* **From the cache.**  `/_web/client.js` ends with a loader carrying the extensions' tags (compiled from the app's
  state).  It adds each `<script src>` / `<link href>` the document lacks, with its attributes (`data-release`), in
  order, and does nothing for one that is already there, so a page that got the tags from the server loads nothing
  twice.  The client is revalidated, so a new extension reaches a shell cached before it.

Nothing to write in `index.html` for an extension.  If the page has no `</head>` the tags cannot be injected, and
the build warns (`C0006`); the loader still adds them in the browser.

## Writing an extension

An extension is a struct type that declares `pub const WEB_EXT: bool = true`.  A state field of such a type is
installed.  Everything else is optional and found by name at compile time (as std.http finds `HTTP_FAILURES`):

| Declares | Used by |
|---|---|
| `pub fn routes() R` (a route, or a tuple of routes) | `web.extensions(S)` |
| `pub const HEAD: []u8` or `pub fn head(comptime ctx: web.ExtContext) []u8` (HTML for `<head>`) | `web.spa`, `web.spa_with` |
| `pub fn open(self: &mut Self, env: &Env, dir: []u8) !void` | `web.open_extensions` |
| `pub fn close(self: &mut Self) void` | the guard, and an `open` that failed later |
| `HTTP_FAILURES` and `failed(..)`, `HTTP_OBSERVER`, ... | std.http, as for any state field |

What it owns lives in a `web.Slot(T)`: a free, defaulted handle to one heap-held `T` (a linear `Store`, say; `T`
needs `deinit(self: Self) void`, and holds owned data only, not borrowed slices).  Because a `Slot` is free and
defaulted, the app builds no value for the field.  Handlers read it through the state they are given: `S` is the
app's state, and the extension finds its own field by type (see `pkg/errors/src/serve.charmi`, `store_of`).  A trimmed
`errors.ExtWith`:

```charmi
pub fn ExtWith(comptime c: Config) type {
    struct {
        pub const WEB_EXT: bool = true
        pub fn head(comptime ctx: web.ExtContext) []u8 { client_with(c.client).head }
        pub slot: web.Slot(Store) = web.Slot(Store) {},
        pub path: ?[]u8 = None,
        pub fn routes() (..) { errors_routes() }
        pub fn open(self: &mut Self, env: &Env, dir: []u8) !void { ... }
        pub fn close(self: &mut Self) void { self.slot.close() }
    }
}
```

A test builds the state and adopts a store of its own (a manual clock, `:memory:`): `app.errors.adopt(env, store)?`.

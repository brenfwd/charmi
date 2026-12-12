# web_spa: an installable single-page app from one binary

A click counter on pkg/web: the page, its JavaScript and icon, the web-app manifest and service worker, a JSON API
and a live channel that pushes every new count to each open tab, all served by one static executable.  The front end
is embedded at compile time with `@embed_dir`, and its TypeScript types are generated from the server's.

```
cd examples/web_spa
charmi run                              # serve http://127.0.0.1:8080 until Ctrl-C; open it in two tabs
charmi run -- --check                   # serve on a free loopback port, request six paths, print what came back
charmi run -- --emit-ts web/src/api.ts  # regenerate the front end's types ("unchanged:" when current)
charmi test                             # web/src/api.ts matches the server's types
```

`--check` prints one line per request (`GET /api/count -> 200 application/json {"count":1,"label":"clicks"}`);
`/board/7` is a client-side route, so it gets the page; `/api/nope` is 404.

## Reading it

Everything is `src/main.charmi`, read top-down:

| piece | what it shows |
| --- | --- |
| `DIST`, `APP` | the built front end compiled into the binary; the installable-app manifest, built by chained calls |
| `Counter`, `API_TS` | one struct shared with the page: `web.typescript` writes its TypeScript at compile time |
| `App`, `count`, `click`, `events` | state shared by every request (an `Atomic` count, a `web.Live` channel) and three handlers |
| `ROUTES` | the API routes and `web.pwa(DIST, APP)`, which serves the page, its assets, the manifest and the worker |
| `main` | three modes from one argument: serve, self-test, write the types |
| `check`, `ask` | the server and a client on one fiber scheduler, stopped through a `Signal` channel |

`web/dist/` is the front end's build output as the binary embeds it (a hand-written bundle; no JavaScript toolchain
is needed to build the example), and `web/src/api.ts` is the generated type file the page's source imports.

The guide is pkg/web/docs/front-ends.md.

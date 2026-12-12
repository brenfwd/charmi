# notes: a notes service on std.rpc

`notesd` stores notes in SQLite and serves them over mTLS (the per-user dev CA: no certificates to make);
`notes` is its command-line client.  Both depend on `api`, the service declared once (`proto.Notes`).

```
cd examples/notes/notesd && charmi run -- --db notes.db &      # listening on 127.0.0.1:7878
cd ../notes && charmi build -o /tmp/notes                      # the client
/tmp/notes add buy milk --tag home                             # added 1
/tmp/notes ls --tag home; /tmp/notes done 1; /tmp/notes rm 1
```

The client is one `rpc.Client(Notes)` and one generated method per call:

```
var notes = rpc.dial(env, proto.Notes, "127.0.0.1:7878")?
let id = notes.add("buy milk", "home")?
for n in notes.list("home")? { show(n) }    // a list result: `rpc.Seq(Note)`, a view of the reply
notes.done(id)?
```

Read `api/src/proto.charmi` first (the whole contract in 40 lines), then `notesd/src/store.charmi` (the handlers)
and `notes/src/main.charmi` (the client).

| Piece | What it shows |
|---|---|
| `api/src/proto.charmi` | the service and its roles, `@rpc.requires(.Reader)` / `.Writer` on every method |
| `notesd/src/store.charmi` | handlers over `std.db.sqlite`; `list` pushes each row into an `rpc.SeqBuilder` as it is read; its `charmi test` runs the service in-process (`rpc.local`) |
| `notesd/src/main.charmi` | `@cli.app` settings layered flag > env (`NOTESD_LISTEN`, `NOTESD_DB`, ...) > `notesd.toml` (`--config FILE`, or found beside the binary or in `/etc/notesd/`) > default; `rpc.listen` + `rpc.serve` + `server.run`, one line each |
| `notes/src/main.charmi` | `std.cli` subcommands (`add TEXT... --tag T`, `ls [--tag]`, `show ID`, `done ID`, `rm ID`) and one error message per failure |

Roles: a peer's certificate names it (`spiffe://dev.local/user/UID` with the dev CA); `notesd --reader PEER` makes that
peer read-only (`notes add` then says so), every other peer reads and writes.  `--connections N` stops the server after
N connections (tests, scripts).  The dev CA is for development: a release build refuses it, and so does any address
other machines reach; bring your own PKI with `rpc.Mtls { cert_file, key_file, roots_file }`.

Tests: `tests/unit/test_notes_example.py` builds both programs with `--leak-check`, starts `notesd` on loopback with
a scratch dev CA and runs every command, the read-only peer and the option layering; `examples/check.py` builds both
(also `--static`) and runs the store's tests.

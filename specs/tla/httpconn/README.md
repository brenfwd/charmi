# std.http server connection lifecycle and shutdown

`HttpConn.tla`: `Server.run_with_task` (accept loop, `stop_all.seal`, join of every connection), `serve_conn` /
`serve_one` (keep-alive, pipelined requests answered in order) and a handler that streams until the stop.

| Action | Code |
|---|---|
| `Accept` | `fiber.select(Listener, stops)`, `fiber.spawn` (std/http/server.charmi:1066-1098) |
| `Accept` with `SpawnFails` | `wire.spawn_conn` fails, or `conns.reserve(1)` does: `TurnAway` (the fix) is `wire.turn_away`, 503; without it the old inline serve |
| `Seal`, `Joined` | `stop_all.seal()` (1103), the joins (1105-1113) |
| `ConnStart`, `Respond`, `StreamEnd` | `wait_request`, `exchange`, `Response.stream`/`fail` |

`MCHttpConn_spawn_ok` (460 states): no error; responses in order, shutdown ends (ShutdownEnds, deadlock).
`MCHttpConn_turn_away` (the code since the fix): spawn may fail; passes.
`MCHttpConn.pre-fix.cfg` (`TurnAway = FALSE`, `--cfg`; not run by default): deadlock: BUG `http-inline-serve-blocks-shutdown` (bugs.jsonl): an inline-served
streaming connection waits for a seal that only the blocked accept loop can do (needs a failed fiber spawn or
`try_push`, i.e. memory pressure).  Fixed; regression test std/http/server_test.charmi (`Options.spawn_limit`).
`FirstServed` (the zero-downtime fix): `serve_conn` reads a connection's first request even after the seal; `FirstAnswered`
holds.  `MCHttpConn.first-closed.cfg` (`FirstServed = FALSE`, expected red): before it, a connection accepted just
before SIGTERM was closed unanswered (a 502 behind the proxy during a socket-activated restart).
Run: `./x tla check specs/tla/httpconn/MCHttpConn.tla --workers 2 --heap 2g` (`--cfg specs/tla/httpconn/MCHttpConn.pre-fix.cfg` is expected red).

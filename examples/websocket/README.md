# A WebSocket chat room on `web.socket`

A chat room on pkg/web: `web.socket("/chat/{room}", chat)` answers the WebSocket handshake and runs `chat` on the
connection's fiber with a `web.Socket(Say, Heard)`; `web.Rooms(Heard, i64)` seats each socket in its room,
broadcasts every line to the room and keeps a line count as the room's state.  `Say` and `Heard` are std.wire
messages with `String` text, so a page that offers the `charmi.wire` subprotocol (the generated TypeScript client
does) gets binary frames and any other client JSON; the handler owns each decoded `Say`.

```
cd examples/websocket
charmi run      # the server on 127.0.0.1:0 and two raw clients: join, broadcast over wire and JSON, close
charmi test     # the TypeScript socket pair the page imports is generated from the server's types
```

`charmi run` prints each client's handshake status and every frame it receives; `ann` speaks std.wire, `bob` JSON.
The last frame is the server closing `ann` with code 1003 after a binary packet that is not a `Say`.

## Reading it

`src/main.charmi` has two halves.  The app is `Say`, `Joined`, `Line`, `Heard`, `App`, `chat` and `ROUTES`; start
at `chat`.  `API_TS` is the TypeScript a page imports, made at compile time from the same types.  The second half
(`Client`, `talk`, `run`) is a harness: a raw client that writes the handshake and frames by hand, and a scheduler
that runs the server and both clients as fibers, stopping the server through a `Signal` channel.

| piece | where |
| --- | --- |
| the route, the typed socket, `recv()` / `broadcast` | `chat`, `ROUTES` |
| rooms with per-room state | `App.rooms`, `seat.with_state` |
| binary std.wire frames beside JSON (`charmi.wire`), and a packet that is not a `Say` (1003) | `Client.show`, `talk` |
| the close handshake (1000) | the end of `talk` |
| a server and its clients on one scheduler | `run` |

The guide is pkg/web/docs/sockets.md.  The protocol itself (RFC 6455: the handshake, the frame codec on std.wire,
the session state machine) is `std.http.websocket`.

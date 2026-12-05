# A WebSocket chat room on `web.socket`

A chat room in four functions: `web.socket("/chat/{room}", chat)` answers the WebSocket handshake and runs `chat` on
the connection's fiber with a `web.Socket(Say, Heard)`; `web.Rooms(Heard, i64)` seats each socket in its room,
broadcasts every line to the room and keeps a line count as the room's state.  `Say` and `Heard` are std.wire
messages with `String` text, so a page that offers `charmi.wire` (the generated client) speaks binary frames and any
other client JSON; the handler owns each decoded `Say`.

```
cd examples/websocket && charmc run     # the server on 127.0.0.1 and two raw clients: join, broadcast over wire and JSON, close, an unknown packet
```

The guide is pkg/web/docs/sockets.md.  The protocol (RFC 6455: the handshake, the frame codec on std.wire, the
session state machine and its hostile-input and fuzz tests) is std.http.websocket; a raw-bytes server can use its
`Session` without std.http.

## What it shows

| piece | where |
| --- | --- |
| the route, the typed socket, `recv()` / `broadcast` | `chat`, `ROUTES` |
| rooms with per-room state | `App.rooms`, `seat.with_state` |
| binary std.wire frames beside JSON (`charmi.wire`), and a packet that is not a `Say` (1003) | `Client.show`, `talk` |
| the close handshake (1000) | the end of `talk` |
| the run: a server and its clients on one scheduler, each step waiting on the frame it expects | `run`, `Client` |

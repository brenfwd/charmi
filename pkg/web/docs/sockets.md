# WebSockets: `web.socket` and `web.Rooms`

A typed, two-way channel between a page and the server. It suits co-op lockstep battles, presence and chat:
small rooms (2 to 8 members) and messages at 5 to 60 Hz. For one-way state sync from server to page, `web.Live(T)`
(SSE) is simpler and resumes on its own.

```charmi
import std.http
import web

const Input = struct { tick: u32, keys: u8 }
const Event = enum { Joined(String), Tick(Turn), Left(String) }

const App = struct { rooms: web.Rooms(Event, Battle) }

fn play(app: &App, req: &http.Request, ws: &mut web.Socket(Input, Event)) !void {
    let who = web.tailscale_login(req) ?? return Err(http.HttpError.Unauthorized)
    defer var seat = app.rooms.join(ws, req.param("room") ?? "lobby")?
    defer let hello = Event.Joined(String.from(who)?)   // a message that owns a String is linear: bind it
    seat.broadcast(&hello)?
    while seat.recv()? is Some(input) {
        let turn = seat.with_state(fn |&input| (battle) { battle.apply(&input) })
        seat.broadcast(&Event.Tick(turn))?
    }
    defer let bye = Event.Left(String.from(who)?)
    seat.broadcast_others(&bye)?
    Ok()
}

const ROUTES = (web.socket("/ws/{room}", play), web.spa(DIST))

pub fn main(env: Env) !void {
    let app = App { rooms: web.Rooms(Event, Battle).init(env.allocator(), Battle.new)? }
    defer app.rooms.deinit()
    http.serve(&env, "127.0.0.1:8080", &app, ROUTES)
}
```

In the page, use the browser's `WebSocket` with JSON: `new WebSocket(`wss://${location.host}/ws/${room}`)`,
`ws.send(JSON.stringify(input))`, and `JSON.parse(e.data)` in `onmessage`. `web.typescript(&[Input, Event])`
generates the declarations for both types.

## The route

`web.socket(pattern, handler)` is a GET route. It checks the RFC 6455 handshake (`std.http.websocket.check_upgrade`:
400 if it is not one, 426 for a version other than 13), checks the origin, answers `101 Switching Protocols`, and
runs `handler` on the connection's own fiber. The handler gets:

- the upgrade request, so headers, `req.param`, `web.tailscale_login(req)` and cookies all work as in any handler;
- a `web.Socket(In, Out)`. The route reads the message types off the handler's signature.

When the handler returns, the socket closes with 1000 (1011 if the handler returned an error). The handler may also
call `ws.close(4000..4999)` itself.

`web.socket_with(pattern, handler, opts)` takes `web.SocketOptions`:

| field | default | meaning |
|---|---|---|
| `max_message` | 64 KiB | the largest message a client may send; a bigger one, or a single frame over it, closes the socket with 1009 |
| `ping_every` | 15 s | after this much silence the server pings; after another `ping_every` of silence the client is gone (1001) |
| `origins` | none | origins besides the server's own that may open the socket, such as `"https://moonbeam.example"` |

**Origin check.** A browser always sends `Origin` on a WebSocket. The socket opens only if that origin is the
server's own (its host matches the request's `Host`, as with every same-origin page and behind `tailscale serve`) or
is listed in `origins`. Anything else gets 403. A request with no `Origin` header (not a browser) is let in, so
authenticate it in the handler.

## `web.Socket(In, Out)`

| call | what it does |
|---|---|
| `ws.recv()? is Some(msg)` | the next message, decoded from JSON as an `In`. None once the socket is over: the client closed it or vanished, broke the protocol, sent JSON that is not an `In` (1007), or the server is stopping (1001) |
| `ws.send(&out)?` | sends `out` as one JSON text message. A closed socket accepts it and sends nothing |
| `ws.close(code)` | closes with `code` |
| `ws.close_code()` | the code the socket closed with (0 while it is open; 1006 if the connection dropped without a close) |

`recv` answers pings and closes as the protocol requires. It sends the keep-alive pings itself and wakes at once on a
server shutdown.

## `web.Rooms(Out, State)`

Named rooms of sockets. Each room has a `State` that the function given to `init` makes fresh each time the room opens (the
last one is disposed then, or at `rooms.deinit`).

| call | what it does |
|---|---|
| `web.Rooms(Out, State).init(alloc, fresh)` / `init_with(alloc, opts, fresh)` | `web.RoomOptions`: `max_rooms` (64), `max_members` (4), `send_queue` (256 KiB per member) |
| `rooms.join(ws, name)?` | seats the socket in room `name` and returns a `Seat`; fails with `RoomError.Full` past `max_members`, `TooManyRooms`, `Closed` |
| `seat.recv()` / `seat.send(&out)` | as the socket's, and also writes what the room queued for this member |
| `seat.broadcast(&out)?` / `seat.broadcast_others(&out)?` | encodes once and queues to every member (or every other member); returns how many it reached |
| `seat.with_state(fn \|..\| (state) { .. })` | runs the closure on the room's state under the rooms' lock and returns its result; keep it short |
| `seat.members()` | the number of members, this one included |
| `seat.leave()` | leaves (a `defer var seat = ..` does it); the last member out closes the room |
| `rooms.broadcast(name, &out)?`, `rooms.count(name)`, `rooms.shut()` | the same from outside any seat (a server task), presence counts, and the end of every seat |

**Backpressure.** A broadcast never waits on a slow client. Each member has its own queue of encoded frames, and only
that member's own fiber writes them to its socket. A member whose queue would grow past `send_queue` bytes (a client
that stopped reading) is dropped with 1008, and its `recv` returns None. Everyone else in the room keeps going.

A mistake in the types is caught at compile time, on the call: a handler with the wrong parameters, or rooms whose
`Out` is not the socket's, gets an error that says what to write instead.

## How it compares

- **Phoenix Channels** (`join`/`broadcast!`/`handle_in`). `seat.broadcast` and `rooms.join` follow its shape; topic
  and presence data are the app's own types, not stringly-typed events.
- **Go nhooyr/websocket** (`Accept`, `wsjson.Read/Write`, `CloseRead`). Like `ws.recv()`/`ws.send(&v)`, but the
  origin check, keep-alive and close are on by default rather than options to remember.
- **Bun.serve** (`websocket: { message, open, close }`, `ws.subscribe(topic)`, `server.publish`). Rooms are like
  Bun's topics, plus a bounded queue per member and a per-room state; the handler is one plain function per
  connection rather than a set of callbacks.

The protocol layer itself, which a raw-bytes server can use alone, is `std.http.websocket`: `Session` (the RFC 6455
state machine over bytes), `check_upgrade`, `accept_for` and the frame codec.

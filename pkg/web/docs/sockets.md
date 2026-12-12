# WebSockets: `web.socket` and `web.Rooms`

A typed, two-way channel between a page and the server: chat, presence, collaborative editing, live dashboards that
also take input.  For one-way state sync from server to page, `web.Live(T)` (SSE) is simpler and resumes on its own.

The server reads and writes in a plain loop; the page does the same with `for await`.  The message types are
declared once, in Charmi, and the page's types come from them.

```charmi
import std.http
import std.meta.text
import std.str.String
import web

pub const Say = struct { pub text: String }
pub const Said = struct { pub who: []u8, pub text: []u8 }
pub const ChatSocket = web.Socket(Say, Said)

// a room's state: the lines said in it
const App = struct { rooms: web.Rooms(Said, u64) }

fn chat(app: &App, req: &http.Request, ws: &mut ChatSocket) !void {
    let who = req.query("name") ?? "guest"
    defer var seat = app.rooms.join(ws, req.param("room") ?? "lobby")?
    seat.broadcast(&Said { who: who, text: "joined" })?
    while seat.recv()? is Some(say) {
        defer say.deinit()
        seat.with_state(fn (lines) { *lines +%= 1 })
        seat.broadcast(&Said { who: who, text: say.text.as_bytes() })?
    }
    seat.broadcast_others(&Said { who: who, text: "left" })?    // presence: the loop ended, the member leaves
    Ok()
}

const ROUTES = (web.socket("/chat/{room}", chat), web.spa(DIST))

/// The page's types: `Say`, `Said` and the pair `Chat` (`web.write_typescript(env, "web/src/api.ts", API_TS)`).
pub const API_TS = text.concat(web.typescript(&[Say, Said]), web.socket_typescript("Chat", ChatSocket))
```

```ts
import { Chat } from "./api";

const s = charmi.connect(Chat, "/chat/lobby?name=ann");   // or `connect` from web.CLIENT_TS with a bundler
s.onclose = ({ code, reason, reconnecting }) => status(code, reason, reconnecting);
s.send({ text: "hello" });                                // type-checked against `Say`
for await (const m of s) show(m.who, m.text);             // each `Said`; the loop ends when the socket does
```

The page never writes a message type or a codec: `web.typescript` declares `Say` and `Said` from the Charmi types,
`web.socket_typescript("Chat", ChatSocket)` generates the pair `Chat` (a `SocketPair<Say, Said>`, carrying the
std.wire codec when the types are std.wire messages, below), and `connect(Chat, url)` is typed by it.  A dropped
connection is dialled again with backoff (250 ms doubling to 30 s, with jitter); messages sent while
it is down are kept and go out once it is back.  A close the server or page meant (1000, a refused message
1003/1007/1008/1009, an app code 4000-4999) ends the loop for good.

## The route

`web.socket(pattern, handler)` is a GET route.  It checks the RFC 6455 handshake (`std.http.websocket.check_upgrade`:
400 if it is not one, 426 for a version other than 13), checks the origin, negotiates the codec and subprotocol,
answers `101 Switching Protocols`, and runs `handler` on the connection's own fiber.  The handler gets:

- the upgrade request: headers, `req.param`, `req.query`, cookies and the session work as in any handler;
- a `web.Socket(In, Out)`.  The route reads the message types off the handler's signature.

When the handler returns, the socket closes with 1000 (1011 if the handler returned an error).

**Authentication is the handler's job, before the first `recv`**: read the session cookie or a header from `req`,
and return `Err(http.HttpError.Unauthorized)` (the socket closes with 1011) or call `ws.close_with(4001, "sign in")`
and return.  No message is read before the handler runs.

`web.socket_with(pattern, handler, opts)` takes `web.SocketOptions`; every field has a default, so write only what
changes (`web.SocketOptions { max_message: 4096 }`):

| field | default | meaning |
|---|---|---|
| `max_message` | 64 KiB | the largest message a client may send; a bigger one closes the socket with 1009.  A bound on what one client can make the server hold; raise it for uploads |
| `ping_every` | 30 s | after this much silence the server pings; after another `ping_every` the client is gone (1001).  Inside the 60 s idle timeout of nginx (`proxy_read_timeout`) and of the AWS and Google Cloud load balancers, so no proxy cuts a quiet socket |
| `origins` | none | origins besides the server's own that may open the socket (`"https://app.example"`) |
| `protocols` | none | subprotocols the server speaks (`Sec-WebSocket-Protocol`), in its order of preference; the first one the client offers is chosen (`ws.protocol()`) |
| `max_age` | none | the longest a socket that `watch`es its session stays open; then it closes with 1008 `"session expired"` and the client reconnects with a fresh session |
| `codec` | `Codec.Auto` | `Auto`: JSON, or std.wire binary frames for a client that asks (below); `Json`; `Wire` (a compile error unless both types are std.wire messages) |

**Origin check.** A browser always sends `Origin` on a WebSocket.  The socket opens only if that origin is the
server's own (its host matches the request's `Host`, as with every same-origin page) or is listed in `origins`.
Anything else gets 403.  A request with no `Origin` header (not a browser) is let in, so authenticate it in the
handler.

## `web.Socket(In, Out)`

| call | what it does |
|---|---|
| `ws.recv()? is Some(msg)` | the next message as an `In`.  None once the socket is over: the client closed it or vanished, broke the protocol, sent what is not an `In` (1007; an unknown std.wire packet id 1003), or the server is stopping (1001) |
| `ws.send(&out)?` | sends `out` as one message.  A closed socket accepts it and sends nothing |
| `ws.close(code)` / `ws.close_with(code, reason)` | closes with `code` (4000-4999 are the app's own) and a reason the page sees as `CloseEvent.reason` (RFC 6455 section 7.4; cut to 123 bytes) |
| `ws.close_code()` | the code the socket closed with (0 while it is open; 1006 if the connection dropped without a close) |
| `ws.refusal()` | why the server closed on a std.wire message: the `wire.Error`, naming the message, field and byte offset, for the server's log |
| `ws.protocol()`, `ws.is_binary()` | the subprotocol chosen from `protocols`; whether the client gets std.wire frames |
| `ws.recv_bytes(&mut list)?`, `ws.send_text(bytes)?`, `ws.send_binary(bytes)?` | messages undecoded, for a protocol of your own beside the typed ones (`Some(true)`: it came as text) |

`recv` answers pings and closes as the protocol requires.  It sends the keep-alive pings itself and wakes at once on a
server shutdown.

## std.wire messages: binary frames

When `In` and `Out` are both std.wire messages (a `@wire.packet(id)` struct, or an enum whose every variant carries
one, as `wire.dispatch` reads), nothing changes in the handler:

```charmi
@wire.packet(1)
pub const Move = struct { pub x: i32, pub y: i32 }

@wire.packet(2)
pub const Moved = struct { pub who: u32, pub x: i32, pub y: i32 }

pub const Up = enum { Move(Move) }
pub const Down = enum { Moved(Moved) }

fn board(app: &App, req: &http.Request, ws: &mut web.Socket(Up, Down)) !void { .. }
```

A client that offers the `charmi.wire` subprotocol (`Sec-WebSocket-Protocol: charmi.wire`: the page's `connect`, a
native app, a Charmi client, a bot) gets binary frames in `web.WIRE` (little-endian, LEB128 varints; a message is its
packet id, then its fields, as `wire.encode_packet` writes it); any other client gets JSON in the same room.  The
codec follows std.wire's rules for versions: a packet id `In` has no variant for closes with 1003, a
malformed packet with 1007, and `ws.refusal()` says which field and byte.  Add messages under new packet ids and
fields with `@wire.since`, so an older client keeps working; std.compat locks a message's shape
(`wire.compat_shape`).  Text is a `String` field (`@wire.packet(1) pub const Say = struct { pub text: String }`): the
socket decodes it
as a copy in the request's allocator (`wire.decode_packet_owned`), as JSON does, so the handler owns each message,
keeps it across `recv`s and `send`s while it holds it.  An `In` with a `[]u8` view does not compile (B0001: the view
would borrow the socket's frame); use `String`.

**The page speaks it too, with no codec to write.**  `web.typescript(&[Up, Down])` sees that the types are std.wire
messages and generates their codec in `web.WIRE` from the same types and annotations (std.wire.typescript,
docs/std/18-binary-protocols.md): the declarations in std.wire's shapes and a value per message.
`web.socket_typescript("Board", web.Socket(Up, Down))` puts the codec in the pair, so `connect(Board, url)` offers
`charmi.wire`, sends each `Up` as one binary frame and reads each `Down` from one, and falls back to JSON if the
server did not choose `charmi.wire` (`Codec.Json`).  The shapes follow std.wire, not JSON: a 64-bit integer is a
`bigint` (exact, where JSON's `number` would round past 2^53), a `.Bytes` field a `Uint8Array`, a `.Str` field a
`string`, a dispatch enum `{ Move: Move }`.  A message the page's codec cannot read closes the socket with 1007, as
the server does.

```ts
import { Board } from "./api";

const s = charmi.connect(Board, "/board/1");   // binary charmi.wire frames
s.send({ Move: { x: 3, y: 4 } });
for await (const m of s) if ("Moved" in m) draw(m.Moved.who, m.Moved.x, m.Moved.y);
```

## `web.Rooms(Out, State)`

Named rooms of sockets.  Each room has a `State` that the function given to `init` makes fresh each time the room
opens (the last one is disposed then, or at `rooms.deinit`).  Rooms and member slots are made as members join and
reused after they leave; nothing is capped unless you cap it.

| call | what it does |
|---|---|
| `web.Rooms(Out, State).init(alloc, fresh)` / `init_with(alloc, opts, fresh)` | `web.RoomOptions`: `max_rooms` and `max_members` (None: no cap), `send_queue` (256 KiB per member, about a Linux socket's default send buffer) |
| `rooms.join(ws, name)?` | seats the socket in room `name` and returns a `Seat`; `RoomError.Full` past an explicit `max_members`, `TooManyRooms` past an explicit `max_rooms`, `Closed` after `shut` |
| `seat.recv()` / `seat.send(&out)` | as the socket's, and also writes what the room queued for this member |
| `seat.broadcast(&out)?` / `seat.broadcast_others(&out)?` | encodes once per codec in the room (not once per member) and queues it to every member (or every other member) |
| `seat.with_state(fn \|..\| (state) { .. })` | runs the closure on the room's state under the rooms' lock and returns its result; keep it short |
| `seat.members()` | the number of members, this one included |
| `seat.leave()` | leaves (a `defer var seat = ..` does it); the last member out closes the room |
| `rooms.broadcast(name, &out)?`, `rooms.count(name)`, `rooms.shut()`, `rooms.encodes()` | the same from outside any seat, presence counts, the end of every seat, and how many encodes broadcasts made |

**Presence** is the handler's own code, in order: a broadcast after `join` is the member arriving; the end of the
`recv` loop is the member leaving (it closed, vanished or was dropped), and a `broadcast_others` there tells the rest.
There are no callbacks to register.

**A capped room.** `init_with(alloc, web.RoomOptions { max_members: Some(8) }, fresh)`, and in the handler:

```charmi
defer var seat = match app.rooms.join(ws, room) {
    Ok(s) => s,
    Err(web.RoomError.Full) => {
        ws.close_with(4001, "room is full")
        return Ok()
    },
    Err(e) => return Err(e),
}
```

**Backpressure.** A broadcast never waits on a slow client.  Each member has its own queue of encoded frames, and only
that member's own fiber writes them to its socket.  A member whose queue would grow past `send_queue` bytes (a client
that stopped reading) is dropped with 1008, and its `recv` returns None.  Everyone else in the room keeps going.
Memory is bounded per member by `send_queue` and per server by `http.Options.max_connections`.

A mistake in the types is caught at compile time, on the call: a handler with the wrong parameters, rooms whose
`Out` is not the socket's, or `Codec.Wire` on types that are not std.wire messages gets an error that says what to
write instead.

## Behind a proxy

Behind `tailscale serve`, nginx or a load balancer the origin check still holds (the proxy passes `Host`), and
`ping_every` keeps a quiet connection inside the proxy's idle timeout.  Who the client is comes from the app's
`auth: web.Auth` chain (auth.md): a handler that takes the principal is identified before the upgrade (401 without
one) and keeps it for the connection's life:

```charmi
fn chat(app: &App, who: &web.Principal, req: &http.Request, ws: &mut ChatSocket) !void {
    ..  // who.id, who.name()
}
```

## How it compares

- **Phoenix Channels** (`join`/`broadcast!`/`handle_in`, Presence).  `seat.broadcast` and `rooms.join` follow its
  shape; topic and presence data are the app's own types, not stringly-typed events.  phoenix.js reconnects with
  backoff as `connect` does, but its messages are untyped.
- **Go nhooyr/websocket** (`Accept`, `wsjson.Read/Write`, `CloseRead`).  Like `ws.recv()`/`ws.send(&v)`, but the
  origin check, keep-alive and close are on by default rather than options to remember.
- **Bun.serve** (`websocket: { message, open, close }`, `ws.subscribe(topic)`, `server.publish`).  Rooms are like
  Bun's topics, plus a bounded queue per member and a per-room state; the handler is one plain function per
  connection rather than a set of callbacks.
- **tRPC subscriptions, socket.io typed events.**  The page's types are shared too, but written in TypeScript; here
  they come from the server's Charmi types, and a std.wire type gets binary frames with no change to the handler.

The protocol layer itself, which a raw-bytes server can use alone, is `std.http.websocket`: `Session` (the RFC 6455
state machine over bytes; `close_with` for a reason), `check_upgrade`, `accept_for` and the frame codec.

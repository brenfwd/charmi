# WebSocket auth (security)

`WsAuth.tla`: keep-alive HTTP requests on one connection, then a WebSocket upgrade whose handler checks the
session cookie once and reads messages until close.

| Spec action | Code |
|---|---|
| `Request(u)` | `std/http/server.charmi` `exchange` 1407-1446: a fresh `build_req`/`build_res` per request (1433-1434) |
| `Upgrade(u)` | `pkg/web/src/sockets.charmi` `SocketRoute.serve` 520-572 (the app's handler checks the cookie) |
| `Msg`, `MsgAfterClose` | `Socket.next` 341-377, `take_message` 395-435; `std/http/websocket.charmi` `process` 413-440 stops at `Phase.Closed` (419), which `close`/`abandon` set at once (683, 470) |
| `Expire(u)` | the session cookie's `exp` passing (`pkg/web/src/session.charmi` `decode_session` 251-279) |

| Model | Result |
|---|---|
| `WsAuth_bleed.cfg` | `NoAuthBleed` holds (136 states, depth 9): no auth context outlives its request |
| `WsAuth.reuse-bug.cfg` | fails by design (depth 3): what a per-connection auth cache would do |
| `WsAuth.expiry.cfg` | fails, depth 4: upgrade, cookie expires, message handled |

The expiry trace is a design limit, like `../rpc` revoke: the session is checked once at the upgrade and
`SocketRoute` cannot know the app's auth, so a socket outlives its cookie's `exp` (and a logout) until it closes.
Remote, low: needs a once-valid session.  A fix is policy: a max socket age option, or handlers re-checking.
No message is handled after close (Session.process breaks at Closed), so that target is clean.

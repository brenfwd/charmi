# WebSocket close handshake over TCP

`WsClose.tla`: `Session` (std/http/websocket.charmi: a close frame in either direction ends the session; input
after it is ignored; `send` is a no-op) in pkg/web/src/sockets.charmi, then the handler returns and `serve_conn`
closes the socket with `close(2)`.  Unread client bytes at that close make Linux send RST, dropping what the
client has not read.  Session logic itself is sound: close racing send and both sides closing are single-threaded
(`process` returns a data message before a later close frame, a pong goes out before the close).

`MCWsClose.pre-fix.cfg` (the code before the fix, `--cfg`; not run by default): CloseDelivered violated: BUG `http-close-rst-loses-final-response` (also the
HTTP early reject, `wire.reject` and `preflight_head` with a body).  `MCWsClose_linger` (drain then close) passes and is the code since the fix: `serve_conn` ends with
`wire.linger_close` (shutdown(Write), drain to EOF or 1 MiB / 2 s / the stop, close); regression test
std/http/server_test.charmi.
Run: `./x tla check specs/tla/wsclose/MCWsClose.tla --workers 2 --heap 2g` (the pre-fix config is expected red).

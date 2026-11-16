# WebSocket server on std.wire

A WebSocket (RFC 6455) echo server: the HTTP Upgrade handshake, then frames.  Phase 11z, item 3.

```
cd examples/websocket && charmc run     # a loopback session: handshake + frames in one write, fragments, lengths, errors
cd examples/websocket && charmc test    # the RFC example key, every length form, masking, fragments, close, hostile headers, fuzz
```

## What it shows

| piece | file | std.wire / std.pipe feature |
| --- | --- | --- |
| `Frame` | `src/ws/frame.charmi` | one custom codec for the whole frame: FIN / RSV / opcode bit fields in byte 0, MASK and a 7-bit length in byte 1, then a 16- or 64-bit big-endian length (`r.fixed(.., u16 / u64, .Big)`), the 4-byte key, the payload as a view (`r.take`); minimal-length and control-frame rules enforced in the codec |
| a cut frame is not an error | `Conn.frame` | `Error.Truncated` means "read more"; any other error closes with 1002 (1009 for a frame over the 1 MiB cap, refused from its header alone) |
| masking | `ws.frame.unmask_into` | XOR with `key[i % 4]` in the single pass that copies the payload out of the input buffer |
| the protocol switch | `src/ws/conn.charmi` | one buffer: the HTTP demo's `parse_head` reads the Upgrade request off its front, the 101 response is queued, and the same buffer (with the frames that arrived in the same read) becomes the frame decoder's input |
| `Sec-WebSocket-Accept` | `Conn.accept_for`, `src/ws/base64.charmi` | `std.crypto.legacy` and a small base64 (std has none yet) |
| fragmentation, control frames between fragments, close handshake, UTF-8 | `Conn` | ping answered with pong, close answered with close, 1000-1011 / 3000-4999 status codes validated |
| the run | `src/ws/server.charmi`, `src/main.charmi` | std.net on 127.0.0.1, one thread; every blocking call has its data already queued, so nothing waits for a time |

This package depends on the HTTP demo (`http = { path = "../http" }`, imported as `http.http.parse`): the handshake is an
HTTP request, parsed by the same bounded parser.

## What it leaves out

No extensions (RSV bits must be 0: no permessage-deflate), no subprotocols, no origin check, no client role, no ping
timers (nothing here reads a clock), the echo is the only behaviour, a message is buffered whole up to `max_message`.

## Findings against std.wire / std.pipe (docs/backlog.md "std.wire follow-ups")

* std.pipe's framer is `Framing` (a length prefix); a WebSocket frame's length is inside its header in three forms, so the
  frame cannot be a `pipe.Framed`, and the demo's `Conn` keeps its own buffer.  A framer *interface* (decode a whole
  frame from the front of the buffer, or "more") would let `Frame.wire_decode` be the framer and masking a frame layer.
* A protocol *switch* (HTTP to frames) is hand-written: `pipe.Switch` swaps a byte layer, not the framer.
* A custom codec cannot raise `Error.TooLong` (its `fault` helper is private), so `Frame` reports an over-size frame as
  `Invalid` with a positive length (negative values are the other reasons): std.wire should export the constructors.
* No bit-field wire kind: the first two bytes are decoded by hand with shifts and masks (as DNS's flag word).
* base64 comes from std.base64 (`ws.base64` keeps only the key-shape check).

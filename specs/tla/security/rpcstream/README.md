# std.rpc call ids, cancellation and late replies (security)

`RpcStream.tla`: one client connection, sequential calls (`Client.call` takes `&mut self`), a scope cancelling a
call while the server still answers it, and the next call reading the wire.

| Spec action | Code |
|---|---|
| `Call` | `std/rpc/client.charmi` 313-314 (`next_id +%= 1`), `exchange` 440-482, `send` 570-590 |
| `Cancel` | `read_matching_reply` 541-545 (`send_cancel_frame`, return) |
| `Serve`, `ServeCancelled` | the server answering, or dropping a request it saw cancelled |
| `Read` | `read_matching_reply` 552-555: a reply with another id is skipped |

| Model | Result |
|---|---|
| `RpcStream_safe.cfg` | `OwnReply`, `IdsUnique`, liveness `CallsFinish` hold (210 states, depth 13) |
| `RpcStream.no-id-check.cfg` | fails by design (depth 5): without the id filter a cancelled call's late reply goes to the next caller |

There are no multiplexed streams: one call is in flight per connection and ids are a u64 counter (no reuse in
practice).  An undecodable frame skips the filter (553) but then fails `decode_reply` as `Malformed`, not as
another call's answer.  Clean.

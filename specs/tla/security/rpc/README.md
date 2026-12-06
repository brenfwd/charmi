# std.rpc peer authentication (security)

`RpcPeer.tla` models how a server connection gets its identity and how calls are judged.

| Spec action | Code |
|---|---|
| `Accept`, `EarlyFrame`, `HandshakeOk` | `std/rpc/transport.charmi:383-420` `Listener.secure` (handshake on a `Budgeted` stream, `peer_identity` 425-434, `Conn.open` only after) |
| `HandshakeOk` roles | `std/rpc/server.charmi:775-798` `serve_accepted` (`roles_of` snapshot into `Peer`) |
| `Call(c)` | `server.charmi:802-898` `serve_conn`, `invoke` 1010-1047 (identity, then role) |
| `Revoke` | an operator removing a grant or revoking the client certificate |

| Model | Invariants | Result |
|---|---|---|
| `MCRpcPeer_auth.cfg` | `NoCallBeforeAuth`, `NoCrossConnAuth` | hold (834 states) |
| `MCRpcPeer_revoke.cfg` | `NoActionAfterRevoke` | holds (834 states) with `PeerCheck = TRUE` |
| `RpcPeer.unchecked.cfg` | `NoActionAfterRevoke` | fails by design: roles fixed at accept |

Fixed by lane sec-web (D-3555): `ServerOptions.peer_check` is asked before every call (`may_call` in
`serve_conn`) and `max_conn_age` bounds a connection; either closes it with `Error.Unauthenticated`.

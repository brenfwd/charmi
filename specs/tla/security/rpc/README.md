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
| `MCRpcPeer_auth.cfg` | `NoCallBeforeAuth`, `NoCrossConnAuth` | hold (1,802 states) |
| `MCRpcPeer_revoke.cfg` | `NoActionAfterRevoke` | **violated**, depth 5: accept, handshake, revoke, call succeeds |

The violation is a design limit, confirmed at `server.charmi:785-795`: roles and identity are
captured once per connection and the certificate is never re-checked, so a long-lived connection
keeps its authority after revocation or cert expiry until it closes.  Severity: needs a client that
was once authorized; low.  A fix is a policy (max connection age, or re-checking grants per call).

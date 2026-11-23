# Remote calls (std.rpc)

Spec: docs/std/20-remote-calls.md.  Code: `std/rpc.charmi`, `std/rpc/` (`scope.charmi`, `observe.charmi`,
`dev_ca.charmi`).

## The rule

A service is a struct of function types.  Comptime reflection derives everything else from it: the server's
dispatcher, the typed client, the wire envelope and the access policy.

```
pub const Kv = rpc.Service(struct {
    @rpc.requires(.Reader) @rpc.idempotent pub get: fn(key: []u8) KvError![]u8,
    @rpc.requires(.Writer) pub put: fn(key: []u8, value: []u8) KvError!u64,
    @rpc.public pub ping: fn() u64,
}, KvRole)

var server = rpc.serve(&env, Kv.bind(&mut store))?
var kv = rpc.local(&mut server)         // in-process; `rpc.dial(env, Kv, address)?` over a network
defer kv.deinit()
let v = kv.get("k1")?                   // a method per service method, checked like any call
```

- **Envelope.**  Four ordinary `std.wire` structs: `Call { id, method, deadline_ns, trace, body }`,
  `Reply { id, status: Ok | Err | Fault, body }`, `Fault { code, role }` and `Cancel { id }`.  `Ok` and `Err` carry
  the encoded result or the service's own error; `Fault` is the server's answer when the call never reached the
  handler (`Unauthenticated`, `PermissionDenied`, `NoSuchMethod`, `Malformed`, `DeadlineExceeded`, `Cancelled`).
  `deadline_ns` is relative (what the deadline has left), so two machines' clocks need not agree.  `trace` is a W3C
  trace context.
- **Generated methods.**  `rpc.Client(Svc)` has one method per service method, with the declared parameter and
  result types.  `Svc.bind(&mut impl)` checks the implementation at comptime and errors at the method's row.
- **One client type.**  `rpc.Client(Svc)` is keyed by the service.  The transport is chosen where the client is made
  (`rpc.local` or `rpc.dial`), so one function body takes either and a test against the in-process server covers
  the network client.  Every in-process call is still encoded to bytes and decoded, as a network call would be.
- **Interceptor order**: identity, then policy, then decode, then the handler.  `rpc.Auth(Role, level)` is the
  proof a handler holds that its role was checked; it has no public constructor.

## The scaling ladder

There is no enterprise API.  `rpc.serve` and `rpc.dial` take an options struct (`ServerOptions`, `ClientOptions`)
whose every field has a default.  Moving up a rung sets fields; the service declaration and every call site stay the
same.  Handlers change once, when the service first declares `roles:`.

| Rung | What you write | What you get |
|---|---|---|
| Hobby | `rpc.serve(&env, Kv.bind(&mut store))?` | mTLS on loopback with a generated per-user dev CA, 24 h leaves reissued before expiry, per-method counters and latency histograms kept by the server, one rate-limited log line per fault (service errors are not logged unless `log_app_errors`) |
| Small team | `listen:`, `security: rpc.mtls(.{ cert_file, key_file, roots_file })`, an observer | own PKI, a network address, metrics into a `std.metrics.Registry` (`MetricsObserver`) |
| Company, Google scale | further seams (peers, authn, policy, audit, quota, balancing, retry) | planned, not in `std/rpc.charmi` today |

Each seam is a comptime interface, so std's default and a package's implementation are interchangeable and a wrong
implementation is a compile error naming the missing method.  Option fields are seams or plain data.  Secure by
default is a property of the defaults, not of a mode: the zero-config rung already authenticates and encrypts.

## Transports and security

A connection is a byte stream (`Local`, `Tcp`, `Unix`) with a `std.pipe` stack on top: `security | framing`.
`Security` is "run a handshake over the stream, return a `Peer` and the sealed stack".  The envelope layer never
sees which was chosen.  A user-built stack is accepted wherever a `Security` is, provided it says it `seals`.
Addresses are `"local"`, `"127.0.0.1:7000"`, `"[::1]:0"` and `"unix:/path"`.

**mTLS is the default** on a network address: TLS 1.3 on aws-lc, no 0-RTT, ALPN `charmi-rpc/1`, a client
certificate required and verified.  The server names the peer by the leaf's SPIFFE id and SPKI digest.  With no
files, the per-user dev CA issues both leaves and each side trusts only that CA; that works on loopback only
(`NeedPeers` elsewhere) and is refused in a release build unless `allow_dev_ca_in_release`.
`insecure_plaintext()` is loopback and unix sockets only, and its peer is `Anonymous`, which only `@rpc.public`
methods answer.  `dev_ca.export` writes the CA certificate (never the key) for a second machine of the same user.

## Security invariants

Every rpc, auth and tls change is checked against these.  Each fails closed.

1. A network listener needs a sealing `Security`; plaintext is loopback or unix only.
2. Credentials travel only over sealed links (`serve` refuses a listener without a sealing `Security`:
   `NeedSecurity`, `PlaintextNotLoopback`).
3. A handler runs only after authentication and policy pass; a service with `roles:` whose method has no policy is
   a compile error.
4. A present but invalid credential is `Unauthenticated`; it never falls through to another scheme.
5. Roles come only from the role map; an unmapped principal holds none.
6. JWT: the key decides the algorithm; no `none`; `exp` required; exact `iss`.
7. A failing policy engine, key source or audit sink denies.
8. Revocation reaches live sessions: sessions have a maximum age, and short certificate lifetimes stand in for
   CRL/OCSP.
9. Limits apply before authentication (handshakes, pre-auth frame sizes, auth failures), never keyed by an
   unverified claim.
10. Secrets cannot be printed: logging a `NO_FORMAT` secret type is a compile error (`C0005`) whose help names
    `log.redact`; key files are created atomically with mode 0600.
11. Unknown servers are refused unless trust-on-first-use is written out.

Invariants 1-3 and 10 are enforced in `std/rpc.charmi` and `std/log.charmi` today (1 and 2 at run time by `serve`'s
security check, 3 and 10 at compile time).  Invariant 9 is partial: pre-authentication frame and handshake sizes
are capped (`Limits`), the rest is not.  4-8 and 11 (JWT, role maps, policy engines, audit, TOFU) have no code yet
and belong to planned auth slices.

## Deadlines and cancellation

A `Scope` (`std/rpc/scope.charmi`) carries a deadline and a cancel flag; it is refcounted and a call's context is
linear, so moving or dropping a parent never invalidates a child or a client.  A call's deadline is the caller's
scope deadline or `ClientOptions.timeout` (30 s by default; `None` for none).  Outbound calls from a handler inherit
deadline, cancellation and a child trace span from the ambient scope with no handler code.  When a client's scope
cancels or expires while waiting on a network reply, the client sends `Cancel { id }` and returns `Cancelled` or
`DeadlineExceeded` at once; the server's connection watcher cancels the handler's child scope on `Cancel` or EOF.
The clock is injected (`ServerOptions.clock`, `ClientOptions.clock`; `time.manual_clock()` in tests).

## List results

A method may return `[]T`.  The caller receives `rpc.Seq(T)` (`wire.Seq(PROTO, T, MAX_LIST)`): the reply decodes in
place, is validated once, is iterated with `.iter()` and is valid until the next call, like a `[]u8` result.  A
handler returns either its own `[]T`, or an `rpc.Seq(T)` from an `rpc.SeqBuilder(T)` it owns (`clear`, `push`,
`seq`) when the items view memory that is gone after the handler returns (a database row).  A list parameter is
`C0005` at the method row: a request decodes in place.

## Why

- One bar for hobby and enterprise: a weekend project and a company service use the same API, so code is never
  rewritten to grow.
- Insecure code should be the thing you have to write out.  Generated dev certs make the safe default also the
  zero-configuration one.
- TLS is what load balancers, meshes, SPIFFE and enterprise PKI speak, and aws-lc is audited; std owns no crypto.
- Treating transport and security as pipe stacks keeps the envelope independent of both, and lets tests use
  `Local` and a simulated stream under the same client.
- Comptime reflection means no IDL, no code generator and no stale stubs; errors point at the service's method row.
- Server allocation per item and client allocation are both avoided for lists, at the cost of `.iter()` over a
  slice.

## Alternatives rejected

- **Two client types** (one per bound server, one per service): code written for one could not take the other.
- **A transport type parameter** (`Client(Svc, T)`): splits the type again.
- **A separate enterprise API or mode**: rungs are option fields, not a different library.
- **Noise as the first-party default**: the earlier design, when std had no TLS; TLS now exists and is what the
  ecosystem speaks.  Noise remains a planned second `Security` for key-only meshes; no Noise code exists.
- **rustls or an external TLS build**: TLS and X.509 come from `std.crypto` (over aws-lc), as will JWT's
  algorithms when the planned JWT slice lands.
- **Owned `Vec<T>` list results** (tonic, Go `[]*T`): an allocation per item.
- **A scheme in the address** (`tcp://`): left for later.

## Consequences

- A service is declared once and used unchanged from tests to production; one test body can run against `local` and
  mTLS.
- A network call can fail in ways a local call cannot (`Transport(e)`), but both share one error enum, and an
  anonymous local peer is refused a non-public method exactly as a network one is.
- A `Client` is linear: `deinit` it, local or not.
- A list result is valid only until the next call on that client.
- The dev CA ties the hobby rung to one user's config directory; leaving loopback requires real identities.

## What would change the answer

- A security slice that cannot meet an invariant would change the default, never the invariant.
- If most callers hold list results across calls, `Seq` would need to own its memory.
- If a second security mechanism cannot be expressed as a pipe stack that yields a `Peer`, the `Security` seam
  needs a different shape.
- If `for x in seq` without `.iter()` lands in the language, the list API simplifies.

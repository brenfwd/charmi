# std.web: Web Push

This file holds the design of `std.web.push`; the front-end half (SPA, live channel, PWA) is the `web` package
(docs/design/std-web.md).

## Web Push

### Goal

A server written in Charmi sends a notification to a browser in a few lines, with no crypto written by the user and
none written in Charmi: RFC 8030 delivery, RFC 8291 aes128gcm payload encryption, RFC 8292 VAPID.

### API (std/web/push.charmi)

| Name | What |
|---|---|
| `VapidKeys` (linear, `NO_FORMAT`) | `generate(rng)`, `from_private_key(b64u)`, `from_pem(text)`; `private_key(alloc) SecretBytes`, `to_pem(alloc) SecretBytes`, `public_key(alloc) String` (the `applicationServerKey`), `authorization(alloc, endpoint, subject, expires) String` |
| `Subscription { endpoint, keys: SubscriptionKeys { p256dh, auth } }` | `PushSubscription.toJSON()`; `from_json(alloc, text)`; decodable inside the user's own std.json types |
| `Options { ttl_secs = 2419200, urgency = .Normal, topic = None, timeout = 30 s, allow = public_only }` | the `TTL`, `Urgency`, `Topic` headers; the addresses an endpoint may resolve to |
| `Sender` (linear) | `init(env, keys, subject)`, `init_client(env, keys, subject, client)`; `send(&sub, payload, opts = Options {}) PushError!Outcome`, `send_to(endpoint, &keys, payload, opts)`, `keys()` |
| `Notification { title, body, url, tag, icon }` (all `?[]u8`) | the payload the `web` package's PWA service worker shows; `to_json(alloc)` omits absent fields; `Sender.notify(&sub, &note, opts)` |
| `Outcome` | `Delivered(u16)` (2xx), `Gone(u16)` (404/410: delete the subscription), `Rejected(u16)`; `status()`, `of_status(u16)` |
| `request(alloc, rng, &vapid, subject, now_secs, endpoint, &keys, payload, opts) Request` | body and headers without the network; `Request.header(name)`, `Request.send(&client, endpoint, timeout)` |
| `encrypt(alloc, rng, &p256dh, &auth, payload)`, `encrypt_with(..)` | the RFC 8291 body alone; `encrypt_with` takes a fixed sender key and salt for test vectors |
| `PushError` | `PayloadTooLarge`, `InvalidSubscriptionKey`, `InvalidEndpoint`, `InvalidUrl`, `InvalidVapidKey`, `InvalidSubject`, `InvalidTopic`, `Fetch(..)`, `Crypto(..)`, `Rng(..)`, `OutOfMemory` |

### Decisions

- **Every primitive is aws-lc's.**  ECDH P-256 (`EcdhP256`), HKDF-SHA256 (`kdf.hkdf`, `hkdf_extract` + `Prk.expand`),
  AES-128-GCM (`aead.Key(.Aes128Gcm)`), ES256 with a raw `r || s` signature (`EcdsaP256.KeyPair.sign`,
  `Signature.to_fixed`).  std.crypto has all of it, including
  `EcdsaP256.KeyPair.to_secret()` (over `ec_core.scalar_of`: `EC_KEY_get0_private_key` + `BN_bn2bin_padded`), the
  raw scalar that the `web-push` tools store as the VAPID private key.
- **Unpadded base64url is std.base64's**, the `.UrlNoPad` alphabet (JWT, Push API keys), not a copy in each user.
  Subscription keys are read with trailing `=` tolerated, as some libraries store them.
- **std.json may build a std type that opts in.**  std.json refused every `std.*` struct (they have private fields);
  `Subscription` and `SubscriptionKeys` declare `pub const JSON_FIELDS_PUBLIC: bool = true`, which `json.derive`
  honours, so a user's `struct { pub sub: push.Subscription, pub mute: List(String) }` decodes.
- **The private key is never printed.**  `VapidKeys` is linear with `NO_FORMAT`; it leaves as `SecretBytes`
  (base64url scalar or PKCS#8 PEM).  Keys decoded from text are decoded on the stack and wiped.
- **A push service's answer is an `Outcome`, not an error**, so the 404/410 "delete this subscription" case is a
  match arm, not error spelunking.  Unreachable services (`Fetch`) are errors.
- **The payload shape is the PWA service worker's.**  `Notification` encodes exactly the JSON its generated service
  worker reads (`title`, `body`, `url`, `tag`, `icon`; absent ones omitted, not `null`), so the common case writes no
  JSON; `send` still takes raw bytes for a hand-written service worker.
- **One record, `MAX_PAYLOAD` = 3,993 bytes** (RFC 8291 section 4: the 4,096-byte body push services must accept).
- **Defaults as the reference libraries**: `TTL` four weeks, `Urgency: normal`, a 12-hour token.  The subject is
  checked to be `mailto:` or `https:` (Apple's service refuses others).
- **Layers**: `Sender.send` (common case) over `request` (no network: queues, other HTTP clients, tests) over
  `encrypt` / `authorization`.  `Sender.send_to` serves a subscription stored in the user's own type.

### Comparison

| | npm `web-push` | Rust `web-push` crate | `std.web.push` |
|---|---|---|---|
| keys | `generateVAPIDKeys()` returns both as base64url strings (private in plain memory) | `VapidSignatureBuilder::from_base64(private, ...)`, PEM | `VapidKeys.generate`, `from_private_key` (same text format), `from_pem`; private only as `SecretBytes` |
| subscription | plain JS object | `SubscriptionInfo::new(endpoint, p256dh, auth)` / serde | `Subscription.from_json`, std.json field |
| send | `sendNotification(sub, payload, {TTL, urgency, topic, vapidDetails})` | build `WebPushMessageBuilder`, set VAPID signature, `client.send(message)` | `sender.send(&sub, payload, Options {..})` |
| gone subscriptions | reject with `WebPushError`, check `statusCode` 404/410 | `Err(WebPushError::EndpointNotValid / NotFound)` | `Outcome.Gone(_)` arm |
| crypto | Node's OpenSSL | `ece` crate over OpenSSL | aws-lc, statically linked |
| no-network layer | `generateRequestDetails` | `WebPushMessage` | `request` + `Request.header` |

Charmi's common case is shorter than the Rust crate's (no builder, no separate signature step) and as short as npm's,
with the gone case as a match arm and the key material typed.

### Before / after

Without the module, an app carries its own unpadded base64url, an aes128gcm record writer and a VAPID signer (about
470 lines) and a `send_one` that builds headers and encrypts by hand (28 lines):

```
let keys = ece.ClientKeys.from_b64u(alloc, sub.keys.p256dh.as_bytes(), sub.keys.auth.as_bytes()).ok() ?? return 0
let body = ece.encrypt(alloc, self.env.random(), &keys, data).ok() ?? return 0
let auth = key.header(alloc, sub.endpoint.as_str(), vapid.subject(self.env), self.store.unix_now()).ok() ?? return 0
let headers = [("Authorization", auth.as_slice()), ("Content-Encoding", "aes128gcm"), ...]
let fetch = http.Fetch { method: "POST", headers: &headers, body: body.as_slice() }
match client.fetch(sub.endpoint.as_bytes(), fetch) { .. }
```

With it, all of that is deleted:

```
const OPTS = push.Options { ttl_secs: 86400, urgency: .High, timeout: Duration.from_secs(15) }
fn send_one(sender: &push.Sender, sub: &Subscription, data: []u8) u16 {
    match sender.send_to(sub.endpoint.as_bytes(), &sub.keys, data, OPTS) {
        Ok(outcome) => outcome.status(),
        Err(_) => 0,
    }
}
// the sender is made once: push.Sender.init_client(env, key, subject, client)
```

### Not covered

- Several records (payloads over 3,993 bytes): push services refuse them anyway.
- The older `aesgcm` content coding (draft-ietf-webpush-encryption-04): every current browser sends `aes128gcm`.
- Batching many subscriptions over one connection: `Sender` reuses its TLS configuration; connection reuse is
  std.http's.

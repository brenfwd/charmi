## Web Push: `std.web.push`

`import std.web.push` sends notifications from your server to a browser that subscribed with the Push API: RFC 8030
delivery, RFC 8291 payload encryption (aes128gcm: ECDH P-256, HKDF-SHA256, AES-128-GCM) and an RFC 8292 VAPID token
(an ES256 JWT).  Every primitive is aws-lc's, through `std.crypto`.

**Keys, once.**  The server has one VAPID key pair.  Its public half is the page's `applicationServerKey`; its
private half is a linear `VapidKeys` that is never printed and leaves only as `SecretBytes`.

```
let keys = push.VapidKeys.generate(env.random())?
defer let private_key = keys.private_key(alloc)?      // base64url scalar, the `web-push` CLI's format; keep it secret
defer let public_key = keys.public_key(alloc)?        // String: hand it to the page
```

`VapidKeys.from_private_key(text)` reads the base64url scalar back (`VAPID_PRIVATE_KEY` of the npm `web-push`
tool works unchanged); `from_pem` / `to_pem` use PKCS#8 PEM.

**The page** subscribes and posts `subscription.toJSON()` to you:

```js
const sub = await reg.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: PUBLIC_KEY})
await fetch("/subscribe", {method: "POST", body: JSON.stringify(sub)})
```

**Subscriptions** are `push.Subscription { endpoint, keys: SubscriptionKeys { p256dh, auth } }`, the shape of
`PushSubscription.toJSON()` (`expirationTime` is ignored).  `Subscription.from_json(alloc, text)` decodes one, and
it works as a field of your own std.json type.  Storing them is yours.

**Sending.**

```
let sender = push.Sender.init(&env, keys, "mailto:ops@example.com")?   // takes the keys; system TLS roots
defer sender.deinit()
match sender.send(&sub, "{\"title\":\"Build green\"}")? {
    push.Outcome.Gone(_) => store.forget(sub.endpoint.as_bytes()),      // 404 / 410: unsubscribed, delete it
    push.Outcome.Rejected(status) => log(status),                        // 400/403 bad token, 413, 429, 5xx
    push.Outcome.Delivered(_) => {},
}
```

**Notifications for std.web.pwa's service worker** are `push.Notification { title, body, url, tag, icon }` (all
optional, absent fields left out of the JSON): `sender.notify(&sub, &push.Notification { title: Some("Build 7"),
url: Some("/builds/7") })?`.  `send` takes any payload bytes for a service worker of your own.

`Options` sets the headers: `ttl_secs` (default 4 weeks, as the npm and Rust libraries), `urgency`
(`.VeryLow`, `.Low`, `.Normal`, `.High`), `topic` (a later message with the same topic replaces an undelivered
one; at most 32 base64url characters) and `timeout`:
`sender.send(&sub, payload, push.Options { urgency: .High, topic: Some("build") })`.

A subscription kept in a type of your own (with extra fields) is sent with
`sender.send_to(endpoint, &keys, payload, opts)`.  Another TLS root store: `Sender.init_client(&env, keys,
subject, http.Client.init_tls(&env, cfg))`.

**Layers.**  `push.request(alloc, rng, &keys, subject, now_secs, endpoint, &sub_keys, payload, opts)` builds the
encrypted body and the header values without sending (`Request.header(name)`, `Request.send(&client, endpoint,
timeout)`), for a queue or an HTTP client of your own; `push.encrypt(alloc, rng, &p256dh, &auth, payload)` is the
RFC 8291 body alone (at most `MAX_PAYLOAD` = 3,993 bytes); `keys.authorization(alloc, endpoint, subject, expires)`
the `vapid t=..., k=...` header alone.

Errors are `PushError`: `PayloadTooLarge`, `InvalidSubscriptionKey`, `InvalidEndpoint`, `InvalidVapidKey`, `InvalidSubject` (the
subject must be a `mailto:` or `https:` URL), `InvalidTopic`, `Fetch(..)` (the push service was not reached),
`Crypto(..)`, `Rng(..)`, `OutOfMemory`.  A push service's answer is never an error: it is the `Outcome`.


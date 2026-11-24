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
it works as a field of your own std.json type.  Storing them is yours.  `{:?}` of a subscription prints its
`endpoint` and `auth` as `..` (a type's `pub const REDACTED: [][]u8 = &["field"]` does this for any struct):
with both, anyone can push to that browser.

**The endpoint is attacker-supplied.**  The page POSTs the subscription, so its `endpoint` can name anything: the
cloud metadata address, a loopback service, the private network.  A server that POSTs there is a request forger,
and the answer (delivered or not) would map the internal network.  So a push goes only to an `https` endpoint on the
public internet: `push.check_endpoint` refuses plain `http`, user info, `localhost` and IP addresses outside
`Options.allow` (`http.Policy.public_only()` by default), and the send resolves the host once, checks every address
and connects to the one checked (no DNS rebinding).  A refused endpoint is `PushError.InvalidEndpoint`, never an
`Outcome`; `Subscription.from_json` refuses it already when the page sends it.  The whole send is bounded by
`Options.timeout` (connect, TLS and the answer, not each byte) and the answer's body by 16 KiB.  A test against a push
service on this machine widens the policy: `push.Options { allow: http.Policy.public_only().allow_loopback() }`.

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

An `Outcome` must be used: `sender.send(&sub, payload)?` as a statement is error T0908 ("this `push.Outcome` is
dropped, but a `push.Outcome` must be used"), whose help says what `Gone` and `Rejected` mean.  Dropped
outcomes are how dead subscriptions pile up and a bad key fails every send unseen.  `_ = sender.send(..)?` drops one
on purpose.  Any type opts in with `pub const MUST_USE: []u8 = "what dropping it loses"`, as Rust's `#[must_use]`.

Before (agentio's `push.webpush`, which keeps the status for its report, and a broadcast that forgets nothing):

```
for sub in subs.iter() { sender.send(sub, data)? }          // compiled: every Gone and Rejected lost
match sender.send_to(sub.endpoint.as_bytes(), &sub.keys, data, opts) {
    Ok(outcome) => outcome.status(),
    Err(_) => 0,                                            // also a metadata-address endpoint: a scan result
}
```

After: the loop is T0908 until it handles `Gone`; agentio's `send_to` is unchanged (it uses the outcome), and an
endpoint off the public internet is now `Err(InvalidEndpoint)` before any connection, so the `0` reveals nothing.
Its test push service on 127.0.0.1 passes `allow: http.Policy.public_only().allow_loopback()` in its `Options`.

**Notifications for std.web.pwa's service worker** are `push.Notification { title, body, url, tag, icon }` (all
optional, absent fields left out of the JSON): `sender.notify(&sub, &push.Notification { title: Some("Build 7"),
url: Some("/builds/7") })?`.  `url` is a path on the app's origin: another origin (`https://evil.example/`,
`//evil.example`, `/\evil.example`) is `PushError.InvalidUrl`, and the service worker opens the app's `/` for one
anyway, so a notification never opens a page it does not seem to come from.  `send` takes any payload bytes for a service worker of your own.

`Options` sets the headers: `ttl_secs` (default 4 weeks, as the npm and Rust libraries), `urgency`
(`.VeryLow`, `.Low`, `.Normal`, `.High`), `topic` (a later message with the same topic replaces an undelivered
one; at most 32 base64url characters), `timeout` (the whole send) and `allow` (where the push service may be):
`sender.send(&sub, payload, push.Options { urgency: .High, topic: Some("build") })`.

A subscription kept in a type of your own (with extra fields) is sent with
`sender.send_to(endpoint, &keys, payload, opts)`.  Another TLS root store: `Sender.init_client(&env, keys,
subject, http.Client.init_tls(&env, cfg))`.

**Layers.**  `push.request(alloc, rng, &keys, subject, now_secs, endpoint, &sub_keys, payload, opts)` builds the
encrypted body and the header values without sending (`Request.header(name)`, `Request.send(&client, endpoint,
opts)`, which checks the endpoint too), for a queue or an HTTP client of your own; `push.encrypt(alloc, rng, &p256dh, &auth, payload)` is the
RFC 8291 body alone (at most `MAX_PAYLOAD` = 3,993 bytes); `keys.authorization(alloc, endpoint, subject, expires)`
the `vapid t=..., k=...` header alone.

Errors are `PushError`: `PayloadTooLarge`, `InvalidSubscriptionKey`, `InvalidEndpoint` (not `https`, or off the
public internet), `InvalidUrl` (a notification `url` of another origin), `InvalidVapidKey`, `InvalidSubject` (the
subject must be a `mailto:` or `https:` URL), `InvalidTopic`, `Fetch(..)` (the push service was not reached),
`Crypto(..)`, `Rng(..)`, `OutOfMemory`.  A push service's answer is never an error: it is the `Outcome`.

**In the browser.**  An app with a bundler imports an ES module that std.web writes, as it writes `web.typescript`
(`web.write_client(&env, "web/src/lib/charmi.ts")?`; keep it current with `testing.expect(web.CLIENT_TS ==
@embed_file("../web/src/lib/charmi.ts"))?`): `import { push, type PushState } from "./lib/charmi"`.  A web.spa app gets
the same code as `window.charmi.push` from `/_web/client.js`, declared by `web.typescript(..)`.  The routes are the ones `push.routes(prefix, ..)` mounts
(default `/api/push`: `GET /key`, `POST` and `DELETE /subscribe`); every call takes an optional `prefix`.

```js
const state = await push.state()                 // "unsupported" | "needs-install" | "denied" | "off" | "on"
button.onclick = async () => setS(on ? await push.disable() : await push.enable())   // enable: from a click; both
                                                 // return the new state
```

`enable` is idempotent: a subscription made with another server key is dropped and made again.  `state` is `"on"` only
when the subscription uses the server's current key.  On iPhone and iPad, Safari allows Push only from a Home Screen
app: outside one `state()` is `"needs-install"` and `push.installHint()` is the text to show ("tap Share, then Add to
Home Screen"; `null` when not needed).  Keep the button hidden for `"unsupported"` and explain `"denied"` (the browser's settings).

**In your own service worker** (workbox, vite-plugin-pwa: `workbox: { importScripts: ["/_web/push-sw.js"] }`, and
`/^\/_web\//` in `navigateFallbackDenylist`), `importScripts("/_web/push-sw.js")` adds, with no fetch or precache
handler of its own, the handlers
`web.pwa`'s generated worker has (one copy): `push` shows a `push.Notification` (title, body, url, tag, icon, badge,
data), `notificationclick` focuses a window of the app on `url` or opens it (same-origin paths only), and
`pushsubscriptionchange` subscribes again and POSTs the new subscription to the prefix `enable` used.  The prefix is
kept in the `charmi-push` cache, which a worker must not delete on activate.


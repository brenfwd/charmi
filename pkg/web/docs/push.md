## Web Push: `web.Push` and `std.web.push`

`web.Push(A)` is Web Push for an app in one type: it keeps the server's VAPID key and every device's subscription
in the app's SQLite database, serves the routes a page subscribes through, and sends a notification to every
device of an *audience* (`A`: who a device belongs to: a login, a user id, a struct), deleting the devices a push
service says are gone.  Underneath is `std.web.push`: RFC 8030 delivery, RFC 8291 payload encryption and an RFC
8292 VAPID token, every primitive aws-lc's through `std.crypto`.

```
import std.http
import std.io
import web

// The server state: the hub is its field of type `web.Push(A)`, where the routes find it.
const App = struct {
    pub auth: web.Auth,                          // who is asking (auth.md)
    pub push: web.Push([]u8),                    // the audience: the principal's id

    pub fn deinit(self: Self) void {
        let App { auth: _, push } = self
        push.deinit()
    }
}

// `audience_of`: the audience of the request's principal (none: 401); None is 403.  `(app: &App, who)` also works.
fn audience(who: &web.Principal) ?[]u8 { Some(who.id) }

fn hello(req: &http.Request, res: &mut http.Response) !void {
    res.text("hello")
    Ok()
}

const ROUTES = (
    http.get("/hello", hello),
    web.Push([]u8).routes("/api/push", audience),   // four routes, in place
)

// Anywhere with the app: every device of `who`.
fn ready(app: &App, env: &Env, who: []u8) !void {
    let sent = app.push.notify(who, web.Notification { title: Some("Order ready"), url: Some("/orders/7") })?
    if sent.failed > 0 { _ = io.println(&mut env.stderr(), "{} devices not reached", sent.failed) }
    Ok()
}

pub fn main(env: Env) !void {
    defer env.finish()
    let app = App { push: web.Push([]u8).open(&env, "app.db", "mailto:push@example.com", web.PushOptions { create_tables: true })? }
    defer app.deinit()
    http.serve_with(&env, "127.0.0.1:8080", &app, ROUTES)
}
```

`app.db` here has no std.db.migrate plan, so the hub makes its tables (`create_tables`; with a plan, list
`web.PUSH_STEP` in it instead: "Tables and migrations" below).

**The routes** are the contract web's push client (`charmi.push.enable()`) uses:

| Route | Body | Answer |
|---|---|---|
| `GET {prefix}/key` | | `{"key": "<VAPID public key, base64url>"}` |
| `POST {prefix}/subscribe` | `PushSubscription.toJSON()` (at most 4 KiB) | 204; the device is kept for the caller's audience, moved to it if another had it |
| `DELETE {prefix}/subscribe` | `{"endpoint": ".."}` | 204; the caller's device is forgotten |
| `POST {prefix}/status` | `{"endpoint": ".."}` | `{"subscribed": true}` when that device is the caller's (what `state()` asks) |

`audience_of` returning None is 401.  It may take the server's state first, `fn login(app: &App, req:
&http.Request) ?[]u8`, to apply the app's own request checks (an allowed `Host`, a session).  The routes that change
or ask about a subscription answer 403 to a cross-site request: `Sec-Fetch-Site: cross-site` or `same-site`, or,
without that field, an `Origin` that is not the request's `Host` (no page of another site subscribes for a user).  A subscription whose endpoint no push may go to (plain `http`, loopback, the
private network, a metadata address: see "The endpoint is attacker-supplied" below) or whose keys are not a P-256
point and a 16-byte secret is 400, refused before it is stored.  The routes go in the route tuple as they are (a
route tuple may hold route tuples); they find the hub as the server state's field of type `web.Push(A)`, and a
state without one is a compile error that names the field to add.

**Audiences.**  An integer audience is stored as an SQLite INTEGER, `[]u8`, `String` or `Str` as TEXT, any other
type as its std.json text.  `hub.devices(&who)` counts a person's devices (a settings page); `hub.subscribe(&who,
&sub)` and `hub.unsubscribe(&who, endpoint)` are what the routes call, for a test or an import.

**Sending.**  `hub.notify(who, note)` sends to the audience's devices, `hub.notify_all(note)` to every device.
Eight devices are sent to at once (`PushOptions.concurrency`), each on a fiber of its own and within
`PushOptions.send.timeout` (15 s).  A push service answering 404 or 410, or an endpoint or keys no push can use,
deletes the device; a delivery stamps its `last_ok_at`; anything else (a timeout, a refused key, 413, 429, 5xx)
counts as failed and keeps it.  The result is `web.Sent { delivered, pruned, failed }`; dropping it is error T0908
(`failed` is how a push service outage or a bad key shows), `_ = ` drops it on purpose.

**Why a push failed.**  `{}` of a `Sent` says: `0 of 1 delivered; 1 failed: 403 BadJwtToken (the VAPID token was
refused: often a subject without a real domain, ..)`.  `sent.failures()` lists them as `Failure { status, reason,
count }` (at most four kinds; no endpoints in them): the status and the reason a push service gave in its JSON body
(Apple's `{"reason":".."}`, FCM's `{"error":{"status":".."}}`), a `FailureReason` such as `BadJwtToken`,
`Forbidden`, `TooManyRequests` or `Unreachable`.  `env.eprintln("push: {}", sent)` is the whole diagnostic.

**The subject** (`open`'s third argument) is the contact a push service sees: `mailto:push@example.com` or
`https://example.com`.  Apple's push service answers 403 BadJwtToken to a domain without a dot or on localhost or
`.local` (`mailto:me@localhost`), and every Apple device then fails: `open` refuses such a subject
(`PushError.Push(InvalidSubject)`), and a literal one is a compile error at the string.

**iOS checklist.**  Web Push on an iPhone or iPad needs: the page added to the Home Screen (a PWA with a manifest,
`web.pwa`), a user tap that calls `enable()` (the permission prompt needs a gesture), and a subject on a real domain.

`web.Notification { title, body, url, tag, icon, badge }` (all optional) is what web's service worker shows;
tapping it opens `url`.  Written as a literal in the call, it is checked at compile time:

```
hub.notify(who, web.Notification { url: Some("https://evil.example/") })?
//                                            ^^^^^^^^^^^^^^^^^^^^^^^ error[C0005]: a notification's `url` is a
//     path of the app's own origin (help: write a path such as "/inbox?id=7" ..)
```

and so are literal texts longer than one push carries (3,993 bytes).  A note held in a variable is checked when it
is sent (`PushError.Push(InvalidUrl)`, `Push(PayloadTooLarge)`).  `PushOptions.send` (a `push.Options`) sets each
message's `ttl_secs`, `urgency` and `topic`.

**Tables and migrations.**  The hub's tables are `_web_push_keys` and `_web_push_subscriptions(id, audience,
endpoint UNIQUE, p256dh, auth, created_at, last_ok_at)`, in the app's database file, so the app can join on them.
An app with a std.db.migrate plan owns its schema: list the hub's one step, and run the plan before `open`:

```
const SCHEMA = migrate.Plan {
    steps: &[Step.sql("tables", @embed_file("tables.sql")), web.PUSH_STEP],
    ..
}

test "the steps make the declared schema" {           // the drift test's declared side
    ..
    declared.exec(TABLES)?
    declared.exec(web.PUSH_SCHEMA)?                   // the hub's tables, as this std declares them
    migrate.compare_schemas(&mut migrated, &mut declared)?
}
```

`web.PUSH_STEP` always makes the current `web.PUSH_SCHEMA`; a later std that changes the hub's tables upgrades a
database made by an earlier one itself when the hub opens, so the plan never gets another step for the hub and the
app's own step numbers never move (a plan numbers its steps in `PRAGMA user_version`; tests compare with
`SCHEMA.version()`, not a number).  `open` never creates tables
under a plan: without them it is `PushError.TablesMissing`.  An app with no plan opens with
`web.PushOptions { create_tables: true }`.  The hub has its own connection to the file (WAL, a busy timeout,
foreign keys) and writes briefly: one statement per subscribe, one transaction per notify.

**Keys.**  The VAPID key is made on the first `open` and stored in `_web_push_keys`; every later open uses it, so
subscriptions stay valid across restarts.  To keep it out of the database, pass it from the program's settings:
`web.PushOptions { vapid_key: s.vapid_key }` with a `?cli.Secret` setting holding the base64url scalar (what
`web-push generate-vapid-keys` prints) or a PEM.

**Tests** need no network.  `web.PushTestService.run(&env, body)` serves an https push service on 127.0.0.1 on one
fiber and runs `body(&svc)` on another; `svc.options(true)` are hub options that trust its test root and allow
loopback (nothing else does).  `svc.device()` is a fresh browser: POST its `subscription` to the subscribe route;
`svc.received(&dev)` counts what reached it, `svc.last(alloc, &dev)` is the last decrypted payload, and
`svc.answer_gone(&dev)` makes the service answer 410 from then on, and `svc.answer_status(&dev, 403,
"{\"reason\":\"BadJwtToken\"}")` any status with a body (`Sent` then lists that failure).  `hub.subscribe_json(&who,
dev.subscription.as_bytes())` keeps a device in a test (it checks the endpoint with the hub's own policy, which
`svc.options(true)` opens to loopback; `push.Subscription.from_json` never allows it):

```
let done = web.PushTestService.run(&env, fn |&env| (svc: &web.PushTestService) !void {
    var app = App { push: web.Push([]u8).open(&env, ":memory:", "mailto:push@example.com", svc.options(true))? }
    defer app.deinit()
    let phone = svc.device()?
    defer phone.deinit()
    app.push.subscribe_json(&"ada", phone.subscription.as_bytes())?
    svc.answer_gone(&phone)
    let sent = app.push.notify("ada", web.Notification { title: Some("hi") })?
    testing.expect(sent.pruned == 1)?
    Ok()
})?
done?
```

tests/run/web_push_hub.charmi is the whole round trip: subscribe through the routes, notify, prune on 410,
unsubscribe, 401.

**Before and after** (agentio's `push/webpush.charmi`, 482 lines, and fridgie's forecast push, about 150): a key
file or row made on first use, a subscriptions file or table with its lock, subscribe / unsubscribe / key handlers
that decode and re-validate the subscription, a send loop matching every `Outcome`, and a second pass deleting the
gone devices.  After: the field, `open`, the routes line and `notify`; the app keeps only what is its own (muted
projects, a presence check, the message text).

## Under the hood: `std.web.push`

`import std.web.push` is the protocol without storage, for a store or a queue of your own.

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
let sender = push.Sender.init(&env, keys, "mailto:push@example.com")?   // takes the keys; system TLS roots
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

**Notifications for web.pwa's service worker** are `push.Notification { title, body, url, tag, icon }` (all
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
subject must be `mailto:push@example.com` or `https://example.com` on a domain with a dot, not localhost or `.local`:
Apple's push service answers 403 BadJwtToken otherwise; `push.check_subject` is the check), `InvalidTopic`, `Fetch(..)` (the push service was not reached),
`Crypto(..)`, `Rng(..)`, `OutOfMemory`.  A push service's answer is never an error: it is the `Outcome` (`Sender.send_answer` adds the `FailureReason`).

**In the browser.**  An app with a bundler imports an ES module that web writes, as it writes `web.typescript`
(`web.write_types(&env, "web/src/lib/api.ts", API_TS)?` writes the types and the client, `charmi.ts`, beside them;
`web.write_client(&env, path)?` writes only the client; keep it current with `testing.expect(web.CLIENT_TS ==
@embed_file("../web/src/lib/charmi.ts"))?`): `import { live, push, type PushState } from "./lib/charmi"` (`live(url, onMessage, onResync)` is `charmi.live` as a module function, for a `web.Live` stream).  A web.spa app gets
the same code as `window.charmi.push` from `/_web/client.js`, declared by `web.typescript(..)`.  The routes are the ones `web.Push(A).routes(prefix, ..)`
mounts (default `/api/push`: `GET /key`, `POST` and `DELETE /subscribe`, `POST /status`); every call takes an
optional `prefix`.

```js
const state = await push.state()                 // "unsupported" | "needs-install" | "denied" | "off" | "on"
button.onclick = async () => setS(on ? await push.disable() : await push.enable())   // enable: from a click; both
                                                 // return the new state
```

`enable` is idempotent: a subscription made with another server key is dropped and made again.  `state` is `"on"` only
when the server holds this browser's endpoint for the user asking (`POST /status`) and the subscription uses the
server's current key; a missing or failing status route is `"off"`.  On iPhone and iPad, Safari allows Push only from a Home Screen
app: outside one `state()` is `"needs-install"` and `push.installHint()` is the text to show ("tap Share, then Add to
Home Screen"; `null` when not needed).  Keep the button hidden for `"unsupported"` and explain `"denied"` (the browser's settings).

**In your own service worker** (workbox, vite-plugin-pwa: `workbox: { importScripts: ["/_web/push-sw.js"] }`, and
`/^\/_web\//` in `navigateFallbackDenylist`), `importScripts("/_web/push-sw.js")` adds, with no fetch or precache
handler of its own, the handlers
`web.pwa`'s generated worker has (one copy): `push` shows a `push.Notification` (title, body, url, tag, icon, badge,
data), `notificationclick` focuses a window of the app on `url` or opens it (same-origin paths only), and
`pushsubscriptionchange` subscribes again and POSTs the new subscription to the prefix `enable` used.  The prefix is
kept in the `charmi-push` cache, which a worker must not delete on activate.


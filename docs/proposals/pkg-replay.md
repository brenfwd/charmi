# replay: session replay for `web` apps

> **Status: proposal.** Nothing in this document is implemented.

**Installation is a web extension.**  The `replay` package is a `web` extension (pkg/web/docs/extensions.md), not a
set of calls the app wires: `pub mut replay: replay.Ext = replay.Ext {}` in the app's state is the whole install (the
recorder script as its `HEAD`, the ingest and playback routes from `routes()`, `replay.db` opened in `open(env, dir)`
beside the app's database and closed in `close()`; settings as `replay.ExtWith(replay.Config { .. })`), the way
`pkg/errors` installs.

**Decisions** that shape the rest:

1. Vendor rrweb (MIT, one pinned 2.x tag), after `pkg/errors`.
2. A separate `replay.db`, not the app's file.
3. Retention 30 days / 1 GiB by default, configurable.
4. `DNT` and `Sec-GPC: 1` turn recording off by default.
5. Error reporting is `pkg/errors`, its own package (`errors = "toolchain"`, installed by the state field
   `pub mut errors: errors.Ext`); replay depends on it instead of owning an error reporter.  Replay links to it
   through the visit id: the browser script sets `X-Charmi-Session` on every same-origin fetch and sends the same
   id in each batch (`charmi.errors.session`); a server failure records the header, so a replay recorded under
   that id shows its errors and an error's page can link to the replay.  Replay reads errors by session from the
   errors database; it never writes them.

## Goal

A first-party package (`replay = "toolchain"`, like `web`) that records what a user saw and did in a
pkg/web PWA, stores it on the app's own server, and plays it back on an admin page, with Sentry Session Replay's
behaviour as the model and privacy on by default.  Not a std module: it is app-layer, and it ships JavaScript.

## 1. How Sentry Session Replay works (what replay mirrors)

* **Recorder**: rrweb.  One full DOM snapshot (a serialized node tree with ids), then incremental events:
  `MutationObserver` batches (adds/removes/attributes/text), input values, scroll, mouse move/click/touch,
  viewport resize, media play/pause, stylesheet rule changes, optional canvas (off by default, costly).
  Periodic full snapshots ("checkouts") bound the replay cost of seeking.
* **Modes**: `session` (record and upload continuously, `replaysSessionSampleRate`) and `buffer` (keep the last
  ~60 s in memory; on an error, sampled by `replaysOnErrorSampleRate`, flush the buffer and switch to session
  mode).  Sampling is decided once per session.  Sessions end after 15 min idle or 60 min total.
* **Privacy defaults** (v8): `maskAllText: true`, `maskAllInputs: true`, `blockAllMedia: true`; selectors and
  classes `block` (replaced by a same-size placeholder), `mask` (text to `*`), `ignore` (input events dropped),
  `unmask`/`unblock` opt-outs.  Scrubbing happens in the browser, before anything leaves it.
* **Upload**: segments (every ~5 s, or at 100 kB), compressed in a Web Worker (deflate, `fflate`), sent to the
  envelope endpoint with a `replay_event` (urls, error ids, trace ids, segment id) plus `replay_recording`.
* **Network details**: method/url/status/size by default; headers and bodies only for `networkDetailAllowUrls`.
* **Linking**: error events carry `replay_id`; the replay carries `error_ids` and `trace_ids`.  Console and
  navigation breadcrumbs are interleaved in the player timeline.
* **Player**: rrweb's `Replayer` rebuilds the DOM in a sandboxed iframe; Sentry wraps it in its own UI.
  Retention follows the plan (90 days typical).

Licenses (verify the pinned tag's LICENSE file at vendoring; the allowlist is `tools/third_party_licenses.py`):
rrweb, rrweb-snapshot, rrweb-player: MIT.  `@sentry-internal/replay`: MIT.  fflate: MIT.
Size: rrweb's record bundle is ~40-50 kB gzip (with its packer and plugins more); Sentry's replay integration is
~50-60 kB gzip on top of the SDK; the player is ~80 kB gzip and is admin-only.

## 2. Recommendation: vendor rrweb (recorder and player), pinned, behind our own small shim

Vendor `rrweb` record + replay (one pinned 2.x tag) under the package's `web/vendor/`, MIT text alongside, built into
one minified script at package build time (no npm at app build time: the minified files are checked in with
their source tag and a hash, refreshed by `./x deps`).  Write our own shim (~300 lines TS) for sampling,
buffering, privacy config, IndexedDB queue and upload; do not vendor `@sentry/*`.

Why not a Charmi-native recorder (Charmi to wasm, or hand-written JS):

| | vendor rrweb | native recorder |
|---|---|---|
| size (page) | ~45 kB gzip, loaded lazily after first paint | maybe 15-20 kB for a fidelity subset |
| fidelity | shadow DOM, iframes, CSS rules, fonts, inputs, canvas | months to reach; every gap is a broken replay |
| maintenance | upstream, used by Sentry/PostHog/OpenReplay/Highlight | ours forever, tracks browser changes |
| security | a DOM serializer is an XSS and leak surface: masking must happen before serialization, and the player must never run recorded script.  rrweb's masking hooks and sandboxed Replayer are well exercised; ours would not be | same risks, less tested |
| player compat | free | write a player too |

The bundle size is the cost; it is paid only by sampled sessions (the shim, ~3 kB, decides and then imports the
recorder) and is cached by the service worker.  Revisit native only if rrweb goes unmaintained.

## 3. Package surface

The package is installed by its extension field (above); its settings are `replay.Config`:

```charmi
const REPLAY = replay.Config {
    sample: 0.1,        // sessions recorded continuously
    on_error: 1.0,      // sessions buffered, uploaded when an error happens
}
// in the app's state: pub mut replay: replay.ExtWith(REPLAY) = replay.ExtWith(REPLAY) {}
```

* The extension's `HEAD` injects into `index.html` a `<script type="module" src="/_replay/r.js">` with the config as
  JSON, and adds `/_replay/` to the SW's never-cache list plus a `sw-extra` handler for the offline queue (§6).
* `replay.Ext.routes()` mounts: `POST /_replay/segments` (ingest), `GET /_replay/r.js`, `/_replay/` (list),
  `/_replay/{id}` (player), `/_replay/{id}/segments` (data).  Player routes require `cfg.viewer` (§4).
* Config fields with defaults: `sample = 0.0`, `on_error = 0.0` (off unless asked), `buffer_seconds = 60`,
  `idle_minutes = 15`, `max_minutes = 60`, `mask = .All`, `block_media = true`, `unmask: []selector`,
  `block: []selector`, `ignore: []selector`, `network = .Summary` (`.Off | .Summary | .Details(allow_urls)`),
  `console = true`, `consent = .Implied` (`.Implied | .Required`), `viewer = .Operators`.
  No number of one application becomes a default.
* JS API (`window.charmi.replay`): `start()`, `stop()`, `consent(bool)`, `tag(key, value)`, `id()`,
  `capture_error(err)`; events `charmi:replay-started`.

## 4. Privacy and security by default

* Browser side, before serialization: all text masked (`*`, same length to keep layout), all inputs masked,
  images/video/audio/canvas/iframes blocked (placeholder box).  Never captured even with `unmask`:
  `input[type=password]`, `autocomplete` values `cc-*`, `current-password`, `new-password`, `one-time-code`,
  and anything under `[data-replay-block]`.  `unmask` is per selector, opt-in, and the docs show it on chrome
  (nav, buttons), not content.
* Consent: `.Required` records nothing until `charmi.replay.consent(true)`; the choice is stored per origin.
  `DNT`/`Sec-GPC: 1` turn recording off unless the app overrides in config (documented).
* URLs: query strings dropped by default (`keep_query = false`); network capture records method, path template
  if known, status, sizes and timing; headers/bodies only for `allow_urls`, with `Authorization`, `Cookie`,
  `Set-Cookie` always stripped.
* Server side: a scrubber pass on ingest re-checks event JSON for e-mail, card (Luhn), token-shaped strings and
  rejects or masks them; it is a backstop, not the primary control.
* Player authz: `viewer = .Operators` uses the app's `web.Auth` chain and an operator capability (the same
  mechanism as `web.Ops`); `.Principal(fn)` for apps with their own rule.  Every view is audit-logged
  (who, which replay, when).  The player renders in a sandboxed iframe (`sandbox` without `allow-scripts` for the
  rebuilt document), CSP `script-src 'self'`, and the rebuilt DOM never loads remote URLs (blocked media means
  none are recorded).
* CSRF: ingest is a cross-cutting POST.  pkg/web's CSRF default (sec-csrf, `std/http/options.charmi`) applies;
  the shim sends the token header pkg/web's client already sends; `sendBeacon` on page hide cannot set headers,
  so the beacon path carries the token in the body and the route checks Origin plus the token.
* DoS: per segment 256 kB compressed / 4 MB inflated (inflate with a hard output cap: zip-bomb guard), per
  session 50 MB and 2 h, per principal/IP token bucket (e.g. 1 segment/s, burst 20), global disk cap
  (`Retention.max_bytes`) with oldest-first eviction, malformed JSON rejected before storage.  All configurable.

## 5. Error linkage

Error reporting is `pkg/errors` (decision 5); replay adds the link between a recording and its errors:

* Browser: `pkg/errors`' script hooks `window.onerror`, `unhandledrejection`, `console.error` and failed `fetch`
  (5xx); when `on_error > 0` an error flushes the replay's ring buffer and switches the session to continuous mode.
  The session id both share is `charmi.errors.session`.
* Server: requests carry `X-Charmi-Session: <id>` (set by the script on same-origin fetches); `pkg/errors` records
  it with a server failure, so a 500 links to the replay and the replay timeline shows the 500.
* Tracing: if OpenTelemetry tracing lands, map the session id to its trace id; out of scope.

## 6. PWA specifics

* Offline: segments go to an IndexedDB queue (`charmi-replay`, capped at 5 MB, oldest dropped) before upload;
  the SW (via the injected `sw-extra` handler) drains it on `online`, on `sync` (Background Sync where
  supported) and at the next page load.  Recording continues offline.
* SW navigations: a full-page navigation ends the segment and starts a new one under the same session id
  (stored in `sessionStorage` + IndexedDB with an expiry), with a fresh full snapshot.  SW update reloads
  (`charmi:update-ready`) are marked in the timeline.
* Multi-tab: a session is per tab (Sentry does the same); tabs of one browser share a `client_id` so the list
  page groups them.  Sampling is per tab session, decided once.
* Installed-app context: display mode, viewport, `visibilitychange` (backgrounded) and online/offline appear as
  custom events in the timeline.

## 7. Data model and wire format

Events are rrweb's JSON events (types FullSnapshot 2, IncrementalSnapshot 3, Meta 4, Custom 5, Plugin 6), so
the vendored player reads them unchanged; our additions are Custom events (`error`, `net`, `console`, `nav`,
`sw`).

Segment upload: `POST /_replay/segments`, body gzip (browser `CompressionStream('gzip')`, no JS compressor),
header JSON line then events:

```
{"v":1,"replay":"<uuid>","seq":17,"client":"<uuid>","start":ts,"end":ts,"url":"/recipes","mode":"session"}
[...rrweb events...]
```

Idempotent on `(replay, seq)`.  Server stores the compressed bytes as received after validating them (inflate
with cap, parse, scrub), so storage costs one inflate and no recompression.  Uses std.compress (gzip/inflate);
no zstd needed (none is vendored; not worth adding for this).

SQLite tables (std.db ORM, in the app's db or a separate file by option):

* `replay(id, client_id, principal, started, ended, duration_ms, url_first, segments, bytes, errored, mode,
  user_agent_family)`
* `replay_segment(replay_id, seq, start, end, bytes, body BLOB)`
* `replay_error(replay_id, at, message, stack, url)`; `replay_view(replay_id, viewer, at)` (audit).

Sizes (rrweb public figures and Sentry docs; to be measured on a real application): a typical app session is
~20-100 kB/min compressed, a mostly idle PWA much less; the full snapshot dominates the first segment
(50-300 kB raw, 5-10x smaller gzipped).  Masked text compresses better.  Retention default 30 days and 1 GiB.

## 8. Comparison

| | Sentry | PostHog | LogRocket | OpenReplay | replay |
|---|---|---|---|---|---|
| recorder | rrweb | rrweb | own | own (tracker) | rrweb |
| hosting | SaaS / self-host heavy | SaaS / self-host (ClickHouse) | SaaS | self-host | in the app, SQLite |
| on-error buffer | yes | no (triggers) | no | no | yes |
| default privacy | mask all | inputs only | inputs | inputs, text opt | mask all + block media |
| extras | errors, traces, perf | analytics, flags | redux, perf | devtools, assist | errors, net, console |

Copy: Sentry's default-deny privacy, buffer-on-error, sampling, segments; PostHog's console/network timeline.
Skip: heatmaps, funnels, analytics, cross-app search, live co-browsing (OpenReplay assist), canvas recording
(opt-in later), mobile-native SDKs, hosted multi-tenant storage.

## 9. Order of work

1. **Recorder, ingest, storage**: the package skeleton (`charmi.toml`, README, docs), vendored rrweb record with
   its license entry, a shim with sampling, masking and buffer, an ingest route with limits and scrubber, store and
   retention, an end-to-end test (a headless page records, the server stores).
2. **Player**: vendored rrweb replay, list and player pages, authz, audit log, sandbox and CSP tests.
3. **Error linkage**: the session header and the link between a replay and `pkg/errors`' records.
4. **PWA offline**: IndexedDB queue, SW drain, navigation segments, multi-tab grouping.

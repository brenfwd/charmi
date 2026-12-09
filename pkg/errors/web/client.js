// charmi errors: the browser half of the `errors` package.  Served at /_errors/client.js; configured by data-*
// attributes of its own <script> tag (written by `errors.client(..)`).  It captures what the page did not catch:
// `window.onerror`, `unhandledrejection`, failed `fetch`es and `console.error` (as breadcrumbs), keeps the last
// few events of the visit, and posts them in batches to the server.  It never throws into the page.
//
//   window.charmi.errors.capture(err)         report an error you caught
//   window.charmi.errors.crumb(kind, message) add a breadcrumb of your own
//   window.charmi.errors.session              this visit's id (also sent as `X-Charmi-Session` on same-origin fetches)
//
// data-endpoint   where to post (default /_errors/report)
// data-release    the build, stored with each error
// data-crumbs     breadcrumbs kept (default 30)
// data-delay      ms to wait for more errors before sending (default 1000)
// data-max-batch  errors per post (default 10)
// data-max-page   errors sent per page load, so a loop cannot flood the server (default 20)
(function (root) {
  "use strict";

  var SESSION_HEADER = "X-Charmi-Session";
  var SESSION_KEY = "charmi-session";
  var CLIP = 1000; // characters of a message or crumb sent

  function install(w, script) {
    if (w.charmi && w.charmi.errors) return w.charmi.errors; // idempotent: a second tag does nothing
    var data = (script && script.dataset) || {};
    var cfg = {
      endpoint: data.endpoint || "/_errors/report",
      release: data.release || "",
      crumbs: int(data.crumbs, 30),
      delay: int(data.delay, 1000),
      maxBatch: int(data.maxBatch, 10),
      maxPage: int(data.maxPage, 20),
    };
    var session = visitId(w);
    var ring = [];
    var queue = [];
    var sent = 0;
    var timer = null;

    function crumb(kind, message) {
      ring.push({ t: Date.now(), kind: clip(String(kind), 32), message: clip(String(message), 256) });
      if (ring.length > cfg.crumbs) ring.shift();
    }

    function report(kind, err, fallbackMessage) {
      try {
        if (sent + queue.length >= cfg.maxPage) return;
        var message = err && err.message ? String(err.message) : String(fallbackMessage || err);
        var name = err && err.name && message.indexOf(err.name) !== 0 ? err.name + ": " : "";
        queue.push({
          kind: kind,
          message: clip(name + message, CLIP),
          stack: err && err.stack ? clip(String(err.stack), 8192) : null,
          url: String(w.location && w.location.href),
          crumbs: ring.slice(),
        });
        if (queue.length >= cfg.maxBatch) flush(false);
        else if (!timer) timer = w.setTimeout(function () { flush(false); }, cfg.delay);
      } catch (e) { /* the reporter never throws into the page */ }
    }

    // Sends what is queued: a `fetch` (kept alive across unload), or `sendBeacon` when the page is going away.
    function flush(leaving) {
      if (timer) { w.clearTimeout(timer); timer = null; }
      if (queue.length === 0) return;
      var reports = queue.splice(0, queue.length);
      sent += reports.length;
      var body = JSON.stringify({ release: cfg.release || null, session: session, reports: reports });
      try {
        // text/plain: a beacon with a JSON type is a CORS-preflighted request; the server reads the body as JSON.
        if (leaving && w.navigator && w.navigator.sendBeacon) {
          if (w.navigator.sendBeacon(cfg.endpoint, new w.Blob([body], { type: "text/plain" }))) return;
        }
        var p = w.fetch(cfg.endpoint, {
          method: "POST",
          body: body,
          keepalive: true,
          credentials: "same-origin",
          headers: { "Content-Type": "text/plain" },
          [NO_CAPTURE]: true,
        });
        if (p && p.catch) p.catch(function () {});
      } catch (e) { /* lost; the next error tries again */ }
    }

    // ---- what the page does ----
    w.addEventListener("error", function (ev) {
      if (ev && ev.error === undefined && !ev.message) return; // a resource error event: nothing to say
      var err = ev.error || { message: ev.message, stack: where(ev) };
      report("error", err, ev.message);
    });
    w.addEventListener("unhandledrejection", function (ev) {
      var r = ev && ev.reason;
      report("rejection", r instanceof Error || (r && r.message) ? r : { message: "Unhandled rejection: " + safe(r) }, "rejection");
    });
    w.addEventListener("pagehide", function () { flush(true); });
    w.addEventListener("visibilitychange", function () {
      if (w.document && w.document.visibilityState === "hidden") flush(true);
    });

    // ---- breadcrumbs ----
    crumb("nav", path(w));
    w.addEventListener("popstate", function () { crumb("nav", path(w)); });
    w.addEventListener("hashchange", function () { crumb("nav", path(w)); });
    wrapHistory(w, "pushState", crumb);
    wrapHistory(w, "replaceState", crumb);
    if (w.console && w.console.error) {
      var orig = w.console.error;
      w.console.error = function () {
        try { crumb("console", Array.prototype.map.call(arguments, safe).join(" ")); } catch (e) {}
        return orig.apply(this, arguments);
      };
    }
    if (typeof w.fetch === "function") {
      var realFetch = w.fetch;
      w.fetch = function (input, init) {
        var url = typeof input === "string" ? input : input && input.url;
        if (init && init[NO_CAPTURE]) { delete init[NO_CAPTURE]; return realFetch.call(this, input, init); }
        var sameOrigin = isSameOrigin(w, url);
        var opts = init;
        if (sameOrigin) {
          opts = Object.assign({}, init);
          var h = new w.Headers((init && init.headers) || (input && input.headers) || undefined);
          if (!h.has(SESSION_HEADER)) h.set(SESSION_HEADER, session);
          opts.headers = h;
        }
        var shown = scrubUrl(w, url);
        return realFetch.call(this, input, opts).then(
          function (res) {
            if (res.status >= 500) crumb("fetch", res.status + " " + shown);
            return res;
          },
          function (e) {
            crumb("fetch", "failed " + shown);
            throw e;
          },
        );
      };
    }

    var api = { capture: function (err) { report("manual", err, err); }, crumb: crumb, flush: function () { flush(true); }, session: session };
    w.charmi = w.charmi || {};
    w.charmi.errors = api;
    return api;
  }

  // A key a `flush` fetch carries so the wrapper above does not log or tag the reporter's own post.
  var NO_CAPTURE = "__charmiErrorsOwn";

  function int(v, fallback) { var n = parseInt(v, 10); return n > 0 ? n : fallback; }
  function clip(s, n) { return s.length > n ? s.slice(0, n) : s; }
  function safe(v) { try { return typeof v === "string" ? v : v instanceof Error ? v.message : JSON.stringify(v); } catch (e) { return String(v); } }
  function where(ev) { return "at " + ev.filename + ":" + ev.lineno + ":" + ev.colno; }
  function path(w) { return w.location ? w.location.pathname : ""; } // a crumb never carries the query
  function isSameOrigin(w, url) {
    try { return new w.URL(url, w.location.href).origin === w.location.origin; } catch (e) { return false; }
  }
  function scrubUrl(w, url) {
    try { var u = new w.URL(url, w.location.href); return u.origin === w.location.origin ? u.pathname : u.origin + u.pathname; } catch (e) { return "?"; }
  }
  function wrapHistory(w, name, crumb) {
    var h = w.history;
    if (!h || typeof h[name] !== "function") return;
    var orig = h[name];
    h[name] = function () { var r = orig.apply(this, arguments); crumb("nav", path(w)); return r; };
  }
  function visitId(w) {
    try {
      var have = w.sessionStorage.getItem(SESSION_KEY);
      if (have) return have;
      var id = randomId(w);
      w.sessionStorage.setItem(SESSION_KEY, id);
      return id;
    } catch (e) { return randomId(w); }
  }
  function randomId(w) {
    if (w.crypto && w.crypto.randomUUID) return w.crypto.randomUUID();
    var out = "";
    for (var i = 0; i < 16; i++) out += Math.floor(Math.random() * 256).toString(16).padStart(2, "0");
    return out;
  }

  if (typeof module !== "undefined" && module.exports) module.exports = install; // the test harness
  else if (root && root.document) install(root, root.document.currentScript);
})(typeof window !== "undefined" ? window : undefined);

// The browser script of the errors package (client.js, served at /_errors/client.js) against a fake window:
// what it captures, what it sends, its breadcrumbs, its caps and its session header.  Run by
// tests/unit/test_errors_client.py (`bun test`).
import { expect, test } from "bun:test";

const install = require("./client.js") as (w: any, script: any) => any;

class Headers {
  m = new Map<string, string>();
  constructor(init?: any) { if (init) for (const k of Object.keys(init)) this.m.set(k.toLowerCase(), init[k]); }
  has(k: string) { return this.m.has(k.toLowerCase()); }
  set(k: string, v: string) { this.m.set(k.toLowerCase(), v); }
  get(k: string) { return this.m.get(k.toLowerCase()); }
}

// A window with what the script touches; timers are run by hand.
function fakeWindow(extra: any = {}) {
  const listeners: Record<string, ((e: any) => void)[]> = {};
  const posts: { url: string; body: any }[] = [];
  const beacons: { url: string; blob: any }[] = [];
  const calls: { url: string; headers?: Headers }[] = [];
  const timers: (() => void)[] = [];
  const store: Record<string, string> = {};
  const w: any = {
    location: { href: "https://app.example/recipes/7?token=s3", pathname: "/recipes/7", origin: "https://app.example" },
    URL, Headers,
    Blob: class { constructor(public parts: string[], public opts: any) {} },
    sessionStorage: { getItem: (k: string) => store[k] ?? null, setItem: (k: string, v: string) => { store[k] = v; } },
    crypto: { randomUUID: () => "visit-1" },
    navigator: {},
    document: { visibilityState: "visible" },
    history: { pushState() {}, replaceState() {} },
    console: { error() {} },
    addEventListener: (t: string, f: (e: any) => void) => { (listeners[t] ||= []).push(f); },
    setTimeout: (f: () => void) => { timers.push(f); return timers.length; },
    clearTimeout: () => {},
    status: 200,
    fetch: (input: any, init: any) => {
      const url = typeof input === "string" ? input : input.url;
      calls.push({ url, headers: init?.headers });
      if (url.endsWith("/_errors/report")) { posts.push({ url, body: JSON.parse(init.body) }); return Promise.resolve({ status: 204 }); }
      if (url.includes("down")) return Promise.reject(new Error("network"));
      return Promise.resolve({ status: w.status });
    },
    ...extra,
  };
  const emit = (t: string, e: any) => (listeners[t] || []).forEach((f) => f(e));
  const tick = () => timers.splice(0).forEach((f) => f());
  return { w, emit, tick, posts, beacons, calls };
}

const script = (data: Record<string, string> = {}) => ({ dataset: { release: "build-9", ...data } });

test("an uncaught error is posted with its stack, URL, release, session and breadcrumbs", () => {
  const { w, emit, tick, posts } = fakeWindow();
  install(w, script());
  w.console.error("boom", { a: 1 });
  const err = new Error("x is undefined");
  err.stack = "TypeError: x is undefined\n    at render (https://app.example/app.js:1:2)";
  emit("error", { error: err, message: "x is undefined" });
  expect(posts.length).toBe(0); // batched
  tick();
  expect(posts.length).toBe(1);
  const b = posts[0].body;
  expect(b.release).toBe("build-9");
  expect(b.session).toBe("visit-1");
  const r = b.reports[0];
  expect(r.kind).toBe("error");
  expect(r.message).toContain("x is undefined");
  expect(r.stack).toContain("at render");
  expect(r.url).toBe("https://app.example/recipes/7?token=s3"); // the server drops the query
  expect(r.crumbs.map((c: any) => c.kind)).toEqual(["nav", "console"]);
  expect(r.crumbs[0].message).toBe("/recipes/7"); // a crumb has no query
});

test("an unhandled rejection is reported, a non-error reason too", () => {
  const { w, emit, tick, posts } = fakeWindow();
  install(w, script());
  emit("unhandledrejection", { reason: new Error("nope") });
  emit("unhandledrejection", { reason: "plain" });
  tick();
  const rs = posts[0].body.reports;
  expect(rs[0].kind).toBe("rejection");
  expect(rs[0].message).toContain("nope");
  expect(rs[1].message).toContain("plain");
});

test("a failed fetch and a 5xx become breadcrumbs; the session header goes on same-origin requests only", async () => {
  const { w, emit, tick, posts, calls } = fakeWindow();
  install(w, script());
  w.status = 503;
  await w.fetch("/api/items?secret=1");
  await w.fetch("https://other.example/x");
  await w.fetch("/down").catch(() => {});
  expect(calls[0].headers!.get("X-Charmi-Session")).toBe("visit-1");
  expect(calls[1].headers).toBeUndefined();
  w.charmi.errors.capture(new Error("seen"));
  tick();
  const crumbs = posts[0].body.reports[0].crumbs.map((c: any) => `${c.kind} ${c.message}`);
  expect(crumbs).toContain("fetch 503 /api/items"); // no query
  expect(crumbs).toContain("fetch 503 https://other.example/x");
  expect(crumbs).toContain("fetch failed /down");
  expect(posts[0].body.reports[0].kind).toBe("manual");
});

test("the breadcrumb ring keeps the newest", () => {
  const { w, tick, posts } = fakeWindow();
  const api = install(w, script({ crumbs: "3" }));
  for (let i = 0; i < 10; i++) api.crumb("click", "n" + i);
  api.capture(new Error("e"));
  tick();
  expect(posts[0].body.reports[0].crumbs.map((c: any) => c.message)).toEqual(["n7", "n8", "n9"]);
});

test("a loop cannot flood: at most data-max-page errors are sent", () => {
  const { w, tick, posts } = fakeWindow();
  const api = install(w, script({ maxPage: "5", maxBatch: "2" }));
  for (let i = 0; i < 50; i++) api.capture(new Error("e" + i));
  tick();
  const total = posts.reduce((n, p) => n + p.body.reports.length, 0);
  expect(total).toBe(5);
  expect(Math.max(...posts.map((p) => p.body.reports.length))).toBeLessThanOrEqual(2);
});

test("leaving the page sends what is queued as a text/plain beacon", () => {
  const { w, emit, posts } = fakeWindow();
  const beacons: any[] = [];
  w.navigator.sendBeacon = (url: string, blob: any) => { beacons.push({ url, blob }); return true; };
  install(w, script());
  w.charmi.errors.capture(new Error("late"));
  w.document.visibilityState = "hidden";
  emit("visibilitychange", {});
  expect(posts.length).toBe(0);
  expect(beacons.length).toBe(1);
  expect(beacons[0].url).toBe("/_errors/report");
  expect(beacons[0].blob.opts.type).toBe("text/plain");
  expect(JSON.parse(beacons[0].blob.parts[0]).reports[0].message).toContain("late");
});

test("installing twice, or a resource error event, does nothing", () => {
  const { w, emit, tick, posts } = fakeWindow();
  const a = install(w, script());
  expect(install(w, script())).toBe(a);
  emit("error", { message: "", error: undefined }); // an <img> that failed to load
  tick();
  expect(posts.length).toBe(0);
});

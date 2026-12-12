# 62. Following a source with a live channel

A `web.Live(T)` channel streams JSON messages to every open browser (Server-Sent Events).  When the state lives in
something that changes (a database, a `Watch`), `live.follow(&source, f)` publishes `f(state)` at start and after
each change, as a server task, until the server stops.  `web` is a first-party package that ships with the
toolchain: `charmi add web` writes its line in `charmi.toml`.

`charmi.toml`
```toml
[package]
name = "live_follow_page"
version = "0.1.0"

[dependencies]
web = "toolchain"
```

`src/main.charmi`
```charmi
import std.fiber.Scheduler
import std.sync.Atomic
import std.sync.Cancel
import std.sync.Channel
import std.sync.Watch
import web

const Count = struct { pub n: u64 }

const App = struct {
    pub count: Watch(u64),  // what changes (a database's `conn.commits()` in a real server)
    pub live: web.Live(Count),  // what browsers stream (`app.live.stream(req, res)` in a route)
    pub publishes: Atomic(u32),

    fn deinit(self: Self) void {
        let App { count, live, publishes } = self
        count.deinit()
        live.deinit()
        publishes.deinit()
    }
}

// The state to publish, read when `count` changed.
fn current(app: &App) !Count {
    let _ = app.publishes.fetch_add(1, .Relaxed)
    Ok(Count { n: app.count.get() })
}

pub fn main(env: &Env) !void {
    let live = web.Live(Count).init_with(env, None, web.LiveOptions.default())?
    defer var app = App {
        count: Watch(u64).init(0),
        live: live,
        publishes: Atomic(u32).init(0),
    }
    // The server's stop (`http.Stop`); here we stop it by hand.
    defer var stopping = Channel(u8).unbounded(env.allocator())
    let stop = Cancel.from(&stopping)
    // A server task: `http.serve_with_task(env, addr, &app, ROUTES, app.live.follow(&app.count, current))`.
    let follow = app.live.follow(&app.count, current)
    let s = Scheduler.init(env.allocator(), env.clock())?
    let follower = s.spawn_or_defer(65536, fn |follow, &app, stop| () {
        var task = follow
        task(&app, stop)
    })
    let writer = s.spawn_or_defer(65536, fn |&app, stop| () {
        for n in 1u64..101 { app.count.set(n) }  // a burst of 100 changes: one publish of the last
        stop.cancel()  // the server stops: the follower returns
    })
    writer.join()
    follower.join()
    s.close()
    env
        .stdout()
        .println("{} publishes, the last of {}", app.publishes.load(.Relaxed), app.count.get())?
}
```

```console
$ charmi run
2 publishes, the last of 100
```

- The source is a `sync.Watch`, a `sync.Notify`, or the `Shared(Notify)` of `sqlite.Conn.commits()`.
- Changes made while `f` runs or the message goes out coalesce: here a hundred changes give one more publish, of
  the newest value.  The order in which the fibers run decides how many publishes there are, never which value
  comes last.
- An `Err` from `f` is printed to stderr and the channel goes on following.
- `http.tasks((http.every(period, tick), app.live.follow(&app.commits, board)))` runs it beside other tasks.
- [Web front ends](../../pkg/web/docs/front-ends.md) has the whole channel; [Select](54-select.md) the waiting underneath.

Previous: [Fallible scopes](61-fallible-scopes.md) | [Index](README.md) | Next: [The prelude](63-the-prelude.md)

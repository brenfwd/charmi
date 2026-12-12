# 61. Fallible scopes: try_scope

`thread.try_scope(E, alloc, body)` is `thread.scope` for threads that can fail: each thread returns `E!T` (it uses
`?`), the first error cancels the scope, and the call returns that error once every thread has ended. Without an
error it returns the body's result as an `E!T`.

```charmi
import std.io
import std.sync.Atomic
import std.thread

const FetchError = enum { NotFound, Timeout }

/// Stands in for a network fetch: the size of the page at `path`.
fn fetch(path: []u8) FetchError!u64 {
    if path == "/missing" { return Err(FetchError.NotFound) }
    Ok(path.len as u64 * 100)
}

/// Fetches every page at once; the first error cancels the rest and is the result.
fn total_size(env: &Env, paths: [][]u8) FetchError!u64 {
    let total = Atomic(u64).init(0)
    let fetched = thread.try_scope(FetchError, env.allocator(), fn |paths, &total| (g) {
        for p in paths {
            g.spawn(fn |p, &total| () { _ = total.fetch_add(fetch(p)?, .Relaxed) })  // `?`: the thread fails
        }
    })  // every thread has ended here
    let size = total.into_inner()
    fetched?
    Ok(size)
}

pub fn main(env: &Env) !void {
    var out = env.stdout()
    let good = ["/", "/about", "/blog"]
    out.println("total: {}", total_size(env, &good)?)?
    let bad = ["/", "/missing", "/blog"]
    match total_size(env, &bad) {
        Ok(n) => out.println("total: {}", n)?,
        Err(e) => out.println("failed: {:?}", e)?,
    }
}
```

```console
$ charmi run 61-fallible-scopes.charmi
total: 1200
failed: FetchError.NotFound
```

- The error type comes first, `try_scope(FetchError, ..)`: a thread's `?` errors convert to it as a function's
  would. A thread that cannot fail returns `void`; any other result is a compile error at the `spawn`.
- The first error cancels the scope: the other threads see it through `let stop = g.cancel_signal()`
  (`stop.is_cancelled()`, `stop.wait()`, `while stop.sleep(d) { .. }`, or a `stop.closed() => break` arm in a
  `select`) and stop early. Nothing is killed: the scope still waits for every thread, and later errors are
  dropped, so `E` must be a free type.
- The body may fail too: a body that uses `?` or returns an `E!T` gives its own result,
  `let n = thread.try_scope(E, alloc, fn (g) { g.spawn(..); count()? })?`.
- `fiber.try_scope(E, alloc, body)` is the same for fibers on the running fiber's scheduler.
- Compared with: Rust's `JoinSet` (`while let Some(r) = set.join_next().await { r?? }`, by hand, and an `abort_all`
  to cancel) and `try_join!(a, b)` (a fixed number of futures); Swift's `withThrowingTaskGroup(of: T.self) { group
  in .. try await group.waitForAll() }` (needs `async` and `await`); Go's `errgroup.WithContext` (no borrow safety,
  `Wait()` by hand); Zig has no scope (a `std.Thread` and a `join` per thread, errors collected by hand).

Previous: [Build artifacts](60-build-artifacts.md) | [Index](README.md) | Next: [Following a source with a live channel](62-live-follow.md)

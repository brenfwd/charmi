# 20. Allocators, Box and Shared

Nothing allocates behind your back. A function that allocates takes an `Allocator`; a collection stores the one
it was created with. Allocation failure is the value `AllocError.OutOfMemory`, never an abort.

```charmi
import std.collections.List
import std.heap
import std.io
import std.mem
import std.mem.Box
import std.sync.Shared

const Config = struct { pub port: u16, pub workers: u32 }

fn squares(alloc: mem.Allocator, n: u32) mem.AllocError!List(u32) {  // the caller picks the allocator
    var xs = List(u32).init(alloc)
    defer xs.deinit()  // skipped on `Ok(xs)`, where `xs` is handed to the caller
    for i in 0..n { xs.push(i *% i)? }
    Ok(xs)
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let gpa = env.allocator()  // the process allocator (checked under `--leak-check`)

    defer let xs = squares(gpa, 5)?
    out.println("{} squares, last {}", xs.len(), *(xs.last() ?? &0))?

    defer let arena = heap.Arena.init(heap.page())?  // many allocations, one free
    defer let ys = squares(arena.allocator(), 1000)?
    out.println("arena list: {}", ys.len())?

    defer let b = Box(Config).init(gpa, Config { port: 8080, workers: 4 })?  // one value on the heap
    out.println("boxed: port {}", b.get().port)?

    defer let h = Shared(Config).init(gpa, Config { port: 9090, workers: 2 })?  // reference counted
    defer let h2 = h.clone()  // one more handle, no copy; the last `deinit` frees the value
    out.println("shared: {} workers via two handles", h2.get().workers)?
    Ok()
}
```

```console
$ charmi run 20-allocators.charmi
5 squares, last 16
arena list: 1000
boxed: port 8080
shared: 2 workers via two handles
```

- `env.allocator()` is the process allocator. `charmi test` and `--leak-check` swap in a checking allocator that
  reports leaks.
- `heap.page()` is an allocator that takes memory straight from the operating system. `heap.Arena` hands out memory from a backing allocator and frees it all at once.
- `Box(T)` puts one value on the heap; `Shared(T)` shares an immutable value through counted handles (like Rust's
  `Arc`). Neither may hold references.
- `defer let x = ..` (or `let x = ..` then `defer x.deinit()`) frees the value on every path. When the value is returned (`Ok(xs)`)
  the `defer` is skipped.

Previous: [Borrows and views](19-borrows-and-views.md) | [Index](README.md) | Next: [Collections](21-collections.md)

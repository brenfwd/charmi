# 1. Hello world

Every program starts at `pub fn main`. A program that does I/O takes `env: Env`: the capability for the
console, files, the network, the clock and the allocator. `Env` is linear, so it must be finished:
`defer env.finish()` does that at every exit.

```charmi
// `main` receives the `Env` capability: all I/O goes through it.
import std.io

pub fn main(env: Env) !void {
    defer env.finish()
    io.println(&mut env.stdout(), "Hello, {}!", "world")
}
```

```console
$ charmi run 01-hello-world.charmi
Hello, world!
```

- `io.println` formats like `fmt` (see [Formatting](09-formatting.md)) and returns an `io.IoError!void`.
  Here it is the last expression, so its result is `main`'s result.
- `main` may also be `pub fn main() i32` (the exit status) or `pub fn main() void` when it needs no I/O.
- `charmi run FILE` builds and runs one file; a project uses `charmi new` (see [Getting started](../getting-started.md)).

[Index](README.md) | Next: [Values and variables](02-values.md)

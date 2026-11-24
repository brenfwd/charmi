# 1. Hello world

Every program starts at `pub fn main`. A program that does I/O takes `env: &Env`: the capability for the
console, files, the network, the clock and the allocator. The runtime owns the `Env` and finishes it when
`main` returns. (A program that hands the `Env` on takes `env: Env` and calls `env.finish()` itself.)

```charmi
// `main` receives the `Env` capability: all I/O goes through it.
import std.io

pub fn main(env: &Env) !void {
    env.stdout().println("Hello, {}!", "world")?
}
```

```console
$ charmi run 01-hello-world.charmi
Hello, world!
```

- `!void` means: returns nothing, or an error. The error set is inferred (see [Errors](11-errors.md)).
- `{}` is a placeholder for the next argument.
- A trailing `?` after a call passes an error up to the caller; `??` gives a default when an option is `None`.
  Both appear on every page; [Options](10-options.md) and [Errors](11-errors.md) explain them.
- `println` formats like `fmt` (see [Formatting](09-formatting.md)) and returns an `io.IoError!void`; its `?`
  passes a write error up.
- A `!void` body that ends in a statement returns `Ok()` by itself: there is no `Ok()` to write. Later pages keep the console in a variable:
  `var out = env.stdout()`, then `out.println("x = {}", x)?`; `out.print(..)` writes without the newline.
  `io.println(&mut w, ..)` still exists and prints to any writer.
- `main` may also be `pub fn main() i32` (the exit status) or `pub fn main() void` when it needs no I/O.
- `charmi run FILE` builds and runs one file; a project uses `charmi new` (see [Getting started](../getting-started.md)).

[Index](README.md) | Next: [Values and variables](02-values.md)

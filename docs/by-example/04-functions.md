# 4. Functions

A function lists its parameters with types and then its result type. The last expression of the body is the
result; `return` leaves early. Functions are values of type `fn(A) R`.

```charmi
import std.io

fn add(a: i32, b: i32) i32 { a +% b }  // the last expression is the result

fn divmod(a: u32, b: u32) ?(u32, u32) {
    if b == 0 { return None }  // early return
    Some((a / b, a % b))
}

fn apply(f: fn(i32) i32, x: i32) i32 { f(x) }

fn double(x: i32) i32 { x *% 2 }

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    io.println(&mut out, "add: {}", add(2, 3))?
    let (q, r) = divmod(17, 5) ?? (0, 0)
    io.println(&mut out, "17 / 5 = {} rest {}", q, r)?
    io.println(&mut out, "apply: {}", apply(double, 21))?
    let n = 10 |> add(_, 5) |> double(_)  // a pipeline: `_` is the value so far
    io.println(&mut out, "pipeline: {}", n)?
    Ok()
}
```

```console
$ charmi run 04-functions.charmi
add: 5
17 / 5 = 3 rest 2
apply: 42
pipeline: 30
```

- `?(u32, u32)` is an optional tuple; `let (q, r) = ...` destructures it.
- The pipeline `x |> f(_, y)` calls `f(x, y)`. The `_` marks where the value goes.
- Named functions cannot be nested. Use a closure for a local function (see [Closures](17-closures.md)).

Previous: [Control flow](03-control-flow.md) | [Index](README.md) | Next: [Structs and methods](05-structs.md)

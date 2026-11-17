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

fn scale(x: i32, by: i32 = 10) i32 { x *% by }  // `by` may be left out

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    out.println("add: {}", add(2, 3))?
    let (q, r) = divmod(17, 5) ?? (0, 0)
    out.println("17 / 5 = {} rest {}", q, r)?
    out.println("apply: {}", apply(double, 21))?
    let n = 10 |> add(_, 5) |> double(_)  // a pipeline: `_` is the value so far
    out.println("pipeline: {}", n)?
    out.println("scale: {} {}", scale(5), scale(5, 3))?
    Ok()
}
```

```console
$ charmi run 04-functions.charmi
add: 5
17 / 5 = 3 rest 2
apply: 42
pipeline: 30
scale: 50 15
```

- `?(u32, u32)` is an optional tuple; `let (q, r) = ...` destructures it.
- The pipeline `x |> f(_, y)` calls `f(x, y)`. The `_` marks where the value goes.
- `by: i32 = 10` is a default: a call may leave out trailing parameters that have one. A default is a constant;
  the call site passes it, so `scale` as a `fn(i32, i32) i32` value still takes both arguments.  A `comptime`
  parameter may have one too: `fn Service(comptime S: type, comptime Role: type = NoRoles) type`.
- A `fn` type may name its parameters, `fn(x: i32, by: i32) i32`, as documentation: it is the same type as
  `fn(i32, i32) i32`.
- Named functions cannot be nested. Use a closure for a local function (see [Closures](17-closures.md)).

Previous: [Control flow](03-control-flow.md) | [Index](README.md) | Next: [Structs and methods](05-structs.md)

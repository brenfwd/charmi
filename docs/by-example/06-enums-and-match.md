# 6. Enums and match

An enum is a closed set of variants; a variant may carry values. `match` takes it apart, and `x is P` tests a
pattern as a `bool`.

```charmi
import std.io
import std.meta

const Shape = enum {
    Circle(u32),
    Rect(u32, u32),
    Dot,
}

const Op = enum(u8) { Add = 1, Sub = 2 }  // explicit tag values

fn area(s: Shape) u32 {
    match s {  // must cover every variant
        .Circle(r) => r *% r *% 3,
        .Rect(w, h) => w *% h,
        .Dot => 0,
    }
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let shapes: [3]Shape = [Shape.Circle(2), Shape.Rect(3, 4), Shape.Dot]
    for s in shapes {
        io.println(&mut out, "{}: {}", meta.tag_name(Shape, &s), area(s))?
    }
    let s = Shape.Rect(5, 5)
    if s is .Rect(w, h) and w == h { io.println(&mut out, "a square of side {}", w)? }  // `is` tests a pattern
    if s is .Rect(var w, _) {  // `var` binds a local you can change
        w = w *% 2
        io.println(&mut out, "twice as wide: {}", w)?
    }
    let op = Op.try_from(2) ?? Op.Add
    io.println(&mut out, "op {} is Sub: {}", op as u8, op == Op.Sub)?
    Ok()
}
```

```console
$ charmi run 06-enums-and-match.charmi
Circle: 12
Rect: 12
Dot: 0
a square of side 5
twice as wide: 10
op 2 is Sub: true
```

- Inside `match`, `.Circle(r)` is short for `Shape.Circle(r)`.
- `if s is .Rect(w, h) and w == h { .. }` binds `w` and `h` for the rest of the condition and the body.
- `var w` in a pattern binds a mutable local copy, as `var` declares one (`s` itself does not change); a plain name
  binds like `let`.  Matched through a reference, the names are references, so `var` there is an error: write
  through the `&mut` instead.
- `enum(u8) { Add = 1, Sub = 2 }` gives the variants numbers: `op as u8` reads one, `Op.try_from(n)` goes back.
- Enums without payloads have `==`. `meta.tag_name` gives a variant's name.

Previous: [Structs and methods](05-structs.md) | [Index](README.md) | Next: [Arrays and slices](07-arrays-and-slices.md)

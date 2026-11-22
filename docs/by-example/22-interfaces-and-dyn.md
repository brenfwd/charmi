# 22. Interfaces and dyn

An interface lists the methods a type must have. Satisfaction is structural: there is no `impl` block.
Use `comptime T: Shape` for static dispatch and `dyn Shape(&x)` for dynamic dispatch.

```charmi
import std.io

const Shape = interface {
    fn area(self: &Self) u32
    fn name(self: &Self) []u8
    fn describe(self: &Self) u32 { self.area() *% 10 }  // a default method
}

const Square = @satisfies(Shape) struct {  // structural: no `impl`; `@satisfies` checks it here
    pub side: u32,
    pub fn area(self: &Self) u32 { self.side *% self.side }
    pub fn name(self: &Self) []u8 { "square" }
}

const Rect = struct {
    pub w: u32,
    pub h: u32,
    pub fn area(self: &Self) u32 { self.w *% self.h }
    pub fn name(self: &Self) []u8 { "rect" }
}

fn total(comptime T: Shape, xs: []T) u32 {  // static dispatch: one copy per `T`
    var t: u32 = 0
    for x in xs { t = t +% x.area() }
    t
}

fn show(out: &mut io.Stdout, s: dyn &Shape) io.IoError!void {  // dynamic dispatch through a view
    out.println("{} has area {}", s.name(), s.area())
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let sq = Square { side: 3 }
    let r = Rect { w: 2, h: 5 }
    out.println("total of squares: {}", total(&[sq, Square { side: 1 }]))?
    show(&mut out, &sq)?  // the view `dyn Shape(&sq)`, made for the `dyn &Shape` parameter
    show(&mut out, &r)?
    let shapes: [2]dyn &Shape = [dyn Shape(&sq), dyn Shape(&r)]  // mixed types in one array
    var sum: u32 = 0
    for s in shapes { sum = sum +% s.area() }
    out.println("sum {}, default method {}", sum, Shape.describe(&sq))?
    out.println("Rect satisfies Shape: {}", Rect.satisfies(Shape))?
    Ok()
}
```

```console
$ charmi run 22-interfaces-and-dyn.charmi
total of squares: 10
square has area 9
rect has area 10
sum 19, default method 90
Rect satisfies Shape: true
```

- `@satisfies(Shape)` on a type checks it where it is defined; without it, the check happens at each use.
- `dyn Shape(&x)` is a `dyn &Shape`: it can call `&Self` methods and is freely copyable. `dyn Shape(&mut x)` is
  a `dyn Shape` and can call `&mut Self` methods too.
- A call makes the view from a reference argument: `show(&mut out, &sq)` passes `dyn Shape(&sq)` to a `dyn &Shape` parameter, and
  `&mut x` fits a `dyn Shape` one. Everywhere else (a `let`, an array element) write `dyn Shape(&x)`.
- A default method is called through the interface: `Shape.describe(&sq)`. `sq.describe()` is an error, because
  `Square` itself has no `describe`.
- `total(&[..])` leaves `T` out: it is the element type of the argument for `xs: []T`, and must satisfy `Shape`.
  `total(Square, &[..])` passes it explicitly; a call gives all such type arguments or none.
- `T.satisfies(I)` asks at compile time.

Previous: [Collections](21-collections.md) | [Index](README.md) | Next: [Reflection and annotations](23-reflection-and-annotations.md)

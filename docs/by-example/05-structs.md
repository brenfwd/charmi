# 5. Structs and methods

A struct is a value bound with `const`. Fields come first, then constants and functions. A function whose first
parameter is `self` is a method.

```charmi
import std.io

const Point = struct {
    pub x: i32,
    pub y: i32,

    pub const ORIGIN: Point = Point { x: 0, y: 0 }

    pub fn new(x: i32, y: i32) Self { Self { x, y } }  // `Self` is the struct
    pub fn len_sq(self: &Self) i32 { self.x *% self.x +% self.y *% self.y }
    pub fn shift(self: &mut Self, dx: i32) void { self.x = self.x +% dx }
}

const Window = struct {
    pub title: []u8,
    pub width: u32 = 800,  // a default: a literal may leave the field out
    pub height: u32 = 600,
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    var p = Point.new(3, -4)
    p.shift(2)  // the receiver is borrowed for you
    io.println(&mut out, "p = ({}, {}), squared length {}", p.x, p.y, p.len_sq())?
    let Point { x, y } = p  // destructure
    io.println(&mut out, "x = {}, y = {}", x, y)?
    let Point { y: py, .. } = &mut p  // through a reference: `py` is a `&mut i32`
    *py = 0
    io.println(&mut out, "p.y is now {}", p.y)?
    let o = Point.ORIGIN
    io.println(&mut out, "origin: ({}, {})", o.x, o.y)?
    let w = Window { title: "demo", height: 400 }  // width is 800
    io.println(&mut out, "{} is {}x{}", w.title, w.width, w.height)?
    Ok()
}
```

```console
$ charmi run 05-structs.charmi
p = (5, -4), squared length 41
x = 5, y = -4
p.y is now 0
origin: (0, 0)
demo is 800x400
```

- `self: &Self` reads, `self: &mut Self` changes, `self: Self` consumes. The call `p.shift(2)` borrows `p` for you.
- Fields are private to the module (the file) unless marked `pub`. In a linear struct (see
  [Linear types](18-linear-types-and-defer.md)) other modules can read `pub` fields but not write them; `pub mut`
  lets them write.
- Each file is a module. `import std.io` brings a module in; `import std.str.Str` brings one item in.
- `let Point { y: py, .. } = &mut p` destructures through a reference: each part is bound `&mut` (a `&` reference gives `&`
  parts), as in a `match` arm, and the struct stays borrowed while they are used.  `..` skips the other fields.
- `Self { x, y }` is shorthand for `Self { x: x, y: y }`.
- `width: u32 = 800` gives the field a default: `Window { title: "demo" }` is 800x600. A default is a constant,
  evaluated once where the struct is declared; adding a defaulted field does not break existing literals.
- Structs have no `==`. Compare fields, or write an `eql` method.

Previous: [Functions](04-functions.md) | [Index](README.md) | Next: [Enums and match](06-enums-and-match.md)

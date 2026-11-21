# 19. Borrows and views

`&x` borrows `x` shared and `&mut x` borrows it exclusively. There are no lifetime annotations: a returned
reference must come from a parameter, and the compiler infers which one. A struct holding a reference or a slice
is a view.

```charmi
import std.collections.List
import std.io

// A view: a struct that holds a slice. It borrows from the text it was made from.
const Words = struct {
    text: []u8,
    pos: usize,
    pub fn of(text: []u8) Words { Words { text, pos: 0 } }
    pub fn next(self: &mut Self) ?[]u8 {  // `for w in it` calls this until `None`
        while self.pos < self.text.len and self.text[self.pos] == b' ' { self.pos += 1 }
        let start = self.pos
        while self.pos < self.text.len and self.text[self.pos] != b' ' { self.pos += 1 }
        if start == self.pos { None } else { self.text.slice(start, self.pos) }
    }
}

fn longest(a: []u8, b: []u8) []u8 { if a.len >= b.len { a } else { b } }  // no lifetimes to write

const NAMES: [_][]u8 = ["zero", "one"]

// `&"many"` borrows a constant: it is a static, so `name` may return it.
fn name(k: usize) &[]u8 { NAMES.get(k) ?? &"many" }

fn bump_all(xs: &mut List(u32)) void {
    for x in xs.iter_mut() { *x = *x +% 1 }
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let text = "the quick  brown fox"
    var best: []u8 = ""
    for w in Words.of(text) { best = longest(best, w) }
    out.println("longest word: {}", best)?

    var xs = List(u32).init(env.allocator())
    defer xs.deinit()
    xs.push(1)?
    xs.push(2)?
    let first = xs.first()  // a shared borrow ...
    out.println("first: {}", *(first ?? &0))?  // ... that ends after its last use
    bump_all(&mut xs)  // so an exclusive borrow is fine here
    out.println("names: {} {}", *name(1), *name(7))?
    for x in xs.iter() { out.println("after bump: {}", *x)? }
    Ok()
}
```

```console
$ charmi run 19-borrows-and-views.charmi
longest word: quick
first: 1
names: one many
after bump: 2
after bump: 3
```

- A view such as `Words` borrows from what it was made from. Returning one is allowed when it borrows from one
  parameter.
- Any type with `fn next(self: &mut Self) ?T` can be used in a `for` loop.
- Borrows end at their last use, not at the end of the scope.
- `&"many"` and `&0` borrow constants, which are promoted to read-only statics: `name` may return one.
- `*(first ?? &0)` reads through the reference, with `&0` as a fallback for the empty list.

Previous: [Linear types and defer](18-linear-types-and-defer.md) | [Index](README.md) | Next: [Allocators, Box and Shared](20-allocators.md)

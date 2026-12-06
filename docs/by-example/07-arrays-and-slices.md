# 7. Arrays and slices

`[N]T` is a fixed-size array, stored inline. `[]T` is a slice: a pointer and a length that views elements
owned by someone else. `[]mut T` is a slice you can write through.

```charmi
import std.io

const PRIMES: [_]u32 = [2, 3, 5, 7, 11]  // `[_]`: the literal gives the length ([5]u32)

fn sum(xs: []u32) u32 {  // a slice: a view of some elements
    var t: u32 = 0
    for x in xs { t +%= x }
    t
}

fn zero(xs: []mut u32) void {  // a mutable slice
    for i in 0..xs.len {
        xs[i] = 0  // `i < xs.len` proves the index is in bounds
    }
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    var a = [1u32, 2, 3, 4, 5]  // [5]u32
    let zeros = [0u8] ** 4  // repeat
    out.println("len {} sum {} zeros {}", a.len, sum(&a), zeros.len)?
    out.println("middle sum {}", sum(a[1..4]))?  // elements 1, 2, 3
    out.println("first three {}", sum(a[..=2]))?  // `..=` includes its end: elements 0, 1, 2
    out.println("{} primes, sum {}", PRIMES.len, sum(&PRIMES))?
    out.println("a[9] exists: {}", a.get(9) is Some(_))?  // `get` never fails
    for x in &mut a { *x *%= 10 }
    out.println("after *10: {}", sum(&a))?
    zero(&mut a)
    out.println("after zero: {}", sum(&a))?
    out.println("equal: {}", a == [0u32] ** 5)?
    Ok()
}
```

```console
$ charmi run 07-arrays-and-slices.charmi
len 5 sum 15 zeros 4
middle sum 9
first three 6
5 primes, sum 28
a[9] exists: false
after *10: 150
after zero: 0
equal: true
```

- `&a` turns an array into a slice; `a[1..4]` takes part of one.  `a..=b` includes `b`: `a[0..=2]` is `a[0..3]`, and
  `for b in 0..=u8.MAX` visits all 256 values without overflowing.
- A table's type can leave the length to its literal: `const PRIMES: [_]u32 = [..]` (a `let` or `var` too), so
  adding an entry is one line.
- An index must be proven in bounds. `while i < xs.len { xs[i] .. }` proves it. Otherwise use `xs.get(i)`, which
  returns an option.
- `for x in &mut a` gives `&mut T` to each element; write through it with `*x = ..`.
- Arrays and slices compare with `==` by contents.

Previous: [Enums and match](06-enums-and-match.md) | [Index](README.md) | Next: [Strings](08-strings.md)

# 7. Arrays and slices

`[N]T` is a fixed-size array, stored inline. `[]T` is a slice: a pointer and a length that views elements
owned by someone else. `[]mut T` is a slice you can write through.

```charmi
import std.io

const PRIMES: [_]u32 = [2, 3, 5, 7, 11]  // `[_]`: the literal gives the length ([5]u32)

fn sum(xs: []u32) u32 {  // a slice: a view of some elements
    var t: u32 = 0
    for x in xs { t = t +% x }
    t
}

fn zero(xs: []mut u32) void {  // a mutable slice
    var i: usize = 0
    while i < xs.len {
        xs[i] = 0  // `i < xs.len` proves the index is in bounds
        i += 1
    }
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    var a = [1u32, 2, 3, 4, 5]  // [5]u32
    let zeros = [0u8] ** 4  // repeat
    io.println(&mut out, "len {} sum {} zeros {}", a.len, sum(&a), zeros.len)?
    io.println(&mut out, "middle sum {}", sum(a[1..4]))?  // elements 1, 2, 3
    io.println(&mut out, "{} primes, sum {}", PRIMES.len, sum(&PRIMES))?
    io.println(&mut out, "a[9] exists: {}", a.get(9) is Some(_))?  // `get` never fails
    for x in &mut a { *x = *x *% 10 }
    io.println(&mut out, "after *10: {}", sum(&a))?
    zero(&mut a)
    io.println(&mut out, "after zero: {}", sum(&a))?
    io.println(&mut out, "equal: {}", a == [0u32] ** 5)?
    Ok()
}
```

```console
$ charmi run 07-arrays-and-slices.charmi
len 5 sum 15 zeros 4
middle sum 9
5 primes, sum 28
a[9] exists: false
after *10: 150
after zero: 0
equal: true
```

- `&a` turns an array into a slice; `a[1..4]` takes part of one.
- A table's type can leave the length to its literal: `const PRIMES: [_]u32 = [..]` (a `let` or `var` too), so
  adding an entry is one line.
- An index must be proven in bounds. `while i < xs.len { xs[i] .. }` proves it. Otherwise use `xs.get(i)`, which
  returns an option.
- `for x in &mut a` gives `&mut T` to each element; write through it with `*x = ..`.
- Arrays and slices compare with `==` by contents.

Previous: [Enums and match](06-enums-and-match.md) | [Index](README.md) | Next: [Strings](08-strings.md)

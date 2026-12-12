# 2. Values and variables

`let` binds a value once, `var` makes a variable. Integers are `i8`..`i128`, `u8`..`u128`, `isize`, `usize`;
floats are `f32` and `f64`. There are no implicit conversions between number types.

```charmi
import std.io

pub fn main(env: &Env) !void {
    var out = env.stdout()

    let n = 7  // an unsuffixed integer with no other type is i32
    let big: u64 = 1_000_000
    let mask = 0xff_u8
    let ratio = 2.5  // f64
    let yes = true and not false
    out.println("{} {} {} {} {}", n, big, mask, ratio, yes)?

    var count: u32 = 0  // `var` can change; `let` cannot
    count += 1
    count *%= 3  // `*%` wraps; plain `*=` would stop the program on overflow
    count <<= 2  // every binary operator has its `op=`: `/=`, `%=`, `<<=`, `>>=` too
    count /= 4
    out.println("count = {}", count)?

    let wide: u64 = count as u64  // `as` only widens
    let small = u8.try_from(300) ?? 0  // narrowing gives an option
    let cut = (300u32).truncate(u8)  // or wraps on purpose
    out.println("{} {} {}", wide, small, cut)?

    let c = b'A'  // a u8
    let t = (1, "two")  // a tuple
    out.println("{} {} {}", c, t.0, t.1)?
    out.println("{} {}", u8.MAX, i16.MIN)?
}
```

```console
$ charmi run 02-values.charmi
7 1000000 255 2.5 true
count = 3
3 0 44
65 1 two
255 -32768
```

- An integer literal with nothing else to give it a type is `i32`; a float literal is `f64`.
- `as` only widens without loss. To narrow, use `T.try_from(x)` (an option) or `x.truncate(T)` (wraps).
- `+%`, `-%`, `*%` wrap. Plain `+`, `-`, `*` stop the program on overflow unless the compiler proves there is none (see
  [No-panic arithmetic](14-no-panic-arithmetic.md)).
- `b'A'` is a `u8`; `'A'` is a `u32` code point. Write `and`, `or`, `not`: there are no `&&`, `||`, `!`.
- There are no semicolons. Statements end at the end of the line.

Previous: [Hello world](01-hello-world.md) | [Index](README.md) | Next: [Control flow](03-control-flow.md)

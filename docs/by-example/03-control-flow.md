# 3. Control flow

`if` and `match` are expressions. `for` loops over ranges, arrays, slices and iterators; `while` loops on a
condition; `loop` loops forever and is the only loop that can `break` with a value.

```charmi
import std.io

fn sign(x: i32) []u8 {
    if x < 0 { "negative" } else if x == 0 { "zero" } else { "positive" }  // `if` is an expression
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    out.println("{} {}", sign(-4), sign(0))?

    var total: u32 = 0
    for i in 0u32..5 { total = total +% i }  // half-open range
    out.println("sum 0..5 = {}", total)?
    let squares = [0u32, 1, 4, 9, 16]
    var sq: u32 = 0
    for i in 0..5 { sq = sq +% squares[i] }  // `i` indexes, so it is a `usize` (else an `i32`)
    out.println("sum of squares = {}", sq)?

    for (i, w) in ["a", "b", "c"].enumerate() { out.print("{}={} ", i, w)? }
    out.println("")?

    var n: u32 = 27
    var steps: u32 = 0
    while n != 1 {
        n = if n % 2 == 0 { n / 2 } else { n *% 3 +% 1 }
        steps = steps +% 1  // `steps += 1` is an error: the compiler cannot prove it never overflows
    }
    out.println("collatz(27) takes {} steps", steps)?

    var i: u32 = 0
    let first = loop {  // only `loop` can `break` with a value
        if i *% i > 50 { break i }
        i = i +% 1
    }
    let size = match first {
        0 => "none",
        1 | 2 | 3 => "small",
        _ => "large",
    }
    out.println("first square over 50: {}^2 ({})", first, size)?
    Ok()
}
```

```console
$ charmi run 03-control-flow.charmi
negative zero
sum 0..5 = 10
sum of squares = 30
0=a 1=b 2=c 
collatz(27) takes 111 steps
first square over 50: 8^2 (large)
```

- `a..b` is half-open. `for i in 0..5` gives `i32` values; write `0u32..5` or `0usize..n` for another type.
- `.enumerate()` gives `(index, value)` pairs over an array or slice.
- A `match` must cover every case; `_` matches anything. `1 | 2 | 3` matches any of them.
- The compiler proves that arithmetic cannot overflow. In the Collatz loop it cannot, so the program uses the
  wrapping `+%`.

Previous: [Values and variables](02-values.md) | [Index](README.md) | Next: [Functions](04-functions.md)

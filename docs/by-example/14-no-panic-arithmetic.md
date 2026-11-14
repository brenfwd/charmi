# 14. No-panic arithmetic

Safe Charmi code has no panics. The compiler proves that `+`, `-`, `*`, division, shifts and indexes cannot fail,
or it reports an error that shows the range it computed and suggests a fix. You write the explicit form where the proof is
not possible.

```charmi
import std.io

const Digit = Range(u8, 0, 10)  // a u8 known to be in [0, 10)

fn to_digit(c: u8) ?Digit {
    if c >= b'0' and c <= b'9' { Some(c - b'0') } else { None }  // the test proves the range
}

fn average(xs: []u32) u32 {
    if xs.len == 0 { return 0 }
    var s: u64 = 0
    for x in xs { s +%= x as u64 }  // `s +%= v` is `s = s +% v`
    u32.try_from(s / (xs.len as u64)) ?? u32.MAX  // the divisor is proven non-zero
}

fn last(xs: []u8) ?u8 {
    if xs.len == 0 { return None }
    var n = xs.len
    n -= 1  // proven: n > 0 here
    Some(xs[n])  // proven: n < xs.len
}

@recursive(max_depth = 32)
fn depth(n: u32) !u32 {  // recursion needs a bound; going deeper is an error, not a crash
    if n == 0 { return Ok(0) }
    Ok(depth(n - 1)? +% 1)
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let a: u8 = 250
    io.println(&mut out, "wrapping: {}", a +% 10)?
    io.println(&mut out, "saturating: {}", a.saturating_add(10))?
    io.println(&mut out, "checked: {}", (a.checked_add(10) ?? 0))?
    io.println(&mut out, "digit: {}", to_digit(b'7') ?? 0)?
    io.println(&mut out, "average: {}", average(&[1u32, 2, 6]))?
    io.println(&mut out, "last: {:c}", last("abc") ?? b'?')?
    io.println(&mut out, "depth(10) = {}", depth(10)?)?
    match depth(100) {
        Ok(_) => io.println(&mut out, "deep: ok")?,
        Err(.StackExhausted) => io.println(&mut out, "deep: stack exhausted")?,
    }
    Ok()
}
```

```console
$ charmi run 14-no-panic-arithmetic.charmi
wrapping: 4
saturating: 255
checked: 0
digit: 7
average: 3
last: c
depth(10) = 10
deep: stack exhausted
```

- `+%` wraps, `saturating_add` clamps, `checked_add` returns an option.
- Tests on values (`if c >= b'0' and c <= b'9'`, `if xs.len == 0 { return }`) are facts the compiler uses.
- `Range(T, lo, hi)` carries a bound in the type, so values of that type need no checks later.
- Recursion must be bounded: `@recursive(max_depth = N)` makes call N+1 return `Err(.StackExhausted)`
  instead of overflowing the stack.
- Accumulating in a loop with `s += x` cannot be proven; write `s +%= x` (wrapping) or use `checked_add`.

Previous: [Guards and let-else](13-guards-and-let-else.md) | [Index](README.md) | Next: [Distinct types and units](15-distinct-types-and-units.md)

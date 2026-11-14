# 11. Errors

Errors are values. `E!T` is either `Ok(T)` or `Err(E)`, where `E` is usually an enum. `?` returns the error to
the caller; `match` handles it.

```charmi
import std.io

const ParseError = enum { Empty, BadDigit(u8), TooBig }

fn parse(s: []u8) ParseError!u32 {  // `E!T`: `Ok(T)` or `Err(E)`
    if s.len == 0 { return Err(.Empty) }
    var v: u32 = 0
    for c in s {
        if c < b'0' or c > b'9' { return Err(.BadDigit(c)) }
        v = v.checked_mul(10) ?? return Err(.TooBig)
        v = v.checked_add((c - b'0') as u32) ?? return Err(.TooBig)
    }
    Ok(v)
}

fn sum(a: []u8, b: []u8) ParseError!u32 {
    let x = parse(a)?  // `?` passes an error up to the caller
    let y = parse(b)?
    Ok(x +% y)
}

fn describe(r: ParseError!u32) []u8 {
    match r {
        Ok(_) => "ok",
        Err(.Empty) => "empty",
        Err(.BadDigit(_)) => "bad digit",
        Err(.TooBig) => "too big",
    }
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    match sum("12", "30") {
        Ok(v) => io.println(&mut out, "sum = {}", v)?,
        Err(_) => io.println(&mut out, "no sum")?,
    }
    let inputs: [4][]u8 = ["7", "", "4x", "99999999999"]
    for s in inputs { io.println(&mut out, "{:?}: {}", s, describe(parse(s)))? }
    io.println(&mut out, "is_err: {}", parse("x").is_err())?
    let v = parse("5")?  // in `main`, an error ends the program with `error: Variant`, exit 1
    io.println(&mut out, "v = {}", v)?
    Ok()
}
```

```console
$ charmi run 11-errors.charmi
sum = 42
"7": ok
"": empty
"4x": bad digit
"99999999999": too big
is_err: true
v = 5
```

- `Err(.Empty)` is short for `Err(ParseError.Empty)` where the type is known.
- `??` does not work on `E!T` (it would throw the error away); use `match`, `is_ok()`, `ok()`, or `?`.
- When an error leaves `main`, the program prints it and exits with status 1: the variant's name (for example
  `error: BadDigit`), or, when the error enum has a `{}` method
  `pub fn format(self: &Self, w: dyn io.Writer) io.IoError!void`, what it writes (`error: invalid value 209,
  expected 210`), so a payload reaches the user without a `match` in `main` (decisions D-3270).
- `v.checked_mul(10)` returns `None` on overflow, which `?? return Err(.TooBig)` turns into an error.

Previous: [Options](10-options.md) | [Index](README.md) | Next: [Error sets and lifting](12-error-sets-and-lifting.md)

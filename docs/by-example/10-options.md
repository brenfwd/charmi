# 10. Options

`?T` is either `Some(x)` or `None`. There is no null and no `unwrap`: you handle the `None` case where it
matters.

```charmi
import std.io

fn find(xs: []u32, want: u32) ?usize {  // `?T`: a value or `None`
    for (i, x) in xs.enumerate() { if x == want { return Some(i) } }
    None
}

fn first_two(xs: []u32) ?u32 {
    let a = xs.get(0)?  // `?` returns `None` early
    let b = xs.get(1)?
    Some(*a +% *b)
}

const LookupError = enum { Missing }

fn index_of(xs: []u32, want: u32) LookupError!usize {
    let i = find(xs, want).ok_or(.Missing)?  // `None` becomes the error `.Missing`
    Ok(i)
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let xs = [4u32, 8, 15, 16]
    let i = find(&xs, 15) ?? 99  // `??` gives a fallback
    let j = find(&xs, 42) ?? 99
    out.println("found at {}, missing gives {}", i, j)?
    if find(&xs, 16) is Some(k) { out.println("16 is at {}", k)? }
    let doubled = find(&xs, 8).map(fn (k: usize) usize { k *% 2 })
    out.println("doubled: {}, is_some: {}", doubled ?? 0, doubled.is_some())?
    out.println("first two: {}", first_two(&xs) ?? 0)?
    out.println("first two of []: {}", first_two(&[]) ?? 0)?
    let none: ?u32 = None
    out.println(
        "chained: {}",
        none ?? find(&xs, 4).map(fn (k: usize) u32 { u32.try_from(k) ?? 0 }) ?? 7,
    )?
    out.println("equal: {}", find(&xs, 4) == Some(0))?
    out.println(
        "ok_or: {}, missing is err: {}",
        index_of(&xs, 15).ok() ?? 0,
        index_of(&xs, 42).is_err(),
    )?
    Ok()
}
```

```console
$ charmi run 10-options.charmi
found at 2, missing gives 99
16 is at 3
doubled: 2, is_some: true
first two: 12
first two of []: 0
chained: 0
equal: true
ok_or: 2, missing is err: true
```

- `opt ?? alt` gives a fallback. `alt` can be another option, `return ..`, or `break`. It is checked
  against the payload type, so `names.get(k) ?? &""` (a `?&[]u8` from a `[_][]u8`) needs no cast.
- Through a reference, `??` gives a reference: with `r: &?T`, `r ?? alt` is a `&T` and moves nothing
  (`let name = &user.name ?? return`); `*r ?? 0` copies the value out instead.
- `?` on an option returns `None` from a function that returns an option.
- `opt.ok_or(.Missing)?` turns `None` into an error, for a function that returns `E!T` where an absent value is
  the error (`.Missing` is a variant of that function's error enum). `ok_or_else(fn () { .. })` builds the error
  only for `None`. `?` on an option in an `E!T` function without it is T0001, and its help suggests this.
- `if o is Some(x) { .. }` runs only when there is a value.
- `xs.get(i)` returns `?&T`, a reference into the slice; `*a` reads it.
- `map` is generic over the closure's result, so the closure here spells out its types. Where a `fn(A) R` type is
  expected, they can be left out (see [Closures](17-closures.md)).

Previous: [Formatting and printing](09-formatting.md) | [Index](README.md) | Next: [Errors](11-errors.md)

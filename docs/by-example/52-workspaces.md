# 52. Workspaces

A workspace is several packages that share one `charmi.lock`, one `target/` and one set of profiles. The root
`charmi.toml` only needs a `[workspace]` table; every other file belongs to a member.

`charmi.toml`
```toml
[workspace]
members = ["crates/*"]
```

`crates/geometry/charmi.toml`
```toml
[package]
name = "geometry"
```

`crates/geometry/src/shapes.charmi`
```charmi
import std.testing

/// The area of a `w` by `h` rectangle.
pub fn area(w: u32, h: u32) u32 { w *% h }

test "area" {
    testing.expect_eq(u32, 12, area(3, 4))?
}
```

`crates/textkit/charmi.toml`
```toml
[package]
name = "textkit"
```

`crates/textkit/src/count.charmi`
```charmi
import std.str.Str
import std.testing

/// The number of vowels in `s`.
pub fn vowels(s: Str) usize {
    var n: usize = 0
    for c in s.as_bytes() {
        if c == b'a' or c == b'e' or c == b'i' or c == b'o' or c == b'u' { n = n +% 1 }
    }
    n
}

test "vowels" {
    testing.expect_eq(usize, 5, vowels("education"))?
}
```

`crates/app/charmi.toml`
```toml
[package]
name = "app"

[dependencies]
geometry = { path = "../geometry" }
textkit = { path = "../textkit" }
```

`crates/app/src/main.charmi`
```charmi
import geometry.shapes
import std.io
import textkit.count

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    io.println(&mut out, "area {}, vowels {}", shapes.area(3, 4), count.vowels("education"))?
    Ok()
}
```

```console
$ charmi run -p app
area 12, vowels 5
```

```console
$ charmi test -j 2
     Testing app
no tests found
test result: ok. 0 passed; 0 failed; 0 filtered out
     Testing geometry
test shapes: "area" ... ok

test result: ok. 1 passed; 0 failed; 0 filtered out
     Testing textkit
test count: "vowels" ... ok

test result: ok. 1 passed; 0 failed; 0 filtered out
```

- `members = ["crates/*"]` is a glob, so `charmi new crates/NAME` adds a member with nothing else to edit. A member
  that depends on another names it with a path: `geometry = { path = "../geometry" }`.
- `charmi run -p app` picks one member. `charmi build` builds every program member; `charmi test` tests every
  member and ends with a summary naming any that failed.
- Members are listed in alphabetical order; `app` has no tests, which is fine. `charmi new crates/NAME` creates a member. `+%` and `*%` are wrapping arithmetic, which Charmi asks for where overflow is not ruled out.
- `-j N` (or `--jobs N`) works on `build`, `check` and `test`: `N` members at a time, each in its own process. The
  output stays in member order, so it does not depend on which finished first, and `-j auto` picks the CPU count
  as far as memory holds. A compile takes 1.5 to 3 GB, so `-j` is also how you spend memory on speed.
- `build` and `check` stop starting members after the first failure and say so:
  `note: stopped after a failure; 2 packages not built (geometry, textkit)`.
  `--keep-going` finishes the rest and reports every error. `test` always reports every member.
- `charmi build --workspace --exclude lint` and `charmi tree -p app` select members; see
  [Getting started](../getting-started.md) for the rest.

Previous: [Build options](51-build-options.md) | [Index](README.md) | Next: [TLS](53-tls.md)

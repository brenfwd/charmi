# 15. Distinct types and units

`distinct T` makes a new type with the same representation as `T`. It does not mix with `T` or with other
distinct types, so ids and units cannot be swapped by mistake.

```charmi
import std.collections.Map
import std.io

const UserId = distinct u32  // a new type: not interchangeable with u32
const Meters = distinct(.additive) f64  // adds `+`, `-` and scaling by f64
const Seconds = distinct(.additive) f64

fn speed(d: Meters, t: Seconds) f64 { d.raw() / t.raw() }

fn total(legs: []Meters) Meters {
    var s: Meters = 0.0
    for x in legs { s += x }
    s
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let id: UserId = 7  // a literal coerces
    let other = UserId.from(8)
    io.println(&mut out, "ids equal: {}, raw {}", id == other, other.raw())?

    var names = Map(UserId, []u8).init(env.allocator())  // distinct types hash and compare
    defer names.deinit()
    _ = names.insert(id, "ada")?
    if names.get(&id) is Some(name) { io.println(&mut out, "user {}: {}", id.raw(), *name)? }

    let d = total(&[Meters.from(100.0), Meters.from(50.0)]) * 2.0
    io.println(&mut out, "distance {} m, speed {} m/s", d.raw(), speed(d, Seconds.from(60.0)))?
    // `speed(Seconds.from(1.0), d)` would not compile: the units are swapped.
    Ok()
}
```

```console
$ charmi run 15-distinct-types-and-units.charmi
ids equal: false, raw 8
user 7: ada
distance 300.0 m, speed 5.0 m/s
```

- A plain `distinct u32` has comparison and hashing only, so it works as a `Map` key.
- `distinct(.additive) f64` also has `+`, `-` and scaling by the base type: units of measure.
- `distinct(.all) i64` has every operator.
- `UserId.from(x)` goes in, `id.raw()` goes out. A literal coerces directly.
- `distinct(.niche = u32.MAX) u32` makes `?UserId` four bytes (spec section on typed ids). `UserId.MAX` is then the
  largest valid id, a `UserId` (`u32.MAX - 1`), and `UserId.niche` is `Some(u32.MAX)`.

Previous: [No-panic arithmetic](14-no-panic-arithmetic.md) | [Index](README.md) | Next: [Generics and comptime](16-generics-and-comptime.md)

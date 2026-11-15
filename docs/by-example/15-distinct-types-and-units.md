# 15. Distinct types and units

`distinct T` makes a new type with the same representation as `T`. It does not mix with `T` or with other
distinct types, so ids and units cannot be swapped by mistake.

```charmi
import std.collections.Map
import std.io

const UserId = distinct u32  // a new type: not interchangeable with u32
const Meters = distinct(.additive) f64  // adds `+`, `-` and scaling by f64
const Seconds = distinct(.additive) f64

const Speed = Meters / Seconds  // a unit of measure: the product of two units
const Millis = distinct(.additive, .scale = Seconds / 1000) i64  // 1 Millis is Seconds / 1000
const Micros = distinct(.additive, .scale = Millis / 1000) i64
const Kilometers = distinct(.additive, .scale = Meters * 1000) f64
const Hours = distinct(.additive, .scale = Seconds * 3600) f64

fn speed(d: Meters, t: Seconds) Speed { d / t }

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
    let v = speed(d, Seconds.from(60.0))
    let back: Meters = v * Seconds.from(60.0)  // Meters/Seconds * Seconds is Meters
    io.println(&mut out, "distance {} m, speed {} m/s, ratio {}", d, v, back / d)?
    io.println(&mut out, "debug {:?}, unit {:u}", v, v)?  // `{:?}` adds the unit, `{:u}` is the unit alone
    let lap = Millis.from(1500)
    io.println(&mut out, "lap speed {} m/s", speed(d, lap.to(Seconds)))?  // i64 milliseconds to f64 seconds
    let kmh = Kilometers.from(90.0) / Hours.from(1.0)  // Kilometers/Hours
    io.println(&mut out, "90 km/h is {} m/s", kmh.to(Meters / Seconds))?  // factor by factor: 1000 / 3600
    let t = Seconds.from(1.2346)
    if t.to_round(Millis) is Some(ms) { io.println(&mut out, "{} s is {} ms", t, ms)? }  // ?Millis: NaN has none
    let early = Micros.from(-1500)
    let (lo, near, hi) = (early.to_floor(Millis), early.to_round(Millis), early.to_ceil(Millis))
    io.println(&mut out, "{:?}: floor {}, round {}, ceil {}", early, lo, near, hi)?
    // `speed(Seconds.from(1.0), d)` would not compile: the units are swapped.
    Ok()
}
```

```console
$ charmi run 15-distinct-types-and-units.charmi
ids equal: false, raw 8
user 7: ada
distance 300.0 m, speed 5.0 m/s, ratio 1.0
debug 5.0 Speed, unit Speed
lap speed 200.0 m/s
90 km/h is 25.0 m/s
1.2346 s is 1235 ms
-1500 Micros: floor -2, round -2, ceil -1
```

- A plain `distinct u32` has comparison and hashing only, so it works as a `Map` key.
- `distinct(.additive) f64` also has `+`, `-` and scaling by the base type, and is a unit of measure: `*` and `/`
  of two units give the product (`Meters / Seconds`), which you can also write as a type. Units that cancel give
  the base: `back / d` is a plain `f64`. A wrong formula names both units and the factor between them: "expected
  `Meters/Seconds^2`, found `Speed`", help "`Speed` is `Meters/Seconds^2` times `Seconds`: check the formula".
  Messages print a product by the `const` that names it (`Speed`), else by its factors in the order the units
  are declared (`Meters/Seconds^2`). Like F#'s `float<m/s>`, but the units are ordinary types: no new syntax
  beyond `*` and `/` in a type.
- `.scale = Seconds / 1000` declares a unit as a multiple of another, and `x.to(U)` converts: `lap.to(Seconds)`
  turns `i64` milliseconds into `f64` seconds, and `(km / h).to(Meters / Seconds)` converts factor by factor. A
  conversion that could lose something (a float unit into an integer one, `Micros` into `Millis`) does not compile;
  say how instead: `x.to_round(Millis)` (nearest), `x.to_floor(Millis)` (down), `x.to_ceil(Millis)` (up) or
  `x.checked_to(Millis)` (`None` unless exact); for -1500 microseconds floor and round give -2 ms, ceil -1 ms. The result is `?Millis` where a value may not fit (a float may be NaN), else `Millis`.
- `{}` prints a unit value as its number (`d`, not `d.raw()`), like F#'s `printf`: write the unit in the format
  text, or let `{:?}` append it (`5.0 Speed`) and `{:u}` print it alone.
- `distinct(.all) i64` has every operator.
- `UserId.from(x)` goes in, `id.raw()` goes out. A literal coerces directly.
- `distinct(.niche = u32.MAX) u32` makes `?UserId` four bytes (spec section on typed ids). `UserId.MAX` is then the
  largest valid id, a `UserId` (`u32.MAX - 1`), and `UserId.niche` is `Some(u32.MAX)`.

Previous: [No-panic arithmetic](14-no-panic-arithmetic.md) | [Index](README.md) | Next: [Generics and comptime](16-generics-and-comptime.md)

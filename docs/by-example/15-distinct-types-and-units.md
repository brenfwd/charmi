# 15. Distinct types and units

`distinct T` makes a new type with the same representation as `T`. It does not mix with `T` or with other
distinct types, so ids and units cannot be swapped by mistake.  `distinct(.secret) T` is for timing-safe code: the
compiler refuses every operation whose time or memory access would depend on the value, and `std.ct` has the
constant-time replacements (spec 3.1, "Secret types").

```charmi
import std.collections.Map
import std.ct
import std.io

const UserId = distinct u32  // a new type: not interchangeable with u32
const Meters = distinct(.additive) f64  // adds `+`, `-` and scaling by f64
const Seconds = distinct(.additive) f64

const Speed = Meters / Seconds  // a unit of measure: the product of two units
const Millis = distinct(.additive, .scale = Seconds / 1000) i64  // 1 Millis is Seconds / 1000
const Micros = distinct(.additive, .scale = Millis / 1000) i64
const Kilometers = distinct(.additive, .scale = Meters * 1000) f64
const Hours = distinct(.additive, .scale = Seconds * 3600) f64
@unit_symbol("nmi")  // its symbol after `in` (`f64 in nmi`, `3.0 in nmi`), here and where imported; no `knmi`
const NauticalMiles = distinct(.additive, .scale = Meters * 1852) f64

fn speed(d: Meters, t: Seconds) Speed { d / t }

fn total(legs: []Meters) Meters {
    var s: Meters = 0.0
    for x in legs { s += x }
    s
}

// `.secret`: arithmetic and bitwise operators only.  `==`, `<`, `match`, `if`,
// indexing, a secret shift amount, `/` by a variable and `as` out are compile
// errors (T070); std.ct's masks replace them, and `declassify("why")` is the
// one way out, with its reason, for review.
const Byte = distinct(.secret) u8
const Limb = distinct(.secret) u64
const Wide = distinct(.secret) u128  // `as` between secret types widens, or keeps the low bits

fn mul_wide(a: Limb, b: Limb) Wide { (a as Wide) *% (b as Wide) }  // modular arithmetic: `+%`, `*%`

fn tag_ok(tag: []Byte, expected: []Byte) bool {
    let same = ct.eq_all(tag, expected)  // all ones or zero, in constant time
    (same & 1).declassify("the MAC check's result is public") == 1
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let id: UserId = 7  // a literal coerces
    let other = UserId.from(8)
    out.println("ids equal: {}, raw {}", id == other, other.raw())?

    var names = Map(UserId, []u8).init(env.allocator())  // distinct types hash and compare
    defer names.deinit()
    _ = names.insert(id, "ada")?
    if names.get(&id) is Some(name) { out.println("user {}: {}", id.raw(), *name)? }

    let d = total(&[Meters.from(100.0), Meters.from(50.0)]) * 2.0
    let v = speed(d, Seconds.from(60.0))
    let back: Meters = v * Seconds.from(60.0)  // Meters/Seconds * Seconds is Meters
    out.println("distance {} m, speed {} m/s, ratio {}", d, v, back / d)?
    out.println("debug {:?}, unit {:u}", v, v)?  // `{:?}` adds the unit, `{:u}` is the unit alone
    let lap = Millis.from(1500)
    out.println("lap speed {} m/s", speed(d, lap.to(Seconds)))?  // i64 milliseconds to f64 seconds
    let kmh = Kilometers.from(90.0) / Hours.from(1.0)  // Kilometers/Hours
    out.println("90 km/h is {} m/s", kmh.to(Meters / Seconds))?  // factor by factor: 1000 / 3600
    let g: f64 in m/s^2 = 9.81  // SI symbols: std.units' units, nothing to declare
    let fall: f64 in s = 2.0
    let drop: f64 in m = g * fall * fall / 2.0
    out.println("falls {:?} in {:?}", drop, fall)?
    let thrust = 2.5 in kN  // a literal in a unit; any SI prefix on any SI symbol
    let pulse = 250 in ms  // over i64: `ms` has whole milliseconds
    out.println(
        "{:?} is {:?}; {:?} is {:?}",
        thrust,
        thrust.to(f64 in N),
        pulse,
        pulse.to(i64 in µs),
    )?
    out.println("a foot is {:?}", (12.0 in inch).to(f64 in m))?  // `inch`: `in` is a keyword
    out.println("{:?} is {} m", 3.0 in nmi, (3.0 in nmi).to(Meters))?
    let t = Seconds.from(1.2346)
    if t.to_round(Millis) is Some(ms) { out.println("{} s is {} ms", t, ms)? }  // ?Millis: NaN has none
    let early = Micros.from(-1500)
    let (lo, near, hi) = (early.to_floor(Millis), early.to_round(Millis), early.to_ceil(Millis))
    out.println("{:?}: floor {}, round {}, ceil {}", early, lo, near, hi)?
    // `speed(Seconds.from(1.0), d)` would not compile: the units are swapped.
    let tag: [3]Byte = [1, 2, 3]
    out.println("tag ok: {}", tag_ok(&tag, &tag))?
    let high = mul_wide(Limb.from(u64.MAX), 2) >> 64
    out.println("high limb: {}", high.declassify("example output"))?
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
falls 19.62 m in 2.0 s
2.5 kN is 2500.0 N; 250 ms is 250000 µs
a foot is 0.3048 m
3.0 nmi is 5556.0 m
1.2346 s is 1235 ms
-1500 Micros: floor -2, round -2, ceil -1
tag ok: true
high limb: 1
```

- A plain `distinct u32` has comparison and hashing only, so it works as a `Map` key.
- `distinct(.additive) f64` also has `+`, `-` and scaling by the base type, and is a unit of measure: `*` and `/`
  of two units give the product (`Meters / Seconds`), which you can also write as a type. Units that cancel give
  the base: `back / d` is a plain `f64`. A wrong formula names both units and the factor between them: "expected
  `Meters/Seconds^2`, found `Meters/Seconds`", help "`Meters/Seconds` is `Meters/Seconds^2` times `Seconds`: check
  the formula". Messages print a product by its factors, in the order the units are declared, not by an alias
  (`Speed` prints as `Meters/Seconds`). Like F#'s `float<m/s>`, but the units are ordinary types (and `f64 in m/s`
  below is F#'s spelling without declaring `m` and `s`).
- `f64 in m/s^2` spells a unit with SI symbols: `m`, `s`, `kg`, `N`, `Hz`, `km`, `ms`, ... name the units of
  `std.units`, with no declaration or import, and the symbols exist only after `in` (a variable `m` is
  untouched). Before: `const Meters = distinct(.additive) f64`, `const Seconds = ...`, `const Accel = Meters /
  (Seconds * Seconds)`, then `let g: Accel`; after: `let g: f64 in m/s^2`. It is the same type as
  `std.units.Meters / (std.units.Seconds * std.units.Seconds)`, and this file's messages and `{:?}` print it as
  written (`19.62 m`). `i64 in ms` is whole milliseconds; `f64 in kg*m/s^2` and `f64 in N` are one type.
- `.scale = Seconds / 1000` declares a unit as a multiple of another, and `x.to(U)` converts: `lap.to(Seconds)`
  turns `i64` milliseconds into `f64` seconds, and `(km / h).to(Meters / Seconds)` converts factor by factor. A
  conversion that could lose something (a float unit into an integer one, `Micros` into `Millis`) does not compile;
  say how instead: `x.to_round(Millis)` (nearest), `x.to_floor(Millis)` (down) or `x.checked_to(Millis)` (`None`
  unless exact). The result is `?Millis` where a value may not fit (a float may be NaN), else `Millis`.
- `{}` prints a unit value as its number (`d`, not `d.raw()`), like F#'s `printf`: write the unit in the format
  text.
- `distinct(.all) i64` has every operator.
- `UserId.from(x)` goes in, `id.raw()` goes out. A literal coerces directly.
- `distinct(.niche = u32.MAX) u32` makes `?UserId` four bytes (spec section on typed ids). `UserId.MAX` is then the
  largest valid id, a `UserId` (`u32.MAX - 1`), and `UserId.niche` is `Some(u32.MAX)`.

Previous: [No-panic arithmetic](14-no-panic-arithmetic.md) | [Index](README.md) | Next: [Generics and comptime](16-generics-and-comptime.md)

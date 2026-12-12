## 3. Type system

Every type has a **kind**: `free` (may be copied and discarded implicitly) or `linear` (must be consumed exactly once). Kind is computed, never guessed: a type is linear if it is declared `linear` or contains any linear component.

### Primitive types (all free)

| Type | Notes |
| --- | --- |
| `bool` | `true`, `false` |
| `i8 i16 i32 i64 i128`, `u8 ... u128` | two's complement |
| `isize`, `usize` | 64 bits on every target, wasm32 included (at least the pointer width) |
| `f32`, `f64` | strict IEEE 754 (see below) |
| `void` | zero-sized unit, value `{}` |
| `never` | type of `return`, `break`, `std.process.exit` and `fatal`, `unsafe` `std.process.abort()` (5.6); coerces to anything |
| `type` | comptime-only; values are types |
| `comptime_int`, `comptime_float` | arbitrary precision, comptime-only |
| `Range(T, lo, hi)` | integer `T` statically known to lie in `[lo, hi)`; see section 5 |

**Strict floats.** `f32` and `f64` arithmetic (`+ - * /`, `%`, comparisons, conversions, and the vector forms) is IEEE 754 binary32/binary64 on every target (x86-64, aarch64, wasm32), rounded to nearest-even, and the result is the same bits on all of them. charmc never fuses, reassociates or widens: `x * y + z` is a multiply and an add, each rounded, never an FMA, whatever the optimization level or CPU features (no `fmuladd`, no `contract` or other fast-math flag in the IR; x86-64 uses SSE2 and never x87). The one way to fuse is the explicit `std.math.float.fma(x, y, z)` / `fma_f32` and the vector method `v.fma(b, c)`, which round once. `std.math.float`'s transcendental and libm functions link LLVM-libc's correctly rounded / IEEE-exact libm and evaluate through the same implementation at compile time, so compile-time tables and run-time calls produce the same bits. A port that must match another program bit for bit (a game's world generator) can rely on this.

### Compound types

- **Structs:** `struct { x: i32, y: i32 }`. Nominal: each `struct` expression creates a distinct type. Named by binding: `const Point = struct { ... }`. A struct literal evaluates its field values in the order they are written, not in declaration order (`S { b: f(), a: g() }` calls `f` first).
- **Field defaults**: a field may be declared `name: T = value`; a struct literal that leaves the field out gets `value`, so `const Zlib = struct { pub window: u8, pub level: u8 = 6 }` is built as `Zlib { window: 15 }` or `Zlib { window: 15, level: 9 }`, and `S {}` sets every field to its default.  `value` is a compile-time constant of type `T`, checked and evaluated once, where the struct is declared (it may name that module's private items; in a generic struct, once per instance), also when no literal uses it: a value comptime code cannot compute is `C0001` / `C0003`, one of another type `T0001`, one that needs the struct's own default `T0002`.  A default does not change who may build the struct: a field another module cannot see still makes its literal `N0102`, defaulted or not.  A union member, and a field of a linear type, cannot have a default (`T0506`: a constant is copied into every literal; a linear value is made by code).  A literal that leaves out a field without a default is `T0404`, whose help offers both fixes.  Patterns are unchanged: `..` names the fields left out.
- **Parameter defaults**: a function's trailing parameters may be declared `name: T = value`, and a call may leave out any suffix of them: `fn join(xs: []Str, sep: []u8 = ", ") String` is called `join(xs)` or `join(xs, " | ")`; a method too (`p.scaled()` for `fn scaled(self: &P, by: i32 = 2)`), and a generic function (`first(i32, x)` for `fn first(comptime T: type, x: T, n: usize = 3)`).  `value` follows field defaults: a compile-time constant of type `T` (a literal, a `const`, constant arithmetic, a struct literal, an enum shorthand, a call comptime code can evaluate), checked and evaluated once where the function is declared (it may name that module's private items, never another parameter), also when no call uses it; the call site passes it, so the function itself, its `fn(..)` type and a `dyn` view keep every parameter: `let f: fn([]Str, []u8) String = join` is called with both arguments.  There are no named arguments, so only trailing parameters may have defaults; a parameter without a default after one with a default, and a default on a closure's, an `extern` function's, an interface method's, a test's or a variadic parameter, or on a parameter of a linear type, is `T0506`.  A call that leaves out a parameter without a default is `T0101` (`` `d` takes 2 to 4 arguments but 1 was given ``), whose help names the missing parameter and shows the defaults as `name = value`.  A `comptime` parameter may have a default too: `fn Service(comptime S: type, comptime Role: type = PeerRole) type` is called `Service(Kv)` or `Service(Kv, KvRole)`, and `Service(Kv)` is the same instance as `Service(Kv, PeerRole)`.  Its default is evaluated like a written comptime argument where a call leaves it out, in the function's own scope, so it may name the earlier comptime parameters (`fn Pair(comptime A: type, comptime B: type = A) type`); a default of the wrong type is `T0001` at the default.  Like a run-time default, a comptime default that names no parameter (nor does its parameter's type) is checked once at the declaration, even when no call uses it (`comptime T: type = Nope` is `N0001`, `comptime R: type = 3` is `T0001`, whose help shows `comptime R: type = u32`), and a call that leaves it out then reports nothing more; one that names an earlier parameter is checked where a call uses it, the first place its value is known.  More than about three options belong in an options struct with field defaults (`connect(addr, Opts { retries: 5 })`).  A default (or a `const`) of a type that is not Copy, say a struct holding a `?dyn io.Writer`, is built afresh at each use, so each call owns its value (as Rust's `const`); a Copy aggregate stays one shared read-only object.
- **Linear structs:** `linear struct { fd: i32 }`. Also linear: any struct with a linear field.
- **Enums (tagged unions):** `enum { Ok(T), Err(E) }`, `enum(u8) { Red, Green }` for explicit tag type. Without one, the tag is the smallest unsigned integer that numbers every variant (`u8` up to 256 variants, then `u16`). Linear if declared `linear` or any payload is linear.
  An enum without payloads and with a tag type may number its variants: `enum(u8) { Add = 1, Sub = 2, Mul }`; a variant without `= N` is the previous one plus 1, the first is 0; the values are constant integers that fit the tag type and are distinct (T0505).  `e as u8` gives the discriminant, `E.try_from(n)` (an `?E`, `None` for a value no variant has, also one that does not fit the tag type; without `= N` the number is the variant's index) is its inverse, `match` and `==` see the variants; `@tag_of(&e)` stays the variant's index (the stored tag is the index, so the enum's byte read through a raw pointer shows the index, not the discriminant; a `@repr(c)` enum stores the discriminant: 7.2; `@bit_cast` takes no enum, 10.2).
- **Equality.**  `==` and `!=` are defined on integers, floats, `bool`, raw pointers (by address), `?T`, `[]T`, `[N]T` and `&[N]T`, and on tuples, structs and enums whose every part is comparable, where `T` is again comparable: variants are equal when they are the same variant and, with a payload, their payloads are equal; `None == None`, `Some(a) == Some(b)` iff `a == b`; tuples and structs are equal when their parts are, in declaration order (the *derived* `==`); slices and arrays are equal when their lengths and then their elements are (`s == "fn"` compares contents, never pointers; a `[]T`, an `&[N]T` and a `[N]T` compare with each other).  A comparison reads its operands (a linear enum is not consumed).  Floats compare as `==` on floats does, so a slice holding a NaN is not equal to itself.  A struct or enum has no derived `==` when it declares its own `eql` method (its author decides what equal means: call `a.eql(&b)`), when it is linear, a closure or a union, when it contains itself, or, seen from another module, when a field is private (`pub(package)` counts as visible); T0006 then names the part that stops it.  Not defined (T0006): structs and enums as just listed, results `E!T`, inferred error sets, views (`dyn`), and the ordering operators on any of these.
- **Ordering.**  `<`, `<=`, `>` and `>=` are defined on integers and floats, and on `[]T`, `[N]T` and `&[N]T` of an integer `T`, lexicographically: the first element where the operands differ decides, and when one is a prefix of the other the shorter is less (`"app" < "apple"`).  `Str` and `String` order by their bytes (code point order), as `==` compares them: `name < "m"`, `a >= b`; `a.cmp(b)` returns the `mem.Order`.  Structs, tuples, enums, `?T`, and sequences of floats or of anything else have no ordering operators (T0006; give a struct a `less` method).
- **Untagged unions:** `union { a: u32, b: f32 }`. Reading a field is `unsafe`. Fields must be free.
- **Arrays:** `[N]T`, length a comptime `usize`. Kind follows `T`.  Array repetition `[x] ** N` repeats a copyable element `N` times, or an expression that holds no linear value or `&mut` reference at run time — such as `[None] ** N` for `[N]?Linear`, `[Slot { item: None }] ** N` for a non-`linear` struct with empty optional fields, or `[[None] ** M] ** N` — while repeating a linear value or `&mut` (`[Some(x)] ** N`, `[Token {}] ** N`) is `T0001`.  In the type of a `let`, `var` or `const` whose initializer is an array literal, the length may be written `_` and is the literal's element count: `const CODES: [_][]u8 = ["E001", "E002"]` is a `[2][]u8`, so adding an entry never means recounting (nested too: `[_][_]u8 = [[1, 2], [3, 4]]` and `[2][_]u8` count the first element).  The elements are still checked against `T`.  Anywhere else (a field, a parameter, a return type) with a non-literal initializer (a call, `[x] ** N`) and for a nested `[_]` of an empty literal `[_]` is T0005 (a field or parameter of any length is a slice `[]T`); inside a pipeline's right-hand side `_` stays the pipeline's value (`3 |> [_]u32` is `[3]u32`).
- **Slices:** `[]T` is a fat pointer (ptr, len) to borrowed data; always free (it is a borrow).
- **References:** `&T` (shared, free, copyable) and `&mut T` (exclusive, free but not copyable: moved like an affine value, released at end of its scope). See section 4.
- **Owning pointer:** `Box(T)` from std, linear; it keeps the allocator it was made with. `Box(T).init(alloc, x)` returns `AllocError!Box(T)` for a disposable T (a value it cannot store is destroyed through its own deinit); `Box(T).try_init(alloc, x)` returns `(AllocError, T)!Box(T)` for every T. Freed by `box.deinit()` or consumed by `box.unbox()`; neither takes an allocator.
- **Raw pointers:** `*T`, `*mut T`, `?*T` (nullable). Free. Dereference only in `unsafe`; they hold no loan, so the `unsafe` code vouches that the pointee is alive (7.1).
- **Optionals:** `?T` is sugar for std `Option(T)` = `enum { Some(T), None }`.
- **Results:** `E!T` is sugar for `Result(T, E)` = `enum { Ok(T), Err(E) }`. `!T` infers the error set (section 5.1).
- **Function types:** `fn(i32, i32) i32`, or with parameter names, `fn(key: []u8, n: u64) u64`: every parameter named or none (`S0001` at the first that breaks the rule, or at a name used twice), `@noescape` / `@escapes` before the name.  The names document the parameters and are not part of the type: `fn(key: []u8) u64` and `fn([]u8) u64` are the same type, and the formatter keeps them.  Function values are free. Closures: see 3.3.
- **Tuples:** `(A, B, C)` anonymous structs with fields `.0 .1 .2`.
- **Vectors:** `Vector(N, T)`, N lanes of an integer, float or `bool` type for SIMD (3.6). Free.
- **Distinct types:** `const NodeId = distinct u32` makes a new nominal type with the representation of an integer or float base; two `distinct u32` are different types and the type prints by its name.  A literal coerces to it where it is expected (`let n: NodeId = 3`); `NodeId.from(x)` converts a base value in and `n.raw()` takes it out; mixing with the base or another distinct type in an operator is T1101, `as` into it is T0402 (`n as u64` out of it widens like the base).  Operators come in opt-in sets: the default is comparison and hashing (`==`, `<`, `Map(NodeId, V)` keys); `distinct(.additive) f64` adds `+` and `-` of two values, unary `-` and scaling by the base (`d * 2.0`, `d / k`); `distinct(.all) i64` has every operator and method of the base.  Others are T1102.  Integer rules (5.2) apply unchanged, `fmt` prints the base value, and an `extern "c"` signature may use it with the base's ABI.  `T.try_from(x)` converts any integer into an integer distinct type (`None` out of range).
- **Secret types:** `distinct(.secret) u8` is a distinct integer type for constant-time code (a float base is T1104).  Its values take part only in operations whose time and memory access do not depend on them: arithmetic, wrapping and bitwise operators, and `as` into a wider or narrower secret type.  A comparison or a branch on one, an index or a shift amount that is secret, `/` and `%` of a secret by anything but a constant, and `as` / `try_from` out of the type are T1104; `std.ct` has the constant-time replacements (masks, `ct.eq_all`), and `x.declassify("why")` is the one way out, a base value, with its reason written for review.  A literal coerces to it and `T.from(x)` converts a public value in.
- **Units of measure:** every `distinct(.additive)` type is a base unit; see "Units of measure" below for products, scales, conversions, printing and `std.units`.
- **Niches:** `const NodeId = distinct(.niche = u32.MAX) u32` names one base value that is never a `NodeId`; a bare `.niche` means the base's `MAX`, the usual choice for an id, so `distinct(.niche) u32` is the same type; `?NodeId` stores `None` as that value and has the size of `NodeId`.  The niche must be an integer constant in the base's range, the base an integer, and the type comparison-only (T1103 otherwise; so a niche never combines with `.scale`, which needs `.additive`).  The niche value where a `NodeId` is expected (a literal or constant), and `NodeId.from(x)` of an `x` not known at compile time, are T1103; `NodeId.try_from(x)` gives `None` for it.  `NodeId.MIN` and `NodeId.MAX` are the smallest and largest `NodeId`s, typed `NodeId` (the base's bounds stepped past the niche: `u32.MAX - 1` here), and `NodeId.niche` is `Some(u32.MAX)`, a `?u32`.  `std.collections.TypedArena(T, Id)` is the append-only table these ids index (`push(x) AllocError!Id`, `get(id) ?&T`).

  ```
  const NodeId = distinct u32
  const Meters = distinct(.additive) f64
  fn walk(legs: []Meters, k: f64) Meters {
      var s: Meters = 0.0
      for x in legs { s += x }
      s * k
  }
  const Seconds = distinct(.additive) f64
  fn speed(d: Meters, t: Seconds) Meters / Seconds { d / t }
  ```

#### Units of measure

##### Unit types

Every `distinct(.additive)` type is a base unit.  `*` and `/` of two units over one base give the product unit (`d / t : Meters/Seconds`, `v * t : Meters`), units that cancel give the base (`a / b : f64` for two `Meters`), and a base value or literal divided by a unit gives its inverse (`1.0 / t : 1/Seconds`).  In a type, `A * B`, `A / B` and `1 / B` of units name the product (`const Accel = Meters / (Seconds * Seconds)`, `fn f(..) Meters / Seconds`); one product is one type however it is written (factors print in one canonical order: `K * M / S` and `M * K / S` are `M*K/S`), and the number `1` is no scale (`1 * S`, `S * 1`, `S / 1` are `S`).  It prints by a `const` alias that names it (`const Force = Kilograms * Meters / (Seconds * Seconds)`: diagnostics, hover and `T.name` say `Force`): one declared in the module the diagnostic is about, else one declared beside its base units (`std.units.Newtons`), else by its factors (`Meters/Seconds^2`); a unit's name drops its module path unless another type has the same last name (`expected Seconds, found std.units.Seconds`).  Units over different bases do not combine (T1101); `*` or `/` of a non-unit in a type is I0002; a number in a unit (`const A = 2 / S`, `S * 60`) is T1101 naming the unit, whose help declares the multiple with a `.scale`.  The operation is the base's, so integer units keep the integer rules.  Mixing two scales of one quantity in an operator is T1101 / T0001 with the `.to` to write.

##### SI symbols

`N in U` is a unit of `std.units` spelled with SI symbols: `f64 in m/s`, `f64 in kg*m/s^2`, `f64 in 1/s`, `i64 in ms`.  `N` is a built-in number type; `U` is symbols, `1` (as `1/s`), `*` and `/` (left to right), `^n` / `^-n` (1 to 64) and parentheses.  `in` binds tighter than `[]`, `?` and `&` (`[]f64 in m` is a slice of `f64 in m`).  The symbols exist only after `in`, need no import (the compiler loads `std.units`) and are: `s m kg A K mol cd`, `N J W Pa Hz C V`, and the scaled units `ns us ms min h d mm cm km ft mi g mg L`; over `i64`, `ns us ms` are `Nanos`, `Micros`, `Millis`.  The type is the product of those units: `f64 in m/s` is `std.units.Meters / std.units.Seconds`, `f64 in N` is `f64 in kg*m/s^2`, `f64 in Hz` is `f64 in s^-1`.  In the module that writes it, diagnostics, hover and `T.name` print it as written (`f64 in m/s`) unless a `const` alias there names the unit, and `T.unit` (`{:?}`, `{:u}`) prints the symbols (`m/s`).  An unknown symbol is N0001 with the nearest one; a symbol whose unit is over another base (`f32 in m`, `i64 in s`) T1101; a unit that cancels, a power 0 or a number (`2*m`) I0002; anything else after `in` S0001.

Prefixes, values and symbols of your own: an SI prefix `k M G m u n` (`µ` or `μ` for `u`) goes on `s m g A K mol cd N J W Pa Hz C V L` and names the unit with that `.scale` over `f64`, as std.units declares `Kilometers` (`.scale = Meters * 1000`): `f64 in kN` has `.scale = Newtons * 1000`, `f64 in µA` `.scale = Amperes / 1000000`, one type in every module, converted with `.to` like any scaled unit.  A symbol of the table wins (`ms`, `km`, `kg`, `cd`, `min`, `mi` keep their meaning; `µs` is `us`), a prefix goes on no prefixed or non-SI symbol (`kkm`, `kft`: N0001), and a prefixed unit over `i64` is T1101.  The micro sign starts a name only after `in`, `*`, `/` or `(`.  Inches are `inch` (`in` is a keyword).  A number literal before `in` is a value: `3.0 in m/s` is `(f64 in m/s).from(3.0)`, a float literal over `f64`, an integer literal over `i64` when every symbol has a whole-number unit (`250 in ms`) and otherwise over `f64` (so `3 in m` asks for `3.0`); a suffix names the number type (`3.0f32 in m`: T1101).  Only a literal takes `in`: a variable converts with `.to(f64 in km)` or becomes a unit with `(f64 in m).from(x)`.  `-3.0 in m` is `-(3.0 in m)`.  `@unit_symbol("nmi")` before a unit's `const` (`.additive`) gives it the symbol `nmi` after `in` in that module and the modules that `import` it; the symbol is a name that is no SI symbol and no prefixed one (I0002), and on anything but a unit the attribute is T0701.  Hover on a symbol shows its unit and `.scale` (or the declaration of a symbol of yours).

A symbol of yours is visible where its module is imported (`import geo`, `import geo.*`) or the unit itself is (`import geo.NauticalMiles`), and takes no SI prefix (`knmi` is N0001: declare the scaled unit with a symbol of its own).  In a module that writes no symbols, `T.unit` (`{:?}`, `{:u}`) prints a unit with symbols when each of its factors has one, from a spelling elsewhere in the program or `@unit_symbol` (`m/s`, `kN`, `nmi`), unless that module declares an alias of it; a unit no module spelled prints by name (`Volts`).  After `in`, completion offers the symbols, and the prefixed ones of the prefix typed (`kN` after `k`).

##### Scales and conversion

`const Millis = distinct(.additive, .scale = Seconds / 1000) i64` declares a unit as `num / den` of another (`.scale = U * k`, `k * U`, `U / k`, `U * k / j`; `k`, `j` positive integer constants, a non-unit or a non-integer factor is I0002, `.scale` without `.additive` T1103).  `x.to(U)` converts a unit value to `U` when both reduce to the same unscaled units (derived units convert factor by factor: `(Kilometers / Hours).to(Meters / Seconds)`), over any bases: the base value is converted to `U`'s base and multiplied by the ratio (`Millis.from(1500).to(Seconds)` is `1.5`).  Into a float unit `.to` always applies (`i64` to `f64` rounded to the nearest, as `f64.round_from` does); into an integer unit only an exact up-scale over a base that holds every source value, whose `*` is proven like any other (5.2); a float unit into an integer one, a remainder (`Micros` to `Millis`) or a narrower base is T1102, two different quantities T1102, a non-unit target T0001.

##### Rounding conversions

`x.to_round(U)` (nearest, ties away from zero), `x.to_floor(U)` (toward negative infinity), `x.to_ceil(U)` (toward positive infinity) and `x.checked_to(U)` (`None` unless exact and in range) say what `.to` may not lose.  Into an integer unit `to_round` / `to_floor` / `to_ceil` give `U` when every result fits its base (`Micros.from(1500).to_floor(Millis)` is `Millis` 1) and `?U` when one may not (a float source: NaN or out of range; a narrower base); `checked_to` is always `?U` and takes integer units only (T1102 names `.to` or `to_round` otherwise).  Into a float unit they give a whole number of `U`.  T1102's help writes the one that applies (`x.to_floor(Millis)`, `x.to_round(Millis)?`, `x.checked_to(Small)?`).  For negative values: `Micros.from(-1500)` is `-2` by `to_floor` and `to_round`, `-1` by `to_ceil`.

##### Printing

`{}` prints a unit value as its number (`{}` of `Meters.from(3.0)` is `3.0`), so logs, CSV and JSON stay unchanged.  `{:?}` appends the unit (`93.5 Seconds`, `3.0 Meters/Seconds`, also inside a struct or array) and `{:u}` prints the unit alone (`Seconds`); `{:.2?}` rounds a float unit's number (`3.00 Meters/Seconds`); `{:u}` of a type that is no unit, or with `+`, `0` or a precision, is C0005.  Both read `T.unit` (3.2): the unit as diagnostics spell it, without module paths.

##### std.units

`std.units` declares the SI base units over `f64` (`Seconds`, `Meters`, `Kilograms`, `Amperes`, `Kelvins`, `Moles`, `Candelas`), their common scales (`Milliseconds`, `Hours`, `Kilometers`, `Inches`, `Grams`, `Liters`, ...), whole-number time over `i64` (`Nanos`, `Micros`, `Millis`) and derived units as products (`Newtons = Kilograms * Meters / (Seconds * Seconds)`, `Joules`, `Watts`, `Volts`, `Hertz`, `MetersPerSecond`); `f64 in m/s` names them by their SI symbols.

### 3.1 Methods

Functions declared inside a struct/enum body are associated functions. If the first parameter is named `self` with type `Self`, `&Self` or `&mut Self`, it is callable with method syntax `x.f()`. Method-call auto-borrows: `x.len()` where `len(self: &Self)` takes `&x` automatically. It never auto-moves a linear value; consuming calls must name the value (`tx.commit()` where `commit(self: Self)` is allowed because the receiver expression is a whole local and the move is visible).

An associated function (also an interface method) may be named after a built-in type, since it is only reached after a `.`: `fn i64(self: &mut Self, v: i64) Value` is called `fb.i64(0)` and `Wire.u8(7)`, and inside the body `i64` still names the type.  Module-level items, locals and associated constants still may not (N0002).

### 3.2 Type reflection (comptime only)

For `T: type`: `T.linear: bool`, `T.size: usize`, `T.align: usize`, `T.name: []u8`, `T.kind_of: TypeKind` (enum: Bool, Int, Float, Void, Never, Type, ComptimeInt, ComptimeFloat, Range, Pointer, Ref, Slice, Array, Tuple, Struct, Enum, Union, Fn, Code, Interface, Dyn, LinearDyn, Vector; an option `?T` is an Enum whose variants are `Some` with payload `T`, then `None`), `T.fields: []Field` for structs, `T.variants: []Variant` for enums, `T.decls` for associated functions and constants, `T.has(name): bool`, `T.satisfies(I): bool` (3.5), `T.view: bool` (a struct that holds a reference or a slice is a view type, 4.4; a reference or slice itself is not), `T.copyable: bool` (a by-value use copies the value: free and holding no `&mut`), `T.send` / `T.sync` (7.4), `T.child` (the element of an array or slice, the target of a reference or raw pointer, the integer type of a `Range`, the lane type of a vector); `T.lanes: usize` for vectors (3.6); `F.params` and `F.result` for a closure or `fn` type (below, 3.3); `T.unit: []u8`, the unit of measure as diagnostics spell it without module paths (`Meters/Seconds`, an alias's name such as `Force`), "" for a type that is no unit (what `{:?}` and `{:u}` print).  For an integer type, `T.MIN` / `T.MAX` (untyped integers; for a distinct type, values of `T` that skip its niche), `T.BITS`, `T.signed` and `T.niche: ?B`, the base value `?T` stores as `None` (`Some(N)` of the base `B` for `distinct(.niche = N) B`, `None` for any other integer type; generic code asks `T.niche == Some(0)` to know whether all-zero bits are a valid `T`).  For a float type, `T.INF`, `T.NAN`, `T.EPSILON`, `T.MAX` and `T.MIN_POSITIVE`.  A `T.fields` row has `f.name`, `f.ty`, `f.offset` (bytes), `f.owner`, `f.doc`, `f.is_pub` and `f.param_names` (below); a `T.variants` row has `v.name`, `v.payload: type`, `v.has_payload`, `v.tag` (the variant's index), `v.owner` and `v.doc`.

**Annotations**. A struct field, an enum variant and a `struct`, `enum` or `union` type expression (or the `const` that binds one, as for `@repr`) may carry user annotations: `@name`, `@name(arg)` or `@name(arg, k = v, ..)`, where `name` is not one of the compiler's attributes (`@link`, `@recursive`, `@intrinsic`, `@target_features`, `@export`, `@audited`, `@thread_spawn`, `@thread_start`, `@stack_hint`, `@satisfies`, `@send`, `@sync`, `@not_send`, `@not_sync`, `@repr`, `@from`, `@doc`, `@annotation`, `@cold`, `@no_trap`, `@release`, `@sealed`, `@result_below`, `@unit_symbol`, and the parameter attributes `@noescape` and `@escapes`); a builtin's name is not an attribute, so `@field(.Varint)` before a field is the annotation type `field`. `name` is a type path, one name or a dotted path written without spaces (`@json.field`: the struct type `field` of the imported module `json`; `@json .field` is `S0001`); it resolves like a type name in the declaring scope and must be an *annotation type*: a struct type `A` whose declaration is marked `@annotation` (`@annotation pub const A = struct { .. }`, or `const A = @annotation struct { .. }`). An unknown name is `N0001`; any other type, an unmarked struct included, is `T0701` (its help names the marker); `@annotation` with arguments, or before anything but a `struct` type expression or the `const` that binds one, is `I0002`; the annotation is the struct literal `A { k: v, .. }`, in which a field left out is its default when it has one (`max: u32 = 5`), else `None` when its type is `?T` and `false` when it is `bool` (any other field must be given: `T0404`), and at most one positional argument fills `A`'s first field; a bare name that spells a `bool` field of `A` is that field set to true (`@arg("Root", positional)` is `positional = true`, it is not the positional argument, and never refers to a constant of that name). An array literal given for a `[]T` or `?[]T` field is a static slice, at every depth (`@skip([3, 4])` is `skip { ids: &[3, 4] }`; `@orm.index([["a", "b"]])` is `keys: &[&["a", "b"]]`); the same holds for a comptime argument (`f([["a"]])` for `comptime keys: [][][]u8`). A field of type `EnumLiteral` (built in, comptime only: `name: []u8` and `at: Span`) takes `.Name` before any enum is known: `@requires(.Writer)` is `requires { role: EnumLiteral { name: "Writer", at: <the token> } }`; comptime code that knows the enum converts it, `const r: Role = req.role` (an `EnumLiteral` coerces to any enum in comptime code, `C0003` in run-time code), and a name that is no payload-less variant of `Role` is `N0004` at the `.Writer` token, with the nearest variant. It is type-checked and evaluated at compile time once, when the annotated type is created, so its errors are reported at the annotation. The same annotation type twice on one place, a compiler attribute on a field or variant (other than a variant's `@from` and `@doc`), and an annotation on a function, a plain `const` or a module are `T0701`. Annotations change nothing in the program; comptime code reads them with `std.meta.annotation.of_type(T, A)` and `.of_field(T, "f", A)` (for an enum, `"f"` names a variant), each `?A`; an `A` that is not an annotation type is `T0701` there too, so a misspelled annotation type cannot read `None` silently.

```
@annotation
pub const json = struct { name: ?[]u8, skip: bool }

pub const Status = struct {
    @json(name = "enforcesSecureChat") pub enforces_secure_chat: bool,
    @json(skip = true) pub cached: u64,
}
// annotation.of_field(Status, "enforces_secure_chat", json) == Some(json { name: Some("enforcesSecureChat"), skip: false })

pub const Mode = enum { @json(name = "fast") Fast, Slow }
// annotation.of_field(Mode, "Fast", json) == Some(json { name: Some("fast"), skip: false }); in `comptime for v in Mode.variants`, `v.annotation(json)`
```

A library's annotation type is usually named through its module, so that importing the module is enough and the
name says whose annotation it is (std.json's `field`, std.cli's `arg`, std.wire's `packet`):

```
import std.json

pub const Status = struct {
    @json.field(name = "enforcesSecureChat") pub enforces_secure_chat: bool,
    @json.field(skip = true) pub cached: ?u64,
}
```

A `T.fields` row `f` also has `f.owner: type` (the type it was read from) `f.doc: []u8` (the `///` doc text written before the field, "" without one) and `f.is_pub: bool` (true for a `pub` field and a tuple element, false for a field only its own module or package can read; seen from inside the declaring module, a private field is listed with `is_pub == false`; generic code uses it to reject a non-`pub` field at check time instead of N0102 at the use), and `f.annotation(A)` is `of_field(f.owner, f.name, A)`; a `T.variants` row `v` has `v.annotation(A)` the same way and `v.doc: []u8`, the `///` text written before the variant. Both are evaluated at compile time wherever they are written; to branch on the result, match it inside a `comptime { }` block (`comptime { match f.annotation(json) { Some(j) => j.name ?? f.name, None => f.name } }`), since `comptime if .. is Some(j)` cannot bind. A name that `T` does not have, or a type with no fields other than a tuple, is `N0003`. `T.fields` lists the fields visible where it is written: read from another package, only `pub` ones.  `T.private_fields: usize` counts the fields it leaves out there (a closure's captures included; 0 for a tuple; on any other type it is `N0004`, so code over every `T` asks it under `comptime if T.kind_of == .Struct`), so generic code that must see the whole value (a structural hash, a generator) asks `T.private_fields == 0` instead of comparing field sizes with `T.size`.  When that leaves out every field of a user's struct and the generic code doing it reports an error, the error carries a note naming the type and the fix.

**Reflective construction**. `std.meta.build.build(P, fn (comptime f) { e })` is the struct literal of `P` whose value for each field is `e` with `f` bound to that field's `P.fields` row (for a tuple type `P`, the tuple of one `e` per element, `f.name` being `"0"`, `"1"`, ..: a decoder reads a parameter tuple `F.params` of any length); the closure must be written in place, with one parameter (left untyped or typed `Field`; it is a comptime value whether or not it is written `comptime f`) and an optional result type that must be the field's (`f.ty`). `e` is checked once per field against the field's type, and an error in it carries a note naming the field. Like a `comptime for` body, `e` is expanded where the call is written: `?` and `return` in it leave the enclosing function, and the enclosing function's names are in scope without a capture list. Fields are evaluated in declaration order, and linearity, `errdefer` and visibility apply as to a literal written by hand (a field not visible at the call is `N0102`), with one addition: when every linear field of `P` has a `deinit` method, the linear fields already built are released with it (in reverse order) when a later field fails with an error, so `r.read(f.ty)?` needs no `errdefer`; a linear field without `deinit` followed by a fallible one is `L0001`. A `P` that is neither a struct nor a tuple type, a second argument that is not such a closure, or a parameter of another type is `C0102`:

```
fn decode(comptime P: type, r: &mut Reader) Error!P {
    Ok(build(P, fn (comptime f) { r.read(f.ty)? }))
}
```

An associated item of `T` named like a reflection member wins over it (`T.name` is a user's `fn name` when `T` has one, `Channel(T).send` the channel's method), so generic code that must name any type uses `std.meta.text.name(T)`, and code that asks about any type uses `std.meta.send(T)`, `sync(T)`, `size(T)` and `align(T)`, which no member hides. When such an item is used where the member was meant, the error there (`T0001`, `T0006`) names the member it hides and the reader to use. Types compare with `==` / `!=` in comptime code: `comptime if F == u8 { .. } else if F.kind_of == .Struct { .. }`.
**Reflective variant construction**. `std.meta.build.build_variant(v, a, ..)` is `E.V(a, ..)` and `build_variant(v)` is the payload-free `E.V`, where `v` is the row of `V` in `E.variants`, known at compile time (usually the variable of `comptime for v in E.variants`); the enum is the row's `owner`. The payload is checked against the variant's payload type as in a call written by hand (`build_variant(v, a, b)` for a variant of two values; `Err` lifting through `@from` as in `E.V(x)`). A first argument that is not a variant row, a missing payload, or a payload for a variant without one is `C0102`; a run-time `if` around the call is checked for every variant, so code over variants of both kinds tests `comptime if v.has_payload`:

```
fn named(comptime E: type, word: []u8) ?E {
    comptime for v in E.variants {
        comptime if not v.has_payload { if word == v.name { return Some(build_variant(v)) } }
    }
    None
}
```


**Function types and calls from a tuple**. For a closure or `fn` type `F`, `F.params: type` is its parameter types as a tuple type (`fn(u32, []u8) bool` gives `(u32, []u8)`, `fn() R` gives `()`), beside `F.result`; on any other type it is `N0004`. A `T.decls` row `d` has `d.name`, `d.is_fn`, `d.is_method` and `d.ty: type`, a function's `fn` type (a method's first parameter is its `self`: `fn(&Kv, u32) []u8`), `void` for a constant and for a function with no run-time type (generic, comptime-only, an intrinsic). **Parameter names** belong to the declaration, not the type (as in Swift): `fn(key: []u8) u64` and `fn([]u8) u64` are one type, so `F.params` is an unnamed tuple and `F.param_names` is `N0004` (its help names the rows below). A `T.fields` row `f` of a field declared with a named `fn` type has `f.param_names: [][]u8` (`get: fn(key: []u8) V` gives `["key"]`; empty when the type is written without names or is not a `fn` type), and a `T.decls` row `d` has `d.param_names`, aligned with `d.ty.params` (`self` first for a method; empty for a constant or a function with no run-time type), so a service declaration's names reach generated code and its messages. `@call(f, args)` calls `f` with the elements of the tuple `args` as its arguments, and `@call(x, name, args)` is the method call `x.name(..)` with them, `name` a comptime `[]u8` (usually `f.name` or `d.name` of a `comptime for`); `{}` passes no argument.  Several tuples pass their elements in order: `@call(f, (auth,), args)` is `f(auth, args.0, args.1, ..)` for an `args` of any length, so generic code prepends a value without a case per arity; a second argument that is a tuple or `{}` makes the function form, anything else is the method name. each tuple is evaluated once, in order, before the callee; its elements are moved into the call (a linear element is consumed by it) and each is checked against its parameter as in a call written by hand, so a count or type mismatch is the same `T0101` / `T0001`. An argument tuple that is not a tuple is `T0001` at it, and a wrong number of `@call` arguments `T0101`, each with a help that shows both forms. Together they let comptime code walk a struct of `fn` fields (a service declaration) and call an implementation's methods with decoded arguments:

```
const KvService = struct { get: fn(u32) []u8, put: fn(u32, u32) u32 }

fn dispatch(comptime S: type, impl: &mut Kv, r: &mut Reader) Error!void {
    comptime for f in S.fields {
        if r.method() == f.name {
            let args = r.read(f.ty.params)?     // `(u32,)` for `get`
            return r.reply(@call(impl, f.name, args))
        }
    }
    Err(Error.NoSuchMethod)
}
```

**Method families**. A struct may declare one method family, `fn [name in S](self: &Self, args: ..P) R { .. }` (with any `self` form and visibility): for each field `f` of the struct type `S`, `x.f(a, b)` is a method of the struct. `S` is evaluated where the struct is created, so a generic struct's comptime parameters are in scope. The call is checked as the family's method called with the comptime string `name = "f"` and `args` the tuple `(a, b)` of type `P`, which usually depends on `name`; so each argument is checked against its element of `P` as in a call written by hand (`T0001` at the argument), and the body is instantiated once per name. The struct's own members win over the family's; a name that is no field of `S` is `N0004` at the method name, whose "did you mean" counts the family's names; a call with the wrong number of arguments is `T0101` at the method name ("`put` takes 2 arguments but 1 was given") when `P` is a tuple type. The language server completes the family's names after `x.` and hovers one as the field of `S` that gives it, when `S` is a named struct (not a comptime parameter). A family takes exactly `self` and one `..` parameter (`S0001` otherwise). This is how a client type generated from a service declaration (a struct of `fn` fields) has named, typed methods:

```
fn Client(comptime S: type) type {
    return struct {
        impl: &mut Kv,
        pub fn [name in S](self: &mut Self, args: ..Params(S, name)) Result(S, name) {
            @call(self.impl, name, args)
        }
    }
}
// Client(KvService) { impl: &mut kv }.get(3) is `@call(kv, "get", (3,))`, typed as KvService's `get: fn(u32) []u8`
```

### 3.3 Closures

`fn |captures| (params) Ret { body }`. Captures are listed explicitly: `x` (move), `var x` (move into a copy the closure may change), `&x` (borrow), `&mut x`. A closure without captures may leave out the empty list: `fn (params) Ret { body }` (a `{` on the same line after the parameter list and the optional result type makes `fn (` a closure, not a function type; in a `no_struct` context, such as a declaration's result type or an `if` head, `fn (` is always a type).

Where a closure is checked against an expected `fn(P1, .., Pn) R` (or `?fn(..)`) type of its arity (an argument, an annotated `let` or `var`, an assignment, a struct field, a `return` or block tail), a parameter written without `: Type` has type `Pi` and a left-out result type is `R`; typed and untyped parameters may be mixed (`fn (a: i32, b) { .. }`). A closure passed for a parameter `f: F` whose type parameter is declared with a bound, `comptime F: fn(P1, .., Pn) R` (a `fn` type as the declared type of a comptime parameter that a later parameter's type is exactly), is checked against that bound in the same way, so a capturing closure leaves its types out too: `fn sort_with(comptime F: fn(&T, &T) bool, less: F)` takes `xs.sort_with(fn |w| (a, b) { w[*a] < w[*b] })`. `F` is then the closure's type (or a function's, `apply(4, double)`, or given explicitly, `apply(@type_of(c), 4, c)`) and must have exactly the bound's parameter and result types (T0001 otherwise); the bound may name earlier type parameters. A `comptime f: fn(..) R` that no later parameter has as its type stays a comptime function value. The bound's result may be `_`, `comptime F: fn(&mut T) _`: the result is then the closure's own, taken from its body (its tail, or its first `return` value, an untyped integer literal being `i32` as in a `let`) unless it writes one, any result meets the bound, and the callee names it `F.result` (`fn with_lock(m: &Mutex(T), comptime F: fn(&mut T) _, f: F) F.result`; `fn sort_by_key(comptime F: fn(&T) _, key: F)` orders by `F.result`). When such a closure's body uses `?`, its result is an error union `!T` whose error set (`@type_of(f).Error`, 5.1) is the union of the errors `?`, `Err(..)` and whole-result returns in its body propagate (respecting `@from` lifts within the set and when the closure is coerced to `fn(..) E!T`) and whose success type `T` comes from its first non-`Err` `return` or its tail (`Ok(v)`, a whole `E!T` result, or a bare `v` wrapped in `Ok(v)`), `void` when the body ends without a value or diverges without `Err` returns (`?` on `?T` without a fixed result, or a body whose paths all return `Err(..)`, is T0002 with a help naming the signature to write). A body whose tail or first `return` has no type of its own (`None`, `Ok(x)` without `?`) is T0002: such a closure writes its result. `_` is a result only in a closure bound's own `fn` type (I0002 elsewhere: a run-time parameter, a `let`, a nested `fn` type). Without such an expected type an untyped parameter is T0003, and a left-out result is the body's, as under a `_` bound: the tail's type or the first `return` value's (an untyped integer literal is `i32`), `void` when the body ends without a value or never ends, and an error union `!T` when the body uses `?`; so a closure passed for `comptime F: type, f: F` (`sc.spawn(STACK, fn |&env, cfg| () { run(&env, cfg)? })`, the callee naming the result `F.result`) or bound by `let` leaves its result out, and a tail with no type of its own (`None`) is T0002 with a note to write the result. Parameters keep `Pi` exactly (no auto-dereference). A closure's type is an anonymous struct type with a call method. A closure is linear if it captures any linear value by move; a linear closure may be called once (its call takes `self`). A by-value capture is read-only in the body (T0601), unless it is written `var x`: the closure's field is then its own mutable copy, initialized from `x` (which need not be a `var` and is not changed), and changes to it last from one call to the next; such a closure's call takes `&mut self`, so it is called through a `var` binding or a `&mut` (T0602 on a `let`: a returned closure is bound with `var`, and a callee that takes one as `comptime F: fn() u32, f: F` writes `var f = f` or takes `f: &mut F`), and `fn |var c| () { c +%= 1 }` in a function whose result is `impl fn() void` returns a stateful closure. A linear `var x` capture makes the closure linear like `x` does. Closures that capture borrows cannot outlive those borrows. Non-capturing closures coerce to `fn` types.

A function returns a capturing closure with the result type `impl fn(P1, .., Pn) R` (`impl` is a keyword only before a result type's `fn`): its result type is the type of what its body returns (the tail, or the first `return` value), which is checked against `fn(P1, .., Pn) R` as against an expected `fn` type (so a closure literal leaves its types out) and must be callable as exactly that type (T0001 otherwise): `fn make_adder(n: i32) impl fn(i32) i32 { fn |n| (x) { x +% n } }`. The caller gets the closure's own type: linear if it captured a linear value, and usable for a closure bound. Every `return` gives the same type (two closure literals are two types, T0001). The body is checked before the signature's first use, so the function's own body may call it only after a `return` has set the result (T0002). `impl` before a type other than `fn(..) R`, or on a function without a body, is I0002.  A fallible function writes `!impl fn(P1, .., Pn) R` or `E!impl fn(P1, .., Pn) R` (`impl` right after the `!` of the whole result type): the error half is as for any `!T` / `E!T`, and the success type is the closure's own, taken from the body's first `Ok(x)` (the tail or a `return`; `Err(..)`, `error.Name` and `?` may come before it), so `let f = make_adder(5)?` gives the closure.  `impl` written as a parameter's type is S0001 with a help naming closure bounds (`comptime F: fn(A) R, f: F`).

### 3.4 Type equality and coercion

Structural for tuples, arrays, slices, pointers, function types; nominal for structs, enums, unions. The implicit coercions are the list below and the context-typed conversions that their own sections define, which apply only where those sections say: a literal to a `distinct` type (3), an `EnumLiteral` to an enum in comptime code (3.2), a closure or a named function to a `fn` type (3.3, 4), a reference argument to a `dyn` view (3.5), an `E2!T` result or `Err(e2)` to an `E!T` that lifts `E2`, and a variant named as a function value (5.1), and the four conveniences of the next paragraph.  The list: `comptime_int` or a char literal (2) to any integer type whose range contains the value; `never` to any type; `&[N]T` to `[]T`; `&xs` with `xs` a `std.collections.List(T)` (or an `xs` that is already a `&List(T)` / `&mut List(T)`, passed as `xs` or `&xs`) to `[]T`, and `&mut xs` to `[]mut T`, as `xs.as_slice()` / `xs.as_mut_slice()`, and `&s` with `s` a `std.str.String` to `[]u8`, as `s.as_bytes()` (the slice borrows `xs` as that call's result does, 4.4; only these two containers); the address of a string the compiler knows, `&"lit"`, to `&[]u8` (the address of its slice, so `names.get(k) ?? &""` on a `[_][]u8` reads as it does in Rust); `&mut T` to `&T`, and likewise a mutable view `dyn I` to `dyn &I` (3.5); `T` to `?T`; `Range(T, a, b)` to `T` and to wider ranges; inside a function returning `!T`, an error enum or inferred error set (and an `E!T`) to that function's own inferred error set (5.1); a string the compiler knows (a literal, `@embed_file`) to std's `Str`, its bytes checked as UTF-8 at compile time (T0403 otherwise). All other conversions use `as` or explicit functions.  `as` converts only where every value of the source is exact in the target: an integer to a wider one that holds every value (`u8 as i16`, `u32 as usize`, `usize as u64`; not `u32 as i32`), `f32 as f64`, an integer to a float whose mantissa holds every value of it (`i32 as f64`, `u16 as f32`; not `i64 as f64` or `u64 as f32`), and `bool` to an integer (`0` or `1`); anything else, a float to an integer included, is T0402 with the function to use (`try_from`, `truncate`, `round_from`; `i32.try_from(x)` returns `?i32`).

A function returning `E!void` (or `!void`), and a test, may end its body in a statement or with no tail: the body's value is then `Ok()`.  A tail that is a `void` expression (`x?`, a loop, an `if` without `else`) is run and `Ok()` returned; a tail `E!void` value is the result, as a `return` would make it; a tail of any other type is T0001, with a help naming `?`, `Ok()` and `_ =`.  Only `E!void` gets this: an `E!T` body still ends in a `T` or an `E!T`.

Four conveniences take their type from context.  `Ok()` is `Ok({})` when the payload type is `void` (the style rule `ok-unit` rewrites `Ok({})` to `Ok()`; the expected type decides; so is `.Done()` for a user variant `Done(void)`; with any other payload `Ok()` stays T0101).  An empty array `&[]` where a `[]T` is expected (a parameter, a struct field, an annotated `let`, a return, a `Some(..)` or variant payload) is the empty slice of `T`, with no storage; with no expected type, `[]` is T0002.  A non-empty `&[a, b]` where a `[]T` is expected checks its elements against `T`, as `[a, b]` does where a `[2]T` is expected (`let ys: []?u32 = &[Some(1), None]`; also the right operand of `==` against a slice).  When an `if`/`else` or the arms of a `match` have no expected type and their values are `&[N]T` and `&[M]T` of one element type `T`, the result is `[]T` (so `if n == 1 { "" } else { "s" }` is a `[]u8`); an array literal with no expected type joins its elements the same way, also inside tuples (`[("a", 1), ("bc", 2)]` is a `[2]([]u8, i32)`), and an element of another type is T0001 against the type the others share, string literals shown as `[]u8`.  These are the only joins, not a general least upper bound.  In such an array literal an element that names a variant as `.Green` (alone or in a tuple) takes its enum from the other elements: `[(Color.Red, "red"), (.Green, "green")]`.  And a built-in constructor (`Ok(..)`, `Err(..)`, `None`; `Some(x)` already infers `?T` from `x`) that is the first arm of a `match` with no expected type takes its type from the first later arm that has one (an arm's payload is checked on its own, then converted); when every arm is such a constructor, the arms' payloads give the type `E!T`: `T` from an `Ok` arm (one whose payload has a type before a literal, which alone is `i32` / `f64` as in `let`) and `E` from an `Err` arm whose payload is an enum, so `let r = match x { 1 => Ok(2), _ => Err(CE.Z) }` is a `CE!i32`; with no `Ok` or no `Err` arm it is T0002.

```
fn plural(n: u32) []u8 { if n == 1 { "" } else { "s" } }
fn lines(f: &mut File) IoError!void { f.flush()? }
fn none_yet() []u32 { &[] }
```

### 3.5 Interfaces

An interface is a named set of method signatures, associated constants and default methods. Satisfaction is structural: a type satisfies an interface by having the members, with no `impl` declaration and no subtyping between concrete types. Interfaces serve two purposes: constraints on comptime type parameters (static dispatch, monomorphized) and `dyn` views (dynamic dispatch through a function table).

```
const Reader = interface {
    fn read(self: &mut Self, buf: []u8) IoError!usize
}

const Writer = interface {
    const BUFFERED: bool = false                    // associated constant with a default
    fn write(self: &mut Self, buf: []u8) IoError!usize
    fn flush(self: &mut Self) IoError!void

    fn write_all(self: &mut Self, buf: []u8) IoError!void {   // default method
        var rest = buf
        while rest.len > 0 {
            let n = self.write(rest)?
            rest = rest.slice(n, rest.len) ?? return Err(IoError.Short)
        }
        Ok()
    }
}

const Stream = interface { Reader, Writer }         // embedding: the union of both

fn greet(comptime W: Writer, w: &mut W) IoError!void {   // static: W is any type satisfying Writer
    w.write_all("hi\n")?
    w.flush()
}

fn log_all(w: dyn Writer, lines: [][]u8) IoError!void {  // dynamic: an erased view
    for l in lines { w.write_all(l)? }
    w.flush()
}

var f = File.open(...)?
greet(File, &mut f)?
log_all(&mut f, &lines)?                           // the view `dyn Writer(&mut f)`, made implicitly; borrows f for the call
```

**Members.**

- **Method signatures** name a receiver (`self: Self`, `&Self` or `&mut Self`), parameters and a return type, with `Self` standing for the satisfying type. Interface methods may not take `comptime` parameters.
- **Associated constants** `const NAME: T` require the type to declare a constant of that type; `= value` gives a default.
- **Default methods** have bodies that may use only the interface's own members. They are checked once, at the interface's definition, like a constrained generic body (6.2).
- **Method macros** (they return code; first parameter `comptime self: Ast(.Expr)`) are not members: no type declares them and no `dyn` table holds them. `x.m(..)` expands one on every receiver whose type satisfies the interface -- a concrete type without its own `m`, a `&mut T`, a `dyn I`, a constrained `T` -- with `self` the receiver borrowed as `(&mut x)` unless it already is a reference or a `dyn`, so the macro writes `dyn I($self)`. A type's own `m` wins. `io.Writer` declares `println` / `print` this way, so `w.println("x = {}", x)` works on every writer.
- **Embedding** a listed interface adds all of its members. A name declared twice with different signatures is an error at the interface (`T0301`).

**Satisfaction.** `T` satisfies `I` when, for every member of `I` (embedded ones included), `T` declares an associated function or constant with that name whose signature is equal after replacing `Self` by `T`, receiver kind included, except that a `&Self` method also satisfies a `&mut Self` member; members with defaults may be absent. A type's own method always wins over a default. Missing or mismatched members are `T0301`, reported where satisfaction is required (the constraint's call site or the `dyn` conversion) with one note per member. Reflection adds `T.satisfies(I): bool` for `comptime if`.

**Declared satisfaction.** `@satisfies(I1, I2, ..)` at the start of a `struct` or `enum` type expression, like `@repr` (ahead of any `pub destructure` and `linear`: `const File = @satisfies(io.Reader, io.Closer) linear struct { .. }`, or in a type function `return @satisfies(Format) struct { .. }`; also, as with `@repr`, before a `const` whose value is directly such a type expression: `@satisfies(I) const S = struct { .. }`) declares that the type satisfies each listed interface and checks it at compile time. It never changes satisfaction, which stays structural: a type without the attribute satisfies the same interfaces, and `T.satisfies(I)`, constraints and `dyn` behave the same. The arguments are comptime expressions evaluated in the type expression's scope once the module's declarations are known, so a type may name itself, a later interface or one in a module that imports its own (so in a type function they may use its comptime parameters: `@satisfies(Sink(T))`), each an interface (`N0005` otherwise, as for `T.satisfies`); `Self` and `@This()` do not name the type there. The check runs once per type, after the signatures of its associated functions and constants are known and before any function body is checked; for a type returned by a type function it runs once per instance, when the instance is made. Missing or mismatched members are `T0301` at the attribute's argument, with the same notes per member as at a use site, and a declared member must be visible wherever both the type and the interface are (a private method does not satisfy a `pub` interface on a `pub` type). An interface whose members all have defaults is satisfied unless the type declares one of them differently. That one error is the only one: later uses of the type where that interface is required report nothing more, though they still fail and `T.satisfies(I)` stays `false`. Any order of attributes is equivalent (`@repr(c) @satisfies(I) struct`). Elsewhere (on an `fn`, an `interface`, or a `const` whose value is not a `struct` or `enum` type expression), with no argument, or listing an interface twice, the attribute is `T0704`. On a `union` type expression it works as on a `struct`.

```
const Console = @satisfies(Writer) struct {      // T0301 here if a member were missing
    fd: i32,
    fn write(self: &mut Self, buf: []u8) IoError!usize { .. }
    fn flush(self: &mut Self) IoError!void { Ok() }
}                                                  // write_all comes from the default
```

**Constraints.** `comptime T: I` accepts any type satisfying `I`. Inside the body, `T` has exactly the members of `I` (plus type reflection, 3.2), so the body is type-checked at the definition (6.2). To require several interfaces, declare one that embeds them. Default methods are called like methods on a constrained `T`, through `dyn`, or explicitly as `I.method(x)`; a plain call on a concrete type only sees that type's own methods.

**`dyn I`.** `dyn I(&x)` and `dyn I(&mut x)` convert a reference to a type satisfying `I` into a `dyn I`: a free view type holding the erased reference and a pointer to a static function table. Associated constants are stored in the table and can be read through the view.

- **What it can call.** A view made from `&x` can call only `&Self` methods; one made from `&mut x` can call `&Self` and `&mut Self` methods. Consuming (`self: Self`) methods cannot be called through `dyn` (`T0303`).
- **Borrowing.** It is a view (4.4): it borrows `x` for as long as it lives, and it may be returned only under the view rule.
- **Upcasts.** `dyn Reader(s)` with `s: dyn Stream` produces a view of an embedded interface.
- **Implicit views.** A call argument of reference type (`&x`, `&mut x`, or a variable holding a `&T`) passed for a parameter declared `dyn I`, `dyn &I` or `?dyn I` is made into the view `dyn I(&x)` / `dyn I(&mut x)` (`Some(..)` of it for `?dyn I`): `log_all(&mut f, &lines)`. `&mut x` fits both; `&x` fits only `dyn &I` (T0001 otherwise, with the fix). `T` must satisfy `I` (`T0301` at the argument). Nowhere else is a `dyn` created implicitly: a `let`, a `return`, a struct field, `Some(..)` or an array element writes `dyn I(&x)`, a reference to a view is upcast explicitly, and `&&x` is T0001 with a help to pass `&x`. There is no overloading, so the rule never competes with another reading of the call: a `comptime T: I` parameter with `x: &T` still takes `&x` as `&T`.

**`linear dyn I`.** `linear dyn I(b)` takes ownership of a `Box(T)` and erases it. The result is linear: it must be consumed exactly once by calling one of `I`'s `self: Self` methods through it, so an interface used this way must declare at least one (`T0303` otherwise). The table's entry for that method unboxes the value, and the compiler never drops it implicitly.

**Errors.** `T0301`: a type does not satisfy an interface (at the requiring site, or at its own `@satisfies`), or an interface declares conflicting members. `T0704`: a misplaced or malformed `@satisfies`. `T0302`: a constrained generic body uses a member its interface does not declare. `T0303`: a method that cannot be called through a `dyn`/`linear dyn` (a consuming method on a plain `dyn`, a `&mut` method through a view made from `&x`), or a `linear dyn` of an interface with no consuming method.

### 3.6 Vectors (SIMD)

`Vector(N, T)` is a built-in comptime type constructor, like `Range`: N lanes of `T` operated on together, lowered to LLVM's `<N x T>` and kept in SIMD registers where the target has them (8.3). `T` is an integer type of 8 to 64 bits (`usize` and `isize` included), `f32`, `f64` or `bool`; `N` is a comptime `usize`, a power of two from 2 to 64, and the vector holds at most 512 bits, so no vector is aligned to more than 64 bytes. Any other shape is a type error that names the rule: a `Range` lane type (use its base type), `i128`, a struct or a linear type. Vectors are free, are never views, and are equal by structure (`Vector(4, f32)` is one type everywhere). A `Vector(N, bool)` is a **mask**. The layout is the same on every target: a numeric vector's size and alignment are both `N * T.size`, and a mask is stored bit-packed as `<N x i1>` (as a scalar `bool` is `i1`), with size and alignment `ceil(N / 8)` bytes. Reflection (3.2) reports `T.kind_of` as `TypeKind.Vector`, `T.child` (the lane type) and `T.lanes`; `kind_of.is_numeric()` is false, so a numeric generic such as `math.max` rejects a vector with its usual error. Vectors have no C ABI: they are refused in `extern "c"` signatures, `extern "c" fn` types, `@export` functions and in `@repr(c)` structs and unions (pass `v.to_array()` through a pointer). There are no vector atomics.

**Making and reading vectors.** `V.splat(x)` repeats one value, `V.from_array(a: [N]T)` and `v.to_array()` convert from and to arrays, and `v[i]` reads a lane. The lane index must be proven to lie in `[0, N)` (`P0001`, as for arrays; an index of type `V.Index` is proven, as `xs.Index` is in 5.3), and `v.get(i)` returns `?T` instead. `v[i] = x` replaces one lane of any mutable place: a `var`, a field (`s.v[i] = x`) or a target reached through `&mut` (`(*r)[i] = x`). A lane has no address, so `&v[i]` is an error.

**Operators.** They work lane by lane, and both operands have the same vector type. A scalar operand is written `V.splat(x)` (the exception is the shift amount, below).

| Lanes | Allowed | Not allowed |
| --- | --- | --- |
| integers | `+%` `-%` `*%`, `&` `\|` `^` `~`, comparisons; `<<` / `>>` by a scalar amount proven to lie in `[0, T.BITS)` (`P0104`, as in 5.2); `/` and `%` by a comptime-constant divisor vector with no zero lane and, for signed lanes, no `-1` lane | `+ - *` and unary `-` are `P0101`: no range analysis runs on lanes, so they cannot be proven safe (5.2). The help names `+%`, `saturating_add` and `checked_add` (for `-v`: `V.splat(0) -% v`). Any other `/ %` is `P0102`, whose help names `checked_div` / `checked_rem` |
| floats | `+ - * /`, unary `-`, comparisons (IEEE 754, as for scalars) | `%`, as for scalar floats |
| masks | `&` `\|` `^` `~`, `==` `!=` | ordering comparisons; `not`, `and` and `or` are type errors whose help names `~`, `&` and `\|` |

Comparisons return a mask, so `a == b` has type `Vector(N, bool)`. A mask used as a condition (`if a == b`, `while m`) is a type error whose help names `.all()` and `.any()`. `for x in v` and `match v` are type errors whose help names `v.to_array()` and `comptime for`.

**Methods** (all of them also run at compile time):

- **Checked and saturating arithmetic.** `checked_add`, `checked_sub` and `checked_mul` return `?V`: `None` when any lane overflows. They lower to the vector forms of LLVM's `*.with.overflow` intrinsics, with the per-lane flags combined by `llvm.vector.reduce.or`. `saturating_add` and `saturating_sub` lower to `llvm.[su]{add,sub}.sat`, and `saturating_mul` widens the lanes, multiplies and clamps. `checked_div` and `checked_rem` return `None` when a lane divides by zero or computes `MIN / -1`. `shl_wrapping` and `shr_wrapping` take a vector of shift amounts and mask each one, as the scalar versions do.
- **Lifted from std.math.** These apply lane by lane. Integer lanes have `min`, `max`, `clamp`, `count_ones`, `leading_zeros`, `trailing_zeros`, `byte_swap` and `reverse_bits`; the three counts return `Vector(N, T)`, because a lane cannot be a `Range`. Float lanes have the exact float operations of `std.math.float`: `sqrt`, `floor`, `ceil`, `trunc`, `round`, `round_even`, `abs`, `copysign`, `minimum`, `maximum` and `fma`. The libm functions (`sin`, `exp`, and the rest) are not lifted. These are methods (`v.sqrt()`), unlike std.math's free functions (`float.sqrt(x)`), so they need no import.
- **Masks.** `m.select(a, b)` takes each lane from `a` where the mask is set and from `b` elsewhere. `m.all()` and `m.any()` test the lanes, `m.count()` counts the set lanes and returns `Range(u32, 0, N + 1)`, like `math.count_ones`, and `m.to_bits()` returns the mask as the smallest unsigned integer of at least N bits.
- **Rearranging lanes.** `a.shuffle(b, comptime idx: [M]u32)` returns a `Vector(M, T)`, where M follows the same shape rule. An index below N picks a lane of `a`, and an index from N to 2N - 1 picks a lane of `b`. An index out of range, or one not known at compile time, is a compile error, and no lane is ever left undefined. `a.swizzle(comptime idx)` is the one-operand form.
- **Reductions.** For integers: `reduce_add_wrapping`, `reduce_mul_wrapping`, `reduce_min` and `reduce_max`. For floats: `reduce_add` and `reduce_mul`, which add or multiply in lane order with no reassociation, so the result is deterministic, and `reduce_minimum` and `reduce_maximum`, which follow IEEE 754-2019 as `float.minimum` does. For integers and masks: `reduce_and`, `reduce_or` and `reduce_xor`. They lower to `llvm.vector.reduce.*`.
- **Conversions.** `v as Vector(N, U)` widens each lane under the scalar `as` rules (lossless only). `v.truncate(U)` wraps each lane. `v.bit_cast(W)` reinterprets the bits as a type `W` of the same size that is an integer, a float or a numeric vector with no `Range` lanes, so every bit pattern is valid (unlike the unsafe `@bit_cast`, 7.1). `Vector(N, U).try_from(v)` returns `?Vector(N, U)` and is `None` when any lane does not convert as the scalar `U.try_from` would (out of range, or not exactly representable; a NaN lane converts only to a float lane).

**Memory.** `V.load(xs: []T, at: usize)` returns `?V`: `None` unless `at + N <= xs.len`, a test that cannot overflow. `v.store(xs: []mut T, at: usize)` returns `bool`; `false` means it wrote nothing. Both use the element alignment, so no alignment is ever assumed. Inside `unsafe`, `V.load_unchecked` and `v.store_unchecked` skip the test (7.1).

**Comptime.** Every vector operation evaluates at compile time, lane by lane, using the scalar rules: an `f32` lane is rounded as an `f32`, and the float functions are exact. A `const` vector is therefore identical to the same computation at run time, at every optimization level and on every target, except for the payload and sign of a NaN, which the language leaves unspecified. The only run-time-only operation is CPU feature detection, `std.arch.cpu_has` (`C0003` at compile time). Calling a `@target_features` function at compile time needs no `unsafe`; turning one into a fn value does, because the value can reach run-time code.

**Target-specific code.** `std.target` describes the build target at compile time. `target.arch` and `target.os` are the soft built-in enums `TargetArch { X86_64, Aarch64, Wasm32 }` and `TargetOs { Linux, Macos, Windows, Wasi }` (there are no `@target_arch()` / `@target_os()` builtins: std.target is the one query, with `is_linux()`, `is_macos()`, `is_windows()`, `is_wasi()`, `is_wasm32()`, `is_static()` and `macos_min`); like every payload-free enum they compare with `==`, and a `match` on them folds at compile time. `target.cpu` is the CPU name, and `target.has_feature(comptime name)` tests a feature, counting implied ones (`avx2` implies `avx`, `sse4.2`, `ssse3`, ...). A feature name that no supported architecture knows is a compile error. A name that only another architecture knows is not: `has_feature` is `false` for it and `std.arch.cpu_has(comptime name)` is the constant `false`. The target CPU and its features come from `--target`, `--cpu NAME` and `--target-features +a,-b` (8.3). They are resolved once, before checking starts, so the type checker, the comptime interpreter and LLVM always agree. `--target` also accepts the aliases `aarch64-linux`, `x86_64-linux` (the static `-llvm` Linux triples), `aarch64-macos` and `wasm32-wasi`, expanded before anything else sees the name. Cross-compilation targets and runtimes are managed with `charmi target list [--json]`, `charmi target add TARGET` and `charmi target remove TARGET`; building with `--target` automatically installs missing LLVM-libc or WASI SDK runtimes unless `CHARMI_NO_AUTO_TARGET=1` is set (which fails with `F0203` naming `charmi target add`). A cross link with no `$CC` uses `zig cc -target ...` when zig is on PATH, and `run` / `test` / `fuzz` / `bench` with `--target` run another architecture's Linux program under `[targets."TRIPLE"].runner` if set or `qemu-<arch>`. An unknown `--target` is `F0203` (exit 2) with the nearest spelling and the known aliases in its help; `fuzz` or `bench` for a target the host cannot run (no `qemu-<arch>` and no manifest `runner`) is `F0203` too; `--no-static` on a cross Linux build is allowed with a note that dynamic linking needs a host sysroot.

`std.arch.x86` and `std.arch.aarch64` declare target intrinsics such as `pshufb` and `crc32c` for x86-64, and `tbl1` and `crc32` for AArch64. Each declaration names the features it needs with `@target_features`, and calling it from code compiled without those features is a compile error. On a function with a body, generic or not, `@target_features("avx2")` compiles that function with extra features (LLVM's `"target-features"` attribute); it is not allowed on `extern` functions, other `@intrinsic` declarations, closures (a closure written in such a function is compiled without its features) or `main` (the start-up calls it without a check). A generic function instantiated from such a body gets its own instance with the same features, so the AVX2 `sum_lanes(8, ..)` below uses AVX2 even at `-O0`. Running an instruction the CPU lacks faults, so calling a `@target_features` function from code without the features requires `unsafe`, after a run-time check with `cpu_has`. Turning one into a fn value requires `unsafe` too, even in a function with the same features, and a call through that value is then an ordinary call; so does making a `dyn` view of a type with such a method, which puts the method in the view's function table. Code under `comptime if target.has_feature(..)` needs no check, because the whole build already assumes the feature. A `@target_features` function that names another architecture's feature is type-checked but not emitted. An `if` whose condition is such a constant-`false` `cpu_has` emits only its `else` side, and a call to that function anywhere else is the missing-feature error, so the example below builds, and gives the same answer, for both architectures. Referring to an intrinsic of another architecture is an error only in a `comptime if` branch that is taken.

```
import std.target
import std.arch

/// The wrapping sum of `xs`, N lanes at a time.
fn sum_lanes(comptime N: usize, xs: []i32) i32 {
    const V = Vector(N, i32)
    var acc = V.splat(0)
    var at: usize = 0
    loop {
        let v = V.load(xs, at) ?? break
        acc = acc +% v
        at = at +% N
    }
    var total = acc.reduce_add_wrapping()
    while at < xs.len {
        total = total +% xs[at]          // `at < xs.len` proves the index (5.3)
        at = at +% 1
    }
    total
}

@target_features("avx2")
fn sum_avx2(xs: []i32) i32 { sum_lanes(8, xs) }

pub fn sum(xs: []i32) i32 {
    comptime if target.has_feature("avx2") { return sum_lanes(8, xs) }
    if arch.cpu_has("avx2") {
        // SAFETY: the CPU reported AVX2, so every instruction of sum_avx2 exists
        return unsafe { sum_avx2(xs) }
    }
    sum_lanes(4, xs)
}

fn count_byte(xs: []u8, b: u8) usize {
    const V = Vector(16, u8)
    let needle = V.splat(b)
    var n: usize = 0
    var at: usize = 0
    loop {
        let v = V.load(xs, at) ?? break
        n = n +% ((v == needle).count() as usize)   // a mask, counted
        at = at +% 16
    }
    while at < xs.len {
        if xs[at] == b { n = n +% 1 }
        at = at +% 1
    }
    n
}
```

**Optimizer hints** (`std.hint`). `hint.likely(c)` and `hint.unlikely(c)` return `c` and mark how the branch usually goes (`llvm.expect`). `hint.prefetch(comptime T: type, xs: []T, at: usize, comptime write: bool, comptime locality: Range(u32, 0, 4))` says that element `at` of `xs` will be used soon; it is safe, and `at` may lie past the end, because a prefetch never faults. Two hints are `unsafe`, because a wrong one is undefined behavior: `hint.assume(c)` (`llvm.assume`) and `hint.unreachable()`, which returns `never` and lowers to LLVM's `unreachable`. When either is evaluated at compile time, a false assumption or a reached `unreachable` is `C0004`.


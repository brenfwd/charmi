# Charmi for LLMs

> git HEAD of 2026-11-12 (wave 14; charmc is the compiler). `docs/spec.md` wins on design; where it differs from the compiler, this file follows the compiler (`docs/decisions.md` D-NNN, code, tests). Every code block compiles with `charmc`; its result follows it.

> `charmc` (written in Charmi, `charmc/`) is the compiler and the whole toolchain: `build`, `run`, `check`, `test`, `fmt`, `audit`, `bindgen`, `fetch`/`update`, `cache` and the language server `lsp` (§13). `charmi0` (Python) is deleted from HEAD and survives only as the first link of the bootstrap chain, the tag `charmi0-seed-1`, from which `scripts/bootstrap_chain.sh` builds HEAD's charmc (docs/bootstrap.md); do not use it for new code.

> **Idiomatic code:** `docs/idioms.md` ("Effective Charmi") lists numbered, checkable rules for what to write (errors, options, linear values, data modelling, iteration, strings, generics, API design, tests), each with a before/after; reviews cite them by number (E2, O2, D1, ...).

## 1. Model
- AOT systems language, LLVM backend, self-hosted compiler `charmc` (bootstrapped through the chain that starts at the deleted Python seed `charmi0`, tag `charmi0-seed-1`). Zig-like surface (`const X = struct {..}`, comptime params for generics, types as values, token/AST macros), Rust-like semantics, plus:
  - **Linear types**: consumed exactly once on every path; no implicit drop.
  - **No panics**: no unwrap/panic/assert/inserted check. Arithmetic, division, shifts and indexes are proven safe by range analysis or written with `?T`/wrapping/saturating methods. Recursion is bounded.
  - **No lifetimes**: a returned reference comes from a parameter.
- Errors are values (`E!T`, `?T`, `?`). All I/O goes through the linear `Env` passed to `main`. No semicolons (`;`, `->`, `let mut`, `&&`, `||` are S001).

## 2. Rust/Zig to Charmi
| Rust / Zig | Charmi |
|---|---|
| `struct P {..}` + `impl P {..}` | `const P = struct { pub x: i32,  pub fn m(self: &Self) R {..} }` (`impl` S008) |
| `enum E { A, B(u8) }` | `const E = enum { A, B(u8), C(X, Y) }`; `enum(u8)` sets the tag type; `enum(u8) { Add = 1, Sub = 2 }` numbers the variants (`e as u8`, `E.try_from(n)` is `?E`) |
| `let mut x`, `;`, `&&`, `\|\|`, `!b` | `var x = e` (initializer required); none; `and`, `or`, `not b` |
| `()` | `void`, value `{}`; `Ok()` (same as `Ok({})`) |
| `Option<T>` / `Result<T,E>` | `?T` (`Some(x)`/`None`; `T` coerces) / `E!T` (`Ok`/`Err`); `!T` = inferred error set |
| `unwrap_or`, Zig `orelse` | `opt ?? alt` (`?T` only; `alt` may be `?T`, `return ..`, `break`) |
| `ok_or(E::X)?`, `.ok()`, `.err()`, `.as_ref()` | `opt.ok_or(.NotFound)?` (`.X` = the function's error enum; the error must be free), `opt.ok_or_else(fn () { .. })`, `r.ok() ?T`, `r.err() ?E` (the dropped side must be free), `o.as_ref() ?&T` / `as_mut()` on a place |
| `if let Err((_, v)) = xs.try_push(x) { drop(v) }` | `xs.try_push(x).or_dispose()?` (calls the handed-back value's `deinit()`, keeps the error), `.or_else_back(fn (back) { back.join() })`, `opt.consume(fn (x) { x.close() })` |
| `let g = m.lock(); ..` (scope drop), Swift `withLock` | `m.with(fn \|n\| (c: &mut u32) void { *c = *c +% n })` (may capture; returns the closure's result), or `var g = m.lock()` + `defer g.unlock()`; on a fiber `fiber.with_lock(T, &m, f)` |
| `T: Trait` | `comptime T: Iface` (structural, no `impl`) |
| `&dyn T` / `&mut dyn T` / `Box<dyn T>` | `dyn &I` from `dyn I(&x)` / `dyn I` from `dyn I(&mut x)` / `linear dyn I(box)` |
| `Vec<T>`, `HashMap` | `List(T)`, `Map(K, V)` from `std.collections`; allocator given at `init(alloc)` |
| `Drop` | none: `defer x.deinit()` right after creating it (skipped where `x` is returned or moved on) |
| `x as u8` (truncating) | `as` widens only (T012); `x.truncate(u8)`; `u8.try_from(x)` gives `?u8` |
| `wrapping_add` | `a +% b` (also `-%`, `*%`) |
| `fn f<T>(x: T)` | `fn f(comptime T: type, x: T)`, called `f(u32, 3)`, or `f(x)` when a later parameter is `T`/`&T`/`[]T`/`*T`/`&mut List(T)` and the argument has a type (T065 if two disagree or only literals) |
| `println!` | `io.println(&mut env.stdout(), "x = {}", x)?` (`io.print` without the newline; any writer reference: `&mut out`, `&mut strbuf`); `out.println(fmt("x = {}", x))?` / `out.println("done")?` on `Stdout` / `Stderr` |
| `&str` parameter taking `"lit"`; `s == "GET"` | `fn f(s: Str)` takes `f("lit")` (a literal coerces to `Str`, UTF-8 checked; T063); `s == "GET"` on a `Str` or `String`; `match s { "GET" => .. }` on a `Str` or `String` |
| `macro_rules!` | comptime fn over `Tokens`/`Ast(K)` with `quote { $x }` |
| `'a'` is a `char` | `'a'` is a `u32`; `b'a'` is a `u8` |
| `if let Some(x) = e {}` / `while let` | `if e is Some(x) { }` / `while e is Some(x) { }` (`and` chains: `if a is Some(x) and x > 3 {}`) |
| `a == b` on enums, `Option<T>`, `&[T]`; `mem::eq` / `std.mem.eql` on slices | `a == b` on enums without payloads, `?T`, slices and arrays: `o == Op.Add`, `x == Some(3)`, `s == "fn"`; enums with payloads and structs: `is` / `match`, fields, or an `eql` method |
| newtype `struct Id(u32)` + derives; Zig `enum(u32) { _ }` | `const Id = distinct u32` (`==`, `<`, hashing); `distinct(.additive) f64` adds `+`, `-` and scaling; `distinct(.all) i64` everything; `Id.from(x)` / `id.raw()` |
| `newtype_index!` + `IndexVec<I, T>`; `Option<NonZeroU32>` | `const NodeId = distinct(.niche = u32.MAX) u32` (`?NodeId` is 4 bytes) + `Arena(Node, NodeId)`: `let id = nodes.push(n)?`, `nodes.get(id)?` |
| `matches!(e, P)` | `e is P` (a bool; borrows `e`, binds nothing) |
| `let Some(x) = e else { return };` | `let Some(x) = e else { return }` (any pattern; for options `e ?? return` is shorter) |
| `?` with `From` / thiserror `#[from]` | `@from Io(IoError)` on the variant; `@from(AllocError) OutOfMemory` for a payload-free one; then `io()?` and `Err(io_err)` lift |
| `opt.ok_or(E::Internal)?` / `.context(..)?` on an `Option` | mark a payload-free variant `@from(None) Internal`; then `xs.get(i)?` in an `E!T` function |
| `.map_err(E::V)`, `.map(Some)` | `.map_err(E.V)` (a payload variant is a `fn(P) E`), `.map_err(.V)` (the function's error enum), `opt.map(Some)`; elsewhere `.V` / `Some` / `Ok` / `Err` need an expected `fn` type (`let f: fn(u32) ?u32 = Some`) |
| `pub` field (read and write) | `pub mut x: T` (other modules write it); `pub x: T` is read-only outside for linear structs |
| `undefined`, labels, `anytype`, `..=` | none |

## 3. Syntax
- **Lexical.** Comments `//`, `///` docs; no block comments. Integers `0x7f 0b1 0o17 1_000 5u8 0xff_u32`; unsuffixed is `comptime_int`, and **`i32` when nothing gives it a type** (D-003), including `for i in 0..5`. Floats default to `f64`; int/float mixing is T007.
  - `"..."` is a static `&[N]u8` with a trailing NUL; coerces to `[]u8`; `"x".ptr` passes it to C. Escapes `\n \t \r \\ \" \' \0 \xNN(<=7f) \u{..}`. A raw newline inside is S002; multiline raw strings start each line with `\\`.
  - Contextual keywords: `test inline destructure`.
- **Items**: `[pub|pub(package)] fn`, `const N[: T] = e`, `import`, `extern "c" { fn f(..) T }`, `test "n" {..}`, macro calls, `package a.b` as first line. Attributes (`@recursive(..)`, `@link("lib")`) go before `pub`. Module-level `var`/`let` and nested named `fn` are S008.
- **Statements**: `let` (pattern), `var`, `=`, `+= -= *= &= |= ^=` (no `/= %= <<= >>= +%=`: S001; write `x = x / d`). Assignments are statements, so a match arm writes `{ n += 1 }`. Also `defer call(..)`, `defer {..}`, `errdefer call(..)`, `break [v]`, `continue`, `return [v]`, `_ = e`. Blocks are expressions; shadowing and local `const` are allowed.
- **Control flow.**
  - `if` is an expression; used as a value without `else` it is T010. Only `loop` can `break v` (in `while`/`for`: T001).
  - `for i in a..b` is half-open. `for x in xs` copies elements; `for x in &mut xs` yields `&mut T`. `for x in it` takes any value with `next(&mut self) ?T`.
  - **Empty and void shorthands (D-1610).** `Ok()` is `Ok({})` for an `E!void` (and `.Done()` for a variant `Done(void)`). `&[]` is the empty `[]T` wherever a `[]T` is expected (`f(&[])`, a field, `let xs: []u32 = &[]`, `Some(&[])`); with no expected type `[]` is T018. `if n == 1 { "" } else { "s" }` is a `[]u8` (branches of `&[N]T` / `&[M]T` join to `[]T`). `match x { A => Ok(1), B => parse(2) }` needs no annotation: a leading `Ok(..)`/`Err(..)`/`None` arm takes its type from the expected type or from a later arm that is not itself such a constructor (all-constructor arms with no expected type are T018). `&[1, 2]` is not typed from an expected `[]u32` (write `&[1u32, 2]`); only the empty `&[]` is. `&[]` is immutable (`&mut []` stays T018). Put a statement after `&[]` on its own line (`let x = &[]  x.len` parses as a slice type). `const N = 12; [N]u8` and `[0] ** N` work. W002: a `let`/`for`/pattern local named like an `import .. as name` alias, in a function that also uses the alias as a module path (parameters are not checked; `m.T` in type position still resolves to the module, `m.len` to the local).
  - `.enumerate()` exists only on arrays and slices: `for (i, x) in xs.enumerate()`. Iterate a `List` with `.iter()` (`&T`), `.iter_mut()` (`&mut T`) or `.as_slice()`; `for x in &list` is T001.
- **Precedence**, tightest first: postfix `() .f [i] ?` > prefix `- not ~ & &mut * try` > `as` > `* / % *% **` > `+ - +% -%` > `<< >>` > `&` > `^` > `|` > comparisons (a chain is S007) > `and` > `or` > `??` (right-assoc) > `|>` (`x |> f(_, y)`; right side needs `_`) > `..`.
- **Closures**: `fn |a, &b, &mut c| (x: i32) i32 {..}`. Captures are explicit; a closure with a `&mut` capture must be a `var`. Without captures, leave out `||`: `fn (x: i32) bool { x > 0 }` (its `{` on the same line; in an `if`/`while` head wrap it in parentheses). Where a `fn(..)` type is expected (a parameter, a typed `let`, a field, a `return`), parameter and result types come from it: `xs.sort_by(fn (a, b) { *a < *b })` (`a`, `b` are `&T`: dereference them); elsewhere an untyped parameter is T064. A non-capturing closure coerces to `fn(i32) i32` and can be returned as one; a capturing closure's type is unnameable, so it cannot be returned.
- **Patterns**: `_`, bindings, literals, negative ints, constants, `.V(p)`, `E.V(p)`, `Some/None/Ok/Err`, tuples, `P { x, y: py }` (missing fields mean `_`), `p | q`.
  - **String patterns (D-1680).** A string literal matches a `[]u8`, `[]mut u8`, `[N]u8` or `&[N]u8` by bytes: `match cmd { "help" | "-h" => usage(), "run" => run(args), _ => unknown(cmd) }`, `if arg is "--verbose" | "-v" { .. }`, also nested (`Some("a")`, `("help" | "-h", _)`) and in comptime code (`const LEVEL: u32 = level("warn")`). A `match` on strings needs a final `_` arm (T022); a repeated literal is T023. A `Str` and a whole `String` scrutinee are matched directly (D-1823, D-1829: a `String` arm binding binds its `Str` view); a `String` inside another value (`Some("x")` on `?String`) is T016: compare it with `==`.
  - Float patterns are T016; `let` patterns must be irrefutable (T016). Exhaustiveness is required (T022); an unreachable arm is an **error** (T023).
  - A bare name is a binding; when it equals a variant name it is T016, so write `.Red`, not `Red`.
  - `match r` on `r: &T` binds references and consumes nothing.
  - **Equality and discriminants (D-1670, D-1671).** `==` / `!=` work on payload-free enums, `?T`, `[]T`, `[N]T`, `&[N]T` and tuples of comparable types: `if k == Kind.Int {}`, `if x == Some(3) {}`, `if s == "fn" {}` (contents, never pointers; lengths first). An enum with payloads or a struct is T007: use `e is .V(_)`, compare fields, or write an `eql` method. `enum(u8) { Add = 1, Sub = 2, Mul }` numbers the variants (next = previous + 1; T056 if it does not fit, repeats, is not constant, or the enum has payloads or no tag type): `op as u8` is the discriminant, `Op.try_from(b)` is the `?Op` inverse (`None` for any value no variant has; without `= N` the number is the variant index), a discriminant may be any constant integer expression (`A = BASE + 2`), `@tag_of(&op)` stays the variant index.
  - **Pattern tests (D-1630).** `e is PAT` is a `bool` (level of `==`; `is` stays a usable name elsewhere): `if tok.kind is .Kw { }`, `not (o is None)`, `n > 0 and o is Some(_)`; it borrows a place and binds nothing (T052). In an `if`/`while` condition, `and`-joined `e is PAT` conjuncts bind for the later conjuncts and the body: `if o is Some(c) { c.close() } else { .. }`, `while it.next() is Some(x) { .. }`. By-value scrutinees move as `match` does; a linear enum whose other variant carries a linear payload cannot be tested by value (L014: use `match` or `&r is Ok(c)`). A struct pattern in a head needs parentheses (S001).
  - **`let .. else` (D-1640).** `let .Pair(a, b) = m else { return 0 }` binds `a`, `b` for the rest of the block; the `else` block must leave (`return`/`break`/`continue`/a `never` call; T053) and cannot see them. Tuples and `|` work: `let (Some(a), Some(b)) = (x, y) else { continue }`. Ownership is `match`'s. An annotation types the value, not the names: `let Some(n): ?u32 = parse(s) else { return 0 }`. A linear enum whose other variant has a linear payload: `else |other| { other.close()  return }` (L014 otherwise), where `other` is the *whole* value (the scrutinee's type, not a payload): give the enum a consuming method, or `match other` (that `match` still needs an arm for the variant that matched).
- **Newlines (D-002, D-038, D-075)**, inside `{}` and at module level (inside `()`/`[]` newlines are ignored):
  - A line starting with `( [ - * &` **starts a new statement**. To continue, end the previous line with the operator. Other binary operators, `.f`, `?`, `as`, `else`, `??` and `|>` continue.
  - After an expression or `let` line, a line starting with `.Red` continues it (T014): write `E.Red` or `(.Red)` there. As a block's first line `.Red` is fine.
  - On one line statements need no separator, but one starting with `- * & ( [` continues the previous expression (`let r = &mut x  *r = 3` is S001). Give such statements their own line.
  - `return`/`break` take a value only from the same line. A struct literal `X { f: v }` needs its `{` on the same line; in `if`/`while`/`match`/`for` heads wrap it in parentheses.

```charmi
fn total(a: i32) i32 {
    let t = a
        - 1  // new statement `-1` (discarded); t == a
    t
}

pub fn main() i32 { total(5) }  // exits 5, not 4
```
`charmc run` → exit 5

```charmi
const Point = struct {
    pub x: i32,
    pub y: i32,
    pub fn new(x: i32, y: i32) Self { Self { x, y } }
    pub fn shift(self: &mut Self, d: i32) void { self.x = self.x +% d }
}
const Shape = enum { Circle(u32), Rect(u32, u32), Dot }

fn area(s: Shape) u32 {
    match s {
        .Circle(r) => r *% r *% 3,
        .Rect(w, h) => w *% h,
        .Dot => 0,
    }
}

pub fn main() i32 {
    var p = Point.new(1, 2)
    p.shift(3)  // auto &mut borrow
    let Point { x, y: py } = p  // destructure
    var count: i32 = 0
    var bump = fn |&mut count| () void { count = count +% 1 }  // explicit captures
    bump()
    var i: i32 = 0
    let found = loop { if i == 7 { break i }  i = i +% 1 }  // only `loop` breaks with a value
    let k = match found { 0 => 10, 1 | 2 | 3 => 20, _ => 30 }
    let t = (x, py)  // tuple literal
    let n = 5u32 |> area(.Rect(_, 2))  // pipeline
    t.0 +% t.1 +% count +% k +% (i32.try_from(n) ?? 0)  // exit 47
}
```
`charmc run` → exit 47

## 4. Types, conversions, comptime
- Primitives: `bool i8..i128 u8..u128 isize usize f32 f64 void never type comptime_int comptime_float`. `Range(T, lo, hi)` holds values in `[lo, hi)` and coerces to `T`.
- Structs/enums are nominal, bound with `const`. An anonymous `struct{}` in a type position is T015 (a type fn may return `struct {..}`). Fields first, comma-separated, then `const` and `fn`; `Self` is implicit. **Every field is private outside its module unless `pub`** (N008; the spec says this only for linear types). No field defaults, no `..base`.
- **`==`/`!=` exist for ints (and Ranges), floats, bool, raw pointers, enums without payloads, `?T`, slices, arrays and tuples of those (D-1670).** Structs and enums with payloads have none (T007): use `e is .V(_)` or `match` for enums, hand-written `eql` for structs; `<` `<=` `>` `>=` stay numbers-only (compare enums by `a as u8 < b as u8`).
- **Distinct types (D-1700..D-1704).** `const NodeId = distinct u32` is a new nominal type (prints `NodeId`); a literal coerces (`let n: NodeId = 3`, `n == 3`), `NodeId.from(x)` / `n.raw()` convert, `as` into it is T012 (out of it widens), mixing with `u32` or another distinct type is T057. Default operators: comparison and hashing (`Map(NodeId, V)` works); `distinct(.additive) f64`: `+`, `-`, unary `-`, `d * k` / `d / k` by the base; `distinct(.all) i64`: every operator and method. Anything else is T058. Bases: integers and floats. `NodeId.try_from(x) ?NodeId` enters from any integer.
  - **Typed ids (D-1710..D-1713).** `const NodeId = distinct(.niche = u32.MAX) u32`: `u32.MAX` is never a `NodeId`, so `?NodeId` stores `None` as it (4 bytes, no tag; `==`, `is`, `??` as usual). Write `parent: ?NodeId`, never a `NONE` sentinel. The niche value as a literal, or `NodeId.from(x)` of a run-time `x` (it could be the niche), is T059: enter run-time values with `NodeId.try_from(x)` (`None` out of range or at the niche); a niche type has comparison only (no `.additive` / `.all`, T059). Arenas: `var nodes = Arena(Node, NodeId).init(alloc)`, `let id = nodes.push(n)?` (`AllocError` also when ids run out; `try_push` hands a linear value back), `nodes.get(id) ?&Node` (no `as usize`; a `TypeId` is T001), `get_mut`, `ids()`, `iter()` of `(NodeId, &Node)`, `next_id()`; `nodes.get(id)?` in a function whose error enum has `@from(None)`.
  ```
  const Meters = distinct(.additive) f64
  fn total(legs: []Meters) Meters {
      var s: Meters = 0.0
      for x in legs { s += x }
      s
  }
  ```
  Ids at the boundaries: `names.get(id.raw() as usize)`; a new id from a length is `NodeId.from(u32.try_from(xs.len()) ?? return ..)`.
- Tuples `(A, B)`, `(A,)`; literals `(a, b)`, `(a,)` (`.{a, b}` is S001); fields `.0`. Arrays `[N]T`, `[0] ** N` (`[0u8; 16]` is S001).
- Slices: `[]T` is shared and free, from `&[N]T`, `xs[a..b]`, `xs[a..]`, `xs[..b]`, `xs[..]`. `[]mut T` is affine, from `&mut arr`. `arr[a..b]` is shared even when `arr` is a `var`.
- References `&T`/`&mut T` are never null. Raw `*T`, `*mut T`, `?*T` (value `null`) are dereferenced or `.add`ed only in `unsafe`. Function types: `fn(i32) i32`.
- `?T`/`E!T` methods: `is_some is_none map ok_or ok_or_else as_ref as_mut consume` / `is_ok is_err map map_err ok err`, and on a hand-back `(E, T)!R`: `or_dispose() E!R` (the value's `deinit()`), `or_else_back(fn (back) { .. }) E!R`. No `unwrap`. `o.as_ref() ?&T` borrows the place `o` (a temporary is B003; `as_mut` needs a `var`). `union`, `@repr`, `@export` are T015.
- Implicit coercions (the only ones): `comptime_int` to an int type that fits (T004 if not); `comptime_float` to `f32`/`f64`; `never` to anything; `&[N]T` to `[]T`; `&mut [N]T` to `[]mut T`; `[]mut T` to `[]T`; `&mut T` to `&T`; `*mut T` to `*T`; `T` to `?T`; `null` to `?*T`; a Range to its `T`; `dyn I` to `dyn &I`; a non-capturing closure to `fn(..)`; an enum into an inferred error set. `u8 +% u16` is T007.
- `as` is decided **by type, not by range**, lossless widening only: u→u or i→i with at least as many bits; u→strictly wider i; int→float when exact; `f32`→`f64`; `bool` and payload-free enums→ints; a Range→any type that holds it. Everything else is T012, including `(n % 1000) as u32` on a `u64`.
- To narrow: `U.try_from(x) ?U` (exact values only; NaN gives None), `x.truncate(U)` (wraps), `f64.round_from(x)`, `x.bit_cast(U)` (the `@bit_cast` builtin needs `unsafe`).
- **Comptime.**
  - Type arguments are always explicit. Each distinct argument tuple is one memoized instance, checked separately.
  - `fn F(comptime T: type) type { struct {..} }` is a generic type. `comptime n: usize` can appear in types (`[n]u8`).
  - Module `const` initializers and `comptime {..}` run at compile time; array lengths must be comptime. `comptime if` type-checks only the branch taken.
  - Compare types with `==` in `comptime if`: `comptime if F == u8 {..} else if F.kind_of == .Struct and F.has("WIRE") {..}` (no `same`/`is` helpers). `@compile_error(..)` is `never`: the branch needs no value and no use of a linear parameter.
  - Comptime strings (`import std.meta.text`): `@compile_error(text.fmt("`{}` has no wire form (field `{}`)", (F, path)))`, `text.concat(path, ".")`; never `@comptime_alloc` + `unsafe` writes. `text.name(T)` is `T.name` that a member `name` cannot hide (use it in generic printers). `text.fmt(f, {})` for no values (run-time `fmt` takes none). Build a string in a loop inside a `comptime { var s: []u8 = ""; for f in T.fields { s = text.concat(s, f.name) }; s }` block (a `var` of the run-time body is not comptime). A message in a `comptime if` branch that is never taken is not evaluated, so a wrong `{}` count there shows only when a type reaches it.
  - Reflective constructor (`import std.meta.build.build`, D-1760): `build(P, fn (comptime f) { r.read(f.ty)? })` is `P { a: .., b: .. }` with the body checked per field (`f` = the field's row; `?`/`return` leave the enclosing fn, like a `comptime for` body). Generic decoders/defaults without `quote`. C013 when `P` is not a struct or the closure is not written in place with one parameter.
  - Annotations (`import std.meta.annotation`, D-1760): a library declares a plain struct (`pub const json = struct { name: ?[]u8, skip: bool }`) and users write `@json(name = "enforcesSecureChat") pub enforces_secure_chat: bool` on a field, or `@wire.packet(0, state = .Status) pub const S = struct {..}` on a struct/enum/union (one positional argument fills the first field; a left-out `?T` field is `None`, a `bool` one `false`, others are required). It is checked as the struct literal `json { name: "x" }` where it is written. The name is a type path: name a library's annotation through its module, no extra import (`import std.json` then `@json.field(name = "enforcesSecureChat")`, `@json.field(skip = true)`: std.json renames / skips the field when encoding and decoding; `@cli.arg(..)`, `@wire.packet(..)`); no spaces inside (`@json .field` is S001). Read it at comptime: `f.annotation(json)` on a `T.fields` row, `f.is_pub` (false for a field a generic caller in another module cannot read; `if not f.is_pub { @compile_error(..) }`), `annotation.of_field(T, "name", json)` / `annotation.of_type(T, json)` give `?json` (a misspelled field name is N003). Idiom: `let key = comptime { match f.annotation(json) { Some(j) => j.name ?? f.name, None => f.name } }` (`comptime if .. is Some(j)` is T052). Not on fns or plain consts (T062); a compiler attribute (`@from`, `@repr`, ..) on a field is T062; an unknown name is N001.
  - `comptime for x in <comptime slice | a..b | .enumerate()>` (also `inline for`) unrolls, up to 16,384 iterations (D003 beyond); `f.ty` can be used as a type.
- Reflection on `T: type`: `linear view copyable size align name kind_of fields variants decls has("x") satisfies(I) child`; ints/Ranges `MIN MAX BITS signed`; floats `INF NAN EPSILON MAX MIN_POSITIVE`. `fields` → `{name, ty, offset, owner, doc}` (`doc`: the field's `///` text); `variants` → `{name, payload, has_payload, tag}`; `decls` → `{name, is_fn, is_method}`; `kind_of.is_numeric()`.
- Builtins (else N001): `@This @type_of @compile_error @compile_warning(msg) @compile_error_at(span | field row | type, msg) @embed_file @field(x, "f") @bit_cast @set_eval_quota @comptime_alloc/free/slice`, `@tag_of(&e) usize`, `@payload_of(&e, i) ?&P`.  `@compile_error_at(f, msg)` with a `T.fields` row `f` or a type reports at the user's field or declaration (D-1897).
- Comptime errors: C008 run-time value where comptime is needed or vice versa, or a type used as a value (`let x = u8`; `@type_of(q).name` as an argument needs `comptime {..}`); C002 1M backward-branch quota (`@set_eval_quota`); C001 I/O, extern or linear at comptime; C003 linear pre-check of a `pub` generic (opt out: `comptime assert_free(T)`).

```charmi
import std.io
import std.str.fmt

fn max(comptime T: type, a: T, b: T) T {
    comptime if not T.kind_of.is_numeric() { @compile_error("max needs a number") }
    if a > b { a } else { b }
}

fn Pair(comptime A: type, comptime B: type) type {
    struct {
        pub a: A,
        pub b: B,
        pub fn swap(self: Self) Pair(B, A) { Pair(B, A) { a: self.b, b: self.a } }
    }
}

const Rec = struct { id: u32, ok: bool, score: f64 }

fn count_fields(comptime T: type) usize {
    var n: usize = 0
    comptime for f in T.fields { n += 1 }
    n
}

fn sq(x: u64) u64 { x *% x }
const SQ: u64 = sq(12)
fn zeros(comptime n: usize) [n]u8 { [0] ** n }

pub fn main(env: Env) !void {
    defer env.finish()
    var o = env.stdout()
    let w = dyn io.Writer(&mut o)
    let q = Pair(u8, bool) { a: 1, b: true }.swap()
    fmt("{} {} {}\n", max(u32, 3, 9), q.a, q.b).write_to(w)?
    fmt("{} {} {} {}\n", count_fields(Rec), SQ, Rec.size, zeros(3).len).write_to(w)?
    fmt("{} {} {} {}\n", u8.MAX, i16.MIN, u64.BITS, Rec.has("id")).write_to(w)?
    fmt("{} {}\n", Rec.name, comptime { @type_of(q).name }).write_to(w)?
    Ok({})
}
```
`charmc run` → exit 0, stdout:
```
9 true 1
3 144 16 3
255 -32768 64 true
Rec Pair(bool, u8)
```

**Macros.** A comptime fn whose params or result are `Tokens` or `Ast(K)`, `K` one of `.Expr .Stmt .Block .Item .Type .Pattern`.
- **Arguments.** A `{..}` argument is a raw token group: a `Tokens` param gets it unparsed, an `Ast(K)` param parsed (M001 if that fails).
- **Variadic.** The last param may be `comptime args: ..Ast(.Expr)` or `..Tokens`: the remaining arguments as code (never evaluated by the call), a slice; repeat with `$( $args, )*`, forward with `let s = meta.lit(f)` then `quote { fmt($s, $( $args, )*) }`. Misdeclared (not last, not comptime, other type, no code result) or called with a trailing `{..}` group: M006.
  - Call forms `m({..})` and `m() {..}` always work. Paren-less `m {..}` works only when the contents look like a struct literal (`{ a }`, `{ a: T, .. }`); otherwise it is S001, S008 or T015, so write `m() {..}`.
  - The call expands to fit its position: expression, statements (spliced in, no new scope), items, type, or `const X = m() {..}`. Expansion depth ≤ 128 (M003).
- **Quoting.** `quote {..}` exists only at comptime. `$x` splices `Tokens`, `Token`, `Group` or `Ast`; **ints, bools and strings need `meta.lit(v)`**; types cannot be spliced (M004). `$( .. )*` repeats, separator written inside; `$$` is a literal `$`. Tokens are never pasted together.
- **API.** `Tokens`: `len get slice concat push span to_text parse(K) ParseError!Ast(K)`; iterating yields `.Token(tok)` or `.Group(g)`. A token has `kind` (`Ident Keyword Int Float Str Char Punct Builtin`), `text`, `span`. `Ast`: `kind_of children span as_ident as_lit as_call as_binary as_field to_tokens to_text`; `std.meta.ast` builds them: `lit(v) call(callee, args) binary(op, l, r) field(base, name)`.
- **Hygiene.** Quoted names are hygienic; free names resolve in the macro's module. `meta.ident("n")` captures a name deliberately; `meta.gensym` makes a fresh one. A macro that builds a name from an argument's text and is itself expanded inside another macro's `quote` uses `meta.ident_at("width", arg)` (the name with the hygiene context of `arg`'s first token, D-2140): with `meta.ident` the name would carry the wrapping macro's mark and miss the user's local (this is how `io.println(out, "{:<width$}", x)` finds `width`).

```charmi
import std.meta

fn square(comptime e: Ast(.Expr)) Tokens { quote { ($e) *% ($e) } }

fn getter(comptime name: Tokens, comptime val: Ast(.Expr)) Tokens {
    quote { fn $name() i32 { $val } }
}
getter({ seven }, { 7 })  // module level: generates `fn seven`

fn opt_of(comptime t: Ast(.Type)) Tokens { quote { ?$t } }

fn count_idents(comptime body: Tokens) Tokens {
    var n: i32 = 0
    for t in body {
        match t {
            .Token(tok) => match tok.kind {
                .Ident => { n += 1 },
                _ => @compile_error_at(tok.span, "identifiers only"),  // C011 at the token
            },
            .Group(_) => {},
        }
    }
    let l = meta.lit(n)  // ints/bools/strings need lit()
    quote { $l }
}

fn sum3() Tokens {
    let xs = [quote { 1 }, quote { 2 }, quote { 3 }]
    quote { 0 $( +% $xs )* }  // repetition; separator goes inside
}

pub fn main() i32 {
    let x = 3
    let a: opt_of({ u8 }) = 200  // type position: ?u8
    let n = count_idents() { a b { c } d }  // trailing brace arg: 3 top-level idents
    square({ x }) +% seven() +% n +% ((a ?? 0) as i32) +% sum3()  // exit 225
}
```
`charmc run` → exit 225

## 5. Linearity, borrows, interfaces
- **free** types copy and drop implicitly: primitives, `[]T`, `&T`, raw pointers, fn values, `dyn &I`.
- **linear**: `linear struct`/`linear enum` and anything containing one (`?T`, `E!T`, tuples, arrays, move-capturing closures). Consumed exactly once. `linear struct { id: u32 }` is the token idiom.
- **affine** (moved, never copied, no obligation to consume): `&mut T`, `[]mut T`, `dyn I`, anything holding a `&mut`. `let m = r` moves `r` (later use L002); a `&mut` passed as an argument or receiver is reborrowed, not moved.
- Consuming: passing by value (incl. a `self: Self` receiver); returning, or yielding from a block or `break`; moving into a literal or capture; destructuring with all linear fields bound; assigning to a moved-out `var`; a by-value `for` over an array.
- `unsafe { std.mem.leak(T, x) }` is the only drop without consuming. Calling a `never` fn (`process.exit`) ends all obligations.
- **L007**: destructuring, moving a field out or matching by value works only in the defining module; allow elsewhere with `pub destructure linear struct {..}` or `pub(package) destructure`. `?T`, `E!T` and inferred sets are already destructurable; matching by reference is always fine.
- **Fields of a linear struct are read-only outside its module** (assign T005, `&mut` T006). Declare `pub mut ds: Diagnostics` (or `pub(package) mut`) and other modules write it directly: `ck.ds.add(ck.ts.name(t))` (disjoint fields borrow independently). Do not write `fn ds(self: &mut Self) &mut Diagnostics { &mut self.ds }` accessors: they borrow all of `self` (B001). `pub mut` never allows moving a linear field out (L007): replace a linear one in place with `let old = mem.replace(Conn, &mut s.conn, new_conn)` (std.mem), then consume `old`.
- `h.t.redeem()` is L011 (write `let t = h.t` first); moving out through a reference is always L011. A field of a temporary (`Ticket.new(1).id`) is L006.
- **Borrows**: `&x` shared/free, `&mut x` exclusive/affine, both non-lexical. `let` bindings and parameters cannot be `&mut`-borrowed (T006). Method calls auto-borrow, never auto-move; borrows are two-phase (`v.push(v.len())` is fine).
  - A returned reference must come from a parameter (B004); plain refs and slices may come from several.
  - A call borrows its arguments **for the call only** unless the callee's body keeps them (returns or stores them; D-1720, inferred, no annotation): a struct holding a slice may have `fn skip(self: &mut Self, chars: []u8)`, and `lx.skip(seps.as_slice()); seps.push(b';')?` is fine; `fn collect(s: []u8, alloc: Allocator) E!List(u16)` that pushes parsed numbers borrows nothing from `s`.  Calls through `dyn`, `fn` values and externs still assume any fitting argument is stored, and so does every caller up the chain of a function that makes such a call with the argument.  Recursion (also mutual) is summarised the same way.  When such a call causes B001/B002/L008, a note names the callee's line that keeps the argument.  The summary does not see inside containers: pushing an argument's slice into any `List`, even a local one, counts as keeping it (copy the bytes instead).
  - **Disjoint fields**: `self.players.get_mut(i)` and `self.outbox.push(..)` borrow different fields, so both work at once; a method call on `self` borrows all of it (B001). There are no `self: &mut Self.{a, b}` receivers (D-1740): move the fields a helper needs into a sub-struct (`Outbox { out, stats, alloc }`) and call `self.outbox.emit(..)` from inside a loop over `self.players`.
  - Where no body is visible (a `dyn` call), an interface member may promise `@noescape` on a parameter (D-1721): `fn put(self: &mut Self, @noescape bytes: []u8) void`; then `out.put(stage.as_slice()); stage.clear()` through a `dyn Sink` compiles, and every implementation that keeps `bytes` is B005 (checked for every `@satisfies(Sink)` type and every type made into a `dyn Sink`).  The same promise on a `fn` type: `const Emit = fn(&mut Tally, @noescape []u8) void`; pass a function by name (`feed(&mut t, &mut stage, count)`) or a capture-free closure, and its body is checked (B005); a plain `fn([]u8) void` value does not coerce to the promised type (T001).  A B002 caused by a `dyn` call has a note suggesting the promise.  On an ordinary function, `@noescape p` is a checked promise for callers and `@escapes p` makes callers assume it is kept; neither is needed in normal code (inference does it).  On an `extern "c"` function a pointer parameter may say `@noescape` (a trusted, unchecked promise that C does not keep it: `fn write(fd: i32, @noescape buf: *u8, n: usize) isize`; D-1722), which is what lets a safe function that hands `buf.ptr` to C keep its own `@noescape`.  Not on closures or parameters without references (T060).
  - A **view** is a struct/enum holding a ref, slice or `dyn` (no marker). It may be returned only if it borrows from **one** parameter; `Box(view)` is B004.
  - `Allocator` is a view, so containers borrow their allocator: freeing it, or `env.finish()`, while a container lives is L008.

**Codes**: L001 not consumed on a path (scope end, `return`, `?`); L002 use after consume/move; L003 branches disagree (also a consume inside short-circuit `and`/`or`); L004 loop consumes outer value; L005 assignment overwrites live value; L006 discarded (`let _ =`, `_` field, expression statement); L007 destructure outside defining module; L008 consumed while borrowed; L009 linear closure called twice / used as `fn`; L010 `defer` block mentions linear value (use `defer x.deinit()`); L011 move out via ref or field receiver; L012 `defer`/`errdefer` call's values partly consumed at an exit; L014 an `is` test or `let .. else` would drop a linear payload; B001 use while `&mut`-borrowed; B002 assign/move while borrowed; B003 borrow outlives value; B004 returned ref not from a param / view from 2 params.

**Editor**: the language server writes the releases (D-1861): on an L001, the quick fix "Add `defer x.deinit()`" inserts the line after the binding; on a `linear struct` without a release method, "Generate `deinit`" writes `pub fn deinit(self: Self) void { let T { a, b: _, c } = self` + the linear fields released in reverse declaration order (`if c is Some(v) { v.deinit() }` for `?T`) `}`. Prefer that shape when writing one by hand. A `Map(K, V)` field of non-disposable linear `V` is released with `for (_, v) in m.drain() { v.deinit() } |> _.free_empty()` (D-2276); a type that is also an element of a container in the document gets `pub const DISPOSABLE = true` with it (D-2286); a fallible release (`close() !void`) is never generated (D-2277). On `@satisfies(I)` with missing members (C005): "Add the missing members of `I`" writes each signature with a placeholder body (D-2275). Refactor: `match r { Ok(v) => v, Err(e) => return Err(.V(e)) }` becomes `r?` where `V` is `@from` (D-2278); a two-arm `match` with an empty arm becomes `if .. is`. `charmc fix FILE... [--dry-run]` applies, from the command line, every fix that is its diagnostic's only one and holds no placeholder (the `defer`, imports, generated `deinit`s). A struct literal missing fields gets "Add the missing `a: 0`, .." (zeros to replace), a `match` statement missing a variant "Add the arm `P => {}`" (D-1864). An unknown name declared `pub` by exactly one module already loaded (e.g. `Map` once `std.collections.List` is imported) gets "Import `m.X`" (D-1865).

**Interfaces**: `const I = interface { const K: T = d, fn m(self: &Self) R, fn d(self: &Self) R {..}, OtherI }` (members separated by `,` or newlines).
- **Satisfaction is structural; no `impl`.** Each member must match once `Self` is substituted, receiver kind included; a `&Self` method also satisfies a `&mut Self` member. Members with defaults may be omitted. A failure is C005 at the requiring site, one note per member.
- **Declared satisfaction**: `const S = @satisfies(I, J) struct {..}` (also `@satisfies(I) const S = struct {..}`, an `enum`, a type fn's `return @satisfies(Sink(T)) struct {..}`) checks at the definition (C005 at the attribute, reported once; later uses stay silent but fail). Name the type, not `Self` (N001); elsewhere / no argument / an interface twice is T039.
- **Static dispatch**: `fn f(comptime T: I, x: &T)`. The body may use only `I`'s members (C006), checked at its definition. For several interfaces declare one that embeds them.
- **Default methods are not callable on a concrete type**: `q.twice()` is N004; write `I.twice(&q)`.
- **`dyn` views.** `dyn I(&mut x)` is a `dyn I` (affine; `&` and `&mut` methods). `dyn I(&x)` is a `dyn &I` (free; `&` methods only). Upcasts are explicit (`dyn Shape(b)`). Passing `&mut x` where a `dyn` is expected is T001.
  - A generic interface needs parentheses in both the type and the conversion: `fn f(i: dyn (Iter(u8)))`, `dyn (Iter(u8))(&mut it)`, or bind `const IterU8 = Iter(u8)` first. `dyn Iter(u8)` as a type is N005.
  - C007 is reported at a call (or const read) through a `dyn` of: a `self: Self` method, a `&mut` method on `dyn &I`, or a member that mentions `Self` in other parameters. Making the view compiles.
- **`linear dyn I(box)`** owns a `std.mem.Box(T)` of a `T` holding no references. It is consumed by a `self: Self` member, which the interface must have (C007 otherwise). No downcasts, no linear upcasts.

```charmi
const Shape = interface {
    const SIDES: u32 = 0  // assoc const with default
    fn area(self: &Self) u32
    fn twice(self: &Self) u32 { self.area() *% 2 }  // default method (uses only members)
}
const Grow = interface { fn grow(self: &mut Self) void }
const Both = interface { Shape, Grow }  // embedding

const Sq = @satisfies(Both) struct {  // no `impl`: structural; `@satisfies` checks it here
    s: u32,
    pub const SIDES: u32 = 4
    pub fn area(self: &Self) u32 { self.s *% self.s }
    pub fn grow(self: &mut Self) void { self.s = self.s +% 1 }
}

fn static_area(comptime T: Shape, x: &T) u32 { x.twice() +% T.SIDES }  // monomorphized
fn dyn_area(s: dyn &Shape) u32 { s.area() }  // view from &x: &Self methods only
fn dyn_grow(b: dyn Both) u32 {  // view from &mut x (affine)
    b.grow()
    let s = dyn Shape(b)  // explicit upcast
    s.area()
}

pub fn main() i32 {
    var q = Sq { s: 3 }
    let a = static_area(Sq, &q)  // 22
    let b = dyn_area(dyn Shape(&q))  // 9
    let c = dyn_grow(dyn Both(&mut q))  // 16
    let d = Shape.twice(&q)  // 32: default called on a concrete type
    if a == 22 and b == 9 and c == 16 and d == 32 and Sq.satisfies(Grow) { 0 } else { 1 }
}
```
`charmc run` → exit 0

## 6. Errors, defer, errdefer
- **`?`.** `e?` (or `try e`) is checked **like a `return`**: a live linear value there is L001. `?` on `?T` works in a function returning `?U`, or `E!U` when a variant of `E` is marked `@from(None)` (`None` becomes that variant); otherwise `?` is T001. With an explicit `E!T`, `?` accepts `E` and every error type a variant of `E` lifts with `@from` (other errors T001; convert with `map_err`).
- **`@from` lifting.** Mark the wrapping variant, and `?` / `Err(e)` wrap for you:
  ```charmi
  import std.collections.List
  import std.mem.AllocError

  const IoError = enum { Closed }
  const ProtoError = enum { BadId(u8) }
  const ConnError = enum {
      @from Io(IoError),               // `read(n)?` and `return Err(io_err)` give `Err(ConnError.Io(e))`
      @from(AllocError) OutOfMemory,   // `out.push(b)?`: payload-free, the AllocError is dropped
      Proto(ProtoError),               // unmarked: converted where it is meant
      Closed,
  }
  fn read(n: u8) IoError!u8 { if n == 0 { Err(IoError.Closed) } else { Ok(n) } }
  fn decode(b: u8) ProtoError!u8 { if b > 9 { Err(ProtoError.BadId(b)) } else { Ok(b) } }
  fn step(n: u8, out: &mut List(u8)) ConnError!u8 {
      let b = read(n)?                              // IoError -> ConnError.Io
      out.push(b)?                                  // AllocError -> ConnError.OutOfMemory
      let v = decode(b).map_err(ConnError.Proto)?   // a payload variant is a `fn(P) E` value
      Ok(v)
  }
  ```
  One variant per source type (T054); `@from(T)` needs payload `T` or none, a payload-free one a free `T`, and a tuple is no source (T055). Only `?` and `Err(..)` lift: `let c: ConnError = io_err` is T001 (wrap it: `ConnError.Io(io_err)`), and a whole `IoError!T` is not a `ConnError!T` (write `Ok(x?)`). A hand-back `(E2, T)!R` never lifts: `?` on it is L006 when `T` is linear, else T001 (use `push(x)?`, whose `AllocError` lifts, instead of `try_push(x)?`). An inferred set (`parse.Error`) cannot be named in `@from`. Hover on a `?` says what it lifts.
- **Inferred `!T`** generates `fname.Error`: the union of the propagated enums and each `error.Name` or `.Name` written in an `Err(..)`. You can name it and match on it. A closure may return `!T` too (a fiber body `fn |out| () !void { .. }` using `?` on several error types); its set is `@type_of(f).Error`, and where a `fn(..) E!T` is expected its errors must all be `E`'s variants or lift into `E` through its `@from` variants (`serve(fn (n) !u32 { Ok(read(n)?) })` with `ConnError { @from Io(IoError), .. }`; T001 names the others) and `Err(.V(x))` builds `E.V(x)`. Leaving the result out (`fn (s) { .. }`) makes it exactly `E!T` instead: then `?` takes only `E`'s errors. The same variant name with different payloads is T030. It does not coerce into an explicit enum.

- **`?` on an option.** List `None` as a source of one payload-free variant, and `?` on a `?T` returns `Err(that variant)`:
  ```charmi
  import std.collections.List

  const Abort = enum { @from(None) Internal }
  fn sum(xs: &List(u32), ids: []u32) Abort!u32 {
      var total: u32 = 0
      for id in ids { total = total +% *xs.get(id as usize)? }   // a missing id is Err(Abort.Internal)
      Ok(total)
  }
  ```
  One `@from(None)` per enum (T054), on a variant without a payload (T055). Without the marker it is T001; `!U` (inferred) has no variant to mark, so write `?? return Err(.Missing)` there, and wherever absence means a specific error.
- The `.V` shorthand works where the type is known (`Err(.Empty)`, `Err(.BadDigit(c)) =>`). `??` works only on `?T`; on `E!T` it is T028.
- An `Err` reaching `main` prints `error: Variant` and exits 1.
- **Guards** keep the main path unindented: `let v = r?` (errors), `let x = opt ?? return Err(.Missing)` (options), `let LoginIn.Start(s) = login_in(buf)? else { return Err(.Proto) }` (any other pattern, D-1640).
- **Hand-back**: `(E, T)!R` returns the linear argument inside the error as `Err((e, t))` (`Map.try_insert`: `Err((e, k, v))`). Plain `push`/`insert`/`Box.new` need a disposable `T` (else C011 names the `try_` form); `try_push`/`try_insert`/`Box.try_new` work for any `T`.
- **`defer call(..)`** (one call or method call) runs at **every** exit of its block after it: the end, `return`, `break`, `continue`, a propagating `?`. Write it right after creating a linear value: `var xs = List(u32).init(a)` then `defer xs.deinit()`. In a loop body it runs at each iteration's end and `continue`.
- **Disarm rule**: a `defer call(..)` names its by-value arguments and its `self`. At each exit: all named values live → it runs; all consumed (returned by `Ok(xs)`, moved into a struct, consumed by `f.close()?`, moved into a hand-back by `xs.try_push(v)?`) → skipped; mixed → **L012** (use one `defer` per value). So `defer xs.deinit()` ... `Ok(xs)` frees `xs` on every error path and hands it over on success.
  - A value consumed in one `if` branch and not the other is still L003 at the join (a `defer` adds no run-time flag): release it in the other branch too, `if c { take(x) } else { x.deinit() }`. A value declared outside a loop and named by a `defer` inside it is L004.
  - The deferred call's result is dropped: `defer f.close()` loses `close()`'s error. When it matters, close explicitly on the success path (`f.close()?`, which disarms the defer). For a generic `T` that may be free, `defer x.drop()` runs even where `x` was returned (a free value is never consumed).
  - The call cannot contain `?`/`return`/`break`/`continue` (T024); its result is discarded (a linear result is L006). Operands are evaluated when it runs.
- **`defer { block }`** runs at every exit too, but may mention only free values (L010): logging, raw handles. Reading through `&` is fine, but a `&t` it uses keeps `t` borrowed to scope end (consuming `t` is L008).
- **`errdefer call(..)`**: the same, but runs only at error exits (a propagating `?`, `return Err(..)` incl. `?? return Err(e)`, `return None`), only in functions returning `E!T`, `!T` or `?T`. Rarely needed now: use it for cleanup that must not run on success (a rollback). Not at normal exit, `break`/`continue`, a tail `Err(..)`, or `return r` of an `E!T` value.
- Defers and errdefers run together: innermost scope first, reverse order of declaration.
- Owner/worker also works: `let r = run(&env)  env.finish()  r`.

```charmi
extern "c" { fn printf(fmt: *u8, ...) i32 }

const ParseError = enum { Empty, BadDigit(u8) }

fn digit(c: u8) ParseError!u32 {
    if c < b'0' or c > b'9' { return Err(ParseError.BadDigit(c)) }
    Ok((c - b'0') as u32)
}

fn parse(s: []u8) ParseError!u32 {  // explicit set: `?` only takes ParseError
    if s.len == 0 { return Err(.Empty) }  // `.V` shorthand when the type is known
    var v: u32 = 0
    for c in s {
        let d = digit(c)?  // propagate
        v = v.checked_mul(10) ?? 0
        v = v +% d
    }
    Ok(v)
}

fn port(s: []u8) !u16 {  // inferred set: port.Error
    let n = try parse(s)  // `try e` == `e?`; ParseError widens in
    let p = u16.try_from(n) ?? return Err(error.TooBig)  // error.Name adds a variant
    Ok(p)
}

fn first_even(xs: []u32) ?u32 {
    for x in xs { if x % 2 == 0 { return Some(x) } }
    None
}

pub fn main() i32 {
    let r: port.Error!u16 = port("70000")
    let code: u32 = match r {
        Ok(p) => p as u32,
        Err(.Empty) => 1,
        Err(.BadDigit(c)) => c as u32,
        Err(.TooBig) => 2,  // exhaustive over port.Error
    }
    let none: ?u32 = None
    let chained = none ?? first_even(&[3u32, 8]) ?? 0  // ?? chains; alt evaluated lazily
    let ok = parse("42").is_ok()
    unsafe { printf("%u %u %u\n".ptr, code, chained, ok as u32) }
    0
}
```
`charmc run` → exit 0, stdout:
```
2 8 1
```

```charmi
extern "c" { fn printf(fmt: *u8, ...) i32 }

const Res = linear struct {
    id: u32,
    pub fn open(id: u32) Res { Res { id: id } }
    pub fn close(self: Self) void {
        let Res { id } = self
        unsafe { printf("close %u\n".ptr, id) }
    }
}
const E = enum { Fail }

fn step(ok: bool) E!u32 { if ok { Ok(1) } else { Err(.Fail) } }

fn work(ok: bool) E!u32 {
    var calls: u32 = 0
    defer { unsafe { printf("defer: %u calls\n".ptr, calls) } }  // a block: free values only
    let a = Res.open(1)
    defer a.close()  // runs at every exit after this line
    let b = Res.open(2)
    defer b.close()
    calls += 1
    let n = step(ok)?  // error: b.close(), a.close(), then the block
    b.close()  // consumes b: its defer is disarmed from here on
    calls += 1
    let m = step(true)?  // error here would run only a.close()
    Ok(n +% m)  // the end: a.close(), then the block
}

pub fn main() i32 {
    let r1 = work(true)
    unsafe { printf("ok=%u\n".ptr, r1.is_ok() as u32) }
    let r2 = work(false)
    unsafe { printf("ok=%u\n".ptr, r2.is_ok() as u32) }
    0
}
```
`charmc run` → exit 0, stdout:
```
close 2
close 1
defer: 2 calls
ok=1
close 2
close 1
defer: 1 calls
ok=0
```

## 7. No-panic rules
| P001 | P002 | P003 | P004 | P005 | P006 | P007 | P008 | U001 |
|---|---|---|---|---|---|---|---|---|
| `+ - *`, unary `-`, `+= -= *=` overflow | divisor may be 0 | signed MIN / -1 | shift not in `[0, bits)` | index/slice bounds | unbounded recursion | main stack (`build`/`run` only) | not inside `Range` | needs `unsafe` |

- Each P error has a note with the intervals and a help with the fix.
- Escapes (operands of the same type): `+% -% *%` (negate with `0 -% x`); `checked_add|sub|mul|div|rem ?T`; `saturating_*`; `shl_wrapping`, `shr_wrapping`; `min max clamp`; `xs.get(i) ?&T`; `xs.slice(a, b) ?[]T`; on `[]mut T` also `get_mut(i) ?&mut T` and `slice_mut(a, b) ?[]mut T` (the only mutable subslice; not on arrays, N004).
- Intraprocedural; one interval per int, bool or tag place, from: literals and types (params, fields, call results get their type's or Range's bounds); `if`/`while` conditions on both edges, through `and`/`or`/`not`; `match` literals, `len`, `for i in a..b`; `min/max/clamp`, `% c`, `& mask`, `>> c`, widening `as`; matched `checked_*` results.
- Comparing two places (`i < xs.len`) records their difference; `i += c` shifts it; a copy (`let n = xs.len`) stays linked.
- `List`: `xs[i]` / `xs[i] = v` / `xs[i] += 1` (still P001-checked: `xs[i] = xs[i] +% 1` wraps) index the list's slice and `for (i, x) in xs.enumerate()` enumerates it; `i < xs.len()` proves them like `i < s.len` (an accessor call such as `len()` is a copy of the field it returns). Any `&mut` use of `xs` (`push`, `clear`, a callee or closure given `&mut xs`) between the test and the index kills the fact (P005). A temporary list cannot be indexed (T007).
- **Facts from std calls**: `mem.index_of(T, s, x) ?usize` returns an index proven `< s.len` (`if mem.index_of(u8, s, b'=') is Some(k) { s[k] }` needs no check; std marks it `@result_below(s)`, a std-only attribute, D-1734/D-2220); only `s[k]` is proven: for a position past it bind `let j = k +% 1` and test `j < s.len`, or use `s.slice(j, s.len) ?? ..` (tests/run/index_of_fact).
- **Not tracked**: differences of expressions (bind `let j = i +% 1`, test `j`); facts across calls other than accessors (use `Range` or `xs.Index` types); struct invariants (use a `Range` field); element values.
- **Loops widen to the type's bounds after 2 iterations**, so the accumulator in `s += x` is P001: write `s = s +% x` or `checked_add`.
- `!=` only trims an interval end: unsigned `d != 0` proves `d > 0`; signed proves nothing (test `d > 0`, or `checked_div`).
- **Indexes** must be `usize` (T001). For `[N]T`, `xs.Index` is `Range(usize, 0, N)`: use it as a parameter type (`i: t.Index`) or via an alias (`Alias.Index`). `for i in 0usize..N` gives `i: Range(usize, 0, N)`.
- **Range values** coerce to `T`; a constant must lie inside (T004), a `T` needs a proof (P008). Arithmetic yields `T`. `let x = r` keeps the Range type; `var x = r` gets `T`.
- **Recursion.** `@recursive(max_depth = 64) fn fact(n: u64) !u64 {..}`. A call-graph cycle (built after monomorphization; fn-value and `dyn` calls count) is P006 unless it goes through `@recursive(max_depth = N)`, an `unsafe fn`, or a call inside `unsafe {}`. `@recursive` needs an error-union return with a payload-less `StackExhausted` (`!T` adds it) and no linear params (T032); activation N+1 returns `Err(.StackExhausted)`.
- **P007**: deepest frames + (N+1) recursive frames + 4 KiB must fit the main stack (8 MiB default; `--main-stack 64M` or `[package] main-stack`). Extern calls count `@stack_hint(N)`, else 64 KiB. Large local arrays count.
- **`unsafe`** unlocks raw deref and `.add`, extern/unsafe fn calls (every `printf`), `@bit_cast`, `mem.leak`, raw allocator ops, `process.abort()`, unbounded recursion. Linearity and borrow checks still apply.

```charmi
fn at(xs: []u8, i: usize) u8 {
    let r = xs.get(i) ?? return 0  // get: ?&T, always allowed
    *r
}
fn next(xs: []u8, i: usize) u8 {
    let j = i +% 1  // bind first; `i + 1 < xs.len` is not tracked
    if j < xs.len { xs[j] } else { 0 }
}
fn last(xs: []u8) u8 {
    if xs.len == 0 { return 0 }
    var n = xs.len
    n -= 1  // `xs[xs.len - 1]` would be P005
    xs[n]
}
fn rev_sum(xs: []u8) u32 {
    var s: u32 = 0
    var i = xs.len
    while i > 0 {
        i -= 1
        s = s +% (xs[i] as u32)
    }
    s
}

pub fn main() i32 {
    let b = "hello"
    let ok = at(b, 9) == 0 and at(b, 1) == b'e' and next(b, 0) == b'e'
    if ok and last(b) == b'o' and rev_sum(b) == 532 { 0 } else { 1 }
}
```
`charmc run` → exit 0

```charmi
const Digit = Range(u8, 0, 10)  // values in [0, 10)
fn to_digit(x: u8) ?Digit { if x < 10 { Some(x) } else { None } }
fn bump(d: Digit) Digit { if d < 9 { d + 1 } else { 0 } }  // result proven back into Range

const Stack = struct {
    buf: [16]u32,
    len: Range(usize, 0, 17),  // struct invariant carried by the type
    fn push(self: &mut Self, x: u32) bool {
        if self.len == 16 { return false }
        self.buf[self.len] = x
        self.len = self.len + 1
        true
    }
    fn pop(self: &mut Self) ?u32 {
        if self.len == 0 { return None }
        self.len = self.len - 1
        Some(self.buf[self.len])
    }
}

pub fn main() i32 {
    let t = [10u32, 20, 30, 40]
    let d = to_digit(7) ?? 0
    var s = Stack { buf: [0] ** 16, len: 0 }
    let _ = s.push(5)
    let _ = s.push(6)
    let a = s.pop() ?? 0
    var sum: u32 = 0
    for i in 0usize..4 { sum = sum +% t[i] }  // i: Range(usize, 0, 4); `0..4` is i32: T001
    if bump(d) == 8 and a == 6 and sum == 100 { 0 } else { 1 }
}
```
`charmc run` → exit 0

## 8. std digest
- **main**: `pub fn main() i32` (exit status) | `() void` | `(env: Env) void|!void|E!void`; anything else (no `pub`, `() !void`, `(env: Env) i32`) is T013.
- **`Env`**: no import needed; linear, consumed by `env.finish()`. Methods take `&self`: `stdout() stderr() stdin()` (free, unbuffered); `fs() clock() spawner()`; `args()` (`len`, `get(i) ?[]u8`; 0 is the program); `vars().get(name)`; `allocator()` (the platform's `malloc`; std's checking Gpa under `--leak-check`, which also makes `alloc_stats().bad_frees` count double frees). **Everything these return (streams, `fs()`, `args()`/`vars()` slices, the allocator and containers made from it) borrows `env`**: call `env.finish()` after their last use (L008).
- **Command lines** (`std.cli`, D-1800): options are a struct; `import std.cli` and `import std.cli.arg`, then `@cli.arg("Port", short = 'p', default = "8080", env = "PORT") pub port: u16`, `@cli.arg("Root", positional = true) pub root: []u8`, `pub verbose: bool` (`--verbose`/`--no-verbose`), `pub name: ?[]u8` (None unless given), enums by kebab-case variant name; `let cfg = cli.parse(Config, &env)` (handles `--help`, prints errors with the usage line, exits 2). Subcommands: `const Cmd = enum { Serve(Serve), Status }`, `match cli.parse(Cmd, &env) { .Serve(s) => .., .Status => .. }`; globals beside them: `@cli.arg(subcommand = true) pub cmd: Cmd`. Library groups: `@cli.arg(flatten = true, prefix = "log") pub log: lib.Flags` (`--log-level`). Annotation flags need `= true`. Repeated names are C011. Tests: `cli.try_parse(T, &cli.Argv { words: &["prog", ..], env: &[] }) cli.Error!T`, `e.write_to(w)`. Values: `time.Duration` (`90s`), `cli.ByteSize` (`64k`, `2MiB`; `.bytes`), `cli.Path` (`.text`), your own type with `pub fn cli_parse(text: []u8) ?Self` (+ `CLI_EXPECTED`, `CLI_VALUE_NAME`). Config file: `@cli.arg(config = true)` on the struct adds `--config FILE.toml` and `--print-config` (flag > env > config > default; keys like `log-file`); `@cli.arg(all = true)` + `cli.parse_all(App, &env)` flattens every group-typed field.
- **Allocator modes** (7h): plain builds use the platform `malloc` (fast); add `--leak-check` in tests/CI for std's checking Gpa. Same code either way:
  `let a = env.allocator(); let p = a.alloc(u8, 40)?; unsafe { a.free(u8, p, 40) }; let s = env.alloc_stats()` -- `s.live_allocations` is exact in both modes; `s.bad_frees` counts double frees only under `--leak-check`.
- **io**: `IoError { Short, EndOfStream, WouldBlock, Interrupted, BrokenPipe, Os(i32) }`; test with `e.kind().is(ErrorKind.NotFound)`. `Reader.read(&mut, []mut u8) IoError!usize` (0 = EOF). `Writer`: `write`, `flush`, defaults `write_all`, `write_u8`, `print` (`Stdout` and `File` define `print`/`write_all` themselves). `io.BufWriter(W, N).init(&mut w)` is linear, `close()?` flushes. Also `BufReader(R, N).read_until`, `io.copy`, `io.read_to_end(R, &mut r, &mut list)`.
- **fs** (via `env.fs()`): `stat(p)?.size()`, `create_dir`, `remove_file`, `rename`, `read_file(p, alloc) !List(u8)`, `read_to_string(p, &mut String)`, `write_file`. `File.open/create(fsys, p)`: linear; `read`, `write_all`, `seek`, `close() IoError!void`. Take turns with other processes on a lock file: `let f = File.open_with(fsys, p, o)?` (`o.create = true`), `f.lock()?`, work, `f.close()?` (closing unlocks; `try_lock()? bool` does not wait). `Dir.next() IoError!?DirEntry`. `fs.path`: `basename dirname extension join`.
- **crypto.Secret** (`import std.crypto`, D-1890): `crypto.Secret(N)` holds N bytes of key material; linear, never implicitly copied (`duplicate()` is the one copy), `deinit()` wipes (`defer key.deinit()`), printing it with `{}`/`{:?}` is a compile error (inside another value's debug text: `Secret(N) { .. }`), compared only in constant time (`a.eq(&b)`, `a.eq_bytes(bytes)`; `std.crypto.ct.eq`). Make one with `Secret(16).take(&mut buf)` (copies, then wipes `buf`), `from(&arr)`, `take_slice(s) ?Self`, `random(&rng)?`; read the bytes only through `expose() &[N]u8` (searchable in review). std.pipe's cipher layers take `&Secret(16)` / `&Secret(32)`. Mark a function whose promise the types cannot state with `@audited("constant-time compare")` (§13).
- **process**: `exit(u8) never`, `unsafe abort()`, `id()`. `Command.new(argv)`, fields `stdout stdin stderr` (`Stdio.Pipe` etc.), `env`, `cwd`. `env.spawner().spawn(alloc, &cmd)` gives a linear `Child`; consume with `wait()`. Read both pipes of a child without deadlock (one filling while the other is read): `std.process.pump.pump(&env, &mut child, grouped, child_stdout, child_stderr, limit_secs, out_max, pump.NO_WATCH, &mut out, &mut err) Pumped` (kills the child after `limit_secs`, 0 = none; caps stdout at `out_max`; `Watch { dir, cap }` kills it when `dir` grows past `cap`; closes the pipes); on wasm32-wasi it reads one pipe after the other without a limit, so programs that import it still build there (std.event itself is D005 on WASI).
- **time**: `Duration.from_millis(..)`, `as_nanos`, `is_zero`; `env.clock().now()`, `.saturating_since(t0)`, `sleep(d)`.  In tests, `time.manual_clock()` (pass `&clock` to `fiber.Scheduler.init`) moves only by `advance(d)`, `sleep` or an idle scheduler, so timer order does not depend on speed.
- **mem**: `AllocError { OutOfMemory }` is the only OOM signal; nothing aborts. `copy(T, d, s) MemError!void` (TooShort; use `?`), `eql(T, a, b)`, `swap`, `replace`, `index_of`. `Allocator` is a free view: `alloc(T, n)`, `create(T)`; frees are `unsafe`. **Disposable** = free, or linear with `pub fn deinit(self: Self) void` **and** `pub const DISPOSABLE = true`. `Box(T)` is linear: `new` (disposable `T`) or `try_new`, then `get`, `get_mut`, `unbox() T`, `deinit()`.
- **heap**: `page()`; `Gpa.init(backing)?` linear: `allocator()`, `stats()`, `deinit() GpaError!void` (reports leaks); `Arena.init(b)?` linear: `reset`, `deinit`; `FixedBuffer.init(&mut buf)` affine (holds the `[]mut u8`).
- **collections**: `List`, `Deque`, `Slab`, `Arena(T, Id)` (append-only, typed ids; `Slab` when values are removed), `PriorityQueue` (pops the least), `Map`, `Set`.
  - Each is **linear and stores the allocator passed to `init(alloc)`** or `with_capacity(alloc, n)?`. No `new` (N004). `xs.new_like()` is an empty one of the same type on `xs.alloc` (also `String`).
  - Plain `push`/`insert` need a disposable `T` (C011 otherwise); `try_*` hand the value back.
  - `deinit`, `clear`, `truncate` need disposable elements; `deinit` is deep. For other linear `T`, drain: `let e = for t in xs.drain() {..}` then `e.free_empty()`; no `?`, `break` or `return` inside that loop (L001).
  - `List`: `push pop get(i) ?&T get_mut first last len insert remove swap_remove extend_from_slice push_n(n, v) resize(n, v) as_slice iter iter_mut clone`, `find(pred) ?&T`, `position(pred) ?usize` (`pred` may capture: `ps.find(fn |id| (p: &Player) bool { p.id == id })`), `sort() AllocError!void` (stable), `sort_unstable`, `sort_by(fn (a, b) { .. })`, `sort_by_key(K, fn (x) { key })` (`xs.sort_by_key(u32, fn (r) { r.id })?`), `sort_by_ctx(&ctx, fn (c, a, b) { .. })` for a comparison that reads state (`sort_by` and `sort_by_key` take plain `fn`s, no captures: pass the state as the context; give the context type an infallible accessor rather than `?? return false` in the closure), `sort_unstable_by` / `sort_unstable_by_ctx` (no allocation). No `[]`.
  - `Map`: `insert(k, v) AllocError!?V`, `get(&k) ?&V`, `entry(k, d) AllocError!&mut V`, `remove(&k) ?(K, V)`, `try_insert(k, v) (AllocError, K, V)!?(K, V)`. `String` keys use `get_str`/`entry_str(Str)`. With `[]u8` keys bind the key first: `let k: []u8 = "a"` then `get(&k)` (`&"a"` is T001).
  - Map/Set keys: ints, bool, Range, `[]u8`, arrays and tuples of keys (`Map((u32, u32), V)`, not a packed `(a << 32) | b`), payload-free enums, structs whose fields are all `pub` keys with no padding (`struct { pub x: i32, pub y: i32 }`), or `Hashable{hash, eql}`; floats are not keys (C011 names the part, reported at your struct or enum declaration when that is the part, D-2202). Hover on `Map(K, V)` / `Set(K)` shows how `K` is hashed (D-2201). `Map((u32, u32), V)` is as fast as a packed `Map(u64, V)` (D-2200): never pack keys by hand. Ordering (sort, sort_by_key, PriorityQueue): ints, bool, Range, `[]u8` (bytewise), payload-free enums (declaration order), tuples of these (part by part), or `Ordered{less}` (`Str`/`String` have it). Floats are not ordered (use `sort_by`).
- **sync** (`import std.sync.Mutex`): `Mutex(T)` is linear (`init(x)`, `deinit` when `T` is disposable, `into_inner`); `m.lock()` gives a linear `MutexGuard(T)` with `get()`, `get_mut()`, `unlock()`: write `let g = m.lock()` then `defer g.unlock()`. Also `try_lock() ?MutexGuard(T)`, `with(f)` (runs the closure `f(&mut T)` under the lock; `f` may capture; on a fiber `fiber.with_lock(T, &m, f)`), `RwLock(T)` (`read()` / `write()` guards), `Atomic(T)` (`load(order)`, `store`, `fetch_add`, `compare_exchange`; `Ordering.SeqCst` ..), `fence(order)`. `Shared(T)` (`import std.sync.Shared`) is an immutable `T` shared by counted linear handles (Rust's `Arc`): `let h = Shared(T).new(alloc, x)?`, `h.get() &T`, `h.clone()` (one more handle, no copy), `h.deinit()` per handle (the last destroys `x`), `into_inner() ?T` (the last handle gets `x` back); no `get_mut` (share a `Shared(Mutex(T))` to write). Crosses threads iff `T` is `Send` and `Sync` (std containers, `String`, free types; a user `linear struct` is never `Sync`). Encode once, `clone()` per receiver, move the clone into the thread or fiber.
- **str**: `Str` is a free UTF-8 view; a string literal is a `Str` where one is expected (`let s: Str = "k=v"`), `Str.from_utf8(b) !Str` checks run-time bytes; `==` compares bytes (also `String == "x"`, and a `Str` inside a tuple, array or option: `pair == ("x", 1)`). One name per operation on `Str` and `String` (D-1825): `len()`, `as_bytes()`, `as_str()`, `trim()`, `starts_with("x")`, `ends_with`, `strip_prefix`, `find("=") ?usize`, `contains("x")`, `split_once("=") ?(Str, Str)`, `lines()`, `chars()`, `parse_int(10) ?i64`; `Str` also `split(u32)`. `String` is linear and disposable: `init(alloc)` (old name `new`), `from(alloc, "text")`, `push_str`, `push_char(u32)?`, `clone`, `deinit`. `StrBuf(N)` is a fixed-size `Writer`. **ascii** (`import std.ascii`) on `u8`: `is_digit is_hex_digit is_alpha is_alnum is_upper is_lower is_space is_print to_upper to_lower to_digit`. Parsing returns options: `parse_int(s, radix) ?i64`, `parse_uint`, `parse_t(T, s, r)`, `parse_f64`.
- **len**: `xs.len` is the length of a slice, array, `List`, `Map`, `Set`, `Deque`, `Str` or `String` (on the containers it reads `len()`, which also works; D-1828).
- **print**: `io.println(&mut env.stdout(), "{} = {}", k, v)?` / `io.print(..)` (checked like `fmt`; an `IoError!void`). Hello world: `pub fn main(env: Env) !void { defer env.finish()  io.println(&mut env.stdout(), "hello") }` on three lines.
- **fmt** (`import std.str.fmt`): `fmt(comptime f, args..)` (`fmt("{} {}", a, b)`) is a macro checked at compile time (misuse: `C011 fmt: ..`). Returns a lazy value with `.write_to(&mut out) IoError!void` (a writer reference or a `dyn io.Writer`), `.len()`, `.to_string(alloc)`, `.append_to(&mut String)`, `.append_to_bytes(&mut List(u8))` (Rust's `write!(vec, ..)`). Pass linear arguments as `&s`.
  - Specs: `{} {:?} {:[[fill]align][+][0][width][.prec][x|X|b|o|e|c|?]}` and `{{ }}`; no positional arguments, no `#`. `{:>6}` → `     r`, `{:08.3}` → `0003.142`, `{:x}` → `ff`. A run-time width is `name$`, a `usize` variable in scope: `fmt("{:<col$}|{}", key, val)` (another type is C011 with the fix).
  - A user type supports `{}` with `fn format(self: &Self, w: dyn io.Writer) io.IoError!void`.
- **math** (explicit `T`, never traps): `checked_pow`, `isqrt`, `gcd`, `abs ?T`, `div_floor ?T`, `count_ones`, `rotl`, `to_le_bytes`; `clamp(T, x, comptime lo, comptime hi)` returns a Range. `math.float`: `sqrt floor is_nan pow sin ..`.
- **hash**: `sha256.digest`, `sha1`, `md5`, `crc32.crc32`, `siphash`, `fxhash`, `to_hex`.
- **testing**: `expect`, `expect_msg`, `expect_eq(T, exp, act)`, `expect_some`, `expect_ok(T, E, r)`, `expect_err(T, E, r)`, `fail`, `expect_no_leaks`. The failure value is linear, so always write `?` (a bare call is L006).
- **meta**: `lit`, `ident`, `gensym`, `assert`, `tag_name(E, &e)` (a variant's name, `"Circle"`; no `.X => "X"` arms); `meta.ast` (§4). `std.meta.annotation`: `of_type(T, A) ?A`, `of_field(T, "f", A) ?A`, row sugar `f.annotation(A)` read user annotations (§4). `std.meta.build.build(P, fn (comptime f) { .. })` constructs a struct field by field (§4). `std.meta.text` builds comptime strings: `text.concat(a, b)`, `text.fmt("`{}` at `{}`", (F, path))` (`{}` shows `[]u8`, integers, `bool`, types by name; a tuple or one value; `{{`/`}}` braces; else C012), `text.name(T)` (the reflected name; a member `name` cannot hide it). Calls run at compile time wherever written: no `comptime { }`, no `.0`, no `unsafe`.
- **wire** (`import std.wire` for the annotations, `import std.wire.*` for the rest, D-1761/D-1762/D-1766): binary messages from structs. `const MC = Protocol { endian: .Big, varint: VarKind.LEB_LENIENT, bools: .Strict, prefix: .Varint, max_len: 32767 }` states every default; fields: ints/floats fixed in the protocol's order (`@wire.field(.Be)`/`.Le` override), `@wire.field(.Varint)` (protocol's kind; `.Leb`/`.Sleb`/`.Zigzag` explicit; at most ceil(bits/7) bytes), `bool` one byte (`.Strict`/`.Nonzero`), `[]u8` needs `@wire.field(.Str, max = 16, unit = .Utf16)` / `@wire.field(.Bytes, max = N, prefix = .U16)` / `@wire.field(.Rest)` (views, no allocation), nested structs. `decode(MC, P, data)?` (trailing bytes are an error), `read(MC, P, data, &mut In { pos: 0 })`, `encode(MC, &p, &mut out)?` with `var out = Out.init(alloc)` + `defer out.deinit()`. `Error` variants (`Truncated`, `TooLong`, `Negative`, `VarIntTooLong`, `BadUtf8`, `BadBool`, `TrailingBytes`, `OutOfMemory`) carry a `Fault` (`field()` = `Login.name`, `offset`, `value`, `max`); `{}` prints it. Unit 4 (D-1767): plain enums (fixed at their size, or `@wire.field(.Varint)` on the field or the enum type; unknown = `BadEnum`), `?T` (presence bool), `@wire.since(5)` / `@wire.until(3)` on `?T` fields (no presence byte; version from `Ctx.at(v)`, `decode_with` / `encode_with`), `[N]T`, `@wire.field(.List, max = 64, item = .Varint) pub ids: []i32` (encode only: decode never allocates), `@wire.field(.Sub, max = N)` on a struct field (length-delimited), `@wire.field(.Varint, max_bytes = 3)`. Custom codec: `pub fn wire_decode(comptime proto: Protocol, r: &mut In, data: []u8, cx: Ctx) Error!Self` / `pub fn wire_encode(self: &Self, comptime proto: Protocol, out: &mut Out, cx: Ctx) Error!void`, primitives with field name `""` (std.wire prefixes the user's path), reject with `Err(invalid(offset, value))`. Packets: `@wire.packet(0x00) pub const Hello = struct {..}`, `pub const In = enum { Hello(Hello), Ping(Ping) }`, `dispatch(MC, In, payload, cx)?` (unknown id = `Error.UnknownId(f)`, `f.value` the id), `encode_packet(MC, In, &msg, &mut out, cx)?`. Frames: `const F = Framing { prefix: .Varint, max_bytes: Some(3), min: 1, max: 2097151 }`, `next_frame(MC, F, buf, &mut r)?` (`None` = wait for more), `let at = out.mark()` ... `end_frame(MC, F, &mut out, at)?`. No linear fields; no decoded `[]T` lists. Worked examples: `examples/dns` (bit-field flags, compression pointers in a custom codec, UDP + TCP), `examples/websocket` (frame header bits, three length forms, masking), `examples/http` (text protocol: hand-written bounded parser), `examples/minecraft`.
- **pipe** (`import std.pipe`, D-1840..D-1845): a connection as a declared stack, lowest layer first, as `pub` fields: `const Io = pipe.Stack(struct { pub cipher: pipe.Switch(Xor), pub framing: pipe.Framed(MC, F), pub sum: Sum })`; order `Bytes* Framer Frames*` is checked at compile time (errors name the field). `var link = Io.init(alloc)` (each layer's `init()`; `Io.with(alloc, ..)` otherwise) + `defer link.deinit()`. Read: `link.feed(bytes)?` then `while` `link.next()?` is `Some(frame)` (a view until the next call; `None` = need more), or `link.read_frame(dyn io.Reader(&mut r))?` (`None` = clean end). Write: `link.write_frame(body)?`, then `link.output()` + `link.consume_output(n)` or `link.flush_to(dyn io.Writer(&mut w))?`. Mid-stream switch: `link.enable(Xor { key: 7 })?` right after `next` returned the frame that says so (later bytes in the read-ahead are still raw, so they get the new layer); inside a frame it is `Error.NotAtBoundary`. A layer: `pub const LEVEL: pipe.Level = .Bytes` (`decode_in_place` / `encode_in_place(buf: []mut u8)`) or `.Frames` (`decode` / `encode(frame: &mut List(u8)) pipe.Reject!void`), plus `pub const NAME: []u8`. Messages: add `pub codec: pipe.Codec(MC)` last, then `link.write(Login, &Login { name: "x" })?` and `match link.read(In)? { Some(In.Login(l)) => .., None => .. }` (`In` a std.wire dispatch enum; version in `link.cx`). Duplex: one layer state per direction (`enable_each(T, rx, tx)` when they differ). Errors print as "framing: frame 0: `frame`: length 0 is under min 1 (at byte 0)". Frame layer `pipe.Zlib { threshold: 256, inflate_max: 8 * MiB }` (Minecraft's `[data length][zlib]`; no default bound: enable it in a `pipe.Switch(pipe.Zlib)` with `link.enable(..)?` or build with `Io.with(alloc, layers)`), `pipe.Deflate { inflate_max }` (raw). Message layers after the codec: `pipe.Translate(E).new(fn (m) { ..; Ok() }, fn (m) { Ok() })` rewrites `E` in place, `pipe.Tap(S).to(sink)` logs (`S.line(dir, n, text)`), or your own (`LEVEL = .Messages`, generic `decode` / `encode(self, comptime M: type, m: &mut M)`). Other framers: `pipe.Lines(max)` (LF/CRLF in, CRLF out), `pipe.Delimited("\0", max)`, `pipe.Datagrams(max)` (`link.feed_datagram(b)?`, `link.next_datagram()`), each the stack's first layer (no byte layer below). Text protocols (RESP, HTTP heads) have no `Codec` (it decodes std.wire packets): `link.next()` gives each line's bytes, parse by hand, `link.write_frame(text)?` adds the terminator; message layers without a codec are C011. A framer of your own: `pub const SCAN: bool = true` plus `LEVEL = .Framer`, `NAME`, `DGRAM`, `TERMINATOR`, `PROTO`, `FRAMING` (only `.max` is read), `PREFIX_MAX` and `pub fn scan(data: []u8, limit: usize, skip: usize, work: &mut u64) pipe.Reject!?pipe.Found` (`Ok(None)` = need more; `Found { head, body, tail }` = framing bytes to skip, the frame, framing bytes to skip; `Err(pipe.Reject.TooLarge(pipe.Limit { value, max: limit as u64 }))` as soon as a header says too much) and `check(body, limit)`: tests/run/pipe_scan_mqtt. A frame from `next` is a view of the stack: an echo or relay copies it (`List(u8)`) before `write_frame` (straight from `next` is B001). `a.drain_to(&mut b)?` links two stacks, also of different types (client and server roles; `Peer` is inferred; a datagram stack with a stream stack is a compile error; `Stack.DATAGRAMS` says which, D-2282). Relay idiom (D-2283): keep one `var copy = List(u8).init(alloc)`, then per frame `copy.clear()`, `copy.extend_from_slice(f)?`, `link.write_frame(copy.as_slice())?`. A message layer (`Translate`, `Tap`) in a stack with no `pipe.Codec` is C011 "the stack has no `pipe.Codec`". Hover on a `const` bound to a `pipe.Stack(..)` lists its layers, lowest first, with their levels. In a program: `pub fn main(env: Env) !void { var stdout = env.stdout(); let r = run(dyn io.Writer(&mut stdout)); env.finish(); r }` and `fmt("{}\n", x).write_to(w)?`. Protocol upgrade: `old.upgrade_to(New, &mut new)?` after the last old frame moves the unread bytes and unsent output to `new` (D-2192). Don't name the variable `io` (it hides `std.io`). `examples/dns/src/dns/tcp.charmi` is a minimal `Stack` over `Framed` with `serve_buffered` (in-memory) and `serve_stream` (a socket).

```charmi
import std.io
import std.str.fmt

pub fn main(env: Env) !void {
    defer env.finish()  // Env is linear: runs at every `?` below and at the end
    var out = env.stdout()
    out.print("hello\n")?
    let w = dyn io.Writer(&mut out)
    fmt("{} + {} = {}\n", 2, 3, 2 + 3).write_to(w)?
    fmt("argc = {}\n", env.args().len()).write_to(w)?
    Ok({})
}
```
`charmc run` → exit 0, stdout:
```
hello
2 + 3 = 5
argc = 1
```

```charmi
import std.heap
import std.mem
import std.mem.Box
import std.mem.AllocError
import std.collections.List

const Ticket = linear struct {  // linear, NOT disposable
    id: u32,
    pub fn redeem(self: Self) u32 { let Ticket { id } = self  id }
}
const Conn = linear struct {  // linear AND disposable (opt-in)
    fd: u32,
    pub const DISPOSABLE = true
    pub fn deinit(self: Self) void { let Conn { fd: _ } = self }
}

fn fill(a: mem.Allocator) AllocError!List(Ticket) {
    var xs = List(Ticket).init(a)
    defer drop_all(xs)  // skipped at `Ok(xs)`: xs is handed on
    for i in 0..3u32 {
        match xs.try_push(Ticket { id: i }) {  // hand-back: Err((e, t)) returns the ticket
            Ok(_) => {},
            Err((e, t)) => {
                let _ = t.redeem()
                return Err(e)  // drop_all(xs) runs
            },
        }
    }
    Ok(xs)
}

fn drop_all(xs: List(Ticket)) void {
    let empty = for t in xs.drain() { let _ = t.redeem() }  // consume each element
    empty.free_empty()  // then the storage marker
}

pub fn main() i32 {
    let a = heap.page()
    let xs = match fill(a) { Ok(l) => l, Err(_) => return 1 }
    let n = xs.len()
    drop_all(xs)
    var cs = List(Conn).init(a)
    let pushed = cs.push(Conn { fd: 4 })  // plain push: disposable T only
    cs.deinit()  // disposes every Conn
    let b = match Box(Ticket).try_new(a, Ticket { id: 9 }) {
        Ok(b) => b,
        Err((_, t)) => {
            let _ = t.redeem()
            return 1
        },
    }
    let id = b.get().id  // borrow the boxed value
    let t = b.unbox()  // move it out, free the block
    let v = t.redeem()  // not inside `and`: short-circuit => L003
    if n == 3 and pushed.is_ok() and id == 9 and v == 9 { 0 } else { 1 }
}
```
`charmc run` → exit 0

## 9. Packages
- **Layout.** A package is a directory with `charmi.toml`; its root is `src/` (without one, the file's directory). `src/geo/point.charmi` is module `geo.point`; an optional first line `package geo` must match its directory (N010).
- **`charmi.toml`**: `[package] name version main="app.cli" main-stack`; `[source] roots path`; `[build] leak_check (true|"all") link_args static llvm-libc c-malloc ("scudo"|"charmi") c_sources c_include c_flags system_libs`; `[dependencies]` / `[dev-dependencies]`: `util = { path = "../util" }` or `http = { git = "URL", rev|tag|branch = "..", version = "1.2" }` (the key is the package name, `-` as `_`; modules are imported as `import http.client`). A bad value is D004. `charmi fetch` / `charmi update [NAME]` resolve git dependencies into `charmi.lock` and the package cache (`--package-cache DIR`, `--offline`, `--verify`); other commands never use the network. D008: dependency resolution failed (no name or version, two sources, a cycle, a name equal to a module of another root); D009: lockfile or package-cache problem (stale, missing, not cached, hash mismatch, git failure).
- **Generating code (D-2266, D-2310..D-2311).** A generator is a manifest entry and a comptime function, no build script: `[[build.generate]] name = "tables"; module = "tools.tables"; inputs = ["data/*.csv"]` (optional `limit_steps`). The module (below a source root, e.g. `src/tools/tables.charmi`) is
  ```
  import std.build.gen
  import std.meta.text

  pub fn generate(comptime input: gen.GenInput) void {
      comptime {
          let csv = input.read("data/names.csv")
          var out = gen.HEADER
          for i in 0..gen.line_count(csv) {
              let row = gen.line(csv, i)
              out = text.concat(out, text.fmt("pub const ROW_{}: ", i))
              out = text.concat(out, text.fmt("[]u8 = \"{}\"\n", row))
          }
          gen.write("tables.charmi", out)
      }
  }
  ```
  and the program says `import tables`: outputs live in `target/gen/NAME/` (`target/gen/.deps/<pkg>/NAME/` for a dependency), a source root of the package, never in `src/`. Use `gen.HEADER` (`// Generated at build time...`), `gen.line_count`/`gen.line` and `gen.part_count`/`gen.part` to split tabular inputs, and remember `text.fmt` takes one format argument and requires doubled literal braces `{{` and `}}` when emitting Charmi `{ ... }` blocks. It runs in the comptime sandbox of a child compile with an empty environment: it reads only the declared inputs (`@embed_file` outside `inputs` and `@embed_dir` are D024), has no clock, process or network, and shares `limit_steps` (default 10^8) across all evaluations (`@set_eval_quota` cannot raise it). Fail with `gen.fail("msg")` (D024 "generator `tables` failed: msg"); a generator that writes nothing, overwrites `_run.charmi`, or clashes with a file in `src/` is D024 too. A generator sees the outputs of the ones before it in the manifest; dependencies' generators run isolated in dependency order before the root's. Results are cached (namespace `gen`, keyed by the inputs and directory listings, validated against the generator's sources); an unchanged run costs no compile (`gen_hits` in `CHARMI_PHASE_TIMES`). The body is a `comptime` block with a `comptime` parameter because `std.meta.text` builds strings from compile-time values.
- **Wrapping C (D-2058, D-2312..D-2313).** C files in the package and system libraries are manifest lines, no build script: `[build] c_sources = ["src/*.c"]`, `c_include = ["include"]`, `c_flags = ["-DFAST=1"]`, `system_libs = ["sqlite3"]` (found with pkg-config), or `[build.system_libs.sqlite3] link = ["sqlite3"]` as a fallback when `pkg-config` or `.pc` files are missing (do not combine `system_libs = [...]` and `[build.system_libs.X]` for the same package; the table entry alone registers `X`). Declare the functions in Charmi with `extern "c" { fn add_c(a: i32, b: i32) i32 }` and call them in `unsafe`. Objects are cached per file (a header edit rebuilds only its dependents); `--static` and cross builds such as `--target aarch64-linux` compile C sources against `-isystem <llvm-libc>/include` (while `system_libs` and `wasm32-wasi` are `D019`). A pattern that matches nothing, a missing library and a C compile error are `D019`; `charmi audit` lists all C sources, system libraries, and generators per package. Paths stay inside the package.

```
# charmi.toml
[build]
c_sources = ["src/*.c"]
[build.system_libs.sqlite3]     # pkg-config --cflags --libs sqlite3, else -lsqlite3
link = ["sqlite3"]
```
- **Search order:** roots, `[source] path`, `-I`, std. A later duplicate is N013.
- **Features (`std.build`, D-2042..D-2046).** `[features]` declares boolean features; `default` is on unless `--no-default-features`; select others with `--features tls` (or `--all-features`) on `build|run|check|test`. Code reads them at compile time with `std.build.feature("tls")` and `comptime if`; each package sees only its own features. A dependency entry takes `optional = true` (turn it on from a feature with `"dep:NAME"`), `features = ["x"]`, `default-features = false`. A name the package does not declare is D015 with "did you mean"; an optional dependency no feature names is W004. An optional dependency that is off can be imported, but using it outside `comptime if build.feature("x") { .. }` is D015 (D-2047); `--features pkg/feat` selects a dependency's feature; `charmi tree --features` shows the sets; `charmi add ../util --optional --features loud`. `[options]` declares typed values with defaults (`max_players = 20`, `verbose = false`, `motd = "hi"`); `--option max_players=50` (or `--option pkg/NAME=V`) sets one; code reads it with `std.build.option(u32, "max_players")` (a comptime constant of that type) and `std.build.profile()` is `Profile.Debug`, `Release` or `Size` (std declares it in phase B; the intrinsic is `build.profile`) (from `-O0`, `-O1..3`, `-Os`); a name the manifest lacks, a wrong type, a number that does not fit and a bad `--option` are D023 with a help. No `build.rs`: comptime is the build script.

```
# charmi.toml
[features]
default = ["color"]
color = []
tls = ["dep:mbed"]

[dependencies]
mbed = { path = "../mbed", optional = true }
```
```charmi
import std.build

fn banner() []u8 {
    comptime if build.feature("color") { return "\x1b[1mready\x1b[0m\n" }
    "ready\n"
}
```
`charmi run` prints the colored banner; `charmi run --no-default-features` the plain one.
- **Imports** (absolute): `import geo.point` (binds `point`), `import geo.util as u`, `import geo.point.Point` (one item visible to the importer), `import geo.point.*`; `pub import a.b` re-exports. Only imported names are in scope: `std.mem.Allocator` without `import std.mem` is N001. A name conflict is N011, an ambiguous use N012. Cycles are fine.
- **Visibility.** Default module-private; `pub(package)` reaches the same directory (N007 outside); `pub` everywhere. Fields need `pub` (N008), and `pub mut` to be changed outside the module when the struct is linear.
- **`@embed_file("rel")`** returns `&[N]u8`; path relative to the file, inside the package (C004), ≤ 16 MiB (D003).
- **`@embed_dir("rel", include = ["**/*.html"], exclude = [..], hidden = true)`** (phase 9a) returns a `std.embed.Dir`: the files below a directory, sorted by `/`-path, each `Entry { path, bytes, size, hash }` (`hash` = sha256 computed by the compiler; `e.hash_hex()` is an ETag). Same path rules as `@embed_file`; dot-files and `*~` backups are left out unless `hidden = true`; globs are string literals matched against the whole path (`*.html` top level only, `**/*.html` any depth; an `include` that matches nothing is C004); ≤ 64 MiB in all (D003). `SITE.get("a/b.css") ?[]u8`, `SITE.entry(p) ?Entry`, `SITE.dir("img")` (a `Dir` of the files below `img`), `for e in SITE.entries()` (run time; in comptime code loop `while i < SITE.len()` with `SITE.at(i)`), `SITE.len()`, `embed.file(SITE, "css/app.css")` (a literal or constant path checked at compile time, C011 naming the closest path; a run-time path is `get`); a path with `..` or a leading `/` is `None`. Works in `const`, at run time and in comptime code, with no `import` for the call itself (`import std.embed` to name `embed.Dir` / `embed.Entry`). `examples/45_static_site.charmi` serves one over HTTP.

```
const SITE = @embed_dir("site")          // site/index.html, site/css/app.css, ...

fn page(path: []u8) []u8 { SITE.get(path) ?? "not found" }   // "css/app.css", never "/css/app.css"
```

```
// charmi.toml
[package]
name = "demo"
version = "0.1.0"
```
```charmi
// src/geo/point.charmi
package geo

pub const Point = struct {
    pub x: i32,
    pub y: i32,

    pub fn new(x: i32, y: i32) Point { Point { x: x, y: y } }
    pub fn sum(self: &Self) i32 { self.x +% self.y }
}

pub(package) fn secret() i32 { 42 }

test "new" {
    let p = Point.new(1, 2)
    if p.x != 1 { return Err(.TestFailed) }
}
```
```charmi
// src/geo/util.charmi
package geo

import geo.point.secret

pub fn answer() i32 { secret() }
```
```charmi
// src/main.charmi
import std.io
import std.str.fmt
import geo.point.Point
import geo.util as u

const MSG = @embed_file("../data/msg.txt")

pub fn main(env: Env) !void {
    var o = env.stdout()
    let p = Point.new(2, 3)
    let r = fmt("{} {} {}\n", p.sum(), u.answer(), MSG.len).write_to(dyn io.Writer(&mut o))
    env.finish()
    r
}
```
```charmi
// tests/point_test.charmi
import std.testing
import geo.point.Point

test "sum" {
    testing.expect_eq(i32, 5, Point.new(2, 3).sum())?
}
```
In the package directory, `charmi run` prints `5 42 3` (`data/msg.txt` = `hi\n`), and `charmi test` passes `geo.point: "new"` and `point_test: "sum"`.

## 10. CLI, tests, diagnostics
- **`charmi build FILE`** `[-o OUT] [--release|--profile NAME] [-O0|-O1|-O2|-O3|-Os] [-g|-g0] [--target T] [--main-stack SIZE] [--leak-check[=all]] (live allocations at exit: exit 1; `=all` also C's, needs `--c-malloc=charmi`) [--static|--no-static] [--pie|--no-pie] [--c-malloc=scudo|charmi] (static only: what serves C's `malloc`/`free` -- LLVM-libc's Scudo, or Charmi's Gpa via std.heap.cexport, counted by `env.c_alloc_stats()`; D014 in a dynamic build) [--llvm-libc DIR] [--openssl DIR] (a static executable linked against LLVM-libc, static-PIE (ASLR) unless `--no-pie` / `[build] pie = false`, x86-64/AArch64 Linux only, never glibc or musl; the cache `tools/llvm_libc_build.py` fills; `std.crypto` links the OpenSSL `libcrypto.a` that `tools/openssl_build.py` builds for that libc; D012 when something static builds lack is used: no LLVM-libc, no OpenSSL for the libc in use, `@link("ssl")` / `("dl")`, a function the libc lacks) [--emit-llvm] [--emit-deps PATH] [--stdlib DIR] [-I DIR] [--error-format=short] [--variants] [--no-cache]`. Default: the `dev` profile (`-O0`; profiles above). Without FILE every command uses the nearest `charmi.toml`. A build cache (spec 8.7, D-2000) in `$XDG_CACHE_HOME/charmi` makes an unchanged `build` / `run` / `check` / `test` replay the whole compile (diagnostics included) and relink, and reuses LLVM's object for an unchanged IR text; a cached compile reports and writes exactly what a full one does, and any input the compile read (a module, `charmi.toml`, `charmi.lock`, an `@embed_file` target, a directory listing an import probed) that changed is a miss. Entries hold no absolute path (D-2006): another checkout of the same package, or a copied cache, hits -- except a `-g` build, an absolute entry path or root, and a compile whose output names its directory, which are reused only in their own directory. `--no-cache` / `CHARMI_NO_CACHE=1` turn it off, `CHARMI_CACHE_MAX=SIZE` (default 1G) bounds it, `charmi cache dir|stats|clean` manages it.
- `run FILE [-- args]` exits with the program's status. `check FILE` does everything except codegen and P007. `test FILE|DIR [--filter S] [--exact] [--timeout SECS]` (default 60) runs each test in its own process, with a leak check.
- **Exit codes:** 0 ok, 1 errors, 2 usage. At most 50 errors shown; warnings never fail. Short format: `file:line:col: error[CODE]: msg`.
- **Stages:** S, then sema (N/T/C/M), then L/B/P only if sema passed. Fixing errors can reveal new ones.
- **Cross compiling (D-2271, D-2272).** `charmi build hello.charmi --target aarch64-linux -o hello` builds a static aarch64 Linux executable; the short names are `aarch64-linux` (= `aarch64-unknown-linux-llvm`), `x86_64-linux` (= `x86_64-unknown-linux-llvm`), `aarch64-macos` (= `aarch64-apple-darwin`) and `wasm32-wasi`, and full triples still work. With no `$CC`, a target that is not the host's platform links with `zig cc -target ...` when zig is on PATH (set `CC` to use another cross linker). `charmi run FILE --target aarch64-linux` runs it under `qemu-aarch64` on an x86-64 Linux host (and `qemu-x86_64` the other way); without qemu on PATH it is D002 `cannot run ... programs on this host` with a help to install qemu-user. `charmi test --target` runs the test binary directly and needs binfmt_misc qemu for another architecture, or `--no-run`.
- **WebAssembly (WASI preview 1).** `charmi build hello.charmi --target wasm32-wasi -o hello.wasm`, then `wasmtime run --dir . hello.wasm a b`. `charmi run --target wasm32-wasi` builds and runs it under wasmtime (or `$CHARMI_WASM_RUNNER`). The link needs the WASI SDK once: `uv run python tools/wasi_sdk.py` installs it into `$CHARMI_WASI_SDK` (default `~/.cache/charmc/wasi-sdk`). Pointers are 4 bytes but `usize` stays 64 bits (it crosses to C as `size_t`). A file path works only under a directory the runtime preopens (`--dir`); without one every open fails with `Os(44)`, WASI's ENOENT (its errno numbers are not Linux's), so test `e.kind().is(ErrorKind.NotFound)`, never the number. Importing `std.thread`, `std.net`, `std.event`, `std.fiber` or `std.crypto` is D005 at the import; `std.process` spawning fails with `Os(ENOSYS)`. Branch with `comptime if target.is_wasi() { .. }` (or `match target.os { .Wasi => .., _ => .. }`):

```charmi
import std.target

pub fn main(env: Env) !void {
    errdefer env.finish()
    var out = env.stdout()
    let where = comptime if target.is_wasi() { "wasm" } else { "a native target" }
    out.print("hello from ")?
    out.print(where)?
    out.print("\n")?
    for a in env.args() {
        out.print(a)?
        out.print("\n")?
    }
    env.finish()
    Ok()
}
```
- **Tests** take no params, `(env: Env)`, `(alloc: Allocator)` or both (T037). The body is `!void`; with no tail it is `Ok({})`. A test error cannot hold a linear value (T036).

```charmi
import std.testing
import std.mem.Allocator
import std.collections.List

const ParseError = enum { BadDigit }
fn digit(c: u8) ParseError!u32 {
    if c < b'0' or c > b'9' { return Err(ParseError.BadDigit) }
    Ok((c - b'0') as u32)
}

test "digit ok" { testing.expect_eq(u32, 7, digit(b'7')?)? }
test "digit bad" {
    let e = testing.expect_err(u32, ParseError, digit(b'x'))?
    testing.expect_eq(ParseError, .BadDigit, e)?
}
test "list" (alloc: Allocator) {
    var xs = List(u32).init(alloc)
    defer xs.deinit()
    xs.push(3)?
    testing.expect_eq(usize, 1, xs.len())?
}
```
`charmi test` prints `test <module>: "digit ok" ... ok` per test, then `test result: ok. 3 passed; 0 failed; 0 filtered out`. A failure prints a `---- mod: "name" ----` section (e.g. `expect_eq failed: expected 1, actual 2`) and the run exits 1.

**Codes.** Each code is described where it applies above (L/B §5, P §7); the compiler message states it too. Letters: S syntax, N names/imports/visibility, T types, C comptime/interfaces (C012 a `std.meta.text.fmt` it cannot build, C013 a misused `std.meta.build.build`), M macros, L/B linearity/borrows, P no-panic, U unsafe, D driver (D001-D005 read, link, limit, toml, target; D012 static builds: no LLVM-libc, no OpenSSL entry for the libc in use (only when `std.crypto.aes`/`rsa` or `@link("crypto")` is linked), macOS, a function or library (`dl`, `ssl`) they lack; D013 a fact of the target's C headers std needs -- `errno`, the `addchdir` file action, `struct stat` -- cannot be determined; D014 `--c-malloc=charmi` in a dynamic build, `--leak-check=all` without it; D015 a feature error; D023 an `[options]` error: an undeclared option or one read as the wrong type, a bad `--option`; D024 a generator error: a read outside its inputs, a failed or empty run, a bad output name), I001 internal. Others: T054 two variants `@from` the same type; T055 a malformed `@from`; T062 a misplaced or malformed annotation; N002 duplicate; N003 no such field; N006 `!T` written as a value; T005 assign to immutable; T008 struct literal fields missing/duplicated/unknown; T011 `break`/`continue` outside a loop; T018 cannot infer, const cycle; T025 `break`/`continue` in a `defer` that would run a nested `defer`; T027 bad capture; T029 `break` in a `while` condition; T033-T035 pipeline `_` misuse; T053 the `else` of a `let .. else` can finish; C009 comptime eval failed; C010 type argument must be free. Warnings: N013 shadowed module, M005 brace-arg macro used as a comptime value, W001 unused `E!T`, W002 local shadows an import alias, W003 `@compile_warning(msg)` (reported at the user's call when it is in std).

**Repo tests** (run memory-capped, see CLAUDE.md): `tests/run/**` header directives `// expect-output:` / `expect-exit` / `expect-stderr` / `expect-warning` / `run-args` / `run-stdin` / `run-env` (rerun at `-O2`, `-Os`, `-g`). `tests/reject/*.charmi`: `// expect-error: CODE at line N` (exact match against `check --error-format=short`) plus `// <- CODE` on each offending line. `tests/test/**`: `test` blocks whose `charmi test --error-format=short` report must equal `expect-output`. A directory with `charmi.toml` is one package test. `examples/` put the expect block at the END.

## 11. Pitfalls (each observed)
- **Newlines:** a line starting with `- * & ( [` starts a new statement (and on one line, such a statement joins the previous one). A `;` is S001.
- **Arrays:** `["ab", "c"]` is T001 (each literal is its own `&[N]u8`; only `if`/`match` branches join, D-1610); write `let xs: [2][]u8 = ["ab", "c"]`.
- **Integers:** `0..n` with literal bounds is `i32` (use `0usize..N` or `xs.len`); `usize as u32` is T012; `let c: u8 = 'a'` is T001.
- **Signed index casts:** after `if i >= 0`, `i as usize` is accepted (range analysis proves it); without the test it is P008, and a narrowing or a negative literal is T012. `for i in 0..xs.len()` (a `List` too) proves `xs[i]`, so there is no `indices()`.
- **No-panic proofs:** `s += x` in a loop and `xs[xs.len - 1]` fail. `xs.get(i) ?? 0` is T001 (`get` gives `?&T`); when the line above proved `i < xs.len()`, write `xs[i]` (a `List` too), not `*(xs.get(i) ?? &0)`: the fallback is never taken.
- **Linear values:** a `?` while one is live is L001 (put `defer x.deinit()` right after creating it); `env.finish()` while a container or stream is alive is L008; a consuming call inside `and`/`or` is L003.
- **Collections/defaults:** `List(Linear).push`/`.deinit` is C011; a default method called on a concrete type is N004 (write `io.Writer.write_all(&mut bw, ..)`).
- **Operators:** structs and enums *with payloads* have no `==` (T007: test a variant with `e is .V(_)`, compare fields, or write an `eql`); enums without payloads, `?T`, slices and arrays do (`o == Op.Add`, `x == Some(3)`, `s == "fn"`); `??` on `E!T` is T028; `not a == b` is `(not a) == b` (one T001 whose help names the fix): write `a != b` or `not (a == b)`; `&[Some(1), None]` takes its element type from an expected `[]?u32`; `x /= 2` is S001.
- A bare `E!T` statement is W001 (a warning). Write `?` or `_ = e`.

## 12. Not yet implemented (do not use; absent std modules are N009)
- Methods on primitive types such as `x.add_unchecked(y)` (T015); slice `get_unchecked` (N004; `List.get_unchecked` exists).
- Targets: Linux x86-64 and AArch64; macOS AArch64 builds and links, but its behaviour is unverified on a Mac; no Windows target. WebAssembly is WASI preview 1 only (`wasm32-wasi`; no preview 2 / components, no browser target).
- An incremental front end (phase 12b): an edited program is checked again whole; only unchanged compiles are served by the cache.

## 13. Tooling
**Start a project** (no configuration, no network, no account):
```
charmi new hello        # hello/charmi.toml ([package] name = "hello"), hello/src/main.charmi, .gitignore, git init
cd hello
charmi run              # Hello, world!
charmi test             # test main: "greeting" ... ok
charmi build --release  # target/release/hello, optimized (default: the dev profile, -O0, target/dev/hello)
```
`charmi new kv --lib` makes a library (`src/kv.charmi`, imported as `import kv`); `charmi init` makes the package in an existing directory; `--name NAME` when the directory's name is not a package name; `--vcs none` skips `git init`. `charmi` alone lists the commands, `charmi help CMD` shows one, `charmi --version` prints `charmi 0.1.0 (edition 2026; charmc <hash>)`. `[package] edition = "2026"` is optional (the default). A single file needs no package: `charmi run hello.charmi`.

**Profiles** (D-2027): `dev` (the default, -O0), `release` (`--release`, -O2) and `small` (`--profile small`, -Os); each builds into `target/<profile>/`. Change one, or add your own, in charmi.toml; a table holds only what differs:
```toml
[profile.release]
debug = true            # -g in release builds too

[profile.bench]         # charmi build --profile bench  ->  target/bench/hello
inherits = "release"    # optional; a custom profile starts from dev otherwise
opt-level = 3           # 0, 1, 2, 3 or "s"; also debug, static, leak-check (true / false / "all")
```
A flag wins over the profile (`charmi build --release -O3 -g`), the profile over `[build]`; without `--profile`, `-O2` means `release` and `-Os` `small`. The build cache is keyed by the settings, not the name: two profiles with the same settings share their compiles. A dependency's profiles are ignored.

**Test selection** (D-2072): `charmi test --filter parse` (repeatable; `--exact` for the whole label), `charmi test --list` (the labels, nothing runs), `charmi test --fail-fast` (stop at the first failure), `--timeout SECS` (default 60). `charmi test --shuffle` runs in a random order and prints `shuffle seed: N`; `--seed N` repeats it. In a workspace `charmi test --jobs 4` runs four members at a time (output stays in member order); `build` and `check` take `-j N` too, and `-j auto` (or `CHARMI_JOBS=auto`) means the CPUs as far as memory holds. Without `--keep-going` a failing member stops the ones not yet started (`note: stopped after a failure; 10 packages not checked (...)`); `test` always reports every member (D-2180, D-2181).

**Benchmarks** (D-2069..D-2071): a `bench` block sits beside the `test` blocks; the code before `measure { .. }` is setup (run once), the block is what is timed, and the runner decides how many times it runs. Pass a result the optimizer could delete to `bench.keep`:
```charmi
import std.bench
import std.collections.List
import std.mem.Allocator

fn sum(xs: []u64) u64 {
    var t: u64 = 0
    for x in xs { t = t +% x }
    t
}

bench "sum 1000" (alloc: Allocator) {
    var xs = List(u64).init(alloc)           // setup: not timed
    defer xs.deinit()
    for i in 0u64..1000 { xs.push(i)? }
    measure { _ = bench.keep(sum(xs.as_slice())) }
}
```
`charmi bench` builds the `bench` blocks with the `release` profile (`-O0` / `--profile dev` print a warning) and runs each in its own process: warm-up, then batches of about 10 ms for 1 s (`--time 0.2`, `--samples 20`). It prints `bench main: "sum 1000" ... 412 ns/iter (+- 0.6%, min 409 ns, wall 415 ns, 0 allocs, 98 samples)`: the median CPU time per iteration, the spread (median absolute deviation), the fastest batch, the wall clock and the allocations per iteration (those of the process allocator: the `alloc` parameter, `env.allocator()`; `heap.page()` is not counted). `--save base` writes `target/bench/base.json`; a later `--compare base` adds `-12.3% faster`, `+6.0% slower` or `(within the spread)` to each line (a change counts when it is larger than both spreads and at least 5%; `--save` with `--filter` replaces only the benchmarks it timed) (never a failure: a CI gate is a script over `--json`, one `{"type":"bench",...}` record per benchmark, times in picoseconds). `--filter`, `--exact`, `--list` work as for `test`; `charmi test` skips `bench` blocks and `charmi bench` skips `test` blocks. A bench needs exactly one `measure` block (S010), reached once: a `break` or `return` inside it, or a `measure` inside a loop, fails the bench. A result about as fast as an empty `measure` loop (std.bench times one) warns that the optimizer probably removed the work: `keep` it; when the input is a constant the optimizer can see (a literal array), `keep` it too (`sum(bench.keep(&xs))`), or the work is done once outside the loop. `charmi watch bench --filter sum` re-times on every save.

**Property tests** (D-2074): `fuzz "name" (xs: []u8, n: u32) { body }` is a `test` whose parameters are generated: the body runs 256 times (`CHARMI_FUZZ_CASES=N`) on inputs made from the parameter types by a fixed seed derived from the name (`CHARMI_FUZZ_SEED=0x..` for another; a failure prints the seed that reproduces it), asserts with `testing.expect*(..)?` like a test, and a failing case is shrunk before it is printed: `fuzz "x" failed with xs = "\xFF\xFF\xFF\xFF", n = 1 (reproduce: CHARMI_FUZZ_SEED=0x..): expect failed`. Needs `import std.testing` (the expansion names `testing`). A parameter is an integer (0, 1, -1, the extremes weighted), float (also NaN, infinities), `bool`, an enum without payloads, `?T`, `[]T` (0 to 24 elements, freed when the case ends) or a struct of these whose fields are `pub`; anything else is C011 naming the type (generate it in the body from smaller values). A fuzz block with no parameters is S008 (write a `test`). Shrinking works on the recorded random choices, so every type shrinks toward 0, `false`, the first variant and the empty list with no code of its own; `[]u8` prints as a string literal; a list shrinks by moving value between elements too (a sum property ends at the fewest, smallest elements, D-2270). A struct parameter with a non-`pub` field is N008 at the fuzz parameter: "`Pair` cannot be built by library code: its field `a` is not `pub`" (D-2245): make the fields `pub` or take the parts as parameters and build it in the body.
```charmi
import std.testing

fn clamp100(n: u32) u32 { if n >= 100 { 99 } else { n } }   // bug: 100 should stay 100

fuzz "clamp keeps what is in range" (n: u32) {
    testing.expect(n < 100 or clamp100(n) == 100)?          // fails with n = 100
}
```

**Watch** (D-2067): `charmi watch` runs `charmi check` now and again on every save; name another command with its own flags after it:
```
charmi watch                        # check on every save (the fastest loop)
charmi watch test --filter parse    # the tests whose name has "parse", on every save
charmi watch run -- --port 8080     # restart the server on every save (the old one is stopped)
charmi watch --no-clear -q build    # watch's own options go before the command
```
`charmi watch bench` re-runs benchmarks the same way.  It watches every file under the package's directory (the nearest charmi.toml; `src/`, `tests/`, the manifest, embedded files) but not `target/`, `.git/`, hidden files, editors' temporary files (`*~`, `.#*`, `*.swp`) or what the package's root `.gitignore` excludes. A burst of saves gives one run (100 ms quiet first); a save while `run` or `test` is running stops it and starts again, while `check`, `build` and `fmt` finish first. It prints `[Running charmi test]` before each run, `[Finished: ok in 0.82s]` (or `failed (exit 1)`) and `Waiting for changes...` after it, on stderr (`-q`: none of them; `charmi watch test -q` quiets the tests instead); Ctrl-C stops it and the program it runs. Outside a package, name the file: `charmi watch run hello.charmi`. Do not redirect its output into a file inside the package (that file's changes start new runs): write it to `target/` or elsewhere.

**Dependencies** (charmi.toml's `[dependencies]` is edited for you; comments and other lines are kept):
```
charmi add ../util                      # util = { path = "../util" }  (the name is util's [package] name)
charmi add github.com/foo/http          # http = "github.com/foo/http@v1.4.2": the highest version tag
charmi add github.com/foo/http@v1.4.1   # that tag (--tag T / --branch B / --rev C pin with the table form); --dev: [dev-dependencies]
charmi tree                             # app / └── http v1.4.1 (git https://github.com/foo/http, tag v1.4.1 @ 3f2a9c1)
charmi update                           # Updating http main (3f2a9c1) -> main (9c1d0e4); Unchanged 2 packages
charmi remove http                      # the entry and its lock entry gone
charmi clean                            # removes target/ (--cache: the build cache too)
```
A dependency can also be a requirement string, `http = "github.com/foo/http@v1.4"` (the lowest tag that works; `host/user/repo` or a full URL): `charmi fetch` takes, per repository, the lowest tag that satisfies the highest requirement in the whole graph (minimal version selection) and writes it to `charmi.lock`; `charmi fetch --locked` fails instead of changing the lock (CI); `charmi update [NAME]` moves to the newest tag of the same major, never to the next major. Two majors of one repository (`D016`, naming who needs which), a missing tag (`D017`) and a stale lock in a build (`D018`) say what to change; builds never run `git`.

Requirement strings in practice: `charmi add github.com/foo/http` writes `http = "github.com/foo/http@v1.4"` (the newest tag's major and minor; `--tag`, `--branch` or `--rev` keep the table form, which is also the form for a branch or commit: `@main` is an error). `@v1.4` and `@v1` mean "at least v1.4.0 / v1.0.0, of that major" and pick the lowest such tag, not the newest: newer tags come only through `charmi update` (`--dry-run` shows the moves and writes nothing), which changes `charmi.lock` but not the requirement (raise the requirement to make a version the minimum). Crossing a major is an edit: change `@v1` to `@v2` and run `charmi fetch` (a build never uses two majors of one repository, `D016`). A pre-release (`@v1.2.0-rc1`) names exactly that tag and cannot be mixed with other requirements of the repository (`D020`). A moved tag is the warning `W005` and the lock wins. One entry per repository: two names for one URL load it twice. Charmi runs git without your git configuration (`GIT_CONFIG_GLOBAL=/dev/null`): credential helpers and `url.insteadOf` do not apply; ssh keys and the agent do, and ssh never prompts (`BatchMode`). An ssh URL is `git@host:user/repo@v1.4` (the requirement is after the last `@`). Every git call is stopped after `CHARMI_GIT_TIMEOUT` seconds (default 900, `0` for none). A repository whose objects pass 500 MiB is not fetched (`CHARMI_FETCH_MAX=MIB`, `0` = no limit; D-2260). `charmi update http@v2.1.0` rewrites the requirement to that exact tag (also across a major or downwards) and resolves with it pinned; another package needing the old major is D016 and charmi.toml is put back; only string-form requirements (a table's `tag` is edited by hand; D-2261). `charmi update NAME` moves only NAME. `charmi tree --outdated` lists, offline from the cached mirrors, each git dependency with newer release tags: `http: v1.2.0 -> v1.3.0 (same major), v2.1.0 (newest; `charmi update http@v2.1.0` moves there)` (D-2262). A password in a URL is never printed (`https://user:***@host`); prefer ssh keys. A dependency's manifest cannot name a repository on your machine or a private network (`file:`, `localhost`, `10.x`, an intranet name): that is `D022`, and `charmi fetch --allow-host HOST` or `CHARMI_ALLOW_HOSTS=HOST` allows it; the entries of your own manifest are never refused. In a workspace every member's requirements count when any member is fetched (one shared lock).

`add` and `remove` lock at once (as `charmi fetch`); if the dependency cannot be fetched, charmi.toml is put back as it was. A dependency is always named by its own `[package] name` (path or git), whatever the directory or repository is called. There is no package registry yet: give a path or a git URL. Then `import util` / `import http.client` in the code. A library made by `charmi new util --lib` (no `version`) is version 0.0.0.

**Workspaces** (D-2034): several packages, one `charmi.lock`, one `target/`, one set of profiles. The root charmi.toml needs one table; `charmi new` inside it adds members:
```
mkdir mono && cd mono && printf '[workspace]\nmembers = ["crates/*"]\n' > charmi.toml
charmi new crates/app && charmi new crates/util --lib    # a glob covers both: nothing else to edit
charmi new tools/lint                                     # Added tools/lint to `[workspace] members` in charmi.toml
cd crates/app && charmi add ../util && cd ../..          # util = { path = "../util" } in app's charmi.toml
charmi build                    # every program member -> target/dev/app, target/dev/lint (libraries are skipped)
charmi run -p app               # one member; `charmi run` at the root with several programs is an error naming them
charmi test                     # every member's tests, then a summary naming any failing member
charmi build --workspace --exclude lint
charmi tree                     # each member as a root;  charmi tree -p app
charmi clean -p app             # only app's outputs; plain `charmi clean` (from anywhere inside) removes target/
```
From an existing package `kv`: either add `[workspace]` with `members = ["crates/*"]` to kv's own charmi.toml (kv stays the root package and a member) and `charmi new crates/NAME` beside it, or move kv into `crates/kv` and write a root charmi.toml with only the `[workspace]` table. `target/` is then at the root: put `/target/` in the root's `.gitignore`. Inside `crates/app`, `charmi run` works on app alone and still uses the root's lock, `target/` and `[profile.*]` (a member's own `[profile.*]` is ignored with a note). The root may also have a `[package]`. `exclude = ["crates/old"]` leaves a directory out; a package the root does not list keeps its own lock and `target/`. `--json` adds `{"type":"member","name":"app","dir":"crates/app"}` before each member's events.

**Monorepo CI** (D-2094, D-2095): test only what a branch changed, no config:

```
charmi test --affected=origin/main        # the members a change since the fork point reaches, plus their dependents
charmi check --affected                   # REV left out: origin/HEAD, main or master
for p in $(charmi query affected); do ...; done      # the same set, one name per line
```

`Affected: 3 of 41 packages (util, http, app)` comes first; a change to the root `charmi.toml`, `charmi.lock` or std affects all (`Affected: all 41 packages (charmi.lock changed)`), and nothing reached is a success (exit 0, the `Affected:` line only, kept under `-q`). Uncommitted and untracked files count (git-ignored ones do not); `.git`, `target/` do not, `*.md` inside a package do (`@embed_file`). Write `--affected=REV` with the `=`; a CI checkout that holds only `origin/main` needs `--affected=origin/main`. Inside a member's directory the set is still the whole workspace's; `-p` / `--exclude` narrow it (`Affected: 1 of 30 packages (p3; 6 more affected but not selected)`). A shallow CI clone needs the base: `git fetch --deepen=100` (the error says so). Why is a package built, what depends on it: `charmi query why util --from app` (`app -> util  (crates/app/charmi.toml:5)`), `charmi query rdeps util --transitive`, `charmi query deps -p app`, `charmi query members` (`--json`: one object per line). Only `path` dependencies make edges (`--dev` adds dev-dependencies, which `test --affected` always counts).

**Toolchain pin** (D-2098, optional): `charmi toolchain pin` writes `toolchain = "HASH"` (the 12 digits of `charmi --version`'s `charmc HASH`) into the root charmi.toml's `[workspace]` (or `[package]`); `charmi toolchain show` prints `compiler HASH` / `pin HASH|none`. Any other compiler then prints `warning: this workspace pins toolchain A but charmi is B` once and builds on (one line `<unknown>:0:0: warning: ...` with `--error-format=short`; a `toolchain` in a workspace member's `[package]` is ignored, with a note); CI sets `CHARMI_LOCKED_TOOLCHAIN=1` (`true` and `yes` too) (or passes `--locked-toolchain`) to make it an error, exit 2. Without the key nothing is checked. To get the pinned build: check out the commit it came from (docs/bootstrap.md).

**What it prints** (D-2023): on a terminal, Cargo-style status lines on stderr: `Compiling kv v0.1.0` (the version when charmi.toml has one; not printed on a build-cache hit), then `Finished dev [-O0] target/dev/kv in 1.24s` (`build`; the profile and its flags: `Finished bench [-O3 -g] target/bench/kv`), `Finished dev [-O0] in 0.13s` and `Running kv` (`run`), `Finished check in 0.12s` (`check`). `test` prints its own per-test lines and summary instead. Piped (scripts, tests, CI) there are none, so the output is the same hit or miss; `-v` / `--verbose` shows them anyway, `-q` / `--quiet` never. A usage error is three lines: the error, the command's usage line, ``run `charmi help build` for its options``. The caches are below `~/.cache/charmi/` (`charmi cache dir`; the package cache is `pkg/`).

**Share a cache in CI** (remote cache, D-2090..D-2093; opt-in, nothing changes without it). CI on the protected branch writes, everyone else only reads; one URL, no Charmi server, `curl` on PATH:
```
# the server: any HTTPS server that returns what was PUT (nginx with its dav module shown), or a shared
# directory (CHARMI_REMOTE_CACHE=file:///mnt/cache).  Reads are open to whoever reaches it; only CI may PUT.
server { listen 443 ssl; ...
  location /charmi/ { root /srv; dav_methods PUT; create_full_put_path on; client_max_body_size 256m;
    limit_except GET { auth_request /check-token; } } }   # or: if ($http_authorization != "Bearer ...") { return 403; }

# .github/workflows/ci.yml: main writes; run `charmi build` / `check` / `test` with an EMPTY local cache
# (an entry restored from a CI cache is a local hit and is not uploaded)
env:
  CHARMI_REMOTE_CACHE_WRITE: ${{ github.ref == 'refs/heads/main' && '1' || '0' }}
  CHARMI_REMOTE_CACHE_TOKEN: ${{ secrets.CHARMI_CACHE_TOKEN }}

# charmi.toml at the workspace root (committed: every laptop reads from it, no setup)
[cache]
remote = "https://cache.example.com/charmi"
```
Hits need the same charmi binary as CI (its hash is in every key) and the same flags and profile. A hit is checked (its key and content hash) before use; a remote that is down is one `warning:` and a local build. Credentials only from the environment (`CHARMI_REMOTE_CACHE_TOKEN`, or `Header: value` lines in the file `CHARMI_REMOTE_CACHE_HEADERS` names), never in charmi.toml or the URL. `--no-remote-cache` / `CHARMI_NO_REMOTE_CACHE=1` skip it, `--remote-cache-write` is the flag form of the write variable, `CHARMI_REMOTE_CACHE=URL` overrides the manifest; Uploads are queued while the command runs and sent at its end in one parallel batch (`curl --parallel`, 8 at a time); a failed upload is one warning, never a failed build. A cold build fetches its `build` entry under both keys at once (D-2255, D-2256). `charmi cache stats` shows the last command's remote hits, `-v` says `Downloaded 3 cache entries (1.4 MiB)`. Trust the writers, then check them: a scheduled CI job on a machine that has read from the remote runs `charmi cache verify --sample 20`, which rebuilds recorded hits with an empty cache and no remote and fails (exit 1, the entry's name and both hashes) when the remote holds anything else.

**Machine-readable output** (`--json` on `build`, `check`, `run`, `test`, `tree`, and `charmi --version --json`): NDJSON on stdout, one object per line, each with `"type"`; the human text and the status lines are not printed:
```
{"type":"diagnostic","code":"T001","level":"error","message":"mismatched types","file":"src/main.charmi","line":4,"column":17,"labels":[{"file":"src/main.charmi","line":4,"column":17,"message":"expected `i32`, found `bool`"}],"notes":[],"help":null}
{"type":"artifact","path":"/home/me/kv/target/dev/kv"}
{"type":"finished","status":"failed","exit":1}
```
- `diagnostic`: `code` (`T001`), `level` (`error` / `warning` / `note`), `message`, `file` / `line` / `column` (1-based; `null` / 0 / 0 without a place), `labels` (each `file`, `line`, `column`, `message`; the first is the primary span's), `notes` (strings), `help` (string or `null`).
- `test` (`test --json`): `name` (`module: "name"`), `result` (`ok` / `failed`), `time` (seconds); a failed test also has `stdout` and `stderr`, what it printed.
- `artifact`: `path`, the executable `build` wrote (an absolute path), and its `profile`.
- `finished`: last; `status` `ok` / `failed` and the `exit` code; `build`, `run` and `test` add the `profile`. With `run` it ends the build; what follows on stdout is the program's own output, not JSON.
- `version`: `version`, `edition`, `compiler` (the binary's hash, 12 hex digits, or `null`).
- `package` (`tree --json`): one per line of the drawing, root first (`"source":"root"`, depth 0): `name`, `version` (`0.0.0` when the manifest has none), `source` (`root` / `path` / `git`), for a path one `path` as written in charmi.toml, for a git one `url`, its ref (`tag`, `branch` or `rev`) and the locked `commit`; `depth` (1 for a direct dependency), `dev` (under `[dev-dependencies]`), `repeat` (shown before: `(*)`, not expanded again).

**Documentation** (D-2082, D-2083): `charmi doc` writes the package's and std's docs as HTML into `target/doc/` (`--open` opens it; `charmi doc std` std alone; `-o DIR`); no configuration, no network. Every `pub` item is shown with its signature as written and its `///` comment as Markdown (paragraphs, `# headings`, lists, `code`, **bold**, *em*, `[text](https://...)`; raw HTML is shown as text); a module's doc is the file's leading `//` comment. Link items with [`name`], [`Type.member`] or [`module.name`] (an unresolved one is a warning). A ```` ``` ```` (or ```` ```charmi ````) block in `///` is an example that `charmi test` runs as a test of its module, named `doc: ITEM (line N)`, with the module's imports in scope; ```` ```text ```` is shown only:
```charmi
/// Copies `src` into the prefix of `dst`.
///
/// ```
/// var buf: [4]u8 = [0u8] ** 4
/// copy(u8, &mut buf, "hi")?
/// testing.expect_eq([]u8, "hi\x00\x00", &buf)?
/// ```
pub fn copy(comptime T: type, dst: []mut T, src: []T) MemError!void { .. }
```

`charmi` and `charmc` are the same binary (D-2018): every command below works under either name (`charmi --help`, `charmi help CMD`). `scripts/bootstrap_chain.sh` builds it and links `build/bin/charmi` and `build/bin/charmc` to it: `export PATH=$PWD/build/bin:$PATH`. Get it with `scripts/bootstrap_chain.sh` (builds HEAD's charmc from the Python seed through `bootstrap/chain.txt`; the last line names the binary, `build/chain/head/<hash>/charmc`; docs/bootstrap.md). Run it memory-capped in this repo (CLAUDE.md).
- **`charmi fmt [--check] [FILE|DIR|-]...`**: the one style (width 100, no options); without a path, the package's roots and `tests/`; `-` filters stdin to stdout. `--check` writes nothing, prints a unified diff per file and exits 1 if any would change; a file that does not parse is left alone (exit 1, the syntax errors on stderr). `// fmt: ignore-file` as the first or last line skips a file. CI runs `charmi fmt --check` over std, examples, tests and charmc: format before committing.
- **`charmi audit [FILE|DIR|std]`** lists every `unsafe` block / `unsafe fn` (with `[N instances]`, `[unchecked]`, `[made by macro ...]`, `[no SAFETY comment]`) and the FFI surface (externs, `@link`, `@export`, link args, std's `@send`/`@sync` overrides), then a per-package table. `--format=json` for tools; `--deny-unsafe` (D010 outside `[audit] allow_unsafe`, default `["std"]`) and `--require-safety` (D011: put `// SAFETY: why` on or above each `unsafe`) are the CI policy flags.
- **`@audited("reason")`** before a function with a body records an author's promise that the signature cannot state (constant-time compare, the one reader of a secret). `charmi audit` lists it with its reason (kind `audited`); `--deny-audited` makes one outside `[audit] allow_unsafe` the error `D021`. It changes no behaviour (D-2190).
- **`charmi bindgen HEADER [-o OUT.charmi] [--link LIB] [--pub] [--allow RE]... [--block RE]... [--clang-arg ARG]... [--target T]`** turns a C header into `extern "c"` declarations, `@repr(c)` types with `comptime` layout checks, and constants; it needs libclang at run time (`CHARMI_LIBCLANG`, else the bindgen wheel of `uv sync --group bindgen`, else the system's). The output is raw (every call `unsafe`) and already formatted; commit it and write safe wrappers by hand (examples/bindings).
- **`charmi fetch` / `charmi update [NAME]`** lock and fetch git dependencies (§9; `charmi add` / `remove` / `tree` above); **`charmi cache dir|stats|clean`**.
- **`charmi lsp [--stdio] [--log-file PATH]`** is the language server (LSP 3.17 over stdio; docs/lsp.md): the diagnostics of `charmi check` on the editor's text plus hover, go to definition / declaration, references (across the package's files), highlights, document symbols, completion (members, import paths, reflection, views), signature help, rename, semantic tokens, run-test and unsafe code lenses, and formatting through `charmi fmt`. The VS Code extension in `editors/vscode` starts `charmi lsp` (setting `charmi.server.command`; default `charmc` on `PATH`). In an editor you rarely run it by hand; a script can drive it with `Content-Length`-framed JSON-RPC (tests/lsp/lsp_client.py is a small client).

Idioms: run `fmt` and `check` on save (the editor does both through the language server); keep `unsafe` in small wrappers with a `// SAFETY:` comment and gate packages with `charmi audit --deny-unsafe --require-safety`; regenerate bindings with the same command line (put it in a comment or script beside them) rather than editing them.

# Charmi for LLMs

> Describes git HEAD as of 2026-11-01 (after slice 5.1, linear-aware `errdefer`). `docs/spec.md` wins on design questions. Where spec and compiler differ, this file follows the compiler (`docs/decisions.md` D-NNN, code, tests). Every code block was compiled with `charmi0` at that HEAD; its result follows it.

## 1. Model
- AOT systems language with an LLVM backend; the bootstrap compiler is `charmi0` (Python).
- Zig-like surface: `const X = struct {..}`, comptime params instead of generics, types as values, token/AST macros.
- Rust-like semantics, plus three rules:
  - **Linear types** are consumed exactly once on every path, and there is no implicit drop.
  - **No panics**: there is no unwrap, panic, assert or inserted runtime check. Arithmetic, division, shifts and indexes must be proven safe by range analysis, or written with explicit `?T`/wrapping/saturating methods. Recursion must be bounded.
  - **No lifetimes**: a returned reference must come from a parameter.
- Errors are values (`E!T`, `?T`, `?`). All I/O goes through the linear `Env` passed to `main`.
- No semicolons.

## 2. Rust/Zig to Charmi
| Rust / Zig | Charmi |
|---|---|
| `struct P {..}` + `impl P {..}` | `const P = struct { pub x: i32,  pub fn m(self: &Self) R {..} }` (`impl` S008) |
| `enum E { A, B(u8) }` | `const E = enum { A, B(u8), C(X, Y) }`; `enum(u8)` sets the tag type |
| `fn f(x: T) -> R` | `fn f(x: T) R` (`->` S001) |
| `let mut x`, `;`, `&&`, `\|\|`, `!b` | `var x = e` (initializer required); none; `and`, `or`, `not b` |
| `()` | `void`, value `{}`; `Ok({})` |
| `Option<T>` / `Result<T,E>` | `?T` (`Some(x)`/`None`; `T` coerces) / `E!T` (`Ok`/`Err`); `!T` = inferred error set |
| `x?`, Zig `try x` | `x?` or `try x` |
| `unwrap_or`, Zig `orelse` | `opt ?? alt` (`?T` only; `alt` may be `?T`, `return ..`, `break`) |
| `unwrap`, `panic!`, `assert!` | do not exist |
| `T: Trait` | `comptime T: Iface` (structural, no `impl`) |
| `&dyn T` / `&mut dyn T` / `Box<dyn T>` | `dyn &I` from `dyn I(&x)` / `dyn I` from `dyn I(&mut x)` / `linear dyn I(box)` |
| `Vec<T>`, `HashMap` | `List(T)`, `Map(K, V)` from `std.collections`; allocator given at `init(alloc)` |
| `Drop` | none: call `deinit()`/`close()`/`finish()`; `errdefer` covers error paths |
| `x as u8` (truncating) | `as` widens only (T012); `x.truncate(u8)`; `u8.try_from(x)` gives `?u8` |
| `wrapping_add` | `a +% b` (also `-%`, `*%`; there is no `+%=`) |
| `fn f<T>(x: T)` | `fn f(comptime T: type, x: T)`, called `f(u32, 3)`; no inference (T002) |
| `println!` | `fmt("{}\n", .{a}).write_to(dyn io.Writer(&mut out))?` |
| `macro_rules!` | comptime fn over `Tokens`/`Ast(K)` with `quote { $x }` |
| `'a'` is a `char` | `'a'` is a `u32`; `b'a'` is a `u8` |
| `#[test]` | `test "name" {..}`, run with `charmi0 test FILE` |
| `undefined`, labels, `anytype`, `if let`, `..=` | none |

## 3. Syntax
- **Lexical.**
  - Comments: `//`, and `///` for docs; no block comments.
  - Integers: `0x7f 0b1 0o17 1_000 5u8 0xff_u32`. An unsuffixed integer is `comptime_int`, and **`i32` when nothing gives it a type** (D-003), including in `for i in 0..5`.
  - Floats default to `f64`. Int/float mixing is T007.
  - `"..."` is a static `&[N]u8` with a trailing NUL; it coerces to `[]u8`, and `"x".ptr` passes it to C. Escapes: `\n \t \r \\ \" \' \0 \xNN(<=7f) \u{..}`. A raw newline inside is S002. For multiline raw strings, start each line with `\\`.
  - Contextual keywords: `test inline destructure`.
- **Items.**
  - Forms: `[pub|pub(package)] fn`, `const N[: T] = e`, `import`, `extern "c" { fn f(..) T }`, `test "n" {..}`, macro calls, and `package a.b` as the first line.
  - Attributes such as `@recursive(..)` or `@link("lib")` go before `pub`.
  - Module-level `var`/`let` and nested named `fn` are S008.
- **Statements.**
  - `let` (takes a pattern), `var`, `=`, `+= -= *= &= |= ^=`. Assignments are statements, so a match arm writes `{ n += 1 }`.
  - Also `defer {..}`, `errdefer call(..)`, `break [v]`, `continue`, `return [v]`, `_ = e`.
  - Blocks are expressions. Shadowing and local `const` are allowed.
- **Control flow.**
  - `if` is an expression. Used as a value without `else`, it is T010.
  - Only `loop` can `break v`; in `while`/`for` that is T001.
  - `for i in a..b` is half-open. `for x in xs` copies elements; `for x in &mut xs` yields `&mut T`; `for (i, x) in xs.enumerate()`.
- **Precedence**, tightest first:
  - postfix `() .f [i] ?`
  - prefix `- not ~ & &mut * try`
  - `as`
  - `* / %`
  - `+ - +% -% *%`
  - `<< >>`
  - `&`, then `^`, then `|`
  - comparisons (a chain is S007)
  - `and`, then `or`
  - `??` (right-associative)
  - `|>` (`x |> f(_, y)`; the right side needs `_`)
  - `..`
- **Closures**: `fn |a, &b, &mut c| (x: i32) i32 {..}`.
  - Captures are explicit. A closure with a `&mut` capture must be a `var`.
  - A non-capturing closure coerces to `fn(i32) i32`.
  - Closure types are unnameable, so a closure cannot be returned.
- **Patterns**: `_`, bindings, literals, negative ints, constants, `.V(p)`, `E.V(p)`, `Some/None/Ok/Err`, tuples, `P { x, y: py }` (missing fields mean `_`), `p | q`.
  - Float patterns are T016.
  - Exhaustiveness is required (T022), and an unreachable arm is an **error** (T023).
  - `let` patterns must be irrefutable (T016).
  - A bare name binds: write `.Red`, not `Red`.
  - `match r` on `r: &T` binds references and consumes nothing.
- **Newlines (D-002, D-038, D-075)**: these rules apply inside `{}` and at module level; inside `()`/`[]` newlines are ignored.
  - A line starting with `( [ - * &` **starts a new statement**. To continue an expression, end the previous line with the operator.
  - Other binary operators, `.f`, `?`, `as`, `else`, `??` and `|>` continue the expression.
  - A line starting with `.Variant` continues the previous one. In tail position write `E.Red` or `(.Red)` (T014).
  - `return` and `break` take a value only from the same line.
  - A struct literal `X { f: v }` needs its `{` on the same line. In `if`/`while`/`match`/`for` heads, wrap it in parentheses.

```charmi
fn total(a: i32) i32 {
    let t = a
        - 1          // new statement `-1` (discarded); t == a
    t
}

pub fn main() i32 { total(5) }       // exits 5, not 4
```
`charmi0 run` → exit 5

```charmi
const Point = struct {
    pub x: i32,                          // fields are private unless `pub`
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
    p.shift(3)                           // auto &mut borrow
    let Point { x, y: py } = p           // destructure
    var count: i32 = 0
    var bump = fn |&mut count| () void { count = count +% 1 }   // explicit captures
    bump()
    var i: i32 = 0
    let found = loop { if i == 7 { break i }  i = i +% 1 }      // only `loop` breaks with a value
    let k = match found { 0 => 10, 1 | 2 | 3 => 20, _ => 30 }
    let t = .{x, py}                     // tuple literal
    let n = 5u32 |> area(.Rect(_, 2))    // pipeline
    t.0 +% t.1 +% count +% k +% (i32.try_from(n) ?? 0)          // exit 47
}
```
`charmi0 run` → exit 47

## 4. Types, conversions, comptime
- Primitives: `bool i8..i128 u8..u128 isize usize f32 f64 void never type comptime_int comptime_float`. `Range(T, lo, hi)` holds values in `[lo, hi)` and coerces to `T`.
- Structs and enums:
  - Nominal, and bound with `const`. An anonymous `struct{}` in a type position is T015; a type fn may return `struct {..}`.
  - Fields come first, comma-separated, then `const` and `fn`. `Self` is implicit.
  - **Every field is private outside its module unless `pub`** (N008; the spec says this only for linear types).
  - There are no field defaults and no `..base`.
- **Enums have no `==`** (this includes `TypeKind` and `ErrorKind`). Slices and strings have none either: use `std.mem.eql(u8, a, b)`. Tuples get `==` when every element has it.
- Tuples: `(A, B)` and `(A,)`; literal `.{a, b}`; fields `.0`. Arrays: `[N]T` and `[0] ** N` (`[0u8; 16]` is S001).
- Slices:
  - `[]T` is shared and free. It comes from `&[N]T`, `xs[a..b]`, `xs[a..]`, `xs[..b]` or `xs[..]`.
  - `[]mut T` is affine and comes from `&mut arr`.
  - `arr[a..b]` is shared even when `arr` is a `var`.
- References `&T`/`&mut T` are never null. Raw `*T`, `*mut T` and `?*T` can only be dereferenced or `.add`ed in `unsafe`. Function types: `fn(i32) i32`.
- `?T` and `E!T` methods: `is_some is_none is_ok is_err map map_err`. There is no `ok` or `unwrap`.
- `union`, `@repr` and `@export` are T015.
- Implicit coercions (the only ones):
  - `comptime_int` to an integer type that fits it (T004 if not)
  - `never` to anything
  - `&[N]T` to `[]T`
  - `&mut T` to `&T`
  - `T` to `?T`
  - a Range to its `T`
  - an enum into an inferred error set
- `u8 +% u16` is T007.
- `as` is decided **by type, not by range**, and allows lossless widening only:
  - u to u, or i to i, with at least as many bits
  - u to a strictly wider i
  - int to float when exact
  - `f32` to `f64`
  - `bool` and payload-free enums to ints
  - a Range to any type that holds it
  - Everything else is T012, including `(n % 1000) as u32` on a `u64`.
- To narrow:
  - `U.try_from(x)` returns `?U` and accepts exact values only (NaN gives None)
  - `x.truncate(U)` wraps
  - `f64.round_from(x)`
  - `x.bit_cast(U)` (the `@bit_cast` builtin needs `unsafe`)
- **Comptime:**
  - Type arguments are always explicit. Each distinct argument tuple gives one memoized instance, checked separately.
  - `fn F(comptime T: type) type { struct {..} }` defines a generic type. `comptime n: usize` can appear in types (`[n]u8`).
  - Module `const` initializers and `comptime {..}` run at compile time. Array lengths must be comptime.
  - `comptime if` type-checks only the branch it takes.
  - `comptime for x in <comptime slice | a..b | .enumerate()>` (also `inline for`) unrolls, up to 16,384 iterations; `f.ty` can be used as a type.
- Reflection on `T: type`:
  - `linear view copyable size align name kind_of fields variants decls has("x") satisfies(I) child`
  - ints and Ranges: `MIN MAX BITS signed`; floats: `INF NAN EPSILON`
  - `fields` gives `{name, ty, offset}`; `variants` gives `{name, payload, has_payload, tag}`
  - `kind_of.is_numeric()`
- Builtins (anything else is N001): `@This @type_of @compile_error @compile_error_at(span, msg) @embed_file @field(x, "f") @tag_of(&e) @payload_of(&e, i) @bit_cast @set_eval_quota @comptime_alloc/free/slice`.
- Comptime errors:
  - C008: a run-time value where a comptime one is needed, or the other way round. For example `@type_of(q).name` as an argument needs `comptime {..}`.
  - C002: the quota of 1M backward branches is used up; raise it with `@set_eval_quota`.
  - C001: I/O, extern calls or linear values at comptime.
  - C011: `@compile_error`.
  - C003: the linear pre-check of a `pub` generic failed (opt out with `comptime assert_free(T)`).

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
const SQ: u64 = sq(12)                        // module const: evaluated at compile time
fn zeros(comptime n: usize) [n]u8 { [0] ** n }

pub fn main(env: Env) !void {
    errdefer env.finish()
    var o = env.stdout()
    let w = dyn io.Writer(&mut o)
    let q = Pair(u8, bool) { a: 1, b: true }.swap()
    fmt("{} {} {}\n", .{max(u32, 3, 9), q.a, q.b}).write_to(w)?
    fmt("{} {} {} {}\n", .{count_fields(Rec), SQ, Rec.size, zeros(3).len}).write_to(w)?
    fmt("{} {} {} {}\n", .{u8.MAX, i16.MIN, u64.BITS, Rec.has("id")}).write_to(w)?
    fmt("{} {}\n", .{Rec.name, comptime { @type_of(q).name }}).write_to(w)?
    env.finish()
    Ok({})
}
```
`charmi0 run` → exit 0, stdout:
```
9 true 1
3 144 16 3
255 -32768 64 true
Rec Pair(bool, u8)
```

**Macros.** A macro is a comptime fn whose params or result are `Tokens` or `Ast(K)`, where `K` is one of `.Expr .Stmt .Block .Item .Type .Pattern`.
- **Arguments.**
  - A `{..}` argument is a raw token group. A `Tokens` param gets it unparsed; an `Ast(K)` param gets it parsed (M001 if that fails).
  - Call forms: `m({..})`, `m() {..}` and `m {..}`.
  - The call expands to fit its position: expression, statements (spliced in, no new scope), items, type, or `const X = m {..}`. Expansion depth is at most 128 (M003).
- **Quoting.**
  - `quote {..}` exists only at comptime.
  - `$x` splices `Tokens`, `Token`, `Group` or `Ast`. **Ints, bools and strings need `meta.lit(v)`**, and types cannot be spliced (M004).
  - `$( .. )*` repeats, with the separator written inside; `$$` is a literal `$`. Tokens are never pasted together.
- **API.**
  - `Tokens` has `len get slice concat push span parse(K) to_text`. Iterating yields `.Token(tok)` or `.Group(g)`.
  - A token has `kind` (`Ident Keyword Int Float Str Char Punct Builtin`), `text` and `span`.
- **Hygiene.** Quoted names are hygienic, and free names resolve in the macro's module. `meta.ident("n")` captures a name deliberately; `meta.gensym` makes a fresh one.

```charmi
import std.meta

fn square(comptime e: Ast(.Expr)) Tokens { quote { ($e) *% ($e) } }

fn getter(comptime name: Tokens, comptime val: Ast(.Expr)) Tokens {
    quote { fn $name() i32 { $val } }
}
getter({ seven }, { 7 })                       // module level: generates `fn seven`

fn opt_of(comptime t: Ast(.Type)) Tokens { quote { ?$t } }

fn count_idents(comptime body: Tokens) Tokens {
    var n: i32 = 0
    for t in body {
        match t {
            .Token(tok) => match tok.kind {
                .Ident => { n += 1 },
                _ => @compile_error_at(tok.span, "identifiers only"),   // C011 at the token
            },
            .Group(_) => {},
        }
    }
    let l = meta.lit(n)                        // ints/bools/strings need lit()
    quote { $l }
}

fn sum3() Tokens {
    let xs = [quote { 1 }, quote { 2 }, quote { 3 }]
    quote { 0 $( +% $xs )* }                   // repetition; separator goes inside
}

pub fn main() i32 {
    let x = 3
    let a: opt_of({ u8 }) = 200                // type position: ?u8
    let n = count_idents() { a b { c } d }     // trailing brace arg: 3 top-level idents
    square({ x }) +% seven() +% n +% ((a ?? 0) as i32) +% sum3()   // exit 225
}
```
`charmi0 run` → exit 225

## 5. Linearity, borrows, interfaces
- **free** types copy and drop implicitly: primitives, `[]T`, `&T`, raw pointers, fn values, `dyn &I`.
- **linear** types are `linear struct`/`linear enum` and anything that contains one: `?T`, `E!T`, tuples, arrays, move-capturing closures. A value must be consumed exactly once. `linear struct { id: u32 }` is the token idiom.
- **affine** types are moved but never copied, and nothing obliges you to consume them: `&mut T`, `[]mut T`, `dyn I`, and anything holding a `&mut`.
  - `let m = r` moves `r`; using `r` afterwards is L002.
  - A `&mut` passed as an argument or receiver is reborrowed, not moved.
- These consume a value:
  - passing it by value, including as a `self: Self` receiver
  - returning it, or yielding it from a block or `break`
  - moving it into a literal or a capture
  - destructuring it with all linear fields bound
  - assigning to a moved-out `var`
  - a by-value `for` over an array
- `unsafe { std.mem.leak(T, x) }` is the only way to drop without consuming. Calling a `never` fn (`process.exit`) ends all obligations.
- **L007**: destructuring, moving a field out or matching by value works only in the module that defines the type.
  - Allow it elsewhere with `pub destructure linear struct {..}` or `pub(package) destructure`.
  - `?T`, `E!T` and inferred sets are already destructurable.
  - Matching by reference is always fine.
- `h.t.redeem()` is L011: write `let t = h.t` first. Moving out through a reference is always L011.
- Using a field of a temporary, as in `Ticket.new(1).id`, is L006.
- **Borrows**:
  - `&x` is shared and free; `&mut x` is exclusive and affine. Both are non-lexical.
  - `let` bindings and parameters cannot be `&mut`-borrowed (T006).
  - Method calls auto-borrow and never auto-move. Borrows are two-phase, so `v.push(v.len())` is fine.
  - A returned reference must come from a parameter (B004). Plain refs and slices may come from several parameters.
  - A **view** is a struct or enum holding a ref, slice or `dyn` (there is no marker). It may be returned only if it borrows from **one** parameter, and `Box(view)` is B004.
  - `Allocator` is itself a view, so containers borrow their allocator. Freeing the allocator, or calling `env.finish()`, while a container lives is L008.

```charmi
const Ticket = linear struct {
    id: u32,
    pub fn new(id: u32) Ticket { Ticket { id: id } }
    pub fn peek(self: &Self) u32 { self.id }
    pub fn redeem(self: Self) u32 {
        let Ticket { id } = self         // destructure: only in the defining module (L007)
        id
    }
}

fn pick(flag: bool, t: Ticket) u32 {
    if flag { t.redeem() } else { t.redeem() +% 100 }   // consumed on every path
}

pub fn main() i32 {
    let t = Ticket.new(7)
    let n = t.peek()                     // auto-borrow &t
    var u = Ticket.new(1)
    let a = u.redeem()                   // consumes u ...
    u = Ticket.new(2)                    // ... so u may be re-assigned
    let b = pick(true, u)
    let c = t.redeem()
    if n == 7 and c == 7 and a == 1 and b == 2 { 0 } else { 1 }
}
```
`charmi0 run` → exit 0

| Code | Meaning | Code | Meaning |
|---|---|---|---|
| L001 | not consumed on a path (scope end, `return`, `?`) | L007 | destructure outside defining module |
| L002 | use after consume or move | L008 | consumed while borrowed |
| L003 | branches disagree (also a consume inside short-circuit `and`/`or`) | L009 | linear closure called twice / used as `fn` |
| L004 | loop consumes outer value | L010 | `defer` mentions linear value |
| L005 | assignment overwrites live value | L011 | move out via ref or field receiver |
| L006 | discarded (`let _ =`, `_` field, expression statement) | L012 | `errdefer` values partly consumed |
| B001 | use while `&mut`-borrowed | B003 | borrow outlives value |
| B002 | assign/move while borrowed | B004 | returned ref not from a param / view from 2 params |

**Interfaces**: `const I = interface { const K: T = d  fn m(self: &Self) R  fn d(self: &Self) R {..}  OtherI }`.
- **Satisfaction is structural; there is no `impl`.**
  - Each member must match once `Self` is substituted, receiver kind included. A `&Self` method also satisfies a `&mut Self` member.
  - Members with defaults may be omitted.
  - A failure is C005 at the site that requires it, with one note per member.
- **Static dispatch**: `fn f(comptime T: I, x: &T)`.
  - The body may use only `I`'s members (C006); it is checked at its definition.
  - To require several interfaces, declare one interface that embeds them.
- **Default methods are not callable on a concrete type**: `q.twice()` is N004. Write `I.twice(&q)`.
- **`dyn` views.**
  - `dyn I(&mut x)` is a `dyn I`: affine, and can call both `&` and `&mut` methods.
  - `dyn I(&x)` is a `dyn &I`: free, and can call `&` methods only.
  - Upcasts are explicit (`dyn Shape(b)`). Passing `&mut x` where a `dyn` is expected is T001.
  - A generic interface needs parentheses: `dyn (Iter(u8))(&it)`.
  - C007 forbids, through a `dyn`: a `self: Self` method, a `&mut` method on `dyn &I`, and a member that mentions `Self` in other parameters.
- **`linear dyn I(box)`** owns a `std.mem.Box(T)` of a type `T` that holds no references.
  - It is consumed by a `self: Self` member, which the interface must have (C007 otherwise).
  - There are no downcasts and no linear upcasts.

```charmi
const Shape = interface {
    const SIDES: u32 = 0                         // assoc const with default
    fn area(self: &Self) u32
    fn twice(self: &Self) u32 { self.area() *% 2 }   // default method (uses only members)
}
const Grow = interface { fn grow(self: &mut Self) void }
const Both = interface { Shape, Grow }           // embedding

const Sq = struct {                              // no `impl`: satisfaction is structural
    s: u32,
    pub const SIDES: u32 = 4
    pub fn area(self: &Self) u32 { self.s *% self.s }
    pub fn grow(self: &mut Self) void { self.s = self.s +% 1 }
}

fn static_area(comptime T: Shape, x: &T) u32 { x.twice() +% T.SIDES }   // monomorphized
fn dyn_area(s: dyn &Shape) u32 { s.area() }      // view from &x: &Self methods only
fn dyn_grow(b: dyn Both) u32 {                   // view from &mut x (affine)
    b.grow()
    let s = dyn Shape(b)                         // explicit upcast
    s.area()
}

pub fn main() i32 {
    var q = Sq { s: 3 }
    let a = static_area(Sq, &q)                  // 22
    let b = dyn_area(dyn Shape(&q))              // 9
    let c = dyn_grow(dyn Both(&mut q))           // 16
    let d = Shape.twice(&q)                      // 32: default called on a concrete type
    if a == 22 and b == 9 and c == 16 and d == 32 and Sq.satisfies(Grow) { 0 } else { 1 }
}
```
`charmi0 run` → exit 0

## 6. Errors, defer, errdefer
- **The `?` operator.**
  - `e?` (or `try e`) is checked **like a `return`**: a live linear value there is L001.
  - `?` on `?T` works in a function returning `?U`. In a function that returns neither, `?` is T001.
  - With an explicit `E!T`, `?` accepts only `E`; any other error is T001 (convert with `map_err`).
- **Inferred `!T`** generates `fname.Error`: the union of the propagated enums and each `error.Name`.
  - You can name it and match on it.
  - The same variant name with different payloads is T030.
  - It does not coerce into an explicit enum.
- **Matching and `??`.**
  - The `.V` shorthand works where the type is known, so `Err(.Empty)` and `Err(.BadDigit(c)) =>` are both fine.
  - `??` works only on `?T`; on `E!T` it is T028.
- An `Err` that reaches `main` prints `error: Variant` and exits 1.
- **Hand-back**: `(E, T)!R` returns the linear argument inside the error, as `Err((e, t))`.
  - Plain `push`/`insert`/`Box.new` need a disposable `T`; otherwise C011 names the `try_` form.
  - `try_push`/`try_insert`/`Box.try_new` work for any `T`.
- **`defer { block }`** runs at every scope exit, in reverse order.
  - It may mention only free values (L010), though reading through `&` is fine.
  - It cannot exit the scope (T024).
- **`errdefer call(..)`** is a single call (a block is T038), allowed only in functions returning `E!T`, `!T` or `?T`.
  - It runs at the error exits after it: a propagating `?`, `return Err(..)` (including `?? return Err(e)`), and `return None`.
  - It does not run at normal exit, on `break`/`continue`, or for a tail `Err(..)`.
  - Its operands are evaluated when it runs.
- **Disarm rule**: an `errdefer` names its by-value arguments and its `self`. At each error exit:
  - all named values live: it runs.
  - all consumed (by `f.close()?`, or moved into a hand-back by `xs.try_push(v)?`): it is skipped.
  - mixed: **L012**. Use one errdefer per value.
- **Owner/worker** (the pre-5.1 style) is still valid: `let r = run(&env)  env.finish()  r`, where `run` borrows `env` and uses `?`.

```charmi
extern "c" { fn printf(fmt: *u8, ...) i32 }

const ParseError = enum { Empty, BadDigit(u8) }

fn digit(c: u8) ParseError!u32 {
    if c < b'0' or c > b'9' { return Err(ParseError.BadDigit(c)) }
    Ok((c - b'0') as u32)
}

fn parse(s: []u8) ParseError!u32 {            // explicit set: `?` only takes ParseError
    if s.len == 0 { return Err(.Empty) }      // `.V` shorthand when the type is known
    var v: u32 = 0
    for c in s {
        let d = digit(c)?                     // propagate
        v = v.checked_mul(10) ?? 0
        v = v +% d
    }
    Ok(v)
}

fn port(s: []u8) !u16 {                       // inferred set: port.Error
    let n = try parse(s)                      // `try e` == `e?`; ParseError widens in
    let p = u16.try_from(n) ?? return Err(error.TooBig)   // error.Name adds a variant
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
        Err(.TooBig) => 2,                    // exhaustive over port.Error
    }
    let none: ?u32 = None
    let chained = none ?? first_even(&[3u32, 8]) ?? 0   // ?? chains; alt evaluated lazily
    let ok = parse("42").is_ok()
    unsafe { printf("%u %u %u\n".ptr, code, chained, ok as u32) }
    0
}
```
`charmi0 run` → exit 0, stdout:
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
    defer { unsafe { printf("defer: %u calls\n".ptr, calls) } }   // free values only
    let a = Res.open(1)
    errdefer a.close()           // runs only on error exits after this line
    let b = Res.open(2)
    errdefer b.close()
    calls += 1
    let n = step(ok)?            // error: b.close(), a.close(), then the defer
    b.close()                    // consumes b: its errdefer is disarmed from here on
    calls += 1
    let m = step(true)?          // error here would run only a.close()
    a.close()
    Ok(n +% m)
}

pub fn main() i32 {
    let r1 = work(true)
    unsafe { printf("ok=%u\n".ptr, r1.is_ok() as u32) }
    let r2 = work(false)
    unsafe { printf("ok=%u\n".ptr, r2.is_ok() as u32) }
    0
}
```
`charmi0 run` → exit 0, stdout:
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

- P checks run only after sema succeeds. Each error has a note with the intervals and a help with the fix.
- Escapes: `+% -% *%` (negate with `0 -% x`); `checked_add|sub|mul|div|rem` returning `?T`; `saturating_*`; `shl_wrapping`; `min max clamp`; `xs.get(i)` returning `?&T`; `xs.slice(a, b)` returning `?[]T`. Operands must have the same type.
- The analysis is intraprocedural and keeps one interval per int, bool or tag place. Intervals come from:
  - literals and types (params, fields and call results get their type's or Range's bounds)
  - `if`/`while` conditions on both edges, including through `and`/`or`/`not`
  - `match` literals, `len`, and `for i in a..b`
  - `min/max/clamp`, `% c`, `& mask`, `>> c`, and widening `as`
  - matched `checked_*` results
- Comparing two places (`i < xs.len`) records their difference. `i += c` shifts it, and a copy (`let n = xs.len`) stays linked.
- **Not tracked**:
  - differences of expressions: bind `let j = i +% 1` and test `j`
  - facts across calls: use `Range` or `xs.Index` types
  - struct invariants: use a `Range` field
  - element values
- **Loops widen to the type's bounds after 2 iterations**, so the accumulator in `s += x` is P001. Write `s = s +% x` or `checked_add`.
- `!=` only trims an interval end. Unsigned `d != 0` proves `d > 0`; signed `d != 0` proves nothing (test `d > 0`, or use `checked_div`).
- **Indexes** must be `usize` (T001).
  - For an array `[N]T`, `xs.Index` is `Range(usize, 0, N)`. Use it as a parameter type (`i: t.Index`) or through an alias (`Alias.Index`).
  - `for i in 0usize..N` gives `i: Range(usize, 0, N)`.
- **Range values.**
  - A Range coerces to `T`. A constant must lie inside it (T004). A `T` needs a proof (P008).
  - Arithmetic yields `T`.
  - `let x = r` keeps the Range type; `var x = r` gets `T`.
- **Recursion.**
  - A call-graph cycle (graph built after monomorphization; fn-value and `dyn` calls count) is P006 unless it goes through `@recursive(max_depth = N)`, an `unsafe fn`, or a call inside `unsafe {}`.
  - `@recursive` needs an error-union return with a payload-less `StackExhausted` (`!T` adds it) and no linear params (T032). Activation N+1 returns `Err(.StackExhausted)`.
- **P007**: deepest frames + (N+1) recursive frames + 4 KiB must fit the main stack: 8 MiB by default, set by `--main-stack 64M` or `[package] main-stack`. Extern calls count `@stack_hint(N)`, else 64 KiB. Large local arrays count too.
- **`unsafe`** unlocks raw deref and `.add`, calls to extern/unsafe functions (every `printf`), `@bit_cast`, `mem.leak`, raw allocator ops, `process.abort()`, and unbounded recursion. Linearity and borrow checks still apply.
- Not implemented: `add_unchecked` (T015), slice `get_unchecked` (N004), `std.hint` (N009).

```charmi
fn add(a: u32, b: u32) u32 { a + b }                       // P001
fn div(a: u32, b: u32) u32 { a / b }                       // P002
fn sdiv(a: i32, b: i32) i32 { if b != 0 { a / b } else { 0 } }   // P002: signed != proves nothing
fn sd(a: i32, b: i32) i32 { if b < 0 { a / b } else { 0 } }      // P003: MIN / -1
fn shl(a: u32, n: u32) u32 { a << n }                      // P004
fn neg(x: i32) i32 { -x }                                  // P001: write `0 -% x`
fn at(xs: []u8, i: usize) u8 { xs[i] }                     // P005
fn last(xs: []u8) u8 {
    if xs.len == 0 { return 0 }
    xs[xs.len - 1]                                         // P005: expressions not tracked
}
fn total(xs: []u32) u32 {
    var s: u32 = 0
    for x in xs { s += x }                                 // P001: loop accumulators unbounded
    s
}

pub fn main() i32 { 0 }
```
`charmi0 check` → P001 line 1, P002 line 2, P002 line 3, P003 line 4, P004 line 5, P001 line 6, P005 line 7, P005 line 10, P001 line 14

```charmi
fn at(xs: []u8, i: usize) u8 { if i < xs.len { xs[i] } else { 0 } }
fn at2(xs: []u8, i: usize) u8 {
    let r = xs.get(i) ?? return 0        // get: ?&T, always allowed
    *r
}
fn next(xs: []u8, i: usize) u8 {
    let j = i +% 1                       // bind first; `i + 1 < xs.len` is not tracked
    if j < xs.len { xs[j] } else { 0 }
}
fn total(xs: []u32) ?u32 {
    var s: u32 = 0
    for x in xs { s = s.checked_add(x)? }
    Some(s)
}
fn tail(xs: []u8, a: usize) []u8 { xs.slice(a, xs.len) ?? xs[0..0] }
fn last(xs: []u8) u8 {
    if xs.len == 0 { return 0 }
    var n = xs.len
    n -= 1                               // `xs[xs.len - 1]` would be P005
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
    var ok = at(b, 9) == 0 and at2(b, 1) == b'e' and next(b, 0) == b'e'
    ok = ok and (total(&[1u32, 2, 3]) ?? 0) == 6 and tail(b, 9).len == 0
    ok = ok and last(b) == b'o' and rev_sum(b) == 532
    if ok { 0 } else { 1 }
}
```
`charmi0 run` → exit 0

```charmi
const Digit = Range(u8, 0, 10)           // values in [0, 10)
fn to_digit(x: u8) ?Digit { if x < 10 { Some(x) } else { None } }
fn bump(d: Digit) Digit { if d < 9 { d + 1 } else { 0 } }   // result proven back into Range
fn pick(t: &[4]u32, i: t.Index) u32 { t[i] }               // t.Index = Range(usize, 0, 4)

const Stack = struct {
    buf: [16]u32,
    len: Range(usize, 0, 17),            // struct invariant carried by the type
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
    for i in 0usize..4 { sum = sum +% t[i] }   // i: Range(usize, 0, 4); `0..4` is i32: T001
    if pick(&t, 3) == 40 and bump(d) == 8 and a == 6 and sum == 100 { 0 } else { 1 }
}
```
`charmi0 run` → exit 0

```charmi
@recursive(max_depth = 64)
fn fact(n: u64) !u64 {                   // must return an error union; gains .StackExhausted
    if n == 0 { return Ok(1) }
    let r = fact(n - 1)?
    Ok(n *% r)
}

fn depth(n: u32) u32 {
    if n == 0 { return 0 }
    // SAFETY: n <= 100 here, so the stack is bounded.
    unsafe { depth(n - 1) } +% 1
}

pub fn main() i32 {
    let a = match fact(10) { Ok(v) => v, Err(.StackExhausted) => 0 }
    let b = match fact(100) { Ok(_) => 1, Err(.StackExhausted) => 0 }
    if a == 3628800 and b == 0 and depth(100) == 100 { 0 } else { 1 }
}
```
`charmi0 run` → exit 0

## 8. std digest
- **main**: `pub fn main() i32` (exit status) | `() void` | `(env: Env) void|!void|E!void`; anything else is T013.
- **`Env`**: needs no import, is linear, and is consumed by `env.finish()`. Its methods take `&self`:
  - `stdout() stderr() stdin()`: free, unbuffered
  - `fs() clock() spawner()`
  - `args()`: `len`, `get(i) ?[]u8`; index 0 is the program
  - `vars().get(name)`
  - `allocator()`: the process Gpa. **Anything made from it borrows `env`.**
- `--leak-check`: allocations still live at exit fail the run (exit 1).
- **io**:
  - `IoError { Short, EndOfStream, WouldBlock, Interrupted, BrokenPipe, Os(i32) }`; test with `e.kind().is(ErrorKind.NotFound)`.
  - `Reader.read(&mut, []mut u8) IoError!usize`; 0 means EOF.
  - `Writer`: `write`, `flush`, plus defaults `write_all`, `write_u8`, `print`. `Stdout` and `File` define `print`/`write_all` themselves.
  - `io.BufWriter(W, N).init(&mut w)` is linear; `close()?` flushes. Also `BufReader(R, N).read_until`, `io.copy`, `io.read_to_end(R, &mut r, &mut list)`.
- **fs** (via `env.fs()`):
  - `stat(p)?.size()`, `create_dir`, `remove_file`, `rename`, `read_file(p, alloc) !List(u8)`, `read_to_string(p, &mut String)`, `write_file`.
  - `File.open/create(fsys, p)`: linear, with `read`, `write_all`, `seek`, and `close() IoError!void`.
  - `Dir.next() IoError!?DirEntry`.
  - `fs.path`: `basename`, `dirname`, `extension`, `join`.
- **process**:
  - `exit(u8) never`, `unsafe abort()`, `id()`.
  - `Command.new(argv)` with fields `stdout`, `stdin`, `stderr` (`Stdio.Pipe` etc.), `env`, `cwd`.
  - `env.spawner().spawn(alloc, &cmd)` gives a linear `Child`; consume it with `wait()`.
- **time**: `Duration.from_millis(..)`, `as_nanos`, `is_zero`; `env.clock().now()`, `.saturating_since(t0)`, `sleep(d)`.
- **mem**:
  - `AllocError { OutOfMemory }` is the only OOM signal; nothing aborts.
  - `copy(T, d, s)`, `eql(T, a, b)`, `swap`, `replace`, `index_of`.
  - `Allocator` is a free view: `alloc(T, n)`, `create(T)`; frees are `unsafe`.
  - **Disposable** means free, or linear with `pub fn deinit(self: Self) void` **and** `pub const DISPOSABLE = true`.
  - `Box(T)` is linear: `new` (disposable `T`) or `try_new`, then `get`, `get_mut`, `unbox() T`, `deinit()`.
- **heap**:
  - `page()`
  - `Gpa.init(backing)?`: linear; `allocator()`, `stats()`, `deinit() GpaError!void` (reports leaks)
  - `Arena.init(b)?`: linear; `reset`, `deinit`
  - `FixedBuffer.init(&mut buf)`: free
- **collections**: `List`, `Deque`, `Slab`, `PriorityQueue` (pops the least), `Map`, `Set`.
  - Each is **linear and stores the allocator passed to `init(alloc)`** or `with_capacity(alloc, n)?`. There is no `new` (N004).
  - Plain `push`/`insert` need a disposable `T` (C011 otherwise); the `try_*` forms hand the value back.
  - `deinit`, `clear` and `truncate` need disposable elements; `deinit` is deep. For other linear `T`, drain: `let e = for t in xs.drain() {..}` then `e.free_empty()`. No `?`, `break` or `return` inside the loop (L001).
  - `List`: `push pop get(i) ?&T get_mut first last len insert remove swap_remove extend_from_slice as_slice iter iter_mut clone`, `sort() AllocError!void` (stable), `sort_unstable`, `sort_by`. There is no `[]`.
  - `Map`: `insert(k, v) AllocError!?V`, `get(&k) ?&V`, `entry(k, d) AllocError!&mut V`, `remove(&k) ?(K, V)`. `String` keys use `get_str`/`entry_str(Str)`.
  - Keys and ordering work for ints, bool, Range, `[]u8` and arrays; other types implement `Hashable{hash, eql}` or `Ordered{less}`. Floats are not ordered.
- **str**:
  - `Str` is a free UTF-8 view: `Str.lit`, `Str.from_utf8 !`, `split(u32)`, `split_once`, `trim`, `find ?usize`, `chars`, `lines`, `eq`.
  - `String` is linear and disposable: `from(alloc, Str)`, `push_str`, `push_char(u32)?`, `as_str`, `as_bytes`, `clone`, `deinit`.
  - `StrBuf(N)` is a fixed-size `Writer`.
  - Parsing returns options: `parse_int(s, radix) ?i64`, `parse_uint`, `parse_t(T, s, r)`, `parse_f64`.
- **fmt** (`import std.str.fmt`): `fmt(comptime f, .{args})` is a macro checked at compile time; a misuse is `C011 fmt: ..`.
  - It returns a lazy value with `.write_to(dyn io.Writer) IoError!void`, `.len()`, `.to_string(alloc)` and `.append_to(&mut String)`.
  - Pass linear arguments as `&s`.
  - Specs: `{} {:?} {:[[fill]align][+][0][width][.prec][x|X|b|o|e|c|?]}` and `{{ }}`; no positional arguments, no `#`. For example `{:>6}` gives `     r`, `{:08.3}` gives `0003.142`, and `{:x}` gives `ff`.
  - A user type supports `{}` with `fn format(self: &Self, w: dyn io.Writer) io.IoError!void`.
- **math** (explicit `T`, never traps): `checked_pow`, `isqrt`, `gcd`, `abs ?T`, `div_floor ?T`, `count_ones`, `rotl`, `to_le_bytes`. `clamp(T, x, comptime lo, comptime hi)` returns a Range. `math.float`: `sqrt floor is_nan pow sin ..`.
- **hash**: `sha256.digest`, `sha1`, `md5`, `crc32.crc32`, `siphash`, `fxhash`, `to_hex`.
- **testing**: `expect`, `expect_msg`, `expect_eq(T, exp, act)`, `expect_some`, `expect_ok(T, E, r)`, `expect_err(T, E, r)`, `fail`, `expect_no_leaks`. The failure value is linear, so always write `?`; a bare call is L006.
- **meta**: `lit`, `ident`, `gensym`, `assert`.
- Absent (N009): `std.target`, `net`, `thread`, `sync`, `fiber`, `json`, compress, crypto.

```charmi
import std.io
import std.str.fmt

pub fn main(env: Env) !void {
    errdefer env.finish()                // Env is linear: covers every `?` below
    var out = env.stdout()
    out.print("hello\n")?
    let w = dyn io.Writer(&mut out)
    fmt("{} + {} = {}\n", .{2, 3, 2 + 3}).write_to(w)?
    fmt("argc = {}\n", .{env.args().len()}).write_to(w)?
    env.finish()
    Ok({})
}
```
`charmi0 run` → exit 0, stdout:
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

const Ticket = linear struct {             // linear, NOT disposable
    id: u32,
    pub fn redeem(self: Self) u32 { let Ticket { id } = self  id }
}
const Conn = linear struct {               // linear AND disposable (opt-in)
    fd: u32,
    pub const DISPOSABLE = true
    pub fn deinit(self: Self) void { let Conn { fd: _ } = self }
}

fn fill(a: mem.Allocator) AllocError!List(Ticket) {
    var xs = List(Ticket).init(a)
    errdefer drop_all(xs)
    for i in 0..3u32 {
        match xs.try_push(Ticket { id: i }) {   // hand-back: Err((e, t)) returns the ticket
            Ok(_) => {},
            Err((e, t)) => {
                let _ = t.redeem()
                return Err(e)                  // error exit: drop_all(xs) runs
            },
        }
    }
    Ok(xs)
}

fn drop_all(xs: List(Ticket)) void {
    let empty = for t in xs.drain() { let _ = t.redeem() }   // consume each element
    empty.free_empty()                                       // then the storage marker
}

pub fn main() i32 {
    let a = heap.page()
    let xs = match fill(a) { Ok(l) => l, Err(_) => return 1 }
    let n = xs.len()
    drop_all(xs)
    var cs = List(Conn).init(a)
    let pushed = cs.push(Conn { fd: 4 })        // plain push: disposable T only
    cs.deinit()                                 // disposes every Conn
    let b = match Box(Ticket).try_new(a, Ticket { id: 9 }) {
        Ok(b) => b,
        Err((_, t)) => {
            let _ = t.redeem()
            return 1
        },
    }
    let id = b.get().id                         // borrow the boxed value
    let t = b.unbox()                           // move it out, free the block
    let v = t.redeem()                          // not inside `and`: short-circuit => L003
    if n == 3 and pushed.is_ok() and id == 9 and v == 9 { 0 } else { 1 }
}
```
`charmi0 run` → exit 0

## 9. Packages
- **Layout.**
  - A package is a directory with `charmi.toml`; its root is `src/`. Without one, the root is the file's directory.
  - `src/geo/point.charmi` is module `geo.point`. An optional first line `package geo` must match its directory (N010).
- **`charmi.toml`.**
  - `[package] name version main="app.cli" main-stack`
  - `[source] roots path`
  - `[build] leak_check`
  - A bad value is D004.
- **Search order:** roots, then `[source] path`, then `-I`, then std. A later duplicate is N013.
- **Imports** (all absolute).
  - Forms: `import geo.point` (binds `point`), `import geo.util as u`, `import geo.point.Point` (one `pub` item), `import geo.point.*`.
  - `pub import a.b` re-exports.
  - A name conflict is N011; an ambiguous use is N012. Cycles are fine.
- **Visibility.**
  - The default is module-private. `pub(package)` reaches the same directory (N007 outside it); `pub` reaches everywhere.
  - Fields need `pub` (N008).
- **`@embed_file("rel")`** returns `&[N]u8`. The path is relative to the file and must stay inside the package (C004), at most 16 MiB (D003).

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
    let r = fmt("{} {} {}\n", .{p.sum(), u.answer(), MSG.len}).write_to(dyn io.Writer(&mut o))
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
In the package directory, `charmi0 run` prints `5 42 3` (`data/msg.txt` = `hi\n`), and `charmi0 test` passes `geo.point: "new"` and `point_test: "sum"`.

## 10. CLI, tests, diagnostics
- **`uv run charmi0 build FILE`** takes `[-o OUT] [-O0|-O2|-Os] [-g] [--target T] [--main-stack SIZE] [--leak-check] [--emit-llvm] [-I DIR] [--error-format=short]`.
  - There is no `-O1` or `-O3`.
  - Without FILE it uses the nearest `charmi.toml`.
- **The other commands.**
  - `run FILE [-- args]` exits with the program's status.
  - `check FILE` does everything except codegen and P007.
  - `test FILE|DIR [--filter S] [--exact]` runs each test in its own process, with a leak check.
- **Exit codes:** 0 ok, 1 errors, 2 usage. At most 50 errors are shown, and warnings never fail. The short format is `file:line:col: error[CODE]: msg`.
- **Stages:** S, then sema (N/T/C/M), then L/B/P, which run only if sema passed. Fixing errors can reveal new ones.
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
    errdefer xs.deinit()
    xs.push(3)?
    let n = xs.len()
    xs.deinit()
    testing.expect_eq(usize, 1, n)?
}
```
`charmi0 test` prints `test 28: "digit ok" ... ok` per test, then `test result: ok. 3 passed; 0 failed; 0 filtered out`. A failure prints a `---- mod: "name" ----` section (e.g. `expect_eq failed: expected 1, actual 2`), and the run exits 1.

| Code | Meaning | Code | Meaning |
|---|---|---|---|
| S001 | syntax (`;` `->` `let mut` `&&`) | T001 | type mismatch |
| S002 / S007 | newline in string / chained comparison | T002 | wrong arg count, missing type arg |
| S008 | item not allowed (`impl`, nested fn) | T004 | constant does not fit |
| N001 | unknown name | T005 / T006 | assign / `&mut` to immutable |
| N004 | no such member/method | T007 | bad operand types |
| N006 | type used as value | T010 | `if` without `else` as value |
| N007 / N008 | private item / field | T012 | lossy `as` |
| N009 / N010 | module not found / `package` mismatch | T013 | bad `main` |
| N011 / N012 | import conflict / ambiguous | T015 | not supported yet |
| N013 | warning: shadowed module | T016 | bad/refutable pattern |
| C001 | comptime I/O, extern, linear | T018 | cannot infer, const cycle |
| C002 / C003 | eval quota / generic linear pre-check | T022 / T023 | non-exhaustive / unreachable arm |
| C004 | bad `@embed_file` | T024 / T025 | exit from `defer` / jump past nested defer |
| C005 / C006 | not satisfied / non-member use | T028 / T030 | `??` on non-option / inferred variant clash |
| C007 | unusable via `dyn` | T032 | bad `@recursive` |
| C008 / C009 | comptime mismatch / eval failed | T036 / T037 / T038 | test error / test params / `errdefer` misuse |
| C011 | `@compile_error`, fmt, plain push of linear | U001 | needs `unsafe` |
| M001 / M003 / M004 | macro parse / depth / splice | D001-D005 | read, link, limit, toml, target; I001 internal |

**Repo tests:**
- `tests/run/*.charmi` start with `// expect-output:` (also `expect-exit`, `run-args`, `run-stdin`), and are rerun at `-O2`, `-Os` and `-g`.
- `tests/reject/*.charmi` have `// expect-error: CODE at line N`, matched exactly against `check --error-format=short`, and a `// <- CODE` marker on each offending line.
- `examples/` put the expect block at the END.
- Run everything memory-capped (see CLAUDE.md).

## 11. Pitfalls (each observed)
- **Newlines:** a line starting with `- * & ( [` starts a new statement (example 02). A `;` is S001.
- **Integer types.**
  - `0..n` with literal bounds is `i32`; use `0usize..N` or `xs.len` as the bound.
  - `usize as u32` is T012.
  - `let c: u8 = 'a'` is T001.
- **No-panic proofs.**
  - `s += x` in a loop and `xs[xs.len - 1]` fail.
  - `xs.get(i) ?? 0` is T001, because `get` gives `?&T`. Write `*(xs.get(i) ?? &zero)` or use `match`.
- **Linear values.**
  - A `?` while a linear value is live is L001; put `errdefer x.deinit()` right after creating it.
  - `env.finish()` while a container is alive is L008.
  - A consuming call inside `and`/`or` is L003.
- **Collections and defaults.**
  - `List(Linear).push`/`.deinit` is C011.
  - A default method on a concrete type is N004; write `io.Writer.write_all(&mut bw, ..)`.
  - `List(u32).new` is N004.
- **Missing operators.**
  - Enums have no `==`.
  - `??` on `E!T` is T028.
- A bare `E!T` statement compiles silently (W001 does not exist yet); write `_ = e` or `?`.
- Extern calls need `unsafe {}` (U001). Pass C strings as `"..".ptr`.

## 12. Not yet implemented (do not use)
- **5.1b**: W001, the unused-`E!T` warning (in progress).
- **5.1c**: `@satisfies(I, ..)`, variadic macro params (`..Ast(.Expr)` is S001), and variadic `fmt("..", a, b)` without `.{..}`. Today `.{..}` is required.
- **5.2**: formatter.
- **5.3**: `Vector(N, T)`, SIMD, `std.simd`, `std.arch`, `std.target`, `--cpu`.
- **Phase 6**:
  - C interop: `@repr(c)`, `@export`, structs across the C ABI, untagged `union`, bindgen, `--link-arg`. FFI today is `extern "c" {..}` only.
  - std modules: `std.net`, `std.thread`, `std.sync`, `Send`/`Sync`, `std.fiber`, `std.event`, compress, crypto, json.
  - Platforms: Windows. **macOS is partial**: anything that uses `std.sys` (allocators, `Env`, fs) is D005 until 6h.
- **Phase 7**: package manager.
- **Phase 8**: self-hosting.

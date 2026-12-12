---
name: charmi
description: >-
  Write, read, review and debug Charmi code: `.charmi` files, `charmi.toml` packages, and `charmi` / `charmc`
  diagnostics such as L0001, B0102 or P0001.  Use before writing or changing any Charmi: the language differs from
  Rust, Zig and Go in ways that recall gets wrong.
---

# Charmi for coding agents

Charmi is a compiled systems language (LLVM, fully static binaries): ownership without lifetime annotations, linear
types the compiler tracks, errors as values, and compile-time proofs where other languages panic.  This file is a
working reference for writing, reading and debugging it.  Every ```` ```charmi ```` block below is a whole file that
compiles with the current compiler, and each ```` ```console ```` block is its real output (a test checks both).

More depth: [Charmi by Example](by-example/README.md) (one runnable program per feature), [idioms](idioms.md),
the [spec](spec/index.md), the [standard library guide](std/index.md), [tooling](tooling.md).

## 1. Work loop

- **Compile, do not recall.**  `charmi check` (seconds, no code generation), then `charmi test` and `charmi run`.
  One file needs no package: `charmi check FILE.charmi`, `charmi run FILE.charmi`, `charmi test FILE.charmi`.
- **Read the whole diagnostic**: `error[CODE]`, the labelled source lines, and `= help:`, which usually states the
  exact edit.  `charmi explain CODE` prints the rule, an example and the fix.
- **Never guess an API name; ask the compiler** (inside a package):
  - `charmi code doc std.collections.List.push`: a signature and its doc.
  - `charmi code members std.str.Str`, `charmi code members "src/main.charmi:12:'xs.'"`: what a type, or the value
    on that line, offers.
  - `charmi code hover FILE:LINE`, `charmi code find NAME`, `charmi code outline FILE`, `charmi code diag` (every
    diagnostic, compact).  `charmi code --help` lists the rest, among them `fix`, `imports` and `rename`.
    A harness that speaks MCP gets the same verbs as tools from `charmi code mcp` (docs/tooling.md).
- **Finish with** `charmi fmt` (one style, no options) and a clean `charmi check`: in a package it also reports
  lints (`warning[X0102]`, each naming its rule), and `charmi code fix` applies the fixable ones.
- Exit status: 0 success, 1 compile errors or failing tests, 2 usage errors.

## 2. What is different

- **No semicolons**: a statement ends at its line.  `and`, `or`, `not` (no `&&`, `||`, `!`).  No `->`:
  `fn f(a: T) R { .. }`.  `let` binds once, `var` can change (no `let mut`).  The last expression of a block is its
  value.
- **No implicit conversions.**  `as` only widens; narrow with `T.try_from(x)` (a `?T`) or `x.truncate(T)` (wraps).
  An index is a `usize`.
- **No null, no exceptions, no `unwrap`.**  `?T` is `Some(x)` or `None`; `E!T` is `Ok(x)` or `Err(e)`; `!T` infers
  the error set.  Both must be handled: `?`, `??`, `match`, `is`.
- **No panics.**  Indexing, `/`, `%` and shifts must be proven safe at compile time, or written in their checked
  form.  `+ - *` are checked: an overflow the compiler cannot rule out stops the program (exit status 101, with the
  source location) and never wraps; `+% -% *%` wrap on purpose.  Recursion needs a declared bound.
- **Linear types.**  A value that owns a resource (`List`, `Map`, `String`, a `File`, a socket, your
  `linear struct`) must be consumed exactly once on every path: released, returned, or passed on by value.  A leak
  is the compile error `L0001`.  Nothing is released implicitly: you write `defer`.
- **No lifetime annotations.**  A returned reference must come from a parameter; a borrow ends at its last use.
- **No hidden allocation.**  Whatever allocates takes an `Allocator` and returns `AllocError!T`.
- **No ambient authority.**  All I/O goes through the `Env` that `main` receives: `env.stdout()`, `env.fs()`,
  `env.net()`, `env.clock()`.
- **Types are values.**  `const Point = struct { .. }`; methods live inside the braces.  Generics are `comptime`
  parameters; a generic type is a function that returns a type.  Interfaces are structural.  Closures list their
  captures.  Items are private to their file unless `pub`.

## 3. The language in three programs

Values, control flow, structs, enums, options and errors:

```charmi
const Shape = enum {
    Circle(u32),
    Rect(u32, u32),
    Dot,
}

const Point = struct {
    pub x: i32,
    pub y: i32 = 0,  // a default: a literal may leave the field out

    pub const ORIGIN: Point = Point { x: 0 }

    pub fn shifted(self: &Self, dx: i32) Self { Self { x: self.x + dx, y: self.y } }
    pub fn shift(self: &mut Self, dx: i32) void { self.x += dx }
}

const ParseError = enum {
    /// empty input
    Empty,
    /// not a digit
    BadDigit(u8),
    /// too big for a u32
    TooBig,
}

fn area(s: Shape) u32 {
    match s {  // exhaustive; `.Circle` is short for `Shape.Circle`
        .Circle(r) => r * r * 3,
        .Rect(w, h) => w * h,
        .Dot => 0,
    }
}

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

fn first_even(xs: []u32) ?u32 {  // `?T`: `Some(x)` or `None`
    for x in xs { if x % 2 == 0 { return Some(x) } }
    None
}

pub fn main(env: &Env) !void {  // `!void`: the error set is inferred
    var out = env.stdout()
    let n = 7  // an i32; `let` binds once, `var` can change
    var total: u64 = 0
    for i in 0u64..5 { total += i }  // half-open range
    let label = if total > 5 { "big" } else { "small" }  // `if` is an expression
    out.println("{} {} {}", n, total, label)?

    var p = Point { x: 3 }
    p.shift(2)  // the receiver is borrowed for you
    out.println("{} {} {}", p.x, p.shifted(1).x, p == Point.ORIGIN)?

    for s in [Shape.Circle(2), Shape.Rect(3, 4), Shape.Dot] { out.print("{} ", area(s))? }
    out.println("")?
    if Shape.Rect(5, 5) is .Rect(w, h) and w == h { out.println("square {}", w)? }

    let xs = [3u32, 8, 5]
    out.println("{} {}", first_even(&xs) ?? 0, xs.get(9) is None)?
    match parse("12x") {
        Ok(v) => out.println("ok {}", v)?,
        Err(e) => out.println("error: {}", e)?,  // `{}` of an error prints the variant's `///` doc
    }
    let v = parse("42")?  // `?` passes the error to the caller
    out.println("{}", v)?
}
```

```console
$ charmi run
7 10 big
5 6 false
12 12 0 
square 5
8 true
error: not a digit
42
```

Linear values, `defer`, borrows, views, allocators and collections:

```charmi
import std.io
import std.str.fmt

/// A linear value must be consumed exactly once on every path.
const Conn = linear struct {
    id: u32,

    pub fn open(id: u32) Conn { Conn { id } }
    pub fn send(self: &Self, out: &mut io.Stdout, msg: []u8) IoError!void {
        out.println("conn {}: {}", self.id, msg)
    }
    /// Takes `self` by value, so it consumes the connection.
    pub fn close(self: Self) void { let Conn { id: _ } = self }
}

const Fail = enum {
    Refused,
    @from Io(IoError),  // `?` on an IoError wraps it in `Io`
    @from(AllocError) OutOfMemory,
}

fn dial(out: &mut io.Stdout, id: u32, ok: bool) Fail!Conn {
    let c = Conn.open(id)
    defer c.close()  // runs at every exit where `c` is still live
    c.send(out, "hello")?
    if not ok { return Err(.Refused) }
    Ok(c)  // handed to the caller: the `defer` does not run
}

/// A view: a struct that holds a slice borrows from what it was made from.
const Words = struct {
    text: []u8,
    pos: usize,

    pub fn of(text: []u8) Words { Words { text, pos: 0 } }
    pub fn next(self: &mut Self) ?[]u8 {  // a `next` method makes a type work in `for`
        while self.pos < self.text.len and self.text[self.pos] == b' ' { self.pos += 1 }
        let start = self.pos
        while self.pos < self.text.len and self.text[self.pos] != b' ' { self.pos += 1 }
        if start == self.pos { None } else { self.text.slice(start, self.pos) }
    }
}

fn longest(a: []u8, b: []u8) []u8 { if a.len >= b.len { a } else { b } }  // no lifetimes to write

fn count_words(alloc: Allocator, text: []u8) AllocError!Map([]u8, u32) {
    var counts = Map([]u8, u32).init(alloc)
    errdefer counts.deinit()  // runs only when an error leaves the function
    for w in Words.of(text) {
        let n = counts.entry(w, 0)?  // a `&mut u32`, inserted as 0 when missing
        *n += 1
    }
    Ok(counts)
}

pub fn main(env: &Env) !void {
    var out = env.stdout()
    let alloc = env.allocator()

    let c = dial(&mut out, 1, true)?
    defer c.close()
    match dial(&mut out, 2, false) {  // a linear result must be taken apart, not just tested
        Ok(other) => other.close(),
        Err(e) => out.println("dial failed: {:?}", e)?,
    }

    defer var names = List(String).init(alloc)  // `defer var`: bind, and release at every exit
    names.push(String.from(alloc, "ada")?)?
    if names.first() is Some(first) {
        defer let line = fmt("{} name(s), first {}", names.len(), first).to_string(alloc)?
        out.println("{}", &line)?  // a linear value prints by reference
    }

    defer let counts = count_words(alloc, "the quick the lazy the end")?
    var best: []u8 = ""
    for (word, n) in counts.iter() {
        if *n == 1 { best = longest(best, *word) }
    }
    let the: []u8 = "the"
    let times = *(counts.get(&the) ?? &0)
    out.println("{} distinct, 'the' x{}, longest single: {}", counts.len(), times, best)?
}
```

```console
$ charmi run
conn 1: hello
conn 2: hello
dial failed: Fail.Refused
1 name(s), first ada
4 distinct, 'the' x3, longest single: quick
```

Generics, comptime, interfaces, closures and reflection:

```charmi
import std.io

fn max(comptime T: type, a: T, b: T) T { if a > b { a } else { b } }  // generic: a `comptime T: type` parameter

fn Stack(comptime T: type, comptime N: usize) type {  // a generic type is a function that returns a type
    struct {
        items: [N]T,
        len: Range(usize, 0, N + 1),  // a bound carried in the type

        pub fn init(zero: T) Self { Self { items: [zero] ** N, len: 0 } }
        pub fn push(self: &mut Self, x: T) bool {
            if self.len == N { return false }
            self.items[self.len] = x  // in bounds: proven by the test above
            self.len += 1
            true
        }
    }
}

const Shape = interface {  // structural: a type satisfies it by having the methods
    fn area(self: &Self) u32
    fn describe(self: &Self) u32 { self.area() * 10 }  // a default method
}

const Square = @satisfies(Shape) struct {  // `@satisfies` checks it here, not at each use
    pub side: u32,

    pub fn area(self: &Self) u32 { self.side * self.side }
}

fn total(comptime T: Shape, xs: []T) u32 {  // static dispatch: one copy per `T`
    var sum: u32 = 0
    for x in xs { sum += x.area() }
    sum
}

fn show(out: &mut io.Stdout, s: dyn &Shape) IoError!void {  // dynamic dispatch through a view
    out.println("area {}", s.area())
}

fn sum_of(xs: []u32, comptime F: fn(u32) u32, f: F) u32 {  // a bound: `f` may be a capturing closure
    var sum: u32 = 0
    for x in xs { sum += f(x) }
    sum
}

fn field_names(comptime T: type, out: &mut io.Stdout) IoError!void {
    comptime for f in T.fields { out.print("{} ", f.name)? }  // unrolled at compile time
    out.println("({} bytes)", T.size)
}

fn squares() [4]u32 {
    var table = [0u32] ** 4
    for i in 0u32..4 { table[i as usize] = i * i }
    table
}
const SQUARES: [4]u32 = squares()  // a module `const` is computed by the compiler

pub fn main(env: &Env) !void {
    var out = env.stdout()
    var s = Stack(u32, 2).init(0)
    let fits = s.push(1) and s.push(2) and not s.push(3)
    out.println("{} {} {}", max(u8, 3, 9), max(f64, 2.5, -1.0), fits)?

    let sq = Square { side: 3 }
    show(&mut out, &sq)?  // `&sq` becomes the view `dyn Shape(&sq)`
    out.println("{} {}", total(&[sq, Square { side: 1 }]), Shape.describe(&sq))?

    let step: u32 = 10
    var calls: u32 = 0
    let add_step = fn |step| (x: u32) u32 { x + step }  // captures are listed: by value ...
    var count = fn |&mut calls| () void { calls += 1 }  // ... or by reference
    count()
    out.println("{} {} {}", add_step(1), calls, sum_of(&[1u32, 2], fn |step| (x) { x * step }))?
    field_names(Square, &mut out)?
    out.println("{}", SQUARES[3])?
}
```

## 4. Syntax reference

| Type | Meaning |
|---|---|
| `i8`..`i128`, `u8`..`u128`, `isize`, `usize`, `f32`, `f64`, `bool`, `void`, `never` | scalars; a bare integer literal is an `i32`, a float an `f64` |
| `[N]T`, `[]T`, `[]mut T` | array (inline), slice (a read-only view), writable slice; `&array` and `&list` give a slice |
| `&T`, `&mut T` | shared and exclusive reference (borrow-checked) |
| `*T`, `*mut T` | raw pointers: `unsafe` to read or write through |
| `?T`, `E!T`, `!T` | option; error union; error union with an inferred set |
| `(A, B)` | tuple: `t.0`, `let (a, b) = t` |
| `fn(A) R` | a function value without captures; take any closure as `comptime F: fn(A) R, f: F`, return one as `impl fn(A) R` |
| `[]u8`, `Str`, `String` | bytes; a UTF-8 view; owned, growable text (linear) |
| `distinct T` | a new type over `T` (`T.from(x)`, `x.raw()`); `distinct(.additive) f64` adds `+ -` and unit arithmetic |
| `Range(T, lo, hi)` | a `T` proven to be in `[lo, hi)` |
| `dyn &I`, `dyn I` | an interface view over `&x` / `&mut x` (it does not own) |
| `type` | a type as a comptime value: `T.name`, `T.size`, `T.fields`, `T.variants`, `T.MAX` |

**Literals.**  `123`, `0xff`, `0b1010`, `0o17`, `1_000`, `300u32`; `2.5`, `1e9`; `b'a'` (a `u8`), `'a'` (a `u32` code
point); `"text"` (a `[]u8` or a `Str`, as expected; escapes `\n \t \\ \" \0 \x7f \u{1F600}`); `x"de ad be ef"` (hex
bytes); `[1, 2, 3]`, `[0u8] ** 16` (repeat); `(a, b)`.

**Operators.**  `+ - * / %` (checked), `+% -% *%` (wrapping); `& | ^ ~ << >>`; `== != < <= > >=` (no chaining);
`and or not`; `opt ?? fallback` (the fallback may be `return`, `break`, `continue`); postfix `?` (propagate);
`e is PATTERN` (a test that binds in `if` / `while` and through `and`); `x |> f(_, y)` (pipeline); `a..b`, `a..=b`;
`as` (widening only).  Every binary operator has an `op=` form.

**Statements.**

- `let x = e`, `let x: T = e`, `var x = e`, `const X: T = e` (compile time), `let (a, b) = pair`,
  `let Point { x, .. } = p`.
- `let Some(x) = opt else { return .. }`: any pattern; the `else` block must leave.  `let v = result else |e| { .. }`
  names the error.
- `for x in xs`, `for (i, x) in xs.enumerate()`, `for i in 0..n` (`i` has the bounds' type; two bare literals give an `i32`, or a `usize` when the body indexes
  with `i`; else type a bound: `0u8..5`),
  `for x in &mut xs` (each `x` is a `&mut T`), `for try e in &mut it` (a `next` that can fail), `while c { }`,
  `while it.next() is Some(x) { }`, `loop { }` (the only loop that can `break value`).
- `match v { PATTERN => expr, .. }` is exhaustive.  Patterns: `_`, a name, literals, strings, `a..b`, `a..=b`,
  `A | B`, `.Variant(p)`, `Some(p)`, `Ok(p)`, `Err(p)`, tuples, `Point { x, y: 0, .. }`.  There are no guards: put
  an `if` inside the arm.
- `defer CALL` runs at every exit of its block (last in, first out); `errdefer CALL` only when an error leaves the
  function; `defer let x = e` and `defer var x = e` bind and release in one line.
- `_ = e` discards a result on purpose.  A struct literal in an `if` / `while` / `match` head needs parentheses.

**Declarations.**

```text
const Name = struct { a: T, pub b: T = DEFAULT, pub fn method(self: &Self) R { .. } }
const Name = linear struct { .. }             const Name = interface { fn m(self: &Self) R }
const Name = enum { A, B(T), C(T, U) }        const Code = enum(u8) { Ok = 0, Bad = 1 }   // `c as u8`, `Code.try_from(n)`
fn name(a: A, b: B = DEFAULT) R { .. }        fn generic(comptime T: type, x: T) T { .. }
import std.fs.File        import std.str as text        import mylib.util.*
```

- Receivers: `self: &Self` reads, `self: &mut Self` changes, `self: Self` consumes.  A call borrows the receiver for
  you: `p.shift(2)`.
- Visibility: private to the file; `pub`; `pub(package)`; `pub(test)` (tests only).  Outside its module a `pub`
  field of a linear struct is read-only unless it is `pub mut`.
- Attributes: `@from`, `@from(E)`, `@from(None)` on an error variant; `@recursive(max_depth = N)`; `@no_trap`;
  `@satisfies(I)`; `@sealed` (only its module can construct it); `@release` (the method `defer let` calls);
  `@repr(c)`; `@annotation`.  Builtins: `@type_of(x)`, `@field(x, "name")`, `@call(f, args)`,
  `@compile_error("msg")`, `@bit_cast(T, x)`, `@in_comptime()`.
- Macros are comptime functions over code (`Tokens`, `Ast(.Expr)`, `quote { .. $x .. }`): see
  [by example 24](by-example/24-macros.md).  Prefer a generic function.

## 5. Errors and options

- `?` on an `E!T` returns the error to the caller.  It converts the error when the caller's error enum has a
  matching `@from` variant; in a `!T` function it joins the inferred set.  An error that leaves `main` prints
  `error: MESSAGE` and exits with status 1.
- `?` on a `?T` returns `None` from a function that returns an option.  In an `E!T` function write
  `opt.ok_or(.Missing)?` or `opt ?? return Err(.Missing)`, or mark one variant `@from(None)`.
- `??` takes an option only: `opt ?? default`, `opt ?? continue`, `opt ?? return RESULT` (a bare `return` only in a
  `void` function; `return Ok()` in an `E!void` one).  For a result use `?`, `match`, or `r.ok() ?? default` (which
  drops the error on purpose).
- `Err(.Variant)`, `.Variant(x)`: the enum's name is inferred where the type is known.  In a `!T` function,
  `Err(error.Name)` adds a variant to the inferred set.
- `{}` prints an error by its variant's `///` doc, or by its `format` method; `{:?}` prints `Enum.Variant`.
- Convert by hand with `r.map_err(E.Variant)?`: a payload variant is a function.
- Tests: `if r is Err(e) { .. }`, `if o is Some(x) and x > 0 { .. }`, `r.is_ok()`, `o.is_some()`, `o.map(f)`.
- Std's I/O errors carry their context (`open "x.toml": no such file or directory (ENOENT)`); test the kind with
  `e.is(.NotFound)`.

## 6. Proofs instead of panics

- `xs[i]` needs `i < xs.len` to be known (`P0001`): `for i in 0..xs.len`, `if i < xs.len { xs[i] }`,
  `while i < xs.len`, a `Range` type; or ask instead: `xs.get(i)` (a `?&T`), `xs.first()`, `xs.last()`,
  `xs.slice(a, b)` (a `?[]T`).
- `a / b` and `a % b` need `b != 0` to be known (`P0102`): `if b > 0 { a / b }`, an early `return`, or
  `a.checked_div(b)` (a `?T`).
- `a << n` needs `n` below the bit width (`P0104`): test it, or `a.shl_wrapping(n)`.
- `+ - *` compile as written and trap on an overflow the compiler could not rule out.  Say what you mean where
  overflow can happen: `+%` (wrap: hashes, checksums), `checked_add` (a `?T`: sizes from input), `saturating_add`
  (clamp).  In an `@no_trap` function every unproven one is the error `P0101`.
- Recursion (`P0201`): `@recursive(max_depth = N) fn f(..) !T`, where call N+1 returns `Err(.StackExhausted)`; or a
  loop with a work list.
- Facts come from tests in the code: after `if xs.len == 0 { return None }`, `xs[xs.len - 1]` is proven.

## 7. Ownership and borrowing

- **Linear**: collections, `String`, `Box`, `Shared`, files, sockets, channel ends, anything declared `linear`, and
  every struct with a linear field.  **Free** (copied on assignment): numbers, `bool`, slices, references, and
  structs, tuples and enums of free values.
- **Consume exactly once**: call a `self: Self` method (`deinit()`, `close()`, `into_inner()`), return it, pass it
  by value, or destructure it.  Using it afterwards is `L0101`; consuming it on one branch only is `L0002`.
- **Owner you keep**: `defer var xs = List(T).init(alloc)`.  **Owner you build and return**: `var x = T.init(a)`,
  `errdefer x.deinit()`, the fallible steps, `Ok(x)`.  A plain `defer x.deinit()` also works: it is skipped where
  `x` was handed on.
- **A release that can fail** (`File.close()`) cannot be deferred blindly (`L0206`): `errdefer f.close()`, then
  `f.close()?` on the success path.
- **Lend, do not move**: pass `&x` / `&mut x`; print a linear value as `&s`; `&list` is a `[]T` and `&string` a
  `[]u8`.  `for x in xs` over a `List` borrows it.
- **Borrows**: any number of `&`, or one `&mut` (`B0001`, `B0002`); a borrow ends at its last use.  You cannot
  change a list while you still use a reference into it: copy the value out, or keep an index.
- **Returned references** derive from a reference parameter (`B0102`); otherwise return an owned value or an id.  A
  struct that holds a slice or a reference is a view under the same rule: long-lived structs hold ids.
- A struct whose linear fields all have `deinit(self: Self) void` gets its own `deinit` derived.
- Testing a linear result with `is` drops it (`L0001`): bind it or `match` it.

## 8. Standard library quick reference

- **Prelude** (no import): `List`, `Map`, `Set`, `String`, `Str`, `fmt`, `Allocator`, `AllocError`, `IoError`,
  `Env`, and the name `testing` in a file with a `test` block (`expect` and `fuzz` blocks still need `import std.testing`).
  Everything else is `import std.MODULE` or `import std.MODULE.Item`; the error for a missing import names it.
- **`Env`** (`env: &Env`): `stdout()`, `stderr()`, `stdin()`, `allocator()`, `fs()`, `net()`, `clock()`, `vars()`,
  `random()`, `spawner()`, `signals()`, and `args()`: the program's name first, `args().len()`, and `args().get(1)`
  is a `?[]u8` (`Str.from_utf8(a)?` before parsing it).  `env.println(..)` and `env.eprintln(..)` are best effort
  and return `void`.  Keep `Env` in `main` and pass capabilities down: an `Allocator`, `&mut out`, the `fs`.
- **Printing**: `out.println("{} {:?}", a, b)?`, `out.print(..)?`, on any writer.  Build text with
  `fmt("{}-{}", a, b).to_string(alloc)?` (`fmt` is in the prelude).  Specs: `{}`, `{:?}` (debug), `{:x}` `{:b}` `{:o}`,
  `{:>6}` `{:<6}` `{:^6}`, `{:08.3}`, `{:+}`, `{:c}`, `{{`.  The format string is checked at compile time.  A type
  prints with `{}` when it has `pub fn format(self: &Self, w: dyn io.Writer) io.IoError!void`; an option needs
  `{:?}`.
- **Text**: `Str` and `String` share `len()`, `trim()`, `split(' ')`, `split_once("=")`, `lines()`, `chars()`,
  `starts_with(..)`, `ends_with(..)`, `contains(..)`, `find(..)`, `parse_int(10)`, `to_ascii_lower(alloc)?`, `as_bytes()`.  `String`:
  `String.init(alloc)`, `String.from(alloc, "..")?`, `push_str(..)?`, `push_char('x')?`, `as_str()`.
  `Str.from_utf8(bytes)?` checks outside bytes.  Raw bytes: `std.str.split(b, b',')`, `std.str.trim(b)`,
  `std.mem.index_of(xs, x)`.  Text compares with `==` and `<`, and `match` takes string patterns.
- **`List(T)`**: `init(alloc)`, `push(x)?`, `pop()`, `len()`, `get(i)`, `first()`, `last()`, `xs[i]` (after a bounds
  test), `insert(i, x)?`, `remove(i)`, `clear()`, `contains(&x)`, `extend_from_slice(s)?`, `sort()?`,
  `sort_with(fn (a, b) { *a < *b })?`, `sort_by(.field)?`, `position(pred)`, `find(pred)`, `iter()`, `iter_mut()`,
  `as_slice()`, `deinit()`.
- **`Map(K, V)`**: `init(alloc)`, `insert(k, v)?` (the old value, if any), `get(&k)` (a `?&V`), `get_mut(&k)`,
  `entry(k, default)?` (a `&mut V`), `contains(&k)`, `remove(&k)` (a `?(K, V)`), `len()`, `iter()` (pairs of
  references: `for (k, v) in m.iter() { .. }`), `keys()`, `values()`.  **`Set(T)`**: `insert(x)?`, `contains(&x)`, `remove(&x)`, `len()`, `iter()`.
  Also in `std.collections`: `Deque`, `PriorityQueue`, `Slab`, `StaticMap` / `static_map` (compile-time tables),
  `TypedArena(T, Id)`, `Interner`.
- **Memory**: `env.allocator()`; `heap.Arena.init(heap.page())?` and `arena.allocator()` (many allocations, one
  free); `mem.Box(T)` (one heap value); `sync.Shared(T)` (reference counted).
- **Standard input**: `var input = env.stdin()`, a `defer var line = String.init(alloc)`, then
  `while input.read_line(&mut line)? { use(line.as_str())  line.clear() }`: `read_line` appends the next line without
  its newline and returns `false` at the end of the input.  `io.BufReader` buffers a large input.
- **JSON** (`import std.json`): `json.decode_text(T, alloc, text)?` fills the `pub` fields of a struct
  (`@json.field("name")` renames one); `json.parse(alloc, bytes)?` gives a `Document` to read by reference
  (`doc.root().path("a.b[1]")`, then `.as_u64()`).  Writing (structs, lists, maps): `var buf = ListWriter.init(alloc)`
  (`import std.json.write.ListWriter`), `defer buf.into_list().deinit()`,
  `var w = json.Writer.init(&mut buf, json.Pretty.compact())`, `json.encode(&value, &mut w)?`, `w.finish()?`, then
  `buf.bytes()`; [by example 32](by-example/32-json.md).
- **Exit status**: an error that leaves `main` prints `error: MESSAGE` and exits 1.  For your own message and
  status: `env.eprintln("usage: ..")` then `process.exit(2)` (`import std.process`; it returns `never`).
- **Command line** (`import std.cli`): `let cfg = cli.parse(Config, env).into_plain()` fills a struct whose fields
  carry `@cli.arg("help text", short = 'p', default = "8080")`; `--help` and the errors are generated
  ([by example 31](by-example/31-command-line.md)).
- **More tasks**: [processes](by-example/30-processes.md), [sockets](by-example/35-networking.md),
  [HTTP](std/29-http.md), [SQL](std/30-typed-sql.md), [time](by-example/38-time-and-clocks.md),
  [hashing](by-example/39-hashing.md), [crypto](by-example/40-crypto.md),
  [compression](by-example/41-compression.md).
- **Modules**: text `str ascii base64 url uuid toml json`; data `collections mem heap bytes table math hash rand
  units simd`; I/O `io fs net http process os time log`; concurrency `thread sync fiber event`; protocols `wire rpc
  pipe compress crypto`; storage `db` (typed SQL, migrations); programs `cli service metrics embed build target`;
  testing `testing bench sim`; metaprogramming `meta`.  First-party packages in `pkg/`: `web`, `image`, `pdf`,
  `linalg`, `errors`, `wasm`.

Files, the `Env` capabilities, and a release that can fail:

```charmi
import std.fs.File

pub fn main(env: &Env) !void {
    var out = env.stdout()
    let fs = env.fs()

    fs.write_file("notes.txt", "alpha\nbeta\n")?  // whole-file helpers
    defer var text = String.init(env.allocator())
    let size = fs.read_to_string("notes.txt", &mut text)?
    for line in text.lines() { out.println("> {}", line)? }

    var f = File.open(fs, "notes.txt")?  // a `File` is linear
    errdefer f.close()  // covers the `?`s below; `defer f.close()` would drop close's error (L0206)
    var buf = [0u8] ** 5
    let got = f.read(&mut buf)?
    f.close()?  // the success path closes it and sees the error

    match File.open(fs, "missing.txt") {
        Ok(g) => g.close()?,
        Err(e) => out.println("{}; not found: {}", e, e.is(.NotFound))?,
    }
    fs.remove_file("notes.txt")?
    out.println("{} bytes, read {}", size, got)?
    env.eprintln("stderr, best effort: returns void, no `?`")
}
```

Threads that borrow from the stack; `Atomic` and `Mutex`:

```charmi
import std.sync.Atomic
import std.sync.Mutex
import std.thread

pub fn main(env: &Env) !void {
    var data = [0u32] ** 100
    for (i, x) in (&mut data).enumerate() { *x = i.truncate(u32) + 1 }

    let total = Atomic(u64).init(0)
    let done = Mutex(u32).init(0)
    thread.scope(env.allocator(), fn |&data, &total, &done| (g) {  // threads may borrow this frame
        for q in 0usize..4 {
            let part = data.slice(q * 25, q * 25 + 25) ?? break
            g.spawn(fn |part, &total, &done| () {
                var sum: u64 = 0
                for x in part { sum += x as u64 }
                _ = total.fetch_add(sum, .Relaxed)
                done.with(fn (n) { *n += 1 })  // runs under the lock
            })
        }
    })  // every thread is joined here
    env.stdout().println("{} threads, sum {}", done.into_inner(), total.into_inner())?
}
```

Channels (`sync.channel`), fibers (`std.fiber`: blocking-style tasks on one thread, no `async`), `select` and the
thread pool are in by example [27](by-example/27-threads.md), [28](by-example/28-fibers.md) and
[54](by-example/54-select.md).

`unsafe` and C: allocating is safe; raw pointers, `extern` calls and `@bit_cast` need `unsafe`, with a `// SAFETY:`
comment.  Keep the `unsafe` inside a safe wrapper:

```charmi
extern "c" {
    fn strlen(s: *u8) usize
}

/// A safe wrapper: callers never write `unsafe`.
fn c_len(s: []u8) usize {
    // SAFETY: a string literal ends with a NUL byte.
    unsafe { strlen(s.ptr) }
}

pub fn main(env: &Env) !void {
    let alloc = env.allocator()
    let p = alloc.alloc(u32, 4)?  // a `*mut u32` to 4 elements; allocating is safe
    // SAFETY: 2 < 4, the number of elements allocated.
    unsafe { *p.add(2) = 20 }
    let third = unsafe { *p.add(2) }
    // SAFETY: `p` came from this allocator with this length and is not used again.
    unsafe { alloc.free(u32, p, 4) }
    env.stdout().println("{} {} {:x}", c_len("hello"), third, (1.0f32).bit_cast(u32))?
}
```

## 9. Tests, benchmarks, fuzzing

```charmi
import std.bench
import std.testing

/// The value of one decimal digit.
///
/// ```
/// expect digit(b'7') == Some(7)
/// ```
pub fn digit(c: u8) ?u32 {
    if c >= b'0' and c <= b'9' { Some((c - b'0') as u32) } else { None }
}

test "digits" {
    expect digit(b'0') == Some(0)  // a failure prints both sides
    expect digit(b'x') == None
}

test "a test can take an allocator; a leak fails it" (alloc: Allocator) {
    defer var xs = List(u32).init(alloc)
    xs.push(3)?  // `?` fails the test with the error
    testing.expect_eq(1, xs.len())?
}

fuzz "digit accepts exactly 0-9" (c: u8) {  // parameters are generated: 256 cases from a fixed seed
    testing.expect_eq(c >= b'0' and c <= b'9', digit(c) is Some(_))?
}

bench "digit" {
    measure { _ = bench.keep(digit(bench.keep(b'7'))) }
}
```

- `charmi test` runs every `test` and `fuzz` block and every ```` ``` ```` example in a `///` comment, each in its
  own process with a leak check.  `--filter NAME`, `--list`, `--shuffle`; `--sim` runs concurrent tests under a
  seeded scheduler and prints the seed that replays a failure.
- A test body is `!void`.  `expect COND`; `testing.expect_eq(a, b)?`, `expect_ok`, `expect_err`, `expect_some`;
  `return Err(testing.fail("why"))`; `testing.skip("reason")?`.
- Test parameters are fixtures: `(alloc: Allocator)`, `(env: &Env)`, `(dir: fs.TempDir)`, `(rng: testing.Rng)`.
- `charmi bench` times `bench` blocks in an optimized build; only the `measure { .. }` block is timed.

## 10. Packages

- `charmi new NAME` makes `NAME/charmi.toml` (`[package] name = "NAME"`) and `src/main.charmi`; `--lib` makes a
  library (`src/NAME.charmi`, imported as `import NAME`).
- Every file under `src/` is a module named by its path: `src/geo/point.charmi` is `import geo.point`, and
  `import geo.point.Point` imports one item.  A file may begin with `package geo` (its directory).
- Dependencies: `charmi add ../lib` or `charmi add github.com/user/repo@v1.2.3`; they are recorded in `charmi.toml`
  and `charmi.lock` (commit both).  There is no package registry.
- Commands: `check`, `run [-- ARGS]`, `build [--release]`, `test`, `bench`, `fmt [--check]`, `doc`, `watch [CMD]`,
  `clean`, `add` / `remove` / `update` / `tree`, `explain CODE`, `help CMD`.  Profiles: `dev` (`-O0`), `release`
  (`-O2`), `small` (`-Os`); output goes to `target/PROFILE/NAME`.  `--json` on `check`, `build`, `run` and `test`
  prints one JSON object per line.

## 11. Debugging

**Compile errors.**  The code's letter is the family: `S` syntax, `N` names, `T` types, `L` linearity, `B` borrows,
`P` proofs, `C` comptime, `M` macros, `F` unsafe and FFI, `K` packages, `X` tests and lints.  The mistakes that
come from other languages:

| You wrote | Diagnostic | Write instead |
|---|---|---|
| `a && b`, `x;`, `let mut x`, `fn f() -> T` | `S0001` | `a and b`, no `;`, `var x`, `fn f() T` |
| `!a` | `N0006` | `not a` |
| `x as u8` from a wider type | `T0402` | `u8.try_from(x) ?? ..` or `x.truncate(u8)` |
| `a + b` with `u32` and `u64` | `T0006` | widen one side: `(a as u64) + b` |
| `xs[i]` with `i: u32` | `T0001` | `xs[i as usize]`, or make `i` a `usize` |
| `xs[i]` without a bounds fact | `P0001` | test `i < xs.len`, loop `0..xs.len`, or `xs.get(i)` |
| `a / b` | `P0102` | `if b > 0 { a / b }` or `a.checked_div(b)` |
| a function that calls itself | `P0201` | `@recursive(max_depth = N)` and a `!T` result, or a loop |
| `opt.unwrap()` | `N0004` | `opt ?? default`, `opt?`, `if opt is Some(x)`, `match` |
| `result ?? x` | `T0901` | `result?`, `match`, or `result.ok() ?? x` |
| `opt?` in an `E!T` function | `T0001` | `opt.ok_or(.Missing)?`, or a `@from(None)` variant |
| a call whose `E!T` result is ignored | `T0905` (warning) | `f()?`, `match`, or `_ = f()` |
| `io.x` without the import | `N0001` | the `import std.io` its help names |
| a `match` that misses a variant | `T0202` | the missing arm, or `_ =>` |
| assigning to a `let` | `T0601` | declare it with `var` |
| a `List` or `String` that is never released | `L0001` | `defer var x = ..`, or return it, or pass it on |
| using a value after `deinit()` or after passing it by value | `L0101` | lend it (`&x`), or `clone()` first |
| `defer f.close()` on a `File` | `L0206` | `errdefer f.close()` and `f.close()?` at the end |
| `println("{}", s)` with `s: String` | `C0005` | `&s` |
| `println("{}", opt)` | `C0005` | `{:?}`, or `opt ?? default` |
| changing `xs` while a reference into it is used later | `B0002` | finish with the reference first, or copy the value out |
| returning `&local` | `B0102` | return the value, or a reference derived from a parameter |
| a closure that uses an outer `k` | `T0104` | list it: `fn \|k\| (x) { .. }`, `fn \|&k\|`, `fn \|&mut k\|` |
| calling an `extern` function | `F0001` | `unsafe { f() }` inside a safe wrapper |
| `a << n` | `P0104` | test `n`, or `a.shl_wrapping(n)` |

**Run-time failures.**

- `FILE:LINE:COL: arithmetic overflow in `+=`` and exit status 101: a checked operator trapped.  Widen the type,
  or choose `+%`, `checked_add` or `saturating_add`.
- `error: ...` and exit status 1: an error left `main`.  Handle it with `match`, or give it context with your own
  error enum (`@from` variants keep `?` short).
- `Err(.StackExhausted)`: a `@recursive(max_depth = N)` function went deeper than `N`.
- A leak report from `charmi test`: memory from the test's allocator was not freed, usually a release that
  `unsafe` code or a raw `alloc` skipped.
- Print: `env.eprintln("x = {:?}", x)`.  Debugger: `charmi build -g`, then `charmi lldb ./app` or `charmi gdb ./app`
  (Charmi values print as Charmi values; see [debugging](debugging.md)).

## 12. Idioms

The full list with reasons is [idioms.md](idioms.md); the lints enforce many of them.

- `pub fn main(env: &Env) !void`; an `E!void` body that ends in a statement returns `Ok()` by itself (a final
  expression with a value is the result: end with `Ok()`, or discard it with `_ = f()`).
- One error enum per API boundary, with `@from` variants, so call sites are just `?`.  `?T` for "not there", `E!T`
  for "went wrong".  Never drop an error silently.
- `opt ?? default`, `opt ?? return`, `let P = e else { .. }`, `if e is P { .. }` instead of two-arm matches.
- `defer var x = ..` where the value is made; `errdefer` only when success hands the value on.
- Borrow by default; take by value to consume or to store.  Long-lived structs hold ids (`TypedArena(T, Id)`, a
  `distinct` id type), not references.
- A closed set of kinds is an `enum` with payloads; an absent id is `?Id`, never a sentinel; quantities are
  `distinct` types or units, not bare numbers.
- Iterate the collection (`for x in xs`), not its indexes; use std's bulk operations (`sort_by(.field)`,
  `extend_from_slice`, `position`).
- Build text with `fmt(..)` and `format` methods; write `b'x'` and `'x'`, never numeric character codes.
- Use the allocator you were given; no global allocator.  Reserve when the size is known.
- The plain operator where a trap is right; `+%` only where wrapping is meant; `checked_add` on sizes from input.
- `///` on every `pub` item; `//` says why, not what.  Names say what the value is.
- Tests sit beside the code and take `(alloc: Allocator)` when they allocate.

## 13. From Rust

| Rust | Charmi |
|---|---|
| `let mut x` / `let x` | `var x` / `let x` |
| `if let Some(x) = e`, `while let` | `if e is Some(x)`, `while it.next() is Some(x)` |
| `e.unwrap_or(d)`, `e?` | `e ?? d`, `e?` |
| `impl From<E1> for E2` | `@from` on the variant of `E2` |
| `Drop` | `defer var x = ..`; nothing is released implicitly |
| `struct Id(u32)` | `const Id = distinct u32` |
| `&str`, `String`, `&[u8]`, `Vec<T>`, `HashMap<K, V>`, `Arc<T>` | `Str`, `String`, `[]u8`, `List(T)`, `Map(K, V)`, `Shared(T)` |
| `fn f<T: Shape>(x: &T)`, `&dyn Shape` | `fn f(comptime T: Shape, x: &T)`, `dyn &Shape` |
| `impl Shape for Square` | nothing: interfaces are structural (`@satisfies(Shape)` checks it early) |
| `\|x\| x + k` | `fn \|k\| (x) { x + k }` |
| `#[derive(..)]`, `macro_rules!` | reflection (`T.fields`, `comptime for`), `quote` |
| `'a` lifetimes | none |
| `panic!`, `unwrap`, index panics | none: options, errors and proofs |
| `println!("{x}")` | `out.println("{}", x)?` |
| `#[test] fn t()` | `test "name" { .. }` |
| `match x { n if n > 0 => .. }` | no guards: `n => if n > 0 { .. } else { .. }` |

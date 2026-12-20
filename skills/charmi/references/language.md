# The language in whole programs

Each program is a whole `src/main.charmi` that builds and runs as shown; read them once, in order.  The tables of
[SKILL.md](../SKILL.md) say the same as rules.

## Values, structs, enums, errors and options

`match` is exhaustive, `if` and `match` are expressions, `E!T` and `?T` replace exceptions and null.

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

## Linear values, defer, borrows, allocators and collections

A `linear struct` must be consumed once on every path; `defer` and `errdefer` do it at each exit.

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

## Generics, comptime, interfaces and closures

Generics are `comptime` parameters; a generic type is a function returning a type; interfaces are structural.

```charmi
import std.io

/// Generic: a `comptime T: type` parameter (inferred from a later argument typed `T`).
fn largest(comptime T: type, xs: []T) ?T {
    var best = *(xs.get(0) ?? return None)
    for x in xs { if x > best { best = x } }
    Some(best)
}

/// A generic type is a function that returns a type.
fn Stack(comptime T: type, comptime N: usize) type {
    struct {
        items: [N]T,
        len: usize,

        pub fn init(zero: T) Self { Self { items: [zero] ** N, len: 0 } }
        pub fn push(self: &mut Self, x: T) bool {
            if self.len >= N { return false }
            self.items[self.len] = x  // in bounds: proven by the test above
            self.len += 1
            true
        }
    }
}

/// Interfaces are structural: a type satisfies one by having its methods.
const Shape = interface {
    fn area(self: &Self) u32
    fn describe(self: &Self) u32 { self.area() * 10 }  // a default method
}

const Square = struct {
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

/// Takes any closure: the closure's type is a comptime parameter.
fn sum_of(xs: []u32, comptime F: fn(u32) u32, f: F) u32 {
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
    out.println("{} {} {}", largest(&[3u8, 9, 4]) ?? 0, largest(&[2.5, -1.0]) ?? 0.0, fits)?

    let sq = Square { side: 3 }
    show(&mut out, &sq)?  // `&sq` becomes the view `dyn &Shape`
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

```console
$ charmi run
9 2.5 true
area 9
10 90
11 1 30
side (4 bytes)
9
```

## Threads, channels and fibers

Scoped threads borrow the caller's frame; a channel's receiver ends when every sender is released.

```charmi
import std.fiber
import std.fiber.Scheduler
import std.sync
import std.sync.Atomic
import std.thread

pub fn main(env: &Env) !void {
    var out = env.stdout()

    // Threads in a scope may borrow from this frame; all are joined at the `}`.
    let data = [1u32, 2, 3, 4, 5, 6, 7, 8]
    let total = Atomic(u64).init(0)
    thread.scope(env.allocator(), fn |&data, &total| (g) {
        for half in 0usize..2 {
            let part = data.slice(half * 4, half * 4 + 4) ?? break
            g.spawn(fn |part, &total| () {
                var sum: u64 = 0
                for x in part { sum += x as u64 }
                _ = total.fetch_add(sum, .Relaxed)
            })
        }
    })
    out.println("threads: {}", total.into_inner())?

    // A bounded channel: `send` blocks when full; the receiver ends when every sender is released.
    let (tx, var rx) = sync.channel(u32, env.allocator(), 4)?
    defer rx.deinit()
    thread.scope(env.allocator(), fn |tx| (g) {
        g.spawn(fn |tx| () {
            for i in 1u32..4 { _ = tx.send(i * 10) }
            tx.deinit()
        })
    })
    var got: u32 = 0
    for v in &mut rx { got += v }
    out.println("channel: {}", got)?

    // Fibers: many blocking-style tasks on one thread, switching where they park.
    let sched = Scheduler.init(env.allocator(), env.clock())?
    let h = sched.spawn(64 * 1024, fn () { fiber.yield_now()
        7u32 })
    let seven = match h {
        Ok(handle) => handle.join(),
        Err((_, f)) => f(),
    }
    sched.close()
    out.println("fiber: {}", seven)?
}
```

```console
$ charmi run
threads: 36
channel: 60
fiber: 7
```

A `Mutex(T)` owns its value; `with` runs a closure under the lock, and `into_inner` consumes the mutex:

```charmi
import std.sync.Mutex
import std.thread

pub fn main(env: &Env) !void {
    let hits = Mutex(u32).init(0)
    thread.scope(env.allocator(), fn |&hits| (g) {
        for _ in 0..3 {
            g.spawn(fn |&hits| () { hits.with(fn (n) { *n += 1 }) })
        }
    })
    env.stdout().println("{}", hits.into_inner())?
}
```

```console
$ charmi run
3
```

## Macros, bounded recursion and distinct types

A macro is a comptime function returning `Tokens`; recursion carries its bound.

```charmi
/// A macro is a comptime function over code that returns `Tokens`.
fn ensure(comptime cond: Ast(.Expr), comptime err: Ast(.Expr)) Tokens {
    quote { if not ($cond) { return Err($err) } }
}

fn parse_len(len: u32) !u32 {
    ensure({ len <= 4096 }, { error.TooLong })
    ensure({ len > 0 }, { error.Empty })
    Ok(len)
}

/// Recursion needs a declared bound; the call past it returns `Err(.StackExhausted)`.
@recursive(max_depth = 64)
fn depth(n: u32) !u32 {
    if n == 0 { return Ok(0) }
    Ok(depth(n - 1)? + 1)
}

const Meters = distinct f64

pub fn main(env: &Env) !void {
    var out = env.stdout()
    for len in [80u32, 5000, 0] {
        match parse_len(len) {
            Ok(n) => out.println("{}: ok", n)?,
            Err(.TooLong) => out.println("{}: too long", len)?,
            Err(.Empty) => out.println("{}: empty", len)?,
        }
    }
    out.println("{} {}", depth(10)?, depth(100) is Err(_))?
    let m = Meters.from(2.5)
    out.println("{}", m.raw() * 2.0)?
}
```

```console
$ charmi run
80: ok
5000: too long
0: empty
10 true
5.0
```

## Conversions, checked arithmetic and small forms

The forms the tables of SKILL.md name, each once.

```charmi
const Shape = interface { fn area(self: &Self) u32 }
const Sq = struct {
    pub side: u32,
    pub fn area(self: &Self) u32 { self.side * self.side }
    pub fn grow(self: &mut Self) void { self.side += 1 }
}
const Grower = interface { fn grow(self: &mut Self) void }
fn bump(g: dyn Grower) void { g.grow() }

const E = enum { Missing }
fn need(o: ?u32) E!u32 { let v = o.ok_or(.Missing)?
    Ok(v) }
fn first_or_zero(xs: []u32) u32 {
    let Some(x) = xs.get(0) else { return 0 }
    *x
}
fn count(xs: []u32) usize { xs.len }

pub fn main(env: &Env) !void {
    var out = env.stdout()
    for (i, x) in [10u32, 20].enumerate() { out.print("{}:{} ", i, x)? }
    out.println("")?
    let big: u32 = 300
    out.println("{:?} {} {:?} {}", u8.try_from(big), big.truncate(u8), big.checked_add(4000000000), big.saturating_add(4000000000))?
    out.println("{:?} {}", big.checked_div(0), big.shl_wrapping(33))?
    out.println("{} {}", need(Some(4))?, need(None) is Err(.Missing))?
    out.println("{} {}", first_or_zero(&[]), count(&[]))?
    var s = Sq { side: 2 }
    bump(&mut s)
    out.println("{}", s.area())?
    let r: E!u32 = Err(.Missing)
    out.println("{}", r.ok() ?? 7)?
}
```

```console
$ charmi run
0:10 1:20 
None 44 Some(4000000300) 4000000300
None 600
4 true
0 0
9
7
```

## Tests and fuzzing

A file of `test` and `fuzz` blocks; `charmi test` runs them, each with a leak check.  `expect COND` prints both
sides when it fails.

```charmi
import std.testing

/// The value of one decimal digit.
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

fuzz "digit accepts exactly 0-9" (c: u8) {  // the parameters are generated from a fixed seed
    testing.expect_eq(c >= b'0' and c <= b'9', digit(c) is Some(_))?
}
```

```console
$ charmi test
test main: "digits" ... ok
test main: "a test can take an allocator; a leak fails it" ... ok
test main: "digit accepts exactly 0-9" ... ok

test result: ok. 3 passed; 0 failed; 0 filtered out
```

- A test body returns `!void`: `?` fails the test with the error.  `testing.expect_eq(want, got)?`.
- Parameters are fixtures: `(alloc: Allocator)` gets an allocator whose leaks fail the test.
- `charmi test --filter TEXT` runs the tests whose module or name holds `TEXT`.
- A failing test prints `expect failed: a + 1 == 4 (left 3, right 4), line 3` or `expect_eq failed: expected 3,
  actual 2`, and `charmi test` exits 1.
- `bench` blocks parse, but this compiler has no benchmark runner yet: time a `--release` build instead.

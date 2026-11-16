# 17. Closures

A closure is written `fn |captures| (params) Result { body }`. Captures are listed explicitly: by value
(`x`), by value the closure may change (`var x`), by reference (`&x`) or by mutable reference (`&mut x`).
Without captures, leave out the `||`.

```charmi
import std.collections.List
import std.io

fn twice(f: fn(i32) i32, x: i32) i32 { f(f(x)) }

// `F: fn(&u32) bool` is a bound: `pred` may be a capturing closure, and its types come from the bound.
fn count_if(xs: []u32, comptime F: fn(&u32) bool, pred: F) usize {
    var n: usize = 0
    for x in xs {
        if pred(&x) { n = n +% 1 }
    }
    n
}

// `F: fn(&mut u32) _`: the bound leaves the result to the closure; the body names it `F.result`.
fn update(x: &mut u32, comptime F: fn(&mut u32) _, f: F) F.result { f(x) }

// `impl fn(i32) i32`: the result is the returned closure's own type, callable as `fn(i32) i32`.
fn make_adder(n: i32) impl fn(i32) i32 {
    fn |n| (x) { x +% n }  // `x: i32` and the result from `impl fn(i32) i32`
}

// `!impl fn(..)`: a fallible function returns a closure; the closure is the `Ok` payload's own type.
fn checked_adder(n: i32) !impl fn(i32) i32 {
    if n < 0 { return Err(error.Negative) }
    Ok(fn |n| (x) { x +% n })
}

// `|var c|`: the closure's own copy of `c`, which its calls change: a counter.
fn make_counter() impl fn() u32 {
    let c: u32 = 0
    fn |var c| () {
        c +%= 1
        c
    }
}

// Calling a closure with a `var` capture changes it, so a callee takes it as `&mut F` (or writes `var f = f`).
fn call_twice(comptime F: fn() u32, f: &mut F) u32 { f() +% f() }

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let inc = fn (x: i32) i32 { x +% 1 }  // no captures: an ordinary `fn` value
    out.println("twice inc: {}", twice(inc, 5))?
    out.println("inline: {}", twice(fn (x) { x *% 3 }, 2))?  // types from the expected `fn(i32) i32`

    let step: i32 = 10
    let add_step = fn |step| (x: i32) i32 { x +% step }  // captures are listed: by value ...
    var calls: u32 = 0
    var count = fn |&mut calls| () void { calls = calls +% 1 }  // ... or by `&mut` (then the closure is a `var`)
    count()
    count()
    out.println("add_step: {}, calls: {}", add_step(1), calls)?
    let later = fn |step| () { step *% 4 }  // no expected `fn` type: the result is the body's, `i32`
    out.println("later: {}", later())?

    var xs = List(u32).init(env.allocator())
    defer xs.deinit()
    for x in [5u32, 3, 9, 1] { xs.push(x)? }
    xs.sort_by(fn (a, b) { *a > *b })?  // descending (a stable sort may allocate)
    let limit: u32 = 4
    let big = xs.find(fn |limit| (x: &u32) bool { *x > limit })  // the first element over 4
    out.println("sorted first {}, found {}", *(xs.first() ?? &0), *(big ?? &0))?
    let over = count_if(xs.as_slice(), fn |limit| (x) { *x > limit })  // `x: &u32` from the bound
    out.println("over the limit: {}", over)?
    let add5 = make_adder(5)
    out.println("add5: {}", add5(2))?
    let checked = checked_adder(6)?  // `?` unwraps the closure
    out.println("checked: {}", checked(2))?
    var next = make_counter()  // a `var`: each call changes the closure's count
    let first = next()
    out.println("count: {} {}", first, next())?
    var other = make_counter()
    out.println("twice: {}", call_twice(&mut other))?
    var n: u32 = 7
    let doubled = update(&mut n, fn (x) {
        *x = *x *% 2
        *x  // the result is `u32`, from the tail
    })
    let big = update(&mut n, fn |limit| (x) { *x > limit })  // ... here `bool`
    out.println("first: {}, big: {}", doubled, big)?
    Ok()
}
```

```console
$ charmi run 17-closures.charmi
twice inc: 7
inline: 18
add_step: 11, calls: 2
later: 40
sorted first 9, found 9
over the limit: 2
add5: 7
checked: 8
count: 1 2
twice: 3
first: 14, big: true
```

- Where the expected type is known (a `fn(i32) i32` parameter), parameter and result types can be left out.
- A generic function taking a closure that may capture declares its type with a bound, `comptime F: fn(&u32)
  bool, pred: F`; the call leaves `F` out and the closure's types come from the bound.
- A closure with a `&mut` capture must be a `var`, because calling it changes it.
- `sort_by` takes `fn (a, b) bool` that returns true when `a` comes first; `a` and `b` are references.
- A closure without captures is an ordinary `fn` value and can be stored or returned.
- A function returns a capturing closure with the result type `impl fn(i32) i32`: the caller gets the closure's own
  type, callable as `fn(i32) i32` (linear if it captured a linear value), and the closure leaves its types out.
  It is not a `fn` value: `let f: fn(i32) i32 = make_adder(5)` is an error; `let f = make_adder(5)` keeps its type.
- A fallible function writes `!impl fn(i32) i32` (or `Fail!impl fn(i32) i32`) and returns `Ok(fn |n| (x) { .. })`; the caller
  writes `let f = make_adder(5)?`.  As a parameter type use a bound, `comptime F: fn(i32) i32, f: F`.
  A returned closure cannot borrow the function's locals (`fn |&mut count|` is B004): capture values.
- A `var` capture is the closure's own copy, which its body may change, and the change is kept from one call to the
  next: `make_counter` above counts its calls.  The variable it was copied from is not changed (it may be a
  `let`).  Calling it changes the closure, so it is a `var` (or passed as `&mut`); a linear `var` capture makes the
  closure linear, as a by-value one does.
- A closure returned with `impl fn() u32` that has a `var` capture must be bound with `var` by the caller; a callee
  that calls such a closure takes it as `&mut F` (`call_twice` above) or rebinds it, `var f = f`.
- A bound may leave the result to the closure, `comptime F: fn(&mut u32) _, f: F`: the closure's result is what
  its body gives (its tail, or its first `return`), and the callee names it `F.result`, so a helper returns whatever
  its closure returns.  A body that uses `?` on an error union gets an error-union result `S!T`, its own error set
  `S` and the type `T` its tail gives (decision closure-try-infer).  A body that cannot give a type (`None`,
  `Ok(x)`, a `?` on an optional) writes the result: `fn (x) ?u32 { .. }`.
- `sort_by` takes a comparison, `find` and `position` take a predicate.

Previous: [Generics and comptime](16-generics-and-comptime.md) | [Index](README.md) | Next: [Linear types and defer](18-linear-types-and-defer.md)

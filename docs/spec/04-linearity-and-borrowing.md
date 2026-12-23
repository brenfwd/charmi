## 4. Linearity and borrowing

The compiler never inserts destruction. A linear value must, on every control-flow path, be **consumed** exactly once. Free values behave like Rust `Copy` types.

### 4.1 What counts as consuming a linear value

1. Passing it by value to a function or method parameter.
2. Returning it, or yielding it as a block's or `break`'s value.
3. Moving it into a struct, enum, array, tuple, or closure capture (the containing value then carries the obligation).
4. Destructuring it with a `let` or `match` pattern (or an `if e is PAT` / `while e is PAT` test or a `let PAT = e else` that binds) that binds or consumes every linear field. Destructuring a linear type is only allowed **inside the module that defines it** (or where its declaration opens it: `pub(package) destructure` in its package, `pub(test) destructure` in test contexts, `pub destructure` everywhere; 7.6). This is how destructors are written. A test whose pattern binds nothing (`if t is Some(_)`, `while it.peek() is .More`) only reads its scrutinee and consumes nothing. A test that may fail to match consumes its scrutinee only where it matches, so on a linear scrutinee whose other variants (or other parts) carry linear values it is `L0005`: use `match`, test a reference (`if &r is ..`), or name the other value with `let P = e else |other| { .. }` and consume it.
5. Assigning it to a `var` place whose previous value has been consumed (moved-out), or to a `?T` place (local, field, array/slice/`List` element, or behind `&mut`) whose value is proven to be `None` at the assignment (freshly initialized to `None` or `[None] ** N`, on the `None` branch of `is None` / `is_none()` / `is Some` / `is_some()` / `match`, or immediately after `mem.take` or `mem.replace(..., None)`). Overwriting a `?T` place that may hold `Some` remains `L0003`; for dynamic emptiness, `std.mem.fill(T, &mut slot, v)` returns `T!void` (storing `Some(v)` when empty and handing `v` back as `Err(v)` when occupied). Linear values never move out implicitly on run-time indexing (`a[i]` is `I0002`); use `a.take(i)` on `[N]?T` / `[]mut ?T`, `a.swap(i, j)` on `[N]T` / `[]mut T`, or `std.mem.replace` / `std.mem.take`. Nor does a linear value move out from behind a reference (`let u = *r`) or out of a constant (`DOC.deinit()` on a `const`): that is `L0106`.
6. Iterating it by value: `for x in it` over a linear iterator (a type with `next(self: &mut Self)`) consumes `it`, and the loop releases it at every exit of the loop (its end, `break`, `return`, a propagating `?`) with its `close(self: Self) void` or `deinit(self: Self) void` method; an iterator with neither is `T0001` at the loop, whose help is to iterate `&mut it` (which borrows it and leaves it usable after the loop) and consume it afterwards.

### 4.2 Errors

| Code | Rule |
| --- | --- |
| `L0001` | Linear value not consumed on some path (report the path: the line where it goes out of scope; help names visible consuming methods with parameters or same-module consumers, omitting destructuring/defer advice where not legal). |
| `L0101` | Linear value used after being consumed. |
| `L0002` | Branches disagree: consumed in one arm of `if`/`match`, not in another (help names a visible consuming method when one exists). |
| `L0102` | Loop consumes a value defined outside the loop without re-initializing it before the next iteration. |
| `L0003` | Assignment would overwrite an unconsumed linear value. |
| `L0004` | Linear value discarded with `_` or as an expression statement result. |
| `L0005` | An `is` test or `let .. else` would drop a linear payload when it does not match (4.1 rule 4). |
| `L0106` | A linear value moved out of a place it cannot leave: from behind a reference, or out of a constant (4.1 rule 5). |
| `L0103` | Destructuring a linear type outside its defining module. |
| `L0104` | Consumed while borrowed. |
| `L0105` | Linear value captured by a non-linear closure, or a linear closure called twice. |
| `L0201` | `defer` block mentions a linear value (name it in a call instead: `defer x.deinit()`, 4.6). |
| `L0202` | `defer <call>` or `errdefer` names values of which some are consumed before an exit and some are not, or one in part (4.6). |
| `L0203` | Warning: a hand-written release that a pending `defer` would make at the next exit anyway (4.6). |
| `L0204` | Warning: a `defer` that never runs, because its value is handed off before every exit (4.6). |
| `L0205` | `defer let` / `errdefer let` with a pattern or `_`, or of a type with no release method; two `@release` methods on one type (4.6). |
| `L0206` | A `defer` would drop the `E!T` result of its call, or of a statement in its block (4.6). |

`L0006` (a generic body fails the linear pre-check) is described in 6.2.

### 4.3 Checking algorithm

Run on the mid-level IR (section 8), after monomorphization: once per instance of a generic function, and once more on a `pub` or constrained generic body with its type parameters opaque and linear (the pre-check, `L0006`, 6.2). For each function, each linear local has an abstract state per program point: `Live`, `Moved`, `PartiallyMoved(fields)`, or `Uninit`. Forward dataflow over the CFG; join of differing states at a merge point is an error (`L0002`) unless one side is `never` (unreachable). Alongside move states, flow analysis tracks canonical `?Linear` places known to hold `None` (intersected at joins, narrowed on `is None` / `is_none()` / `is Some` / `is_some()` branches, established by `None` / `[None] ** N` / `mem.take` / `mem.replace(..., None)`, and killed on mutations, index changes, or escaping `&mut` uses; never tracked through raw pointers). At every `return` and at function end, all linear locals must be `Moved`/`Uninit` except the returned one. Fields: moving out of `s.f` leaves `s` `PartiallyMoved`; a partially moved struct may only be destructured or have the field re-assigned.

### 4.4 Borrows

- `&x` creates a shared borrow; `&mut x` an exclusive borrow. Borrowing never consumes.
- Lexical-plus-liveness rule (simplified NLL): a borrow is live from creation until its last use. While a shared borrow is live, `x` cannot be moved or mutably borrowed. While a mutable borrow is live, `x` cannot be used at all.
- **Two-phase call borrows**: a `&mut` argument of a call (the receiver `v.push(..)`, an explicit `&mut x`, or a `&mut` place passed on, `f(p.s, ..)`) is evaluated in its left-to-right position but is only *reserved* until the call: nothing goes through it yet, so the later arguments may read and change the place (`v.push(v.len())`, `f(x.s, x.s.n)`, `f(ck, g(ck).x)`).  The call activates all its argument borrows at once, as fresh `&mut`s: one still conflicts with any other borrow of the place that is live at the call, including another argument (`f(&mut s, &mut s)` and `f(x.s, &mut x.s.n)` are `B0001`, `f(&mut s, &s.n)` is `B0002`), and moving the place while it is reserved is `L0104`/`B0002`.  A borrow from before the call that is no longer used after it does not conflict (`let p = &s; f(&mut s, p.k)`).  A later argument may even change the reserved place through its own `&mut`, which ends before the call: `f2(&mut s, g(&mut s))` compiles and `f2` sees `g`'s change (Rust rejects this; a `g` whose result still borrows `s` is `B0001`).  Calls of `fn` values, intrinsics and the operands of literals and `dyn` views keep the plain rule (their borrows are taken when evaluated).
- **Reserved through a call result**: when the reserved `&mut` is the receiver of a call whose result is itself passed straight to an outer call (`put(l.as_mut_slice(), 1, at(l.as_slice(), 1) + x)`), the borrow stays reserved in that result until the outer call activates it.  Until then the later arguments may only *read* the place (a read, or a shared borrow that has ended, such as `at(l.as_slice(), 1)` yielding an `i32`); a write or a `&mut` borrow of it (`l.push(2)`) is `B0001`, because the result already points into the place.  At the outer call the borrow conflicts with any borrow still live, so a later argument that keeps one (`pair(l.as_mut_slice(), l.as_slice())`) is `B0002`.
- References cannot be stored in structs that outlive the function, **except** through explicit lifetime parameters, which the language does not have. Instead, it allows references inside structs only as comptime-marked view types: `struct` with a `&T` field is a **view type** that cannot be returned from a function unless every reference field was derived from a parameter. Its borrows may come from several reference parameters, as a tuple's may: the call then keeps every such argument borrowed while the result lives (`Phase.init(&mut diags, &mut names)`; one lifetime shared by all of them, as Rust's `fn init<'a>(d: &'a mut D, n: &'a mut N) -> Phase<'a>`). This covers iterators, slices-of-buffers and a phase's view of arenas its caller owns.
- A value never holds a reference into itself: storing a borrow of memory behind `*p` into the value behind the same `*p` (`self.data = self.path[0..2]`) is `B0101`, since the value's owner may move it.  Conversely, a method's result that is only read out of `*self` (a slice of the view an iterator holds: `fn next(self: &mut Self) ?[]u8 { .. self.s.slice(a, b) .. }`) borrows what `*self` views, not `self`: the summary below records, per reference parameter, whether the result may point into the referent's own memory (a reborrow `&self.buf`, a slice of an array or a `List` the value owns, a made-up reference) or only at what the referent holds, so pieces an iterator yields outlive the loop and the iterator.
- **Calls borrow their arguments for the call only, unless the callee keeps them**.  The compiler summarises every function body: for each parameter, whether a reference passed through it may be part of the result, or may be kept beyond the call (stored in memory reached through a parameter, a static or an untracked pointer, or handed to an extern function or a thread).  At a call, an argument whose parameter is in neither set stays borrowed only while the call runs, whatever the parameter and receiver types are; otherwise the type-based rule applies to the part the summary names: an argument that may be kept may be received by any `&mut` argument its type fits in, and one that may be part of the result is borrowed by a result whose type can point to it.  Calls through `dyn` values, `fn` values and extern functions use the type-based rule for both, except for the arguments an interface member or a `fn` type promises `@noescape` (below) (so a function that passes its parameter to one keeps it).  A function known at compile time, such as a `comptime h: H` parameter, is no such value: calling it is a direct call, and its own summary applies.  Recursive functions, directly or mutually, are summarised together: their summaries are the smallest that cover every body of the cycle.  When a call that keeps an argument causes a borrow error, a note names the callee and the line of its body that stores the argument or passes it on.  The summary does not look inside containers or unsafe code: a parameter whose value is written through a raw pointer (as `List.push` does, even into a local list) or turned into one counts as kept and returned.  A block an allocator returns is a fresh object, not memory reached through the allocator: a value written into it, even one that holds the allocator, is held by what the function makes of the pointer (`std.cli` returns the words it parses that way), and only a store into the allocator's own state, through its `&mut`, keeps a borrow there.  A result the body makes up from an integer or a raw pointer (`mem.from_raw_parts` of a handle the receiver keeps as an address, as `sqlite.Stmt.column_text` does) borrows every reference argument, also one whose type cannot point to it, as Rust's elision ties `fn f(&self) -> &[u8]` to `self`: `st.column_text(0)` borrows `st`, so returning it while `st` is a local is `B0102`.  An argument passed by value lends such a result the borrows it holds, as the memory the result points into may be its allocator's (`List.leak` of a list over a local buffer borrows that buffer, as Rust's `Vec::leak` needs `A: 'a`).  An `Allocator` is the exception: a result that views nothing else (`task.join()` of a fiber that returns `struct { alloc: Allocator }`) borrows, of the memory the handle points at and what the closure captured, only values an `Allocator` can depend on: those that implement `RawAllocator` (a captured `&Arena`) or hold a raw byte pointer (`&Env`), not the `Scheduler`. When the body stores a parameter's loans behind another parameter inside a value whose type does not name them (a `JoinHandle` holds every loan of its fiber), the summary records which parameter receives them, and at a call that argument's value holds the first argument's loans whatever their types: `spawn_into(&s, &mut q, &mut x)` that queues a handle of a fiber writing `*x` into `q` keeps `x` borrowed as long as `q` holds it. Example: with `fn skip(self: &mut Self, chars: []u8) void` on a struct holding `src: []u8`, where `skip` only reads `chars`, `lx.skip(seps.as_slice()); seps.push(b';')?` is fine: the loan on `seps` ends with the call.
- **Boundary annotations: `@noescape` / `@escapes`**.  Inference is the common case and needs no
  syntax; an annotation goes where no body is visible, or pins a function's summary for its callers.  Written before
  the parameter's name: `fn put(self: &mut Self, @noescape bytes: []u8) void`.
  - On an **interface member** (`@noescape` only): a promise that no implementation keeps the argument beyond the call
    or returns it.  A call through a `dyn` view then borrows that argument for the call only (without it, a `dyn` call
    keeps every fitting argument, and a borrow error it causes carries a note suggesting the promise).  Every
    implementation, default methods included, is checked against it: every type that declares `@satisfies(Sink)` and
    every type made into a `dyn` view of it somewhere in the program: `B0103` "`Keeper.put` implements `Sink.put`, which
    promises `@noescape bytes`, but keeps it beyond the call", at the line that stores the argument.
  - On a **function's** parameter: `@noescape` is a checked promise (`B0103` if the body may keep or return the
    argument), so a later edit of the body cannot silently tie callers' arguments; `@escapes` reserves the right to
    keep it: callers use the type-based rule for that argument whatever the body does now.
  - `T0706`: an unknown parameter attribute, both or a repeated one on one parameter, one on a `comptime` parameter, on
    an extern function (`@escapes`, and `@noescape` on a parameter that is not a pointer), on a closure's or a test's parameter (closures are always
    inferred), or on a function parameter whose type holds no reference ("`@noescape` applies to parameters that can
    hold a reference; `n: u32` holds none"; a generic parameter `x: T` is exempt in instances where `T` holds none, as is a method's parameter in a struct a type constructor made (`Counter(u32)`),
    and an interface member's parameter whose type depends on `Self`), and on a C function pointer type.
  - On an **extern function's** pointer parameter: `fn write(fd: i32, @noescape buf: *u8, n: usize)
    isize` is a trusted promise that the C function does not keep the pointer after it returns.  Nothing checks it (the
    body is C), like `unsafe`; without it a call keeps every pointer argument (do not write it on a function that stores the pointer, like `putenv`).  A safe function that reads `buf.ptr`
    and passes it only to such a parameter, or copies bytes through it (`mem.copy` and `mem.set` of a type with no
    reference), keeps nothing, so `@noescape` on its own parameter holds.
  - On a **`fn` type's** parameter, before its type: `fn(&mut Tally, @noescape []u8) void`.  A call through a value of
    that type borrows the promised argument for the call only.  The promise is part of the type: a function named
    directly (`count`) or a closure without captures coerces to it and its body is checked against the promise
    (`B0103` "`keep` is used as `fn(&mut Tally, @noescape []u8) void`, which promises `@noescape bytes`, but keeps it
    beyond the call"); a promised value coerces to the same type without the promise, but a `fn` value without it does
    not gain one (`T0001`: nothing shows that its function keeps the argument for the call only).  `@escapes` there is
    accepted and changes nothing (it is what a call through a `fn` value assumes).

  ```
  const Sink = interface {
      fn put(self: &mut Self, @noescape bytes: []u8) void
  }
  fn drain(out: dyn Sink, stage: &mut List(u8)) void {
      out.put(stage.as_slice())
      stage.clear()          // fine: `put` promises not to keep `bytes`
  }
  ```
- **Borrows are of place paths**.  A borrow is of a place: a variable, or a path into it (`p.hits`, `o.p.hits`, `(*s).x`, `xs[i]`).  Two borrows conflict only when one path is a prefix of the other, so `&mut p.hits` and `&mut p.misses` are live at once (also through a reference parameter, and in two threads of one scope), while `&mut p` or a second `&mut p.hits` beside `&mut p.hits` is `B0001`.  `for x in &mut xs` over an array borrows, each iteration, only that iteration's element: element references of different iterations may be in use at once, so a scope may give each element to its own thread (`for x in &mut xs { g.spawn(fn |x| () { *x *%= 2 }) }`); the loop run again (an outer loop), or a use of `xs` while a thread holds an element, is `B0001`.  When `xs` is itself a reference to an array or slice of that mutability (a `xs: &mut [N]T` parameter), `for x in &mut xs` (`&xs`) reborrows it implicitly, as an argument does (Rust's `&mut *xs`): no `&mut &mut [N]T` is formed, and `xs` is usable again after the loop.  Inside a closure's body, what it reads from one capture holds that capture's loan, not the whole environment's (Rust 2021's per-field closure captures): a scope's thread is checked by the captures it takes (7.4).
- **Constant borrows are static**: a shared borrow of a constant expression -- a literal, a constant, or a tuple, array, struct literal or enum case of those -- is the address of one read-only static that lives as long as the program, so it may be returned or stored: `fn name(k: usize) &[]u8 { TAB.get(k) ?? &"" }`, `fn five() &i64 { &5 }`.  `&mut 5`, a computed value (`&(n + 1)`, `&f()`), a linear type and a type with interior mutability stay temporaries (`B0102` when returned).  A constant of a type updated through shared references (`metrics.Counter`, a struct, array or option holding one) is `T0507`: every use borrows its one read-only static, so make the value at run time and pass `&g`.
- Error codes `B0001` (use while mutably borrowed), `B0002` (move while borrowed), `B0101` (borrow outlives value), `B0102` (returned reference not derived from parameter), `B0103` (a body breaks a `@noescape` promise), `B0003` (an operand copies a place that a later operand of the same call or literal mutates: `f(x, &mut x)`; the copy would not see the change, so bind it with `let` first), `T0706` (a misplaced `@noescape` / `@escapes`).

### 4.5 Free type rules

Free values may be copied, ignored, and overwritten. Copying is bitwise. A struct with only free fields is free unless declared `linear`, which lets library authors force handling of plain-data tokens (for example `linear struct { id: u32 }` for an unanswered request ID).

### 4.6 defer

`defer <call>` (one call or method call) runs its call at **every exit** of its scope that comes after it: the normal end of the enclosing block, `return`, `break`, `continue`, a `?` or `try` that propagates, and `x ?? return ..`. The scope is the enclosing block, so a `defer` in a loop body runs at the end of each iteration and at each `continue`. The linear values the call moves (a `self: Self` receiver, a by-value argument) are its *named* values. At each exit, if they are all still live, the call consumes them; if they were all consumed already (returned, moved into a struct or a hand-back error, consumed by an explicit call), the call is skipped there (*disarmed*). A mix, or a named value consumed in part, is `L0202`. So one `defer` right after creating a value releases it on every path where it is not handed on:

```
import std.collections.List
import std.mem.Allocator

fn read_config(fs: &Fs, path: []u8, alloc: Allocator) !List(u8) {
    var f = File.open(fs, path)?
    errdefer f.close()             // runs at the `?` below (`close()` can fail: L0206 for `defer`)
    var out = List(u8).init(alloc)
    defer out.deinit()             // runs at the `?`s; skipped at `Ok(out)`: `out` is returned
    _ = f.read_to_end(&mut out)?
    f.close()?                     // the success path sees `close()`'s error
    Ok(out)
}

fn locked_sum(m: &Mutex(List(u32))) u32 {
    let g = m.lock()
    defer g.unlock()               // the result is computed first, then the lock is released
    sum(g.get().as_slice())
}
```

A value that is consumed on some paths into a join point and not on others is still `L0002` there: a `defer` adds no run-time flag. Assigning a new value to a `var` a `defer` names while the old one is live is `L0003`, whose help names the deferred call to write first; once the old value is consumed, the new one is live and the `defer` releases it. A hand-written copy of the deferred call (`out.deinit()` next to `defer out.deinit()`) is legal and only disarms the `defer`; the `L0002` and `L0101` it can cause say to delete it, and when nothing but other such releases and a plain tail (`Ok()`, `Ok(x)`, `x`, or a `return` of one) comes between it and the exit, it is dead and warns `L0203` (a release followed by other code, such as a reassignment or a long-running section, is kept quietly). A `defer` whose value is handed off before every exit (returned, wrapped, moved) never runs and warns `L0204`, with a label at each hand-off: delete it. Safe code cannot panic (5), so there is no unwinding exit to miss; a process that ends early (a trap in `unsafe` code, `process.exit`) runs no deferred call, like any other code after it. A value declared outside a loop and named by a `defer` inside it would be consumed by the first iteration (`L0102`). The call is checked where it is written; it cannot leave its scope itself (`?`, `return`, `break` or `continue` in it is `T0803`), and its result is discarded: a linear result is `L0004`, and an `E!T` is `L0206` (also an unused `E!T` statement or tail of a `defer { .. }` block), since the error would vanish while the scope is left.  A cleanup that can fail (`File.close`, a buffered writer's `flush`) is written `errdefer f.close()` for the error exits plus `f.close()?` on the success path (which disarms it for a linear `f`); `defer _ = f.close()` drops the error on purpose (the only assignment `defer` takes; inside a `defer { .. }` block, `_ = g()`).  An `errdefer`'s `E!T` is dropped quietly: it runs while an error is already leaving, and a second error has nowhere to go (Zig forbids an error union in `defer` the same way; Rust's `Drop` cannot report one at all). Only linear values are named: a deferred call on a free value runs at every exit, also where the value was returned.

`defer let x = e` and `defer var x = e` (optionally typed, `defer let x: T = e`, and with `else`, `defer let x = e else { .. }` / `defer var x = e else { .. }`) bind one name as `let` / `var` do and then defer `x.m()`, where `m` is the release method of `x`'s type: the method marked `@release`, else `deinit`. The statement is exactly the binding followed by `defer x.m()`, so when `else` runs and leaves the scope `x.m()` is not armed, and on the bound path every rule above applies (disarmed where `x` was handed on or released by hand, `L0002`, `L0102`, `L0003`, `L0204`); `errdefer let x = e` (and `errdefer var x = e`, with or without `else`) is the binding followed by `errdefer x.m()`. `@release` goes on one `fn name(self: Self)` method of a struct or enum. A compound pattern (such as `(a, b)` or `Some(x)`), `_`, or a type with neither method is `L0205`:

```
fn load(a: Allocator, fs: &Fs, path: []u8) !usize {
    defer let text = fs.read_file(a, path)?        // released at every exit below
    defer var words = List([]u8).init(a)
    for w in str.split(text.as_slice(), b' ') { words.push(w)? }
    Ok(words.len())
}
```

An optional linear value is released the same way: for a linear `T`, each release method of `T` (a `fn m(self: Self) void`, or its `@release` method) is also a method of `?T`, `opt.m()`, which is `match opt { Some(v) => v.m(), None => {} }` and consumes `opt`.  So `errdefer key.deinit()` releases a `key: ?Key` at the error exits, `defer let key: ?Key = load()` at every exit, and either is disarmed where `key` was consumed (`if key is Some(k) { k.keep() }`, handed on, released by hand).  `errdefer if key is Some(k) { k.deinit() }` is `T0806` (a block-form operand); its help, and the built-in fmt rule `option-release`, write `errdefer key.deinit()`:

```
fn configure(fs: &Fs, a: Allocator) !Config {
    let key: ?SecretBytes = read_key(fs, a)
    errdefer key.deinit()                // `None`: nothing to release
    let port = parse_port(fs)?           // releases `key` here
    Ok(Config { key: key, port: port })  // handed on: disarmed
}
```

`defer { ... }` runs its block at every exit the same way. A block may only mention free values (`L0201`): a block can do anything with a linear value, so no per-exit rule fits it. Use it for code on free values, such as logging or unlocking through a raw handle.

`errdefer <call>` (one call, not a block) runs its call only at the **error exits** of its scope that come after it: a `?` or `try` that propagates, a `return Err(..)` (also `x ?? return Err(e)`), and `return None` in a `?T` function. The normal end of the scope, `break`, `continue`, and a `return` of any other value skip it; it is allowed only in a function returning `E!T`, `!T` or `?T` (`T0806` elsewhere, and for an operand that is not one call). It names values and is disarmed exactly as a `defer <call>` is. Since a `defer <call>` is disarmed where its value is handed on, `errdefer` is needed only for cleanup that must not run on success (rolling back a partial write, say).

Defers (both forms) and errdefers run together, innermost scope first and in reverse order of declaration.

A struct, tuple or array literal (and the fields of `std.meta.build`), and a call's arguments, release the linear operands already evaluated when a later operand leaves early: a `?` that propagates, a `return`, or a `break` / `continue` out of the literal. They are released in reverse order with their type's release method (the `@release` method, else `deinit`, written or derived, else a `fn name(self: Self) void` method), exactly as if each were bound with `let` and followed by `defer x.m()`; the path that builds the literal releases nothing. A linear operand whose type has no such method is `L0001` at that operand, labelling the later exit:

```
fn export(d: &Db, a: Allocator) !Export {
    Ok(Export { items: d.query_as(Item, a, ITEMS)?, products: d.query_as(Product, a, PRODUCTS)? })
    // the second `?` releases `items`
}
```

A call's arguments are operands in the same sense, in evaluation order: a method call's receiver first, then its arguments; an indirect, closure or `dyn` view call's callee or view first. In `send(open(1)?, open(2)?)` a failing `open(2)?` releases the first connection; with no release method the error reads "linear argument of type `T` leaks if a later one leaves early".

### 4.7 Linearity and errors

A function that returns early with an error while holding linear values must consume them first, return them inside the error type, or release them with a `defer` (or an `errdefer`, 4.6). The `?` operator is checked like a `return`. Idiom:

```
fn send_all(sock: Socket, data: []u8) (IoError, Socket)!Socket {
    match sock.write(data) {
        Ok(s) => Ok(s),
        Err((e, s)) => Err((e, s)),   // hand the socket back to the caller
    }
}
```

### 4.8 Leaks

Leaking is permitted only through `unsafe { std.mem.leak(T, x) }`. Shared ownership of an immutable value is `std.sync.Shared(T)` (counted handles, each linear and released by its own `deinit()`, or `deinit_with(f)` when `T` is not disposable; the last one destroys or hands the value to `f`); otherwise it uses arenas or indices. So in safe code, every linear value is destroyed by an explicit call. A cycle of counted handles through interior mutability (a `Shared(Mutex(T))` whose value holds a handle to itself, an `Rx` sent into its own channel) is the one way safe code loses a value, which `--leak-check` reports; so a counted handle (`Shared`, `Tx`, `Rx`) cannot hold a value whose loss is unsound, a scoped thread's handle (C0005 at the type, and erasing one into a `linear dyn` is C0005 too). The handles of one cell reach a value stored through any of them, so a value stored into a counted handle's cell (`tx.send(x)`, a store through `Shared`) may not borrow short-lived storage of the storing frame, other than an owner the handle already borrowed where it was made (B0101; a store through a parameter is checked at the caller; a counted handle is a std type that declares `COUNTED`, 7.4): an `Arena`'s allocator or a slice of a stack buffer sent to `rx` would outlive its owner or reach another thread without its loan. A std owner may destroy a disposable value it was given (a free value, or a linear type that declares `deinit(self: Self) void` and `pub const DISPOSABLE = true`, std.mem.Deinit) by calling that deinit. This is consumption by the callee (4.1 rule 1), never compiler-inserted destruction. Ending the process (5.6) is the only exception.  A data struct's `deinit` can be derived (4.9).

### 4.9 Derived release: owned data structs

A struct that owns resources but makes no decision in releasing them gets its destructor written by the compiler.
A struct **derives** `deinit` when

1. it declares no release of its own: no `deinit`, no `DISPOSABLE`, and no other method `fn name(self: Self)` that
   returns `void` or `E!T` or is marked `@release` (a `close` that can fail keeps the type's own rule);
2. it has at least one linear field (a `linear struct` of free fields is a token, consumed by destructuring);
3. every linear field releases without a decision: its type has a release returning `void` (`deinit(self: Self) void`, or an `@release` `close`), or is `?P` or `[N]P` of
   such a type, or is a generic parameter (checked again for each instance); and
4. it is not marked `@linear(manual)`.

It then has, as if written in its body,

```charmi
pub const DISPOSABLE: bool = true
pub fn deinit(self: Self) void {
    let Self { a, b: _, c } = self      // every field, `_` for a free one
    std.meta.release_value(@type_of(c), c)    // each linear field, last to first
    std.meta.release_value(@type_of(a), a)
}
```

which releases the linear fields in **reverse declaration order** (array elements last to first, a `?P` field only
when `Some`); free fields are skipped.  The destructure is in the struct's own module, so private fields are
released too.  (The hand-written `std.meta.release_fields(self)` reflects from std, which sees only `pub` fields:
it rejects a struct with a private field at compile time rather than leak it.)  Reordering fields therefore reorders their `deinit` calls, which is
observable only through side effects in those `deinit`s.  The struct stays linear: every value is still consumed
explicitly (`defer m.deinit()`, a container that disposes it), never by compiler-inserted destruction; only the
body is generated.  `T.has("deinit")`, `T.satisfies(std.mem.Deinit)`, `std.mem.disposable(T)` and the language
server see the derived members like written ones.  A hand-written `deinit` always wins.

```charmi
pub const Message = struct {
    pub thread: String,
    pub sender: String,
    pub text: String,
}

let m = Message { thread: t, sender: s, text: x }
defer m.deinit()   // derived: text, sender, thread
```

When a struct derives none, `x.deinit()` is N0004 and its help names the reason: the field whose type has no
infallible `deinit` (including a container declaring `DISPOSABLE = false`, where the help writes out the
destructure and `drain_into` / `deinit_with` calls and the language server offers a quick fix), the token, or
`@linear(manual)`.  `@linear(manual)` takes exactly the argument `manual` and goes before a `struct` type
expression or the `const` that binds it (I0002 otherwise).

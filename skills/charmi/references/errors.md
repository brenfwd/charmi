# Diagnostics

Search this page for a few plain words of the message; names it quotes (`xs`, `u32`) are those of the program that
triggered it.  A diagnostic prints `error[CODE]: message`, the source lines, then `= note:` and `= help:`; the help
is usually the edit to make, so read it before this page.  The letter is the family: `S` syntax, `N` names, `T`
types, `L` linear values, `B` borrows, `P` proofs, `C` compile-time code (also format strings), `F` unsafe and C,
`K` packages.  The most common come first.

| Seen | Cause | Write |
|---|---|---|
| `L0001` linear value `xs` is not consumed on this path | A `List`, `String`, `Map`, `File` or other linear value reaches the end of its scope (or a `return`, or a `?`) unreleased.  Nothing is released implicitly. | `defer var xs = List(u32).init(alloc)` where it is made; or `defer xs.deinit()` after it; or return it or pass it by value |
| `L0101` linear value `xs` is used after being consumed | A `self: Self` method (`deinit`, `close`, `into_list`), a by-value argument, or a `return` consumed it earlier. | Use it before that point; pass `&xs` when the callee only reads it |
| `L0002` linear value `xs` is consumed on some paths but not on others | Released in one branch of an `if` or `match` and not in the other; or consumed inside a loop body. | Release it on every path, or after the `if`; one `defer` at the binding covers every exit |
| `L0004` linear temporary of type `std.str::String` is discarded | `_ = make_string()?`, an expression statement, or `if mk() is Ok(_)` on a linear result: the value is dropped. | Bind it (`defer let s = ..`) or `match` it and release the payload |
| `L0206` a `defer` would drop the `std.io.IoError!void` result of `f.close()` | Closing a `File` can fail; a `defer` cannot report it. | `errdefer f.close()` after opening, then `f.close()?` at the end of the success path; or `defer _ = f.close()` to drop it on purpose |
| `L0003` assignment overwrites linear value `s`, which has not been consumed | `s = new_value` while `s` still owns the old one. | Release first: `s.deinit()` then `s = ..`; or bind a new name |
| `L0201` `defer` block mentions the linear value `s` | `defer { s.deinit() }`: a deferred block may touch only free values. | `defer s.deinit()` (a deferred call) |
| `L0105` linear closure `f` is called after it was consumed | A closure that captures a linear value by move can be called once. | Capture `&s` instead, or call it once |
| `B0002` cannot mutably borrow `xs` while it is borrowed | A reference into `xs` (from `xs.get(i)`, `for x in xs`, a slice of it) is used after a call that changes `xs` (`push`, `clear`). | Copy the value out (`let v = *first`) before changing `xs`, or keep an index and read it again after |
| `B0001` cannot mutably borrow `n` while it is mutably borrowed | Two `&mut` to one place alive at once. | End the first borrow (its last use) before taking the second, or pass the first one on |
| `B0102` returned reference is not derived from a parameter | A function returns `&local` or a slice of a local. | Return the value, an owned `String`/`List`, or a reference into a reference parameter |
| `T0001` mismatched types: expected `u64`, found `u32` | No implicit conversions, also not between integer widths. | `x as u64` widens; narrowing is `u32.try_from(x)` (a `?u32`) or `x.truncate(u32)` |
| `T0001` mismatched types: an index must be `usize`, found `u32` | Indexes are `usize`. | Declare the index `usize`, or `xs[i as usize]` |
| `T0001` mismatched types: expected `std.str.String`, found a string literal (`Str`) | A literal is a `[]u8` or a `Str` view, never an owned `String`. | Take `[]u8` or `Str` in the signature, or build one: `String.from(alloc, "hi")?` |
| `T0001` `?` propagates the error `A` of `A!u32`, but `b` returns `B!u32` | `?` converts an error only into an enum with a matching `@from` variant. | In `B`: `@from Parse(A)` (a payload) or `@from(A) Bad`; or `.map_err(B.Variant)?`; or return `!u32` to infer the set |
| `T0001` `?` on `?u32` returns `None`, but `f` returns `E!u32` | `o?` on an option works only in a function that returns an option. | `o ?? return Err(.Missing)`, `o.ok_or(.Missing)?`, or a `@from(None) Missing` variant |
| `T0001` mismatched types: expected `main.Error {}!void`, found `u8!u32` | A call's result is the last expression of a `!void` body, so it becomes the body's value. | `f()?`, or `_ = f()`, or end with `Ok()` |
| `T0006` mismatched operand types for `+`: `u32` and `u64` | Both operands of an operator have one type. | Widen one: `(a as u64) + b` |
| `T0402` `u32 as u8` may lose information | `as` only widens. | `u8.try_from(x) ?? fallback`, or `x.truncate(u8)` to keep the low bits |
| `T0901` `??` needs an option `?T` on its left, found the error union `u8!u32` | `??` takes options only. | `r?`, `match r { .. }`, or `r.ok() ?? d` to drop the error on purpose |
| `T0905` the `u8!u32` result of this expression is never used | A warning: an error result is ignored. | `f()?`, `match`, or `_ = f()` |
| `T0202` `match` is not exhaustive: pattern `C.B` is not covered | Every variant needs an arm. | Add the arm, or `_ =>` |
| `T0601` cannot assign to `x` | `let` binds once. | `var x = ..` |
| `T0104` `k` is not captured by this closure | Closures list what they use from outside. | `fn \|k\| (x) { x * k }` (copy or move), `fn \|&k\|`, `fn \|&mut k\|` |
| `T0301` `main.Sq` does not satisfy the interface `main.Shape` (1 member missing or different) | A value passed as `dyn &Shape` or to `comptime T: Shape` lacks a method, or its signature differs (`self: &Self` vs `&mut Self`). | Add the method with the exact signature the note shows |
| `T0101` `f` takes 1 argument but 2 were given | Arity. | Match the signature; parameters may have defaults (`b: u32 = 0`) |
| `T0002` cannot infer the element type of the empty array `[]` | `[]` alone has no type. | `&[]` where a `[]T` is expected, or `let xs: []u32 = &[]` |
| `T0907` an inferred error set `!T` is written only as the result of a function | Usually `!x` written for "not x": `!` makes an error-union type. | `not x` |
| `N0001` cannot find value `File` in this scope | The item is not imported.  The help names the import when std has it. | `import std.fs.File` |
| `N0001` cannot find value `std` in this scope | A path like `std.process.exit(1)` used without an import. | `import std.process`, then `process.exit(1)` |
| `N0001` cannot find `NoSuchThing` in module `std.io` | Misspelled, or not `pub` there. | Look the name up (std.md, "Finding more") |
| `N0001` cannot find value `totl` in this scope | A typo, or a local from another scope or closure. | Fix the name; a closure must capture it |
| `N0004` no method named `unwrap` on type `?u32` | Options and results have no `unwrap`. | `o ?? d`, `o?`, `if o is Some(v)`, `match`; the help lists the methods |
| `N0003` no field `y` on type `main.P` | Misspelled field, or a method called without `()`. | The field's name; `p.len()` for a method |
| `N0101` `go` is private to module `helpers` | Items are private to their file. | `pub fn go()` (or `pub(package)`) |
| `N0201` cannot find module `nosuchpkg` on the search path | No `src/nosuchpkg.charmi`, and no dependency of that name. | Create the module, fix the path (absolute, dotted: `import geo.point`), or `charmi pkg add PATH` |
| `P0001` index into `xs` is not proven in range | The compiler cannot see `i < xs.len` where `xs[i]` runs. | `if i < xs.len { xs[i] }`, `for i in 0..xs.len`, or `xs.get(i)` (a `?&T`) |
| `P0102` divisor of `/` is not proven nonzero | `b` may be 0. | `if b > 0 { a / b }`, an early `return` when `b == 0`, or `a.checked_div(b)` |
| `P0104` shift amount is not proven less than the bit width of `u32` (32) | `a << n` with `n` unbounded. | Test `n < 32`, or `a.shl_wrapping(n)` |
| `P0201` recursion in safe code: `fact` calls itself | Recursion needs a bound on the stack. | `@recursive(max_depth = 64) fn fact(n: u64) !u64` and `?` on each call; or a loop |
| `C0005` fmt: placeholder 1 (column 1) with an argument of type `std.str.String`: a linear argument cannot be passed by value (help: pass a reference, `&x`) | A linear value passed to a format by value. | `out.println("{}", &s)?` |
| `C0005` fmt: placeholder 1 (column 1): `?u32` has no `{}` format (help: print it with `{:?}`, or unwrap it first: `x ?? default`, or `if x is Some(v) { .. }`) | Options print only with `{:?}`. | `{:?}`, or `o ?? 0` |
| `C0005` fmt: placeholder 1 (column 1) with an argument of type `P`: this argument has no `{}` form (help: use `{:?}`, or give the type a `format(self: &Self, w: dyn io.Writer) io.IoError!void` method; for an enum, a `///` doc on every variant is what `{}` prints) | A struct without a `format` method. | `{:?}`, or add `pub fn format(self: &Self, w: dyn io.Writer) io.IoError!void` |
| `C0005` fmt: the format string has 2 placeholder(s) but 1 argument(s) were given | Format strings are checked at compile time. | One argument per `{}` |
| `C0005` n must be at most 8 | Text of a `@compile_error` in library or your comptime code: the code reached it with these arguments. | Change the arguments of the call that reached it |
| `C0003` `k` is a run-time value; it is not known at compile time | A `comptime` parameter (an array length, a type) given a value known only when the program runs. | Pass a constant, or make the parameter a run-time one (a `List` instead of `[n]T`) |
| `F0001` call to extern function `abs` requires an `unsafe` block or function | C calls are unsafe. | `unsafe { abs(x) }` with a `// SAFETY:` comment, inside a safe wrapper |
| `S0001` Charmi does not use semicolons | `;` at the end of a statement. | Delete it: a line ends a statement |
| `S0001` `&&` is not part of the language | C-style logic. | `and`, `or`, `not` |
| `S0001` `let mut` is not part of the language | Rust's mutable binding. | `var x = ..` |
| `S0001` a result type is written without `->` | `fn f() -> u32`. | `fn f() u32` |
| `S0001` expected `=>`, found `if` | A match guard (`x if x > 2 =>`): there are none. | `x => if x > 2 { .. } else { .. }` |
| `K0101` the dependency `util` has no `charmi.toml` in `../nope` | A `path` dependency that is not a package directory. | Fix the path in `[dependencies]`, or `charmi pkg add ../util` |
| `K0001` `charmi.toml` is not valid TOML: Invalid value (at line 2, column 8) | Usually an unquoted string. | `name = "k2"` |

## When it runs

| Seen | Cause | Write |
|---|---|---|
| arithmetic overflow in `+=`, after `FILE:LINE:COL:`, exit status 101 | `+ - *` trap on overflow; the compiler could not rule it out. | A wider type, `checked_add` (a `?T`) for sizes from input, `saturating_add`, or `+%` where wrapping is meant |
| error: the input was empty, exit status 1 | An error left `main`; `{}` printed the variant's `///` doc. | Handle it with `match`, or let it end the program on purpose |
| a test FAILED with leaked 1 allocations (16 bytes) | Memory from the test's `alloc` was not freed, usually a raw `alloc.alloc(..)` without its `free`. | Release it; the leak check runs in every test |
| `Err(.StackExhausted)` | A `@recursive(max_depth = N)` call went deeper than `N`. | Raise `N`, or use a loop with a work list |

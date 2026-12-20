---
name: charmi
description: >-
  Write, build, test and debug programs in Charmi (.charmi files, charmi.toml packages): ownership with linear
  types, errors as values, compile-time proofs instead of panics.  Use before writing or changing any Charmi code,
  and for a `charmi` diagnostic such as L0001, B0002, T0001, P0001 or C0005: the language looks like Rust, Zig and
  Go but differs from each where recall goes wrong.
license: Apache-2.0 WITH LLVM-exception
---

# Writing Charmi

Charmi compiles to fully static native binaries.  A value that owns a resource is linear: the compiler makes you
release it exactly once.  Errors are values, nothing panics, and an index, a division or a shift must be proven safe
at compile time.  Every ```` ```charmi ```` block on these pages is a whole file that the current compiler builds,
and each ```` ```console ```` block is its real output.

Read [references/language.md](references/language.md) once (whole programs that show most of the language).  This
page holds the loop, a whole package, and the rules in tables.  The specification is `docs/spec/` in Charmi's
source tree; search it by heading, never read it whole.

## The loop

1. Write the code.  One file needs no package (`charmi run hello.charmi`); a program with several modules is a
   package (below).
2. Run `charmi check` (a file, or the package's directory by default).  It takes seconds and generates no code, so
   run it after every edit.  Exit status 0 is clean, 1 means errors, 2 a bad command line.
3. Read each diagnostic whole: `error[CODE]: message`, the labelled lines, then `= note:` and `= help:`.  The help
   usually states the exact edit; make it.  `--error-format short` prints one line per diagnostic, `json` one
   object per line.  Fix the first error first: later ones are often its echo.
4. Run `charmi test`, then `charmi run`.  A run-time trap prints `FILE:LINE:COL: arithmetic overflow ...` and exits
   101; an error that leaves `main` prints `error: MESSAGE` and exits 1.
5. Finish with `charmi fmt` (one style, no options) and `charmi lint`.  You are done when `check`, `test`, `fmt
   --check` and `lint` all exit 0.
6. Never guess an API: open the std source or `charmi doc . --text` ([references/std.md](references/std.md), "Finding
   more").  A message you do not understand: [references/errors.md](references/errors.md), searched by its words.

Never get a pass by deleting a test, adding `unsafe`, or wrapping an operation that must be proven
(`xs[i]`, `a / b`) in a form that hides a real bug.  If the compiler refuses something that should be valid, cut it
to a small repro and say so.

## A whole package

`charmi.toml`.  Every module lives under `src/`; `src/main.charmi` is the program.

```toml file=wc/charmi.toml
[package]
name = "wc"
version = "0.1.0"
```

`src/counts.charmi` is the module `counts`.  Items are private to their file unless `pub`.

```charmi file=wc/src/counts.charmi
import std.io

/// Line, word and byte counts of a text.
pub const Counts = struct {
    pub lines: u64 = 0,
    pub words: u64 = 0,
    pub bytes: u64 = 0,

    /// Adds one line, given without its newline.
    pub fn add_line(self: &mut Self, line: []u8) void {
        self.lines += 1
        self.bytes += line.len as u64 + 1
        var in_word = false
        for c in line {
            let blank = c == b' ' or c == b'\t'
            if not blank and not in_word { self.words += 1 }
            in_word = not blank
        }
    }

    /// `{}` prints a type that has this method.
    pub fn format(self: &Self, w: dyn io.Writer) io.IoError!void {
        w.print("{} {} {}", self.lines, self.words, self.bytes)
    }
}

test "words are runs of non-blank bytes" {
    var c = Counts {}
    c.add_line("  two  words ")
    expect c.words == 2
    testing.expect_eq(14u64, c.bytes)?
}
```

`src/main.charmi`.  `main` receives `env`, the only way to reach I/O.

```charmi file=wc/src/main.charmi
import counts

/// Prints the line, word and byte counts of standard input.
pub fn main(env: &Env) !void {
    var input = env.stdin()
    defer var line = String.init(env.allocator())
    var total = counts.Counts {}
    while input.read_line(&mut line)? {
        total.add_line(line.as_bytes())
        line.clear()
    }
    env.stdout().println("{}", total)?
}
```

A test file under `tests/` (`counts_test.charmi`).  `charmi test` runs the `test` blocks of `src/` and `tests/`.

```charmi file=wc/tests/counts_test.charmi
import counts

test "an empty line counts as one line and one byte" {
    var c = counts.Counts {}
    c.add_line("")
    expect c.lines == 1 and c.words == 0 and c.bytes == 1
}
```

In the package's directory:

```console cwd=wc
$ charmi check
$ printf 'hello world\nbye\n' | charmi run
2 3 16
$ charmi test
test counts: "words are runs of non-blank bytes" ... ok
test counts_test: "an empty line counts as one line and one byte" ... ok

test result: ok. 2 passed; 0 failed; 0 filtered out
$ charmi test --filter empty
test counts_test: "an empty line counts as one line and one byte" ... ok

test result: ok. 1 passed; 0 failed; 1 filtered out
$ charmi build && ls target/dev
wc
$ charmi fmt --check && charmi lint
```

`charmi run -- ARGS` passes arguments.  `charmi test --filter TEXT` runs the matching tests.  Dependencies,
release builds and layout: [references/large.md](references/large.md).

## Syntax that differs

| Write | Not |
|---|---|
| `fn f(a: u32) u32 { a + 1 }`: the last expression is the value | `-> u32`, `return` at the end |
| `let x = 1` binds once, `var x = 1` can change | `let mut`; `;` (there are none: a line ends a statement) |
| `and`, `or`, `not` | `&&`, `\|\|`, `!` |
| `const Point = struct { pub x: i32, pub fn len(self: &Self) u32 { .. } }`: methods inside | `impl` blocks |
| `if c { a } else { b }`, `match v { .A => .., _ => .. }`: both are expressions | `?:`, match guards (`x if ..`) |
| `for x in xs`, `for (i, x) in xs.enumerate()`, `for i in 0..n`, `while c`, `loop` | C `for(;;)` |
| `if v is Some(x) and x > 0 { .. }`, `let Some(x) = o else { return .. }` | `if let`, `while let` |
| `x as u64` only widens; `u8.try_from(x)` (a `?u8`), `x.truncate(u8)` (wraps) | `as` to narrow; implicit conversions |
| `+ - *` trap on overflow; `+% -% *%` wrap; `x.checked_add(y)`, `saturating_add` | wrapping by default |
| `b'a'` (a `u8`), `'a'` (a `u32`), `"text"` (`[]u8` or `Str`), `[0u8] ** 16` | |
| `import std.fs.File`, `import counts`; absolute paths only | `use`, relative imports |
| `pub fn main(env: &Env) !void` | `fn main()` with global stdout |

## Ownership

| Kind | Rule |
|---|---|
| Free values | numbers, `bool`, slices `[]T`, references, and structs, tuples and enums of free values: copied on use |
| Linear values | `String`, `List`, `Map`, `Set`, `File`, sockets, channel ends, `linear struct`, anything holding one: consumed exactly once on every path (`L0001`, `L0002`, `L0101`) |
| Consume | call a `self: Self` method (`deinit()`, `close()`), return it, pass it by value, or destructure it |
| Release at scope end | `defer var xs = List(u32).init(alloc)`, or `defer xs.deinit()` after the binding; `errdefer` runs only when an error leaves the function |
| A release that can fail | `errdefer f.close()`, then `f.close()?` on the success path (`defer f.close()` is `L0206`) |
| Lend | `&x`, `&mut x`; a method call borrows its receiver for you; `&list` is a `[]T`, `&string` a `[]u8` |
| Borrows | many `&` or one `&mut`, live until their last use (`B0001`, `B0002`); no lifetime annotations |
| Returned reference | must come from a reference parameter (`B0102`); otherwise return an owned value or an index |
| A struct holding `[]T` or `&T` | a view: it follows the same rule, so long-lived structs hold indices or ids |
| Printing a linear value | `println("{}", &s)`, not `s` (`C0005`) |
| Testing a linear result | bind or `match` it; `if r is Ok(_)` discards it (`L0004`) |

## Errors and optionals

| Form | Meaning |
|---|---|
| `E!T` | `Ok(T)` or `Err(E)`, with `E` usually an `enum`; `!T` infers the error set (results and `main` only) |
| `?T` | `Some(T)` or `None`; there is no null |
| `r?` | return `r`'s error to the caller; converts through a `@from` variant of the caller's error enum (`T0001` otherwise) |
| `o?` | in a function returning `?U`: return `None`; in one returning `E!U`: write `o ?? return Err(.Missing)` or `o.ok_or(.Missing)?` |
| `o ?? d` | the value or `d`; `d` may be `return ..`, `break`, `continue`; options only (`T0901` on a result: `r.ok() ?? d`) |
| `Err(.Variant)`, `Err(error.Name)` | the enum is inferred; in a `!T` function `error.Name` adds a variant |
| `@from Io(IoError)`, `@from(AllocError) OutOfMemory`, `@from(None) Missing` | variants that `?` fills from another error, or from `None` |
| `{}` of an error | prints the variant's `///` doc; `{:?}` prints `Enum.Variant`; an option needs `{:?}` |
| `_ = f()` | discards a result on purpose; an unused `E!T` is warning `T0905` |
| an `E!void` body | may end in a statement: its value is `Ok()`; an early exit is `return Ok()` (a bare `return` is `T0001`) |

## Types

| Want | Write |
|---|---|
| Struct | `const P = struct { pub x: i32, pub y: i32 = 0 }`, literal `P { x: 1 }`, field defaults allowed |
| Enum with payloads | `const S = enum { Circle(u32), Rect(u32, u32), Dot }`; `match` must be exhaustive (`T0202`) |
| Interface (structural) | `const Shape = interface { fn area(self: &Self) u32 }`; any type with the methods satisfies it |
| Static dispatch | `fn total(comptime T: Shape, xs: []T) u32` |
| Dynamic dispatch | `fn show(s: dyn &Shape)`, called as `show(&sq)`; `dyn Shape` for a mutable view |
| Generic function | `fn max(comptime T: type, a: T, b: T) T`; a leading `comptime T` is inferred from a later `x: T` |
| Generic type | `fn Stack(comptime T: type) type { struct { .. } }`, used as `Stack(u32)` |
| Compile-time code | `const K = f()` runs `f` in the compiler; `comptime for f in T.fields { .. }`; `@compile_error("..")` |
| Closure | captures are listed: `fn \|k\| (x: u32) u32 { x * k }`, `fn \|&k\|`, `fn \|&mut n\|` (`T0104`) |
| Take a closure | `fn apply(comptime F: fn(u32) u32, f: F)`; a `fn(A) R` value has no captures |
| New type over another | `const Meters = distinct f64`, `Meters.from(2.5)`, `m.raw()` |
| Bounded recursion | `@recursive(max_depth = 64) fn f(..) !T`; plain recursion is `P0201` |
| Raw pointers, C calls | `unsafe { .. }` with a `// SAFETY:` comment, inside a safe wrapper (`F0001`) |
| Macro | a comptime function returning `Tokens` built with `quote { .. $x .. }` |

## Proofs instead of panics

| Operation | Needs (else) | Write |
|---|---|---|
| `xs[i]` | `i < xs.len` known (`P0001`) | `for i in 0..xs.len`, `if i < xs.len { xs[i] }`, or `xs.get(i)` (a `?&T`) |
| `xs.slice(a, b)` | nothing | returns `?[]T` |
| `a / b`, `a % b` | `b != 0` known (`P0102`) | `if b > 0 { a / b }`, `a.checked_div(b)` |
| `a << n` | `n` below the bit width (`P0104`) | test `n`, or `a.shl_wrapping(n)` |
| `a + b` | nothing at compile time | traps on overflow at run time; `+%` for hashes, `checked_add` for sizes from input |

Facts come from tests in the code: after `if xs.len == 0 { return None }` the index `xs.len - 1` is proven.

## Memory and concurrency

- Whatever allocates takes an `Allocator` and returns `AllocError!T` (`List(T).init(alloc)`, `xs.push(x)?`).  Get one
  from `env.allocator()` or a test's `(alloc: Allocator)` parameter, and pass it down; there is no global one.
- `heap.Arena.init(heap.page())?` and `arena.allocator()`: many allocations, one `deinit`.
- `thread.scope(alloc, fn |&data| (g) { g.spawn(fn |..| () { .. }) })`: threads that borrow the caller's frame, all
  joined at the end.  `Atomic(T)`, `Mutex(T)` (`m.with(fn (v) { .. })`), `sync.channel(T, alloc, cap)?` (a sender and
  a receiver; `for v in &mut rx` ends when every sender is released).
- `std.fiber`: blocking-style tasks on one thread (no `async`); a fiber switches where it parks.

## Rust, Zig and Go habits that fail

| Habit | Charmi |
|---|---|
| A value is dropped at the end of its scope | Nothing is released implicitly: `defer var x = ..`, or consume it |
| `x.clone()` to silence the borrow checker | Lend `&x`; end the earlier borrow first; keep an index instead of a reference into a list |
| `opt.unwrap()`, `expect("..")` | `opt ?? d`, `opt?`, `if opt is Some(x)`, `match` (`N0004`) |
| `impl Trait for T`, `#[derive(..)]` | Nothing: interfaces are structural; reflection (`T.fields`) and `comptime for` |
| `\|x\| x + k` | `fn \|k\| (x) { x + k }`: the capture is named |
| `match x { n if n > 0 => .. }` | `n => if n > 0 { .. } else { .. }` |
| `xs[i]` and let it panic | prove it, or `xs.get(i)` |
| `n as u8` from a `u32` | `u8.try_from(n) ?? ..`, `n.truncate(u8)` (`T0402`) |
| `a + b` with `u32` and `u64` | `(a as u64) + b` (`T0006`) |
| `println!("{}", s)` with an owned string | `out.println("{}", &s)?`; every write returns a result |
| Zig: `allocator.free`, `try`, `catch` | linear owners with `deinit`; `?`; `match` or `??` |
| Zig: `anytype` | `comptime T: type` or an interface bound |
| Go: `if err != nil { return err }` | `?` |
| Go: `go f()`, unbounded goroutines | `thread.scope` (joined) or fibers; channels have a capacity |
| Go: `fmt.Println` anywhere | `env.stdout()` from `main`, passed down as `&mut io.Stdout` or `dyn io.Writer` |
| Go: `nil` slices and maps | `List(T).init(alloc)`; an empty slice is `&[]` where a `[]T` is expected |

## What to copy

| Task | Start from (in Charmi's source tree) |
|---|---|
| A first program, structs, enums | `examples/01_hello.charmi`, `02_structs_methods.charmi`, `05_shapes.charmi` |
| Linear handles, `defer`, `errdefer` | `examples/03_linear_handle.charmi`, `08_defer.charmi`, `31_errdefer.charmi` |
| Error enums with `@from` | `examples/14_error_sets.charmi`, `10_errors_linear.charmi` |
| Proven arithmetic and indexing | `examples/06_no_panic_math.charmi`, `07_arrays_slices.charmi` |
| Generics, comptime, reflection | `examples/18_generics.charmi`, `19_reflection.charmi` |
| Interfaces, `dyn` | `examples/22_interfaces.charmi`, `23_dyn_views.charmi` |
| Closures, pipelines | `examples/12_closures.charmi`, `16_pipelines.charmi` |
| Macros | `examples/21_macros.charmi` |
| Collections, strings, formatting | `examples/27_collections.charmi`, `28_strings_fmt.charmi` |
| Files, stdin, the `Env` | `examples/29_env_io.charmi` |
| Threads, channels, fibers | `examples/37_threads.charmi`, `38_sync_channel.charmi`, `44_fibers.charmi` |
| JSON, a config service, HTTP | `examples/41_json.charmi`, `49_service_config.charmi`, `51_http_server.charmi` |
| Tests, fuzzing | `examples/24_testing.charmi` |
| C libraries | `examples/33_ffi.charmi` |
| Packages with dependencies | `examples/packages/hello_pkg`, `examples/packages/deps_app` |
| One feature, small | `tests/run/NAME.charmi` (each prints its expected output in its header) |
| Larger libraries | `pkg/web`, `pkg/linalg`, `pkg/image` |

## Where to read more

| For | Read |
|---|---|
| A diagnostic | [references/errors.md](references/errors.md) |
| What std offers for a task | [references/std.md](references/std.md) |
| Packages, dependencies, release builds, speed, size | [references/large.md](references/large.md) |
| Whole programs that show the language | [references/language.md](references/language.md) |
| Linear values, borrows, `defer` | `docs/spec/04-linearity-and-borrowing.md`: 4.1, 4.4, 4.6 |
| Indexing, overflow, recursion proofs | `docs/spec/05-no-panics-in-safe-code.md`: 5.2, 5.3, 5.5 |
| Error unions, `?`, `@from` | `docs/spec/05-no-panics-in-safe-code.md`: 5.1 |
| Types, conversions, interfaces, closures | `docs/spec/03-type-system.md`: 3.3, 3.4, 3.5 |
| Generics, comptime, macros | `docs/spec/06-comptime.md` |
| `unsafe`, C, modules, packages, concurrency | `docs/spec/07-unsafe-ffi-modules-standard-library.md`: 7.1-7.4 |
| Grammar | `docs/spec/02-lexical-structure-and-grammar.md` |
| The command line, lints, `charmi code` | `docs/tooling.md` |
| Editor support | `docs/lsp.md` |

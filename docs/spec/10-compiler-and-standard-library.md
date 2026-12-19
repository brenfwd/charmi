## 10. The compiler and the standard library

The compiler and `std/` are written against each other.  This chapter is the contract between them: the operations
std declares and the compiler supplies (10.1), the builtins and attributes std relies on beyond chapters 2 to 7
(10.2), the std declarations the compiler calls, constructs or gives meaning to (10.3), and the representation facts
std depends on (10.4).  With this specification and `std/`, a compiler can be written that runs every program.

A sentence marked (implementation-defined until now) states what the first implementation did and this
specification adopts; the rest follows from std's own documentation or from behaviour a program can observe.
Where std's doc comments state a contract in full, this chapter names the declaration instead of repeating it.

### 10.1 Intrinsics

#### Declaring an intrinsic

An intrinsic is a body-less, module-level function declaration of the standard library carrying
`@intrinsic("NS.NAME")`.  A call of it is an operation the compiler provides.  10.2 lists the other attributes
reserved for std.

- `@intrinsic` takes exactly one string literal, the intrinsic's name.  A name the compiler does not know is
  `T0001` (implementation-defined until now).
- Only std may declare one: `@intrinsic` anywhere else is `I0002` ("reserved for the standard library"), for
  known and unknown names alike.  User code reaches intrinsics only
  through std's wrappers.  The exception is the start-up module (10.3.1): the compiler's own `runtime/start.charmi`,
  which the driver adds to every program.  It alone declares the `rt.*` and `start.*` names and `x86.cpuid` /
  `x86.xgetbv`; a declaration of one of them anywhere else, std included, is `I0002` ("`NAME` is reserved for the
  compiler's start-up code").
- The declaration has no body and is not a member of a type; otherwise `I0002` (implementation-defined until now).
- One name may be declared in any number of std modules; every declaration denotes the same operation and, for
  the state intrinsics, the same storage.
- The declaration's `unsafe` must match the intrinsic's (column U below), its parameters must match the
  intrinsic's in number, name and `comptime`-ness; a mismatch is `T0001` at the declaration ("the intrinsic `X`
  is declared ...") (implementation-defined until now).  The parameters named `T`, `order`, `fail` and `name`
  are `comptime`.
- A call of an `unsafe` intrinsic outside an `unsafe` block or function is `F0001`; a wrong argument count is
  `T0101`.  An intrinsic is not a function value: naming it other than in a call is `I0002`
  (implementation-defined until now).
- **Result types the compiler supplies.**  The declared result of `meta.build` and `meta.build_variant` (`void`)
  and of `meta.annotation.of_type` / `of_field` (`?void`) is a placeholder; a call has the type given in their
  rows.  For `math.*` the result is computed (`u32` for the counts, `T` otherwise) whatever is declared; for
  `float.*` the declared parameter and result types must be one float type, else `T0001`.
- **`anytype`** is accepted only as a parameter type of an intrinsic declaration (`meta.lit`, `meta.ast.lit`,
  `meta.fmt`, `meta.build`, `meta.build_variant`) and means "any compile-time value" there.
- **Compile time.**  Column CT says what the comptime interpreter does.  "C0003" means a call evaluated at compile
  time is `C0003` "`NAME` is a run-time operation; it cannot be evaluated at compile time".  "const" means the call is
  a compile-time constant everywhere (usable in `comptime if`, folded in run-time code).  "ct-only" means the call is
  evaluated at compile time wherever it is written; its arguments must be compile-time values (`C0003` otherwise).
- **Target features.**  `@target_features("...")` is allowed on a declaration only for `x86.*` and `aarch64.*`
  (`T0703` otherwise) (implementation-defined until now).  Calling one from code not compiled with its features
  is `T1006`, also for an instruction of another architecture unless the call is under an `if arch.cpu_has(..)` /
  `comptime if target.has_feature(..)` that excludes it.

std declares 97 names (121 declarations); the start-up module declares 6 more.  Signatures below are as std declares them; "Declared at" lists every
declaration.

#### `arch`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `arch.cpu_has` | `fn(comptime name: []u8) bool` | | C0003 | std/arch.charmi |

- Whether the CPU running the program has feature `name` (LLVM's spelling).  The start-up detects the features
  once, before any thread runs.
- A name no supported architecture knows is `T1007` (as `target.has_feature`).  A feature of another
  architecture is the constant `false` (an `if` on it compiles only its `else`); a feature the build or the
  enclosing `@target_features` function already assumes is the constant `true`; otherwise it is a run-time test.
- At compile time it is `C0003`, even for a feature that would fold.

#### `atomic`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `atomic.load` | `fn(comptime T: type, p: *mut T, comptime order: u8) T` | U | eval | std/sys.charmi, std/testing.charmi |
| `atomic.store` | `fn(comptime T: type, p: *mut T, v: T, comptime order: u8) void` | U | eval | std/sys.charmi, std/testing.charmi |
| `atomic.swap` | `fn(comptime T: type, p: *mut T, v: T, comptime order: u8) T` | U | eval | std/sys.charmi |
| `atomic.cmpxchg` | `fn(comptime T: type, p: *mut T, expected: T, new: T, comptime order: u8, comptime fail: u8) T` | U | eval | std/sys.charmi |
| `atomic.cmpxchg_weak` | as `cmpxchg` | U | eval | std/sys.charmi |
| `atomic.add`, `.sub`, `.and`, `.or`, `.xor`, `.max`, `.min` | `fn(comptime T: type, p: *mut T, v: T, comptime order: u8) T` | U | eval | std/sys.charmi |
| `atomic.fence` | `fn(comptime order: u8) void` | | no-op | std/sys.charmi |

- **T.**  An integer of at most 64 bits, `bool`, or a non-nullable raw pointer; any other `T` (`u128`, `f64`, ...)
  is `T0001` "takes an integer of up to 64 bits, `bool` or a raw pointer".  `add`, `sub`,
  `max` and `min` require an integer `T` (`T0001`) (implementation-defined until now).
- **Orderings.**  `order` and `fail` are compile-time `u8`: 0 Relaxed, 1 Acquire, 2 Release, 3 AcqRel,
  4 SeqCst.  A constant of 5 or more is `T0001` "`order` is an ordering from 0 to 4"; a value not known at
  compile time is `C0003`.
- **Valid combinations** are those of C++/LLVM: a load is not Release or AcqRel; a store is not Acquire or AcqRel; a
  failure order is not Release or AcqRel.  A failure order stronger than the success order is accepted.  An invalid
  combination is a compile error at the call.  std.sync's wrappers reject them first with `C0005`
  (`std.sync.Ordering`; a load is never Release/AcqRel, a store never Acquire/AcqRel, `fence(.Relaxed)` is an error,
  the failure order is the success order without its release part).
- **Semantics.**  Every operation is one indivisible access of the `T` at `p`, which is aligned to `T.size` (undefined
  behaviour otherwise) and accessed only atomically by every thread. `load` returns the value; `store` writes `v`;
  `swap`, `add`, `sub`, `and`, `or`, `xor`, `max`, `min` write the combined value and return the value before;
  `add`/`sub` wrap modulo 2^bits; `max`/`min` compare signed for a signed `T`, unsigned otherwise.  `and`, `or`, `xor`
  and `swap` also take `bool`.  `cmpxchg` writes `new` iff the value equals `expected` and returns the value before
  (success is "returned == expected"; there is no success flag).  `cmpxchg_weak` may in addition fail spuriously.
  `fence(order)` is a memory fence; order 0 emits nothing.  `fence` is safe.
- **Compile time.**  On a pointer known at compile time each operation acts as the plain read/write it
  describes, orders ignored.  A pointer not known at compile time is `C0003` (implementation-defined until now).

#### `bench`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `bench.state` | `fn() *mut u8` | | C0003 | std/bench.charmi |
| `bench.keep_addr` | `fn(p: *mut u8) void` | | C0003 | std/bench.charmi |

- `bench.state` is the address of 1024 bytes, aligned to 16, zero-initialised at program start, one per
  process (not per thread), private to std.
- `bench.keep_addr(p)` does nothing, but the optimizer must assume it read `p` and read and wrote any memory
  (an empty `asm` with a memory clobber).  It may not be removed.

#### `build`

All are compile-time constants about the build (CT: const), except `emit` and the `gen_*` operations, which act
at compile time.  None is `unsafe`.

| Name | Signature | Declared at |
|---|---|---|
| `build.feature` | `fn(comptime name: []u8) bool` | std/build.charmi |
| `build.package_name` | `fn() []u8` | std/build.charmi |
| `build.program_name` | `fn() []u8` | std/build.charmi |
| `build.package_version` | `fn() []u8` | std/build.charmi |
| `build.emit` | `fn(comptime path: []u8, comptime bytes: []u8) void` | std/build.charmi |
| `build.option` | `fn(comptime T: type, comptime name: []u8) T` | std/build.charmi |
| `build.profile` | `fn() u8` | std/build.charmi |
| `build.gen_write` | `fn(name: []u8, data: []u8) void` | std/build/gen.charmi |
| `build.gen_read` | `fn(name: []u8) []u8` | std/build/gen.charmi |
| `build.gen_fetched` | `fn(name: []u8) []u8` | std/build/gen.charmi |

Every answer is about the package whose code makes the call.

- `feature(name)`: whether `name` of the calling package's charmi.toml `[features]` is on: its `default` list
  unless `--no-default-features`, plus `--features A,B`, or all with `--all-features`.  A name the package does
  not declare is `K0002` naming the declared ones; outside a package every name is `K0002` ("this file is not
  in a package").
- `package_name()` / `package_version()`: the calling package's `[package] name` / `version`; "" outside a
  package or without a version.
- `program_name()`: the root package's `[package] name` (or the `--bin NAME` being built), also when called
  from a library; "" outside a package.
- `option(T, name)`: the calling package's `[options]` entry `name`: its default, or the `--option NAME=VALUE`
  (`PKG/NAME=VALUE`) given.  Errors are `K0003` (implementation-defined until now).
- `profile()`: 0 at `-O0`, 1 at `-O1`/`-O2`/`-O3`, 2 at `-Os`; std maps it to `Profile.Debug/Release/Size`.
- `emit(path, bytes)`: records the artifact `path` with `bytes` where the call is checked (once per generic
  instance, once per round of a `comptime` loop); `charmi build --emit-artifacts` writes it below
  `target/<profile>/artifacts/`, otherwise nothing is written.  A path that is not relative `/`-separated names
  of `[A-Za-z0-9_.+@-]` not starting with `.`, or other bytes for a path already emitted, is `K0205`.
- `gen_write(name, data)` records an output file `name` (a file name, not a path) of the running
  `[[build.generate]]` generator; the name `!error` reports the generator's failure with `data` as message.  A
  bad name is `K0203` (implementation-defined until now).  `gen_read(name)` returns the bytes of the package
  file `name` (relative to charmi.toml) and `gen_fetched(name)` those of the declared `[[build.fetch]]` input
  `name`; both record the file as an input of the generator.

#### `crypto`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `crypto.secure_zero` | `fn(buf: []mut u8) void` | | C0003 | std/crypto/ct.charmi, std/heap.charmi |

- Sets every byte of `buf` to 0 with volatile stores: the write is never removed as dead, even when `buf` is
  freed or goes out of scope right after.

#### `fiber`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `fiber.switch` | `fn(from: *mut u8, to: *mut u8) void` | U | C0003 | std/fiber.charmi |
| `fiber.tls_slot` | `fn() *mut usize` | | C0003 | std/fiber.charmi, std/sync/wait.charmi |

**Context.**  `from` and `to` point to std's `Context` (std/fiber.charmi, `@repr(c)`), five 8-byte words:

| Offset | Field | Meaning to `fiber.switch` |
|---|---|---|
| 0 | `sp` | the saved stack pointer; for a fresh context the initial stack pointer (16-aligned) |
| 8 | `fresh` | non-zero until the context first runs |
| 16 | `run` | `fn(*mut u8) never`, called on a fresh start |
| 24 | `arg` | `run`'s argument |
| 32 | `limit` | the stack's `@recursive` limit, installed on a fresh start |

**`fiber.switch(from, to)`** saves the current execution state, stores the stack pointer into `from.sp`, and
transfers control to `to`:

- If `to.fresh` is non-zero: `to.fresh` becomes 0, the thread's `@recursive` stack limit becomes `to.limit`, the
  `@recursive` activation counts start at 0, and `to.run(to.arg)` is called with the stack pointer at `to.sp`.
  The frame-pointer and return-address registers are 0 there, so a backtrace ends at `run`.  `run` never returns
  (implementation-defined until now).
- Otherwise execution resumes where `to` last switched away: the registers saved then are restored and that
  `fiber.switch` call returns.
- The `@recursive` stack limit and the activation counts of the stack switched away from are restored when it is
  resumed.
- Saved and restored per architecture (on the stack being left, below the value stored in `from.sp`; the layout
  there is private to the intrinsic) (implementation-defined until now):

| Target | Saved / restored | Not saved |
|---|---|---|
| x86-64 | `rbx`, `rbp`, `r12`-`r15`, the stack pointer, MXCSR, the x87 control word | all caller-saved registers (`xmm*` included), segment / TLS registers |
| aarch64 | `x19`-`x28`, `x29` (fp), `x30` (lr), the low 64 bits of `v8`-`v15` (`d8`-`d15`), the stack pointer | caller-saved registers, `x18`, FPCR, FPSR |
| wasm32 | not available: a program that uses `std.fiber` on a wasm/WASI target is `F0204` "`std.fiber` is not available on `<triple>`" | |

- Undefined behaviour: `to` neither fresh nor saved by a `switch` whose stack is still mapped, a fresh `sp` not
  16-aligned, or another stack in use on the thread.

**`fiber.tls_slot()`** is the address of one thread-local word, 0 when a thread starts, the same word for every
declaration, and distinct from `heap.tls_stripe`.  std keeps the thread's scheduler
there.  At compile time `fiber.*` is `C0003`.

#### `float`

Each name has an `f64` and an `f32` declaration (`NAME` and `NAME_f32`) in std/math/float.charmi; none is
`unsafe`; all are evaluated exactly at compile time, rounding once to the declared width.  Operations are IEEE
754-2019, with no fast-math relaxation.

| Name | Result |
|---|---|
| `float.sqrt` | √x; NaN for x < 0 or NaN; `sqrt(±0) = ±0`, `sqrt(+inf) = +inf` |
| `float.fma` | `x*y + z` rounded once (the f32 form never rounds through f64) |
| `float.floor` | largest integer value ≤ x; ±0, ±inf, NaN unchanged |
| `float.ceil` | smallest integer value ≥ x; `ceil(-0.5) = -0.0` |
| `float.trunc` | x rounded toward zero; a zero result keeps x's sign |
| `float.round` | nearest integer value, ties away from zero (`round(2.5) = 3`, `round(-2.5) = -3`) |
| `float.round_even` | nearest integer value, ties to even (`round_even(2.5) = 2`) |
| `float.abs` | x with the sign bit cleared, NaN included |
| `float.copysign` | x's magnitude with y's sign bit |
| `float.minimum` | IEEE `minimum`: NaN if either is NaN; `-0.0 < +0.0` |
| `float.maximum` | IEEE `maximum`: NaN if either is NaN; `-0.0 < +0.0` |

Each result is the same at compile time and at run time (`minimum(0.0, -0.0)` is `-0.0`, `floor(-0.5)` is `-1.0`,
`copysign(3.0, -0.0)` is `-3.0`), except the sign and payload of a NaN result, which are not specified: a
compile-time `sqrt(-1.0)` may be a positive NaN and the run-time one a negative NaN.

#### `heap`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `heap.process_state` | `fn() *mut u8` | | C0003 | std/heap/gpa.charmi, std/sys.charmi, std/testing.charmi, std/io.charmi, std/rpc/scope.charmi, std/rpc/observe.charmi, std/db/sqlite/handles.charmi |
| `heap.c_state` | `fn() *mut u8` | | C0003 | std/heap/cmalloc.charmi |
| `heap.tls_stripe` | `fn() *mut usize` | | C0003 | std/heap/gpa.charmi |
| `heap.leak_checked` | `fn() bool` | | const | std/heap/gpa.charmi |
| `heap.c_free` | `fn(p: *mut u8, size: usize) void` | U | C0003 | std/heap/gpa.charmi |
| `heap.c_max_align` | `fn() usize` | | C0003 | std/heap/gpa.charmi |

| Storage | Size | Align | Initial | Lifetime / sharing |
|---|---|---|---|---|
| `heap.process_state` | 16384 bytes | 16 | zero | one per process, every declaration the same address |
| `heap.c_state` | 4096 bytes | 16 | zero | one per process, distinct from `process_state` |
| `heap.tls_stripe` | one `usize` | 8 | 0 at thread start | one per thread, distinct from `fiber.tls_slot` |

None of the storage is visible to user code except through std.  The byte layout inside `process_state` is std's own
business (std/sys.charmi).

- `leak_checked()`: whether the build checks leaks (`--leak-check`, `--leak-check=all`, a profile's
  `leak-check`), a compile-time constant.
- `c_free(p, size)`: the C library's `free_sized(p, size)` when the target's <stdlib.h> declares it, else
  `free(p)`.  `p` is a live block of `malloc(size)` (undefined behaviour otherwise).
- `c_max_align()`: the alignment the target's C `malloc` guarantees, `_Alignof(max_align_t)`: 16 on every
  supported target.

#### `hint`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `hint.likely` | `fn(c: bool) bool` | | identity | std/hint.charmi |
| `hint.unlikely` | `fn(c: bool) bool` | | identity | std/hint.charmi |
| `hint.assume` | `fn(c: bool) void` | U | `C0004` if false | std/hint.charmi |
| `hint.unreachable` | `fn() never` | U | `C0004` if reached | std/hint.charmi |
| `hint.prefetch_at` | `fn(p: *u8, offset: usize, comptime write: bool, comptime locality: u32) void` | | no-op | std/hint.charmi |

- `likely(c)` / `unlikely(c)` return `c` and tell the optimizer which value is usual; they change no result.
- `assume(c)`: undefined behaviour when `c` is false; at compile time a false `c` is `C0004` "`hint.assume` was
  given `false` at compile time".
- `unreachable()`: undefined behaviour when reached; at compile time reaching it is `C0004`.
- `prefetch_at(p, offset, write, locality)`: a data-cache prefetch of the byte at `p + offset` for reading or
  (`write`) writing, with temporal `locality` 0 (none) to 3 (keep in every cache).  It never faults, whatever the
  address, and changes no result.  std's wrapper limits `locality` to 0..3 by its
  type; the intrinsic does not check it (implementation-defined until now).

#### `math`

| Name | Signature | Result | Declared at |
|---|---|---|---|
| `math.count_ones` | `fn(comptime T: type, x: T) u32` | ones in x's two's-complement form | std/math.charmi |
| `math.leading_zeros` | `fn(comptime T: type, x: T) u32` | leading zero bits; `T.BITS` for 0 | std/math.charmi |
| `math.trailing_zeros` | `fn(comptime T: type, x: T) u32` | trailing zero bits; `T.BITS` for 0 | std/math.charmi |
| `math.byte_swap` | `fn(comptime T: type, x: T) T` | bytes reversed (identity for 8 bits) | std/math.charmi |
| `math.reverse_bits` | `fn(comptime T: type, x: T) T` | bits reversed | std/math.charmi |
| `math.value_barrier` | `fn(comptime T: type, x: T) T` | x | std/ct.charmi |

- `T` is an integer type of any width, signed or unsigned (`T0001` otherwise).  The bit counts never have an
  undefined case: zero gives `T.BITS`.  For a signed `T`, `byte_swap` and
  `reverse_bits` reinterpret the reversed bits as `T`.
- The counts are refused on a secret (`distinct(.secret)`) type (implementation-defined until now).
- All six are safe and evaluated exactly at compile time, with the run-time results.
- `value_barrier(T, x)` returns `x` and the optimizer may assume nothing about the result (an empty `asm` that
  passes the value through a register), so code selected by it stays branch-free; at compile time it is the
  identity.

#### `mem`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `mem.leak` | `fn(comptime T: type, x: T) void` | U | no-op | std/mem.charmi |
| `mem.uninit` | `fn(comptime T: type) T` | U | uninit value | std/mem.charmi |
| `mem.copy` | `fn(comptime T: type, dst: *mut T, src: *T, n: usize) void` | U | eval | std/mem.charmi |
| `mem.set` | `fn(dst: *mut u8, v: u8, n: usize) void` | U | eval | std/mem.charmi, std/heap/gpa.charmi, std/heap/cmalloc.charmi |
| `mem.from_raw_parts` | `fn(comptime T: type, p: *T, n: usize) []T` | U | eval | std/mem.charmi |
| `mem.from_raw_parts_mut` | `fn(comptime T: type, p: *mut T, n: usize) []mut T` | U | eval | std/mem.charmi |

- `leak(T, x)` consumes `x` and runs nothing: no destructor, no release of what a linear `x` owns (spec 4.8).
- `uninit(T)` is a `T` with unspecified contents; reading it before writing it is undefined behaviour.
- `copy(T, dst, src, n)` copies `n` elements (`n * T.size` bytes, `memcpy`); the ranges must not overlap and
  must be valid for `n` elements (undefined behaviour otherwise).  `n = 0` does
  nothing.  Evaluated at compile time on compile-time memory.
- `set(dst, v, n)` sets `n` bytes at `dst` to `v` (`memset`, not volatile: a dead one may be removed; use
  `crypto.secure_zero` for secrets).
- `from_raw_parts(T, p, n)` / `_mut` make the slice of `n` elements at `p` without any check; `p` must point to `n`
  initialised `T`s that stay live and unchanged (and, for `_mut`, unaliased) while the slice is used.  At compile time
  `n = 0` gives an empty slice and a slice leaving its object is `C0004` (implementation-defined until now).

#### `meta`

All are compile-time only (ct-only); none is `unsafe`.

| Name | Signature (std) | Real result | Declared at |
|---|---|---|---|
| `meta.lit` | `fn(comptime v: anytype) Tokens` | `Tokens` | std/meta.charmi |
| `meta.ident` | `fn(comptime name: []u8) Token` | | std/meta.charmi |
| `meta.ident_at` | `fn(comptime name: []u8, comptime like: Ast(.Expr)) Token` | | std/meta.charmi |
| `meta.gensym` | `fn(comptime name: []u8) Token` | | std/meta.charmi |
| `meta.concat` | `fn(comptime a: []u8, comptime b: []u8) []u8` | | std/meta/text.charmi |
| `meta.fmt` | `fn(comptime f: []u8, comptime args: anytype) []u8` | | std/meta/text.charmi |
| `meta.name` | `fn(comptime T: type) []u8` | | std/meta/text.charmi |
| `meta.ast.lit` | `fn(comptime v: anytype) Ast(.Expr)` | | std/meta/ast.charmi |
| `meta.ast.binary` | `fn(comptime op: []u8, comptime l: Ast(.Expr), comptime r: Ast(.Expr)) Ast(.Expr)` | | std/meta/ast.charmi |
| `meta.ast.field` | `fn(comptime base: Ast(.Expr), comptime name: Token) Ast(.Expr)` | | std/meta/ast.charmi |
| `meta.annotation.of_type` | `fn(comptime T: type, comptime A: type) ?void` | `?A` | std/meta/annotation.charmi |
| `meta.annotation.of_field` | `fn(comptime T: type, comptime field: []u8, comptime A: type) ?void` | `?A` | std/meta/annotation.charmi |
| `meta.build` | `fn(comptime P: type, make: anytype) void` | `P` | std/meta/build.charmi |
| `meta.build_variant` | `fn(v: anytype, payload: anytype) void` | the enum `E` of row `v` | std/meta/build.charmi |

- `lit(v)`: one literal token from a compile-time value: an integer in decimal keeping a typed suffix (`5u8`), a
  negative number as the group `( - 5 )`, a float as the shortest text that reads back as it, `true`/`false`, a
  `[]u8` as a string literal with escapes; the token's span is the call's.  A non-finite float, non-UTF-8 bytes
  or another kind of value is `M0004`.
  `ast.lit(v)` is `lit(v)` parsed as an expression.
- `ident(name)`: the identifier `name` with the hygiene context of the macro call being expanded (deliberate
  capture); `ident_at(name, like)` the same with `like`'s first token's context; `gensym(name)` with a fresh
  context of its own, shown as `name` in messages.  A name that is not `[A-Za-z_][A-Za-z0-9_]*` or is a keyword is
  `M0004`.
- `concat(a, b)`: `a` then `b`.  `fmt(f, args)`: `f` with each `{}` replaced by the next value of `args` (a
  tuple, one value, or `{}` for none); `{:spec}` as run-time `fmt` for integers and text (fill, align, `+`, `0`,
  width, `x X o b`); `{{`/`}}` are braces; a count mismatch, an unprintable value or an unknown spec is `C0101`.
  `name(T)`: `T`'s reflected name, not hidden by a member named `name`.  The three are evaluated at compile
  time wherever they are written, and their `[]u8` result may reach run time as a constant
  (`fmt("reg_{:02x} {} {}", (10, true, u8))` is `"reg_0a true u8"`, `name(?[]u8)` is `"?[]u8"`); a run-time
  argument is `C0003`.
- `ast.binary(op, l, r)`: `l op r` for an operator of spec 2's binary table (`*` `/` `%` `*%` `+` `-` `+%` `-%`
  `<<` `>>` `&` `^` `|` `==` `!=` `<` `<=` `>` `>=` `and` `or` `??` `|>` `..`); other text is `M0004`.
  `ast.field(base, name)`: `base.name` for an identifier token or a decimal tuple index; another token is
  `M0004`.
- `annotation.of_type(T, A)` / `of_field(T, field, A)`: the annotation of type `A` written on `T` / on its field
  (or variant) `field`, or `None`.  A `field` `T` does not have is `N0003`; an `A` not marked `@annotation` is
  `T0701`.
- `build(P, make)`: the struct (or tuple) literal of `P` whose field values are `make`'s body with its one `comptime`
  parameter bound to each `P.fields` row, expanded where the call is written (`?` and `return` in it leave the
  enclosing function).  `build_variant(v, payload)`: `E.V(payload)` (`E.V` with no payload) for the variant row `v`.
  `P` not a struct or tuple, `make` not a closure written in place with one parameter, `v` not a variant row, or a
  missing/extra payload is `C0102`.  These two may appear in run-time code (they expand to a literal).
- In run-time code, a call of `lit`, `ast.*` whose result is not spliced by a macro is `I0002`, and of `ident`,
  `ident_at`, `gensym` is `C0003` ("makes a `Token`, which exists only at compile time") (implementation-defined
  until now).

#### `rt`

Declared only by the start-up module (10.3.1).  Both are state intrinsics, like `heap.tls_stripe`: the back end that
emits a use defines the storage, `linkonce_odr` and hidden, so the linker keeps one.

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `rt.cpu_features` | `fn() *mut u64` | | C0003 | runtime/start.charmi |
| `rt.stack_low` | `fn() *mut usize` | | C0003 | runtime/start.charmi |

| Storage | Size | Align | Initial | Lifetime / sharing | Symbol |
|---|---|---|---|---|---|
| `rt.cpu_features` | one `u64` | 8 | 0 | one per process | `charmi.cpu_features` |
| `rt.stack_low` | one `usize` | 8 | 0 at thread start | one per thread, local-exec in a static build | `charmi.stack_low` |

- `cpu_features()`: the word the start-up fills once, before any thread runs, with the features of the CPU
  running the program: bit `n` is set when the CPU has the feature numbered `n` in the compiler's feature table
  (the order of `std.target`'s feature names for the architecture).  A run-time `arch.cpu_has(name)` reads it.
- `stack_low()`: the thread's `@recursive` stack limit (10.3.9), the word `thread.set_stack_low` writes and a
  `@recursive` prologue reads.  The start-up writes the main thread's limit through it.

#### `start`

Declared only by the start-up module (10.3.1).  They exist for the code that runs before the C library's start-up
in a static Linux executable, when no relocation has been applied yet: neither reads a global variable, a GOT
entry or any other word the dynamic relocations would patch.

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `start.trampoline` | `fn(prepare: extern "c" fn(*mut usize) void) never` | U | C0003 | runtime/start.charmi |
| `start.symbol_address` | `fn(comptime name: []u8) usize` | | C0003 | runtime/start.charmi |

- `trampoline(prepare)` is the whole body of the function that contains it, which must be a module-level
  `@export("charmi_entry")` function with no parameters and the result `never`, and must contain nothing else
  (`T0001` otherwise).  That function becomes the executable's entry: the back end emits no prologue for it.  On
  entry it keeps the stack pointer the kernel passed and the register the C start-up reads as its finalizer
  (`rdx` on x86-64, `x0` on aarch64), aligns the stack to 16 bytes, calls `prepare(sp)` with that stack
  pointer, which points at `argc`, restores both registers and the stack pointer, and jumps to the C library's
  `_start` (LLVM-libc's), which then runs as if it had been the entry.  `prepare` runs before any relocation:
  what it may do is in the section's introduction.  Only x86-64 and aarch64 Linux have it (`F0204` elsewhere).
- `symbol_address(name)`: the run-time address of the linker-defined symbol `name`, computed relative to the
  program counter, so it is correct before relocation.  `name` is `__ehdr_start` (the ELF header, the load
  address of the executable) or `_DYNAMIC` (the dynamic section); another name is `T0001`.  Only ELF targets
  have it (`F0204` elsewhere).

#### `sys`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `sys.spawn_addchdir` | `fn(fa: *mut u8, path: *u8) i32` | U | C0003 | std/sys.charmi |
| `sys.c_layout` | `fn() *usize` | | C0003 | std/sys.charmi |
| `sys.errno_location` | `fn() *mut i32` | | C0003 | std/sys/errno_slot.charmi, std/rpc/scope.charmi |

- `spawn_addchdir(fa, path)` calls the target's `posix_spawn_file_actions_addchdir` when its <spawn.h> declares it,
  else `posix_spawn_file_actions_addchdir_np` (macOS), and returns its result (0 or an error number).  `fa` is an
  initialised file-actions object, `path` NUL-terminated.  Not available on WASI (implementation-defined until now).
- `c_layout()` points to six read-only words of the target's C layout: the byte offsets in `struct stat` of
  `st_mode`, `st_size`, `st_mtim.tv_sec`, `st_mtim.tv_nsec` (`st_mtimespec` on macOS), then
  `sizeof(pthread_mutex_t)`, `sizeof(pthread_cond_t)`.  A target whose `struct stat` exceeds 256
  bytes or whose mutex or condition variable exceeds 64 bytes is not supported (std's buffers have those sizes).
- `errno_location()` is the address of the calling thread's `errno`, valid for the thread's lifetime and unique
  per thread: a call of the C library's errno-address function as the target's <errno.h> defines `errno`
  (`__llvm_libc_errno` with LLVM-libc, `__error` on macOS).
- When the target's C headers cannot answer one of these, a program that uses it fails to link with `F0103`
  (implementation-defined until now).

#### `target`

All are compile-time constants (CT: const), safe, resolved once from `--target`, `--cpu` and
`--target-features`.

| Name | Signature | Value | Declared at |
|---|---|---|---|
| `target.arch` | `fn() TargetArch` | the architecture (`.X86_64`, `.Aarch64`, `.Wasm32`) | std/target.charmi |
| `target.os` | `fn() TargetOs` | the OS (`linux`, `macos`, `windows`, `wasi`) | std/target.charmi |
| `target.cpu` | `fn() []u8` | the CPU name, `generic` by default | std/target.charmi |
| `target.is_static` | `fn() bool` | a static LLVM-libc executable (`--static`, `[build] static`, a `-llvm` target) | std/target.charmi |
| `target.has_feature` | `fn(comptime name: []u8) bool` | the build may use CPU feature `name`, counting implied features | std/target.charmi |

- `has_feature`: a name no supported architecture knows is `T1007` (the help lists the architecture's names);
  a feature of another architecture is `false`.  An unsupported target is
  `F0204`.

#### `thread`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `thread.set_stack_low` | `fn(lo: usize) void` | U | C0003 | std/thread.charmi |

- Sets the calling thread's `@recursive` stack limit to `lo` plus a reserve of 64 KiB; `lo` is the lowest usable
  address of the calling thread's own stack.  In a program with no `@recursive` function it does nothing
  (implementation-defined until now).  A wrong `lo` makes the `@recursive` stack check meaningless
  (undefined behaviour).

#### `valgrind`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `valgrind.request` | `fn(code: usize, a1: usize, a2: usize, a3: usize, a4: usize, a5: usize) usize` | U | 0 | std/valgrind.charmi |

- Valgrind's client request `code` with five arguments (`VALGRIND_DO_CLIENT_REQUEST_EXPR`): Valgrind's answer, or 0
  outside Valgrind.  Built without `--valgrind` it is the constant 0 and emits no instruction, so libraries may leave
  requests in.  With `--valgrind` it emits Valgrind's magic sequence for x86-64 or aarch64 (Linux only; `--valgrind`
  elsewhere is `F0104`) (implementation-defined until now).  At compile time it is 0.

#### `x86` and `aarch64`

Each requires its CPU feature (`T1006` otherwise); none is `unsafe` (the `@target_features` requirement is what
makes a call well-defined); each is evaluated exactly at compile time.

| Name | Signature | Feature | Result | Declared at |
|---|---|---|---|---|
| `x86.pshufb` | `fn(a: Vector(16, u8), b: Vector(16, u8)) Vector(16, u8)` | `ssse3` | lane i: 0 if bit 7 of `b[i]`, else `a[b[i] & 15]` | std/arch/x86.charmi |
| `x86.crc32c_u8` / `_u16` / `_u32` | `fn(crc: u32, x: u8/u16/u32) u32` | `crc32` | CRC-32C (Castagnoli, reflected poly 0x82F63B78) of x's 1/2/4 bytes, little endian, into state `crc` | std/arch/x86.charmi |
| `x86.crc32c_u64` | `fn(crc: u64, x: u64) u64` | `crc32` | as above, 8 bytes; the state is the low 32 bits | std/arch/x86.charmi |
| `x86.cpuid` | `fn(leaf: u32, subleaf: u32) [4]u32` | -- | `eax`, `ebx`, `ecx`, `edx` of `cpuid` with `eax = leaf`, `ecx = subleaf` | runtime/start.charmi |
| `x86.xgetbv` | `fn(index: u32) u64` | -- | `edx:eax` of `xgetbv` with `ecx = index` | runtime/start.charmi |
| `aarch64.tbl1` | `fn(t: Vector(16, u8), idx: Vector(16, u8)) Vector(16, u8)` | `neon` | lane i: `t[idx[i]]`, 0 for an index ≥ 16 | std/arch/aarch64.charmi |
| `aarch64.crc32b` / `h` / `w` / `x` | `fn(crc: u32, x: u8/u16/u32/u64) u32` | `crc` | CRC-32 (IEEE 802.3, reflected poly 0xEDB88320) of x's 1/2/4/8 bytes, little endian | std/arch/aarch64.charmi |

- No inversion before or after: the caller does that (`!crc32c(!0, ..)`).
- `x86.cpuid` and `x86.xgetbv` are the start-up module's (the introduction of 10.1): no CPU feature is required,
  neither is evaluated at compile time (`C0003`), and `xgetbv` is `unsafe`, since it faults unless
  `cpuid(1, 0)` reports `OSXSAVE` (bit 27 of `ecx`).  On aarch64 the start-up reads the features from the C
  library's `getauxval(AT_HWCAP)` and `getauxval(AT_HWCAP2)`, an ordinary C call.

### 10.2 Builtins and attributes

This section completes what chapters 2 to 7 say about the builtins and attributes std uses.  Where those chapters
define one fully (`@compile_error`, `@caller_span`, `@embed_file`, `@call`, `@in_comptime`, `@noescape`, `@export`,
`@target_features`, `@satisfies`, `@from`, `@release`, `@audited`, `@recursive`, `@annotation`, `@sealed`, `@cold`,
`@no_trap`), this section adds nothing.

**Attributes reserved for the standard library.**  `@intrinsic`, `@thread_spawn`, `@thread_start`, `@result_below`,
`@send` and `@sync` are accepted only in a module of package `std`; anywhere else each is `I0002` ("reserved for the
standard library").  They are std's side of the contract in this chapter, not user features.

- `@intrinsic("ns.name")` binds a body-less module-level `fn` to an operation of the compiler (10.1, "Declaring an
  intrinsic").  `anytype`, the parameter type some intrinsics use, is not a type anywhere else (`N0001`).
- `@thread_spawn(kind, stack, f)` before a function marks it as a spawn function, and `@thread_start` before an
  `extern "c" fn` definition marks the C entry every thread starts in: 10.3.7.
- `@result_below(s)` before a function returning `?usize` names one of its slice parameters: the result, when
  `Some(k)`, is promised to be below `s.len`, so a caller that matches `Some(k)` has `k` proven as an index of the
  argument passed for `s` (5.3).  The compiler trusts the promise and does not check the body; the function's author
  vouches for it (implementation-defined until now).  std uses it on `std.mem.index_of`.
- `@send(cond)` and `@sync(cond)` at the start of a type expression set the type's `T.send` / `T.sync` to the
  comptime `bool` `cond` instead of computing them from the fields (7.4).  `cond` may read the type's own comptime
  parameters (`@send(T.send)`).  `charmi audit` lists each one (7.1).

**`@repr`.**  `@repr(c)` and `@repr(c, packed)` are the only forms (`T0702` for another argument list, help naming
both).

- `@repr(c)` on a `struct` lays its fields out in declaration order with C's padding and alignment for the target;
  on a `union` it is allowed and changes nothing (every union has C layout: each member at offset 0, size the
  largest member's rounded up to the largest alignment); on an `enum(T)` without payloads it stores the discriminant
  (7.2).
- `@repr(c, packed)` on a `struct` lays its fields out in declaration order with no padding: the struct's alignment
  is 1 and its size the sum of its fields' sizes (`@repr(c, packed) struct { a: u8, b: u64, c: u16 }` is 11 bytes,
  `b` at offset 1).  It matches C's `__attribute__((packed))`.  A field of a packed struct is read and written by
  value (`k.b = 7`, `let v = k.b`); borrowing one (`&k.b`, `&mut k.b`, a method call with `&self` on it) is
  `T0603`, since it may be misaligned, whose help says to copy the field out and write it back.  `packed` on a
  `union` or an `enum` is `T0702`.  std uses it for x86-64's `struct epoll_event` and BLAKE2's parameter blocks.

**`@field(x, name)`** (6.1) applies to a struct, a tuple (`@field(t, "1")` is `t.1`) and a union (reading a union
member is `unsafe`, 7.1); through a reference it reaches the referenced value, as `x.f` does.  `name` is a comptime
`[]u8` (`C0003` for a run-time value).  A name the type does not have is `N0003`; a type without fields is `T0007`.
The result is the same place as `x.name`, so borrowing, assignment and moves follow 4.

**`@bit_cast(T, x)`** (`unsafe`, 7.1) reinterprets the bytes of `x` as a `T`.  Both types must be *plain data*:
integers (and `distinct` types over them), floats, raw pointers, `extern "c" fn` pointer types and their options
(`?extern "c" fn(..)`), and arrays of plain data.  Anything else, `bool`, enums (C enums included), structs, tuples,
slices, `dyn` views, closures, `fn` values and vectors included, is `T0402` ("not plain data").  The sizes must be
equal (`T0402`, "the sizes differ"), except between a pointer and `usize` / `isize`, which convert on every target
(on wasm32 the 4-byte address is zero-extended, and narrowed back).  An untyped integer constant takes the unsigned
type of `T`'s size (`@bit_cast(f32, 0x3f800000)`), an untyped float `f32` or `f64` by `T`'s size; a constant cast to
another size is `T0002`.

**`@comptime_alloc(T, n)`, `@comptime_slice(p, n)` and `@comptime_free(p)`** (6.1).  The block lives on the compile-time heap of the
evaluation and is not initialized: reading an element before it is written is `C0004` ("reads an uninitialized
cell"), and so is a `@comptime_slice` (or a pointer step) that leaves the block (`@comptime_slice` of 4 elements of a
3-element block).  `n` is a `usize`.  A slice that reaches run time is emitted as constant read-only data holding the
bytes it had when the evaluation that made it ended; writing through it at run time is undefined behaviour.  `@comptime_free(p)` releases a block `@comptime_alloc` made; it
is for compile time only.

**`@stack_hint(N)`** (5.5): `N` is a comptime integer, the bytes of stack the C function may use, and replaces the
default 64 KiB in `P0202`'s bound for every path through a call of that function.

**`@link("lib")`** (7.2): the library is linked when the program contains the module, whether or not a function of
the block is reached.  A library name std uses is one of: `c`, `m`, `pthread`, `rt`, `util` (parts of the C
library: nothing more is linked), `crypto`, `ssl`, `blake2`, `lz4`, `sqlite3`, `turbojpeg`, `iwasm` (vendored
static archives built from `third_party/deps.toml`).

**`@embed_dir`** (6.1) produces a constant `std.embed.Dir` whose table the compiler writes and std reads (std's
`embed.charmi` header comment).  The table is one byte string, all integers `u32` little-endian:

| Offset | Bytes | Contents |
|---|---|---|
| 0 | 4 | the number of files `n` |
| 4 | 4 | the table version, `1` |
| 8 + 48 i | 4 | file `i`'s path: offset of its first byte from the table's start |
| 12 + 48 i | 4 | the path's length |
| 16 + 48 i | 4 | file `i`'s bytes: offset from the table's start |
| 20 + 48 i | 4 | the bytes' length |
| 24 + 48 i | 32 | the SHA-256 of the file's bytes |
| 8 + 48 n | | file 0's path, file 0's bytes, file 1's path, ... with no separators |

Files are sorted bytewise by path; a path is relative to the embedded directory, `/`-separated, with no leading `/`.
A table whose offsets would not fit 32 bits is a compile error at the call.  The value is the `Dir` whose private
fields are `blob` = the table, `lo` = 0, `hi` = `n`, `strip` = 0 (implementation-defined until now).

### 10.3 Compiler-known library items

A *compiler-known item* is a declaration of the standard library that the compiler calls, constructs or gives
meaning to.  This section lists every one with the contract between the two: which std declarations a program's
generated code calls, in what order, with which arguments, and what std must provide for that to work.  Items whose
whole contract is already stated elsewhere are listed by reference only:

| Item | Where |
|---|---|
| prelude names (`List`, `Map`, `Set`, `String`, `Str`, `Allocator`, `AllocError`, `IoError`, `Env`, `fmt`, `testing`) | 7.5 |
| `main`'s forms and its error message | 7.3 |
| iteration (`next`, `iter`, `iter_mut`, drains, `for try`), `List` indexing and accessors | 5.1, 5.3 |
| `?T`/`E!T` built-in methods (`ok_or`, `consume`, `or_dispose`, ...) | 5.1 |
| `Box`, allocation, `AllocError` propagation | 3 (Compound types), 5.4 |
| ordering, `a.cmp(b)` and `mem.Order` | 3 (Ordering) |
| release methods, `@release`, derived `deinit`, `mem.leak`, `mem.dispose`, `mem.disposable`, `meta.release_fields` | 4.6, 4.8, 4.9, 6.3 |
| format strings of `print`, `println`, `std.str.fmt`; `Format` for `main`'s and a test's error | 7.3, 7.5 |
| `std.thread`, `std.fiber`, `select` semantics, `Send`/`Sync` | 7.4 |
| `process.exit`, `process.fatal`, `process.abort`, the overflow trap | 5.2, 5.6 |
| comptime heap `std.heap.page()`, float and inflate at comptime | 6.1 |
| `std.units`, `std.hint`, `std.ct`, `std.target`, `std.arch.cpu_has` | 3 |

Every name the compiler calls here is a std declaration; the symbols the compiler makes for its own code (other than
`main` and `@export` names) are its own and not part of the contract.  The functions named below that std keeps
private (`std.env`'s start-up functions, `std.testing`'s runner functions, `std.sync`'s `Select`) form one interface
with the compiler: they change together.

#### 10.3.1 Program entry and start-up

1. A program with a `pub fn main` gets a C-ABI entry `main(argc: c_int, argv, envp) c_int`, the executable's only
   global Charmi-made symbol besides `@export`s; the C library's `_start` calls it and passes its result to `exit`
   (implementation-defined until now).
2. Before running any Charmi code the entry, in this order: (a) in a static executable, makes the `PT_GNU_RELRO`
   segment read-only (8.3); (b) when the program reads CPU features (`std.arch.cpu_has`), detects them once;
   (c) when `main` takes an `Env` (and in every test executable), sets `SIGPIPE` to ignored, so a write to a closed
   pipe is an `IoError` and never a signal; (d) maps the main stack (rule 3) and starts the main thread on it; (e)
   waits for it and returns its status (implementation-defined until now).
3. **Main stack.**  The main thread runs on a stack the start-up maps itself on every target but wasm32 (8.3):
   its size is the main-stack size (`--main-stack`, else `[package] main-stack`, else 8 MiB) plus some slack, with a
   `PROT_NONE` guard below it, and the thread is started on it with `pthread_attr_setstack`.  At least the main-stack
   size is usable below the thread's first frame.  The `@recursive` limit of the main thread is its entry stack
   pointer minus the main-stack size (implementation-defined until now).
4. A start-up failure (the RELRO segment cannot be made read-only, no thread with the main stack can be started, on
   wasm32 a module linked with a smaller stack than `main` needs) writes one line beginning `charmi: cannot start` to
   file descriptor 2 and exits with status 71 (`EX_OSERR`), running no Charmi code (implementation-defined until now).
5. **wasm32-wasi.**  The entry is the WASI command's `__main_argc_argv`; `main` runs on the module's one stack,
   whose size the link sets from `--main-stack`; there is no thread, no guard and no `SIGPIPE`.
6. **`main() void` and `main() i32`** are called directly with no std call before or after: no `Env` is made, no
   leak check runs (even with `--leak-check`), and the status is `main`'s `i32` truncated to the C `int` (a `void`
   `main` exits 0) (implementation-defined until now).
7. **`main` with an `Env`.**  The generated code calls, in this order (all `std.env` functions are private: user code
   cannot name them):
   1. `env = std.env.from_os(argc, argv, envp)` (`argc: i32`, `argv` and `envp` as `usize` addresses);
   2. `main(env)` (by value) or `main(&env)`;
   3. with `&env`: `env.finish()`, whether `main` returned `Ok` or `Err`, before anything is reported;
   4. the result: `Ok` or a `void` result calls `start_ok(check)` (`check` is `true` under `--leak-check`) or, under
      `--leak-check=all`, `start_ok_all()`, and the status is its `i32`; an `Err(e)` calls either
      `start_err(text)` or the sequence `out = start_err_out()`, `r = e.format(&mut out)`, `start_err_done(r)`
      (rule 8), which exit the process with status 1 and do not return.
8. The error text: `e.format` is used when `e`'s type, or for a variant of an inferred set its origin enum, or the
   variant's payload, has the `{}` method `fn format(self: &Self, w: dyn io.Writer) io.IoError!void`; else `text` is
   the variant's `///` doc (its first line, as `{}` prints it) when every variant of the type has a non-empty doc;
   else the variant's name.  `start_err` writes `error: `, `text`, `\n`; `start_err_out` writes `error: ` and returns
   an unbuffered writer on descriptor 2; `start_err_done` writes `\n`; write failures are ignored; the exit is
   `_exit(1)` (no atexit handler, no flush).
9. `start_ok(false)` returns 0.  `start_ok(true)` returns 0 when the process allocator has no live block, else
   writes `error: N allocations (B bytes) still live at exit` and returns 1; `start_ok_all()` does the same and also
   writes `error: N C allocations (B bytes) still live at exit` (status 1) for live blocks of the C allocator
   (`--c-malloc=charmi`).  This holds for `main(env: &Env)` and `main(env: Env)` alike.
10. A `main` whose error type is not an enum, or an error with a linear payload, is `T0501` (7.3 lists the valid
    forms); no start-up is generated for it.
11. **The start-up module.**  The start-up is Charmi source compiled with the program like any module: the
    compiler's `runtime/start.charmi`, which the driver adds to every program it links.  It defines the entry
    `charmi_entry` of a static Linux executable (10.1 `start`), which applies the `RELATIVE` relocations (8.3)
    before the C library's `_start` runs, and it fills `rt.cpu_features` (rule 2 (b)).  User code cannot name it.

#### 10.3.2 Test, bench and fuzz runners

1. `charmi test` builds one executable holding every selected `test` (and `fuzz`) block and runs it once per test,
   each in its own process.
2. **The table.**  The tests are numbered from 0: modules in order of their label (the module path, or the file stem
   of an input file outside every source root), then by path; within a module in source order.  `--list` prints
   them as `module: "name"` in that order, then `N tests` (implementation-defined until now).
3. **Selection.**  The driver tells the test executable which entry of the table to run; how is the driver's and the
   executable's business, since both are made by the compiler.  Run by hand with arguments it cannot use, the
   executable writes a `usage:` line to descriptor 2 and exits 2 (implementation-defined until now).  Start-up is
   10.3.1 rules 2-4, with `SIGPIPE` ignored.
4. **Parameters.**  `env: Env` is `std.env.from_os(argc, argv, envp)` given by value; `env: &Env` is the same, lent,
   and `env.finish()` is called after the body, before the result is reported; `alloc: Allocator` is
   `std.heap.process()`; any other parameter is a fixture, desugared exactly as std/testing/fixtures.charmi
   states (`testing.Context.init(name)`, `testing.fixture(T, &mut ctx)?`, `defer testing.teardown(T, x)`, in
   parameter order, after the `Env`).
5. **Verdicts.**  After the body, exactly one of these private `std.testing` functions is called with the test's
   result (`name` is the test's name without quotes):

   | Result | Call(s) | Record written |
   |---|---|---|
   | `Ok` | `runner_pass()` | `ok`, or `leak N B` when the process allocator has live blocks |
   | `Err(TestFailed(f))` (`std.testing.TestError`) | `runner_fail(name, f)` | `skip MSG` for a skip, else `fail TEXT` |
   | another `Err(e)` whose type has `format` (10.3.1 rule 8) | `out = runner_error_out()`, `r = e.format(&mut out)`, `runner_error_done(r)` | `error ` + the formatted text |
   | another `Err(e)` | `runner_error(name, "Variant")` | `error Variant` |

   Each record is one line written to file descriptor 3 (the driver's pipe); a failed write is ignored, so a test
   with no `ok` record is reported failed.  On wasm32-wasi the records are appended to the file named by the
   environment variable `CHARMI_VERDICT_FILE`.  The driver renders them (`leaked N allocations (B bytes)`,
   `SKIPPED (MSG)`, `error Boom`).
6. `opt?` on `None` in a test whose error set can hold `TestError` returns `testing.none_failed(msg)` with `msg` =
   `` `SRC` is None at FILE:LINE:COL `` (`SRC` the operand's source text; FILE the file name as the test report shows
   it), rendered `` `?` failed: `SRC` is None at FILE:LINE:COL ``.
7. `expect COND` is `testing.expect_that(COND)` (7.5).
8. **Fuzz.**  `fuzz "n" (x: T, ..) { body }` is a test whose body is `testing.fuzz_run("n", fn (st) { let x =
   st.arg("x", T); ..; body })?` (the closure also marks the case passed at its end).  Under `charmi fuzz` only fuzz
   blocks are in the table, and the driver passes its options (cases, time, seed, corpus) to the process.
9. **Bench.**  `measure { body }` is `while std.bench.measure_next() { body }`; `keep(x)` is the plain function
   `std.bench.keep` (no compiler support beyond the intrinsic `bench.keep_addr`).  `charmi test` leaves bench blocks
   out and reports them skipped; `charmi bench` builds a table of bench blocks only, selected the same way, with the
   budget in `CHARMI_BENCH`; each batch writes `sample ITERS CPU_NS WALL_NS ALLOCS` to descriptor 3.
10. Snapshot texts (`expect_snapshot`) travel on the same descriptor.

#### 10.3.3 Traps and fatal paths

1. An overflowing `+`, `-`, `*` or negation (5.2) calls a routine the compiler generates into the program (no std
   function is called), which makes one `write(2, msg, len)` of the whole line `PATH:LINE:COL: arithmetic overflow in
   `OP`\n` and then `_exit(101)`.  `PATH` names the file as every path in the compiled program does, so the bytes
   do not depend on where the checkout is (Go's `-trimpath`, rustc's `--remap-path-prefix`, as the default): a file
   of the package being built relative to its package root (`src/main.charmi`; without a `charmi.toml`, relative
   to the entry file's directory), a standard library file as `std/` and its path below the standard library's
   directory (`std/diff.charmi`), a dependency's file as `ID@VERSION/` and its path below that package's root
   (`ID` is its `[package] id`, else its name), and a file below none of these (an `-I` root outside the package)
   by its normalized path.  Diagnostics keep the paths as read.  `LINE:COL` is the operator's position; `OP` is
   the operator (`+`, `-`, `*`).  No
   destructor, `defer` or atexit handler runs; nothing is flushed. (implementation-defined until now)
2. There is no run-time trap for division, remainder, shifts, indexing or slicing: their obligations are proven at
   compile time (5.2, 5.3) or the operation is a checked one returning `?T`.
3. `std.process.fatal(fmt, args..)` is a std macro: it writes `PATH:LINE:COL: fatal: `, the formatted message and
   `\n` to descriptor 2 and calls `_exit(101)` (5.6).  `PATH:LINE:COL` is the call's `@caller_span()` (its `span.file`
   names the file as item 1 does, and `LINE:COL` is where the call is written), so `fatal` and a trap name a place
   alike; a macro that reads `@caller_span()` is expanded once per call site.
4. F0204 (an unavailable std module on wasm32, `@recursive(grow)`) is a compile-time error only; no run-time stub
   exists.
5. Status values a program can show: 0 (success), 1 (`main`'s `Err`, a leak), 2 (a test executable run with arguments
   it cannot use), 71 (start-up), 101 (trap, `fatal`), 134 (`abort`'s `SIGABRT`, 5.6), `main() i32`'s own value.

#### 10.3.4 Leak checking and the allocator protocol

1. `std.heap.leak_checked()` (intrinsic) is the compile-time `bool` "this build uses `--leak-check`" (also `[build]
   leak_check`, a profile's `leak-check`).  std uses it to make the process allocator its Gpa (exact counts) instead
   of the platform allocator.
2. The counts start-up (10.3.1 rule 9) and the test runner (10.3.2 rule 5) read are `std.heap.process_stats()`'s
   `live_allocations` and `live_bytes`; the C allocator's are `cmalloc.c_stats()`'s.  The per-test check runs in
   every test build, with or without the flag.
3. The compiler itself allocates nothing on the heap: closures are plain values whose captures are fields, array
   and tuple literals are values, `List` has no literal form; a `List` or `Box` exists only through std calls the
   program writes. (implementation-defined until now)
4. `linear dyn I(b)` takes a `Box(T)` the program made (3.5).  Each method call through it, and its release, uses
   `std.mem.Box`'s `from_raw(p, alloc)` and `unbox()` (both required, N0201 when missing) to get the value back from
   the view's data pointer and allocator; the view is the data pointer, the `Allocator`, the table (10.4)
   (implementation-defined until now).
5. The comptime evaluator recognises `std.heap.page()`'s allocator (`std.heap.PageAllocator`) and serves its
   `RawAllocator` methods (`alloc_bytes`, `free_bytes`, `resize_bytes`, `remap_bytes`) from the comptime heap (6.1);
   every other allocator is interpreted from its std source.
6. `Allocator` must be a free view of `RawAllocator` (5.4); the compiler names `Allocator` to recognise a test's
   `alloc` parameter and to treat a capture of it as not `Sync`-safe for scoped threads (7.4).
7. `--c-malloc=charmi` adds module `std.heap.cexport` (the C `malloc` family as `@export`s) to the program.

#### 10.3.5 Protocols

1. Iteration, drains, `for try`, `List` indexing and accessor facts: 5.1, 5.3; nothing else is compiler-known.
2. Formatting: `print` / `println` are method macros of the `io.Writer` interface (and of `Env`), `std.str.fmt` a
   std macro; the compiler only expands macros (6.4): the format-string check is std code run at compile time, whose
   `@compile_error` gives `C0005` (`fmt:` message).
3. `Format`: the compiler looks for a method `format(self: &Self, w: dyn io.Writer) io.IoError!void` by name and
   signature (10.3.1 rule 8, 10.3.2 rule 5), not for an interface declaration.
4. Release: 4.6-4.9.  Derived `deinit` calls `std.meta.release_value(T, x)` per linear field (4.9).
5. Ordering: `Str`/`String` ordering operators and `a.cmp(b)` return `std.mem.Order` (3).
6. `fmt` (`std.str.fmt`) is in the prelude (7.5).

#### 10.3.6 `select`

A `select` (7.4) behaves exactly as the following calls of `std.sync`'s package-private `Select` and `SelectArm(T)`,
checked and borrow-checked as if written out (std's doc comment on `Select` states the same sequence).  Let the
*channels* of the `select` be the distinct channel expressions of its arms, compared by their source text with white
space removed, numbered from 0 in the order each is first written; an operation arm (`recv`/`send`) and the `closed()`
arm on one channel share its number.  `n` is the number of channels.

1. Each channel expression is evaluated once: `a_k = c_k.select_arm()` for k = 0 .. n-1.  `select_arm()` is a method
   of `Sender`, `Receiver`, `Consumer`, `Tx`, `Rx`, `Cancel` and `Watcher` (the last returns a `WatchArm` with the
   same methods).
2. `var s = a_0.select(n, biased)`, `biased` the literal `true` for `select biased`; it is `Select.init(n, biased,
   seed)` with `seed` the first channel's traffic count.  Then `a_k.mix_into(&mut s)` for k = 1 .. n-1.
3. A timer arm: `s.timer_after(d)` for `after(d)`, `s.timer_at(t)` for `at(t)`; its argument is evaluated once,
   here.
4. Then a loop.  Each round: `let k = s.turn()`.
   - `k < n`, receive arm on channel k: `match a_k.recv(&mut s) { Ok(PAT) => <recv body>, Err(.Closed) => <closed()
     body>, Err(_) => {} }`.
   - `k < n`, send arm `c.send(v)`: `match a_k.send(v, &mut s) { Ok(_) => <send body>, Err((.Closed, back)) => { v =
     back; <closed() body> }, Err((_, back)) => v = back }` (the variable `v` owns the value again in every arm but
     the send arm, 7.4).
   - `k < n`, a lone `closed()` arm: `if a_k.closed(&mut s) { <body> }`.
   - `k == n`: the `else` body if there is one; else, with a timer, `if s.timed_out() { <timer body> }`; else
     nothing.
   - otherwise the loop runs another round.
   Running a body ends the loop; the `select`'s value is the body's.  `break`, `continue`, `return` and `?` in a body
   act on what surrounds the `select` (7.4).
5. `turn()`'s contract, which makes 7.4's semantics: the first pass returns every arm once, in a random order
   (written order when `biased`), while the arms only try (`try_take`, a non-waiting send); after it, `n` (so an
   `else` arm runs only when no arm could go at once); a second pass returns every arm again while the arms list a
   waiter on their channels instead; then it parks the fiber or blocks the thread until a waker chooses an arm or
   the deadline passes, takes every waiter out, and returns the chosen arm (whose attempt then succeeds, or a new
   round starts) or `n` (timer due).  So no waiter is listed while a body runs and no cleanup call follows.
6. The arms and `s` are hidden locals of the enclosing function's frame (no heap); they hold one another's
   addresses, so they stay in place for the whole `select` (implementation-defined until now).

**Example.**  `select { let x = rx.recv() => f(x), rx.closed() => g(), tx.send(v) => h(), tx.closed() => i(),
after(d) => j() }` makes these calls:

1. `a0 = rx.select_arm()`; 2. `a1 = tx.select_arm()`; 3. `s = a0.select(2, false)`; 4. `a1.mix_into(&mut s)`;
5. `s.timer_after(d)`; 6. `k = s.turn()`; 7. if `k == 0`: `a0.recv(&mut s)`: `Ok(x)` runs `f(x)` and ends,
`Err(Closed)` runs `g()` and ends, else go to 6; 8. if `k == 1`: `a1.send(v, &mut s)`: `Ok` runs `h()`,
`Err((Closed, v'))` sets `v = v'` and runs `i()`, else `v = v'` and go to 6; 9. if `k == 2`: `s.timed_out()`: true
runs `j()`, else go to 6.

#### 10.3.7 Thread and fiber spawning

1. `@thread_spawn(KIND, STACK, F)` is a std-only attribute (I0002 elsewhere) on a function: `KIND` is `thread`,
   `scoped` or `fiber`, `STACK` names a `comptime` parameter, `F` the (run-time) closure parameter; a malformed one is
   T0001.
2. At each call the closure argument is checked (C0005 with the reason): it is a closure; for `thread` and `scoped`
   it takes no parameters, every capture is `Send`, its result is `Send`, holds no reference and is not `never`;
   `thread` holds no loan at all; `scoped` holds loans only of `Sync` owners (shared) or `Send` owners (`&mut`),
   kept by the returned handle or the scope; a `scoped` function whose closure type parameter is `comptime F:
   fn(..)` (the `Pool` calls, run by many threads) needs `Sync` captures and no `&mut` capture; `fiber` has no
   `Send` check, needs the stack in 32 KiB .. 1 GiB, and a result that holds no reference and is not `never`.
3. When `STACK`'s argument is an integer, the closure's call is a run-time root (5.5) and P0202 checks it: the
   closure's deepest path, plus a fixed allowance for the entry frames (the trampoline and the frame holding the
   closure) and a reserve, must fit `STACK`; for a fiber, `STACK` less the fiber's record (16 KiB, std's
   `FIBER_RESERVE`).  `STACK` must be known at compile time (C0003 at the argument otherwise).  A function that
   forwards to a sized spawn names its closure's type as `STACK` and is checked at the forwarded call
   (implementation-defined until now).
4. The compiler generates no thread code: std starts each thread in the one function marked `@thread_start`
   (an `extern "c"` function, std-only), which is exempt from the 64 KiB C-caller stack rule and counted as the
   trampoline frame of rule 3; it sets the thread's `@recursive` limit by calling `thread.set_stack_low(lo)`, which
   stores `lo` + 64 KiB.
5. A C-ABI `@export` function entered on a thread whose `@recursive` limit is 0 (a thread std did not start) sets
   it to its stack pointer − 64 KiB first (implementation-defined until now).

#### 10.3.8 The fiber context

1. The layout of std's `Context` and what `fiber.switch` saves, restores and does on a fresh start are in 10.1,
   `fiber`.  std writes `sp`, `fresh`, `run`, `arg` and `limit` before the first switch to a context; the switch
   writes `sp` and clears `fresh`, and nothing else in the context.
2. The fresh start calls `run(arg)` on the new stack with the return address and frame pointer zero, after storing 0
   in `fresh`, setting the thread's `@recursive` limit to `limit` and every `@recursive` activation count to 0
   (implementation-defined until now).  `run` never returns: a fiber ends by switching away for the last time.
3. Around a switch the running stack's `@recursive` limit and activation counts are saved and restored, so each
   stack keeps its own.  A fiber never changes thread, so the thread pointer and thread-locals are not part of a
   context.
4. std's fiber stacks are laid out as `std.fiber` states: a guard page, then `stack_size - FIBER_RESERVE` bytes of
   stack (whose bottom is `limit`), then the 16 KiB fiber record at the top, where a fresh `sp` points.  Only the
   record's size enters `P0202` (10.3.7 rule 3).
#### 10.3.9 Thread-local storage the compiler uses

1. Per thread, zero at thread start, local-exec in static builds (8.3), invisible to Charmi code except through the
   two intrinsics named and, for the start-up module (10.3.1 rule 11), `rt.stack_low`:

   | Word | What | Set by |
   |---|---|---|
   | stack limit | the lowest stack pointer `@recursive` code may run at | start-up (10.3.1 rule 3), `thread.set_stack_low`, a fiber's start, a switch, a foreign C entry |
   | one activation count per `@recursive` function | its live activations on this stack | its prologue / returns; 0 at a fiber's start |
   | the fiber slot | `fiber.tls_slot()` returns its address (`*mut usize`): the thread's scheduler | `std.fiber` |
   | the heap stripe | `heap.tls_stripe()` returns its address: the thread's Gpa stripe + 1 | `std.heap` |

   The first two exist only in a program with an `@recursive` function.
2. A `@recursive(max_depth = N)` call is refused (`error.StackExhausted`) when the count is already `N` or the
   stack pointer is below the limit.

#### 10.3.10 Comptime-native functions

1. The comptime evaluator may run a std function as host code instead of interpreting its body, when the result is the
   same (rule 2).  The first implementation does so for `std.math.float`'s transcendental and libm functions (`exp`,
   `exp2`, `expm1`, `ln`, `ln1p`, `log2`, `log10`, `cbrt`, `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `sinh`,
   `cosh`, `tanh`, `pow`, `hypot`, `atan2`, `fmod`, `remainder`, `ldexp`, their `_f32` twins and
   `asinh_f32`/`acosh_f32`/`atanh_f32`); `std.compress.inflate` (`decompress`, `decompress_format`),
   `std.compress.gzip.decompress`, `std.compress.zlib.decompress`; `std.hash.crc32.crc32` / `crc32_update`;
   `std.mem.find_bytes`; `std.json.parse_into` (behind `parse_const`); and helpers of `std.compress.zip`.
2. This is unobservable: a native run gives the same value, the same error value, and the same failures (an
   argument the native path cannot take, an output above 256 MiB or an allocation failure falls back to the
   interpreted body, which then decides).  Float results are bit-identical to run time because both use the same
   LLVM-libc code (6.1).  Comptime has no step quota (6.1), so speed is the only difference.
3. The set may grow or shrink freely; the interpreted std body stays the reference.

### 10.4 Layout and ABI facts std depends on

Sizes and alignments are observable through `T.size` and `T.align` (3.2), so they are part of the language where
this section states them.  Field offsets of a type that is not `@repr(c)` are not (3, "Structs"; 7.2): the compiler
may reorder fields, and nothing in std or a program may depend on their order.  The size of such a struct, and
of a closure value, is observable, and is that of its fields placed by alignment, largest first, fields of equal
alignment in the order declared (observed).

| Type | Representation |
|---|---|
| `bool` | 1 byte, `0` or `1`; any other byte read through a raw pointer is undefined behaviour |
| `void`, `struct {}`, `[0]T`, a closure capturing nothing | 0 bytes (`[0]T` keeps `T`'s alignment) |
| `u128` / `i128` | 16 bytes, aligned 16 |
| `[N]T` | `N` elements, no padding between them; `T`'s alignment |
| `[]T`, `[]mut T` | two words: the pointer to the first element, then the length as a `usize` (16 bytes, aligned 8, on every target: on wasm32 the 4-byte pointer is followed by padding) |
| `&T`, `&mut T`, `*T`, `*mut T` | one pointer (8 bytes; 4 on wasm32) |
| `fn(..) R`, `extern "c" fn(..) R` | one code pointer |
| a closure value | its captures only, as an anonymous struct (each closure literal has its own type; the code is not stored in the value): a closure capturing one `i32` is 4 bytes |
| `dyn I`, `dyn &I` | two pointers: the value, then the method table (16 bytes on a 64-bit target) |
| `linear dyn I` | three parts: the value's box pointer, the `Allocator` that owns the box, the table (40 bytes on a 64-bit target) |
| `Range(T, lo, hi)`, `distinct T` | `T`'s representation |
| `Vector(N, T)` | LLVM's `<N x T>`: `N` times `T`'s size, aligned to its size (16 bytes for `Vector(4, f32)`); a `bool` vector is a bit mask of `N` bits (`Vector(8, bool)` is 1 byte) |
| `struct` | fields in an order the compiler chooses, each at its alignment; size rounded up to the largest alignment |
| `@repr(c)` / `@repr(c, packed)` struct, `union` | 10.2 "`@repr`" |
| tuple, the several values of one enum payload | its elements in the order written, each at its alignment, padded as C pads a struct (observed) |

**Enums.**  An enum is its tag followed by a payload area: the tag is the smallest unsigned integer that numbers its
variants (3, "Enums"), or the declared `enum(T)`; the payload area starts at the largest payload alignment and is as
large as the largest payload; the size is rounded up to the enum's alignment (`enum { A, B(u64), C(u8) }` is 16
bytes, aligned 8).  The tag stores the variant's index in declaration order (0 for the first variant), also for an
`enum(T)` with numbered variants; a `@repr(c) enum(T)` without payloads is the discriminant as a `T` and nothing
else (7.2).

**Options and results.**  `?T` is the enum `{ Some(T), None }` and `E!T` the enum `{ Ok(T), Err(E) }`, in that
order: `Some` and `Ok` have index 0 (`@tag_of(&x)` is 0), `None` and `Err` index 1.  So `?u64` is 16 bytes, `?u8` 2,
`?void` 1, `?bool` 2, `?[]u8` 24, `E!void` with a one-byte `E` 2.  An inferred error set (`!T`, 5.1) is an enum
without payloads of the error names that reach it; the order of its variants is the compiler's
choice.  The niche types store `None` in the payload instead of a tag and have the payload's size: `?&T`,
`?&mut T`, `?*T`, `?*mut T` and `?extern "c" fn(..)` store `None` as the null pointer (8 bytes), and `?D` of a
`distinct(.niche = v)` type stores it as `v` (3, "Niches").  No other type has a niche: `?fn(..)` (16 bytes), `?bool`,
`?` of an enum, a struct, a slice, a `Box`, a closure or another option store their own tag.  std relies on the null
niche of `?*T` and `?extern "c" fn` across C calls (a C function returning a nullable pointer, a C callback slot
that may be empty).

**std's own types.**  `Str`, `String`, `List(T)`, `Map`, `Allocator` (a `dyn &RawAllocator` and a depth byte, 24
bytes), `Box(T)` (a pointer and its `Allocator`, 32 bytes) and `Env` are ordinary std structs: their layout follows
from their std definitions by the rules above, and the compiler relies on none of their fields except as 10.3 names.

**String literals.**  A string literal's bytes are read-only static data and are not followed by a NUL byte: std
writes `"wb\x00"` where C needs a terminated string.  Writing through a pointer into one is undefined behaviour.

**Calling conventions.**  Between Charmi functions the convention is the compiler's (7.2) and nothing observes it:
`@bit_cast` refuses `fn` values, closures and `dyn` views, and C never calls a Charmi `fn` value.  The C convention
applies exactly where C is on one side: `extern "c"` declarations, `extern "c" fn` definitions (std's C entries: the
thread trampoline, callbacks it hands to C libraries), `@export` functions, and values of type `extern "c" fn(..)`.
There, `bool` is C's `_Bool`, a `@repr(c)` enum its tag integer, `usize` / `isize` are `size_t` / `ssize_t` (on wasm32
an argument saturates and a result is extended, 8.3), `?*T` and `?extern "c" fn` a nullable pointer, and a `@repr(c)`
aggregate is passed as the target's C ABI passes that C type.  The method table of a `dyn` view, its slot order and
the closure calling convention are the compiler's (no std code reads them).

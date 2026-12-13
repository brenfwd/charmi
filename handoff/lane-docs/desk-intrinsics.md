# 10.x Intrinsics

(Draft for docs/spec/10-compiler-and-standard-library.md.  Source tags: `[probe NAME]` is an observable test
under `probes-desk/NAME.charmi` run against the current charmc; `[std doc PATH:LINE]` is std's own doc comment or
test at that declaration; `[impl]` is defined only by the current implementation.  Sentences marked
*(implementation-defined until now)* are `[impl]` facts this draft recommends keeping.)

## 10.x.1 Declaring an intrinsic

An intrinsic is a body-less, module-level function declaration of the standard library carrying
`@intrinsic("NS.NAME")`.  A call of it is an operation the compiler provides.

- `@intrinsic` takes exactly one string literal, the intrinsic's name.  A name the compiler does not know is
  `T0001` (*implementation-defined until now*).
- Only std may declare one: `@intrinsic` anywhere else is `I0002` ("reserved for the standard library"), for
  known and unknown names alike [probe intr_user_decl, intr_user_unknown].  User code reaches intrinsics only
  through std's wrappers.
- The declaration has no body and is not a member of a type; otherwise `I0002` (*implementation-defined until
  now*).
- One name may be declared in any number of std modules; every declaration denotes the same operation and, for
  the state intrinsics, the same storage [probe intr_sp_rt].
- The declaration's `unsafe` must match the intrinsic's (column U below), its parameters must match the
  intrinsic's in number, name and `comptime`-ness; a mismatch is `T0001` at the declaration ("the intrinsic `X`
  is declared ...") (*implementation-defined until now*).  The parameters named `T`, `order`, `fail` and `name`
  are `comptime`.
- A call of an `unsafe` intrinsic outside an `unsafe` block or function is `F0001`; a wrong argument count is
  `T0101`.  An intrinsic is not a function value: naming it other than in a call is `I0002`
  (*implementation-defined until now*).
- **Result types the compiler supplies.**  The declared result of `meta.build` and `meta.build_variant` (`void`)
  and of `meta.annotation.of_type` / `of_field` (`?void`) is a placeholder; a call has the type given in their
  rows.  For `math.*` the result is computed (`u32` for the counts, `T` otherwise) whatever is declared; for
  `float.*` the declared parameter and result types must be one float type, else `T0001`.
- **`anytype`** is accepted only as a parameter type of an intrinsic declaration (`meta.lit`, `meta.ast.lit`,
  `meta.fmt`, `meta.build`, `meta.build_variant`) and means "any compile-time value" there.
- **Compile time.**  Column CT says what the comptime interpreter does.  "C0003" means a call evaluated at
  compile time is `C0003` "`NAME` is a run-time operation; it cannot be evaluated at compile time"
  [probe intr_cpu_has_ct, intr_sp_ct].  "const" means the call is a compile-time constant everywhere (usable in
  `comptime if`, folded in run-time code).  "ct-only" means the call is evaluated at compile time wherever it is
  written; its arguments must be compile-time values (`C0003` otherwise) [probe intr_meta_e4].
- **Target features.**  `@target_features("...")` is allowed on a declaration only for `x86.*` and `aarch64.*`
  (`T0703` otherwise) (*implementation-defined until now*).  Calling one from code not compiled with its features
  is `T1006`, also for an instruction of another architecture unless the call is under an `if arch.cpu_has(..)` /
  `comptime if target.has_feature(..)` that excludes it [std doc std/arch/x86.charmi:3, probe intr_misc].

Std declares 97 names (121 declarations).  Signatures below are as std declares them; "Declared at" lists every
declaration.

## 10.x.2 `arch`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `arch.cpu_has` | `fn(comptime name: []u8) bool` | | C0003 | std/arch.charmi:26 |

- Whether the CPU running the program has feature `name` (LLVM's spelling).  The start-up detects the features
  once, before any thread runs [std doc std/arch.charmi:4].
- A name no supported architecture knows is `T1007` (as `target.has_feature`).  A feature of another
  architecture is the constant `false` (an `if` on it compiles only its `else`); a feature the build or the
  enclosing `@target_features` function already assumes is the constant `true`; otherwise it is a run-time test
  [std doc std/arch.charmi:22, probe intr_target].
- At compile time it is `C0003`, even for a feature that would fold [probe intr_cpu_has_ct].

## 10.x.3 `atomic`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `atomic.load` | `fn(comptime T: type, p: *mut T, comptime order: u8) T` | U | eval | std/sys.charmi:267, std/testing.charmi:1333 |
| `atomic.store` | `fn(comptime T: type, p: *mut T, v: T, comptime order: u8) void` | U | eval | std/sys.charmi:271, std/testing.charmi:1338 |
| `atomic.swap` | `fn(comptime T: type, p: *mut T, v: T, comptime order: u8) T` | U | eval | std/sys.charmi:275 |
| `atomic.cmpxchg` | `fn(comptime T: type, p: *mut T, expected: T, new: T, comptime order: u8, comptime fail: u8) T` | U | eval | std/sys.charmi:281 |
| `atomic.cmpxchg_weak` | as `cmpxchg` | U | eval | std/sys.charmi:293 |
| `atomic.add`, `.sub`, `.and`, `.or`, `.xor`, `.max`, `.min` | `fn(comptime T: type, p: *mut T, v: T, comptime order: u8) T` | U | eval | std/sys.charmi:304-330 |
| `atomic.fence` | `fn(comptime order: u8) void` | | no-op | std/sys.charmi:333 |

- **T.**  An integer of at most 64 bits, `bool`, or a non-nullable raw pointer; any other `T` (`u128`, `f64`, ...)
  is `T0001` "takes an integer of up to 64 bits, `bool` or a raw pointer" [probe intr_sp_types].  `add`, `sub`,
  `max` and `min` require an integer `T` (`T0001`) (*implementation-defined until now*).
- **Orderings.**  `order` and `fail` are compile-time `u8`: 0 Relaxed, 1 Acquire, 2 Release, 3 AcqRel,
  4 SeqCst.  A constant of 5 or more is `T0001` "`order` is an ordering from 0 to 4"; a value not known at
  compile time is `C0003` [probe intr_sp_order, intr_sp_order2].
- **Valid combinations** are those of C++/LLVM: a load is not Release or AcqRel; a store is not Acquire or
  AcqRel; a failure order is not Release or AcqRel.  A failure order stronger than the success order is
  accepted [probe intr_ord_acas_u32__p__1__2__0__4_].  The intrinsics do not diagnose an invalid combination
  themselves: it surfaces as the backend failure `F0201` [probe intr_ord_aload_u32__p__2__, intr_sp_store,
  intr_ord_acas_u32__p__1__2__0__2_] (see Judgements).  std.sync's wrappers reject them first with `C0005`
  (`std.sync.Ordering`; a load is never Release/AcqRel, a store never Acquire/AcqRel, `fence(.Relaxed)` is an
  error, the failure order is the success order without its release part) [probe intr_atomic_bad, std doc
  std/sync.charmi:331].
- **Semantics.**  Every operation is one indivisible access of the `T` at `p`, which is aligned to `T.size`
  (undefined behaviour otherwise) and accessed only atomically by every thread [std doc std/sys.charmi:262].
  `load` returns the value; `store` writes `v`; `swap`, `add`, `sub`, `and`, `or`, `xor`, `max`, `min` write the
  combined value and return the value before; `add`/`sub` wrap modulo 2^bits [probe intr_atomic: `i8` −5 + 127
  wraps to −126]; `max`/`min` compare signed for a signed `T`, unsigned otherwise [probe intr_atomic].  `and`,
  `or`, `xor` and `swap` also take `bool`.  `cmpxchg` writes `new` iff the value equals `expected` and returns
  the value before (success is "returned == expected"; there is no success flag) [std doc std/sys.charmi:271
  (before edit), probe intr_atomic].  `cmpxchg_weak` may in addition fail spuriously [std doc
  std/sync.charmi:470].  `fence(order)` is a memory fence; order 0 emits nothing.  `fence` is safe.
- **Compile time.**  On a pointer known at compile time each operation acts as the plain read/write it
  describes, orders ignored; `cmpxchg_weak` never fails spuriously there [probe intr_atomic: `ct=5009` equals
  the run-time result].  A pointer not known at compile time is `C0003` (*implementation-defined until now*).

## 10.x.4 `bench`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `bench.state` | `fn() *mut u8` | | C0003 | std/bench.charmi:19 |
| `bench.keep_addr` | `fn(p: *mut u8) void` | | C0003 | std/bench.charmi:24 |

- `bench.state` is the address of 1024 bytes, aligned to 16, zero-initialised at program start, one per
  process (not per thread), private to std [std doc std/bench.charmi:17, probe intr_sp_rt: 16-aligned].
- `bench.keep_addr(p)` does nothing, but the optimizer must assume it read `p` and read and wrote any memory
  (an empty `asm` with a memory clobber) [std doc std/bench.charmi:21].  It may not be removed.

## 10.x.5 `build`

All are compile-time constants about the build (CT: const), except `emit` and the `gen_*` operations, which act
at compile time.  None is `unsafe`.

| Name | Signature | Declared at |
|---|---|---|
| `build.feature` | `fn(comptime name: []u8) bool` | std/build.charmi:28 |
| `build.package_name` | `fn() []u8` | std/build.charmi:33 |
| `build.program_name` | `fn() []u8` | std/build.charmi:39 |
| `build.package_version` | `fn() []u8` | std/build.charmi:43 |
| `build.emit` | `fn(comptime path: []u8, comptime bytes: []u8) void` | std/build.charmi:59 |
| `build.option` | `fn(comptime T: type, comptime name: []u8) T` | std/build.charmi:63 |
| `build.profile` | `fn() u8` | std/build.charmi:71 |
| `build.gen_write` | `fn(name: []u8, data: []u8) void` | std/build/gen.charmi:48 |
| `build.gen_read` | `fn(name: []u8) []u8` | std/build/gen.charmi:62 |
| `build.gen_fetched` | `fn(name: []u8) []u8` | std/build/gen.charmi:67 |

Every answer is about the package whose code makes the call [std doc std/build.charmi:15].

- `feature(name)`: whether `name` of the calling package's charmi.toml `[features]` is on: its `default` list
  unless `--no-default-features`, plus `--features A,B`, or all with `--all-features`.  A name the package does
  not declare is `K0002` naming the declared ones; outside a package every name is `K0002` ("this file is not
  in a package") [probe intr_pkg, intr_build_feat].
- `package_name()` / `package_version()`: the calling package's `[package] name` / `version`; "" outside a
  package or without a version [probe intr_pkg, intr_target].  (std's doc said `main` outside a package; the
  observed answer is "", and the doc now says so.)
- `program_name()`: the root package's `[package] name` (or the `--bin NAME` being built), also when called
  from a library; "" outside a package [std doc std/build.charmi:36, probe intr_pkg].
- `option(T, name)`: the calling package's `[options]` entry `name`: its default, or the `--option NAME=VALUE`
  (`PKG/NAME=VALUE`) given [std doc std/build.charmi:62, probe intr_pkg: `--option max_players=7`].  Errors are
  `K0003` (*implementation-defined until now*).
- `profile()`: 0 at `-O0`, 1 at `-O1`/`-O2`/`-O3`, 2 at `-Os`; std maps it to `Profile.Debug/Release/Size`
  [std doc std/build.charmi:66, probe intr_pkg: dev → Debug, `-Os` → Size, `-O2` → Release].
- `emit(path, bytes)`: records the artifact `path` with `bytes` where the call is checked (once per generic
  instance, once per round of a `comptime` loop); `charmi build --emit-artifacts` writes it below
  `target/<profile>/artifacts/`, otherwise nothing is written.  A path that is not relative `/`-separated names
  of `[A-Za-z0-9_.+@-]` not starting with `.`, or other bytes for a path already emitted, is `K0205` [std doc
  std/build.charmi:46, probe intr_emit_bad].
- `gen_write(name, data)` records an output file `name` (a file name, not a path) of the running
  `[[build.generate]]` generator; the name `!error` reports the generator's failure with `data` as message.  A
  bad name is `K0203` (*implementation-defined until now*).  `gen_read(name)` returns the bytes of the package
  file `name` (relative to charmi.toml) and `gen_fetched(name)` those of the declared `[[build.fetch]]` input
  `name`; both record the file as an input of the generator [std doc std/build/gen.charmi:47-68].  Outside a
  running generator, `gen_write` does nothing, at compile time and at run time [probe intr_gen_ct,
  intr_gen_rt] (see Judgements).

## 10.x.6 `crypto`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `crypto.secure_zero` | `fn(buf: []mut u8) void` | | C0003 | std/crypto/ct.charmi:24, std/heap.charmi:213 |

- Sets every byte of `buf` to 0 with volatile stores: the write is never removed as dead, even when `buf` is
  freed or goes out of scope right after [std doc std/crypto/ct.charmi:15].

## 10.x.7 `fiber`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `fiber.switch` | `fn(from: *mut u8, to: *mut u8) void` | U | C0003 | std/fiber.charmi:239 |
| `fiber.tls_slot` | `fn() *mut usize` | | C0003 | std/fiber.charmi:244, std/sync/wait.charmi:14 |

**Context.**  `from` and `to` point to std's `Context` (std/fiber.charmi, `@repr(c)`), five 8-byte words:

| Offset | Field | Meaning to `fiber.switch` |
|---|---|---|
| 0 | `sp` | the saved stack pointer; for a fresh context the initial stack pointer (16-aligned) |
| 8 | `fresh` | non-zero until the context first runs |
| 16 | `run` | `fn(*mut u8) never`, called on a fresh start |
| 24 | `arg` | `run`'s argument |
| 32 | `limit` | the stack's `@recursive` limit, installed on a fresh start |

**`fiber.switch(from, to)`** saves the current execution state, stores the stack pointer into `from.sp`, and
transfers control to `to` [std doc std/fiber.charmi:230]:

- If `to.fresh` is non-zero: `to.fresh` becomes 0, the thread's `@recursive` stack limit becomes `to.limit`, the
  `@recursive` activation counts start at 0, and `to.run(to.arg)` is called with the stack pointer at `to.sp`.
  The frame-pointer and return-address registers are 0 there, so a backtrace ends at `run`.  `run` never returns
  (*implementation-defined until now*).
- Otherwise execution resumes where `to` last switched away: the registers saved then are restored and that
  `fiber.switch` call returns.
- The `@recursive` stack limit and the activation counts of the stack switched away from are restored when it is
  resumed [std doc std/fiber.charmi:233].
- Saved and restored per architecture (on the stack being left, below the value stored in `from.sp`; the layout
  there is private to the intrinsic) (*implementation-defined until now*):

| Target | Saved / restored | Not saved |
|---|---|---|
| x86-64 | `rbx`, `rbp`, `r12`-`r15`, the stack pointer, MXCSR, the x87 control word | all caller-saved registers (`xmm*` included), segment / TLS registers |
| aarch64 | `x19`-`x28`, `x29` (fp), `x30` (lr), the low 64 bits of `v8`-`v15` (`d8`-`d15`), the stack pointer | caller-saved registers, `x18`, FPCR, FPSR |
| wasm32 | not available: a program that uses `std.fiber` on a wasm/WASI target is `F0204` "`std.fiber` is not available on `<triple>`" | |

- Undefined behaviour: `to` neither fresh nor saved by a `switch` whose stack is still mapped, a fresh `sp` not
  16-aligned, or another stack in use on the thread [std doc std/fiber.charmi:234 (SAFETY)].

**`fiber.tls_slot()`** is the address of one thread-local word, 0 when a thread starts, the same word for every
declaration, and distinct from `heap.tls_stripe` [std doc std/fiber.charmi:239 (before edit), probe
intr_sp_rt: two declarations give one address, unlike `heap.tls_stripe`].  std keeps the thread's scheduler
there.  At compile time `fiber.*` is `C0003` [probe intr_sp_fiber_ct].

## 10.x.8 `float`

Each name has an `f64` and an `f32` declaration (`NAME` and `NAME_f32`) in std/math/float.charmi; none is
`unsafe`; all are evaluated exactly at compile time, rounding once to the declared width.  Operations are IEEE
754-2019, with no fast-math relaxation.

| Name | f64 / f32 declared at | Result |
|---|---|---|
| `float.sqrt` | 46 / 49 | √x; NaN for x < 0 or NaN; `sqrt(±0) = ±0`, `sqrt(+inf) = +inf` |
| `float.fma` | 53 / 56 | `x*y + z` rounded once (the f32 form never rounds through f64) |
| `float.floor` | 60 / 63 | largest integer value ≤ x; ±0, ±inf, NaN unchanged |
| `float.ceil` | 67 / 70 | smallest integer value ≥ x; `ceil(-0.5) = -0.0` |
| `float.trunc` | 74 / 77 | x rounded toward zero; a zero result keeps x's sign |
| `float.round` | 81 / 84 | nearest integer value, ties away from zero (`round(2.5) = 3`, `round(-2.5) = -3`) |
| `float.round_even` | 88 / 91 | nearest integer value, ties to even (`round_even(2.5) = 2`) |
| `float.abs` | 95 / 98 | x with the sign bit cleared, NaN included |
| `float.copysign` | 102 / 105 | x's magnitude with y's sign bit |
| `float.minimum` | 111 / 114 | IEEE `minimum`: NaN if either is NaN; `-0.0 < +0.0` |
| `float.maximum` | 118 / 121 | IEEE `maximum`: NaN if either is NaN; `-0.0 < +0.0` |

Sources: [std doc std/math/float.charmi:45-121] for every row; [probe intr_float] for `sqrt(-1)`, `minimum(0,
-0) = -0`, `maximum(-0, 0) = +0`, `minimum(1, NaN) = NaN`, round/round_even ties, `floor(-0.5) = -1`,
`ceil(-0.5) = -0`, `trunc(-1.7) = -1`, `copysign(3, -0) = -3`, `abs(-NaN)` positive, `fma_f32`, each at
compile time and at run time with equal results.  The sign and payload of a NaN result are not specified: a
compile-time `sqrt(-1)` is `0x7ff8000000000000`, the x86-64 run-time one `0xfff8000000000000` [probe intr_float].

## 10.x.9 `heap`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `heap.process_state` | `fn() *mut u8` | | C0003 | std/heap/gpa.charmi:988, std/sys.charmi:246, std/testing.charmi:1328, std/io.charmi:267, std/rpc/scope.charmi:467, std/rpc/observe.charmi:25, std/db/sqlite/handles.charmi:28 |
| `heap.c_state` | `fn() *mut u8` | | C0003 | std/heap/cmalloc.charmi:28 |
| `heap.tls_stripe` | `fn() *mut usize` | | C0003 | std/heap/gpa.charmi:303 |
| `heap.leak_checked` | `fn() bool` | | const | std/heap/gpa.charmi:993 |
| `heap.c_free` | `fn(p: *mut u8, size: usize) void` | U | C0003 | std/heap/gpa.charmi:999 |
| `heap.c_max_align` | `fn() usize` | | C0003 | std/heap/gpa.charmi:1004 |

| Storage | Size | Align | Initial | Lifetime / sharing |
|---|---|---|---|---|
| `heap.process_state` | 16384 bytes | 16 | zero | one per process, every declaration the same address |
| `heap.c_state` | 4096 bytes | 16 | zero | one per process, distinct from `process_state` |
| `heap.tls_stripe` | one `usize` | 8 | 0 at thread start | one per thread, distinct from `fiber.tls_slot` |

[std doc std/heap/gpa.charmi:983 (16 KiB, 16, zero), std/heap/cmalloc.charmi:26, std/heap/gpa.charmi:300;
probe intr_sp_rt: same address from two declarations, both 16-aligned].  None of the storage is visible to user
code except through std.  The byte layout inside `process_state` is std's own business (std/sys.charmi:244).

- `leak_checked()`: whether the build checks leaks (`--leak-check`, `--leak-check=all`, a profile's
  `leak-check`), a compile-time constant [std doc std/heap/gpa.charmi:990, probe intr_sp_leak: `true` with
  `--leak-check`, `false` without].
- `c_free(p, size)`: the C library's `free_sized(p, size)` when the target's <stdlib.h> declares it, else
  `free(p)` [std doc std/heap/gpa.charmi:993 (before edit)].  `p` is a live block of `malloc(size)` (undefined
  behaviour otherwise).
- `c_max_align()`: the alignment the target's C `malloc` guarantees, `_Alignof(max_align_t)` [std doc
  std/heap/gpa.charmi:1000 (before edit), probe intr_sp_rt: 16 on x86-64 Linux].  The current implementation
  answers 16 on every target (*implementation-defined until now*).

## 10.x.10 `hint`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `hint.likely` | `fn(c: bool) bool` | | identity | std/hint.charmi:12 |
| `hint.unlikely` | `fn(c: bool) bool` | | identity | std/hint.charmi:16 |
| `hint.assume` | `fn(c: bool) void` | U | `C0004` if false | std/hint.charmi:21 |
| `hint.unreachable` | `fn() never` | U | `C0004` if reached | std/hint.charmi:27 |
| `hint.prefetch_at` | `fn(p: *u8, offset: usize, comptime write: bool, comptime locality: u32) void` | | no-op | std/hint.charmi:33 |

- `likely(c)` / `unlikely(c)` return `c` and tell the optimizer which value is usual; they change no result
  [std doc std/hint.charmi:3, probe intr_unreach_ct (run-time values)].
- `assume(c)`: undefined behaviour when `c` is false; at compile time a false `c` is `C0004` "`hint.assume` was
  given `false` at compile time" [std doc std/hint.charmi:19, probe intr_hint_ct].
- `unreachable()`: undefined behaviour when reached; at compile time reaching it is `C0004` [std doc
  std/hint.charmi:25, probe intr_unreach_ct].
- `prefetch_at(p, offset, write, locality)`: a data-cache prefetch of the byte at `p + offset` for reading or
  (`write`) writing, with temporal `locality` 0 (none) to 3 (keep in every cache).  It never faults, whatever the
  address, and changes no result [std doc std/hint.charmi:34-37].  std's wrapper limits `locality` to 0..3 by its
  type; the intrinsic does not check it (*implementation-defined until now*).

## 10.x.11 `math`

| Name | Signature | Result | Declared at |
|---|---|---|---|
| `math.count_ones` | `fn(comptime T: type, x: T) u32` | ones in x's two's-complement form | std/math.charmi:477 |
| `math.leading_zeros` | `fn(comptime T: type, x: T) u32` | leading zero bits; `T.BITS` for 0 | std/math.charmi:481 |
| `math.trailing_zeros` | `fn(comptime T: type, x: T) u32` | trailing zero bits; `T.BITS` for 0 | std/math.charmi:485 |
| `math.byte_swap` | `fn(comptime T: type, x: T) T` | bytes reversed (identity for 8 bits) | std/math.charmi:489 |
| `math.reverse_bits` | `fn(comptime T: type, x: T) T` | bits reversed | std/math.charmi:493 |
| `math.value_barrier` | `fn(comptime T: type, x: T) T` | x | std/ct.charmi:28 |

- `T` is an integer type of any width, signed or unsigned (`T0001` otherwise).  The bit counts never have an
  undefined case: zero gives `T.BITS` [std doc std/math.charmi:504, probe intr_bits: `leading_zeros(u32, 0) =
  32`, `trailing_zeros(u64, 0) = 64`, `u8` 8, `u128` 128, `count_ones(i8, -1) = 8`, `count_ones(i16, -1) = 16`,
  `byte_swap(u32, 0x11223344) = 0x44332211`, `reverse_bits(u8, 1) = 128`].  For a signed `T`, `byte_swap` and
  `reverse_bits` reinterpret the reversed bits as `T`.
- The counts are refused on a secret (`distinct(.secret)`) type (*implementation-defined until now*).
- All six are safe and evaluated exactly at compile time, with the run-time results [probe intr_bits].
- `value_barrier(T, x)` returns `x` and the optimizer may assume nothing about the result (an empty `asm` that
  passes the value through a register), so code selected by it stays branch-free; at compile time it is the
  identity [std doc std/ct.charmi:19, probe intr_misc: `ct.barrier(u32, 42) = 42` at compile time].  An unused
  result may be removed.

## 10.x.12 `mem`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `mem.leak` | `fn(comptime T: type, x: T) void` | U | no-op | std/mem.charmi:38 |
| `mem.uninit` | `fn(comptime T: type) T` | U | uninit value | std/mem.charmi:44 |
| `mem.copy` | `fn(comptime T: type, dst: *mut T, src: *T, n: usize) void` | U | eval | std/mem.charmi:50 |
| `mem.set` | `fn(dst: *mut u8, v: u8, n: usize) void` | U | eval | std/mem.charmi:55, std/heap/gpa.charmi:200, std/heap/cmalloc.charmi:32 |
| `mem.from_raw_parts` | `fn(comptime T: type, p: *T, n: usize) []T` | U | eval | std/mem.charmi:345 |
| `mem.from_raw_parts_mut` | `fn(comptime T: type, p: *mut T, n: usize) []mut T` | U | eval | std/mem.charmi:351 |

- `leak(T, x)` consumes `x` and runs nothing: no destructor, no release of what a linear `x` owns (spec 4.8)
  [std doc std/mem.charmi:35].
- `uninit(T)` is a `T` with unspecified contents; reading it before writing it is undefined behaviour [std doc
  std/mem.charmi:42].  At compile time the current implementation reads such a value as 0 rather than reporting
  it [probe intr_uninit_ct] (see Judgements).
- `copy(T, dst, src, n)` copies `n` elements (`n * T.size` bytes, `memcpy`); the ranges must not overlap and
  must be valid for `n` elements (undefined behaviour otherwise) [std doc std/mem.charmi:48 (before edit)].  `n =
  0` does nothing.  Evaluated at compile time on compile-time memory [probe intr_misc: same result at compile
  time and run time].
- `set(dst, v, n)` sets `n` bytes at `dst` to `v` (`memset`, not volatile: a dead one may be removed; use
  `crypto.secure_zero` for secrets) [std doc std/mem.charmi:53 (before edit), probe intr_misc].
- `from_raw_parts(T, p, n)` / `_mut` make the slice of `n` elements at `p` without any check; `p` must point to
  `n` initialised `T`s that stay live and unchanged (and, for `_mut`, unaliased) while the slice is used [std doc
  std/mem.charmi:342-349].  At compile time `n = 0` gives an empty slice and a slice leaving its object is
  `C0004` (*implementation-defined until now*).

## 10.x.13 `meta`

All are compile-time only (ct-only); none is `unsafe`.

| Name | Signature (std) | Real result | Declared at |
|---|---|---|---|
| `meta.lit` | `fn(comptime v: anytype) Tokens` | `Tokens` | std/meta.charmi:29 |
| `meta.ident` | `fn(comptime name: []u8) Token` | | std/meta.charmi:42 |
| `meta.ident_at` | `fn(comptime name: []u8, comptime like: Ast(.Expr)) Token` | | std/meta.charmi:46 |
| `meta.gensym` | `fn(comptime name: []u8) Token` | | std/meta.charmi:52 |
| `meta.concat` | `fn(comptime a: []u8, comptime b: []u8) []u8` | | std/meta/text.charmi:18 |
| `meta.fmt` | `fn(comptime f: []u8, comptime args: anytype) []u8` | | std/meta/text.charmi:31 |
| `meta.name` | `fn(comptime T: type) []u8` | | std/meta/text.charmi:37 |
| `meta.ast.lit` | `fn(comptime v: anytype) Ast(.Expr)` | | std/meta/ast.charmi:17 |
| `meta.ast.binary` | `fn(comptime op: []u8, comptime l: Ast(.Expr), comptime r: Ast(.Expr)) Ast(.Expr)` | | std/meta/ast.charmi:36 |
| `meta.ast.field` | `fn(comptime base: Ast(.Expr), comptime name: Token) Ast(.Expr)` | | std/meta/ast.charmi:41 |
| `meta.annotation.of_type` | `fn(comptime T: type, comptime A: type) ?void` | `?A` | std/meta/annotation.charmi:27 |
| `meta.annotation.of_field` | `fn(comptime T: type, comptime field: []u8, comptime A: type) ?void` | `?A` | std/meta/annotation.charmi:39 |
| `meta.build` | `fn(comptime P: type, make: anytype) void` | `P` | std/meta/build.charmi:22 |
| `meta.build_variant` | `fn(v: anytype, payload: anytype) void` | the enum `E` of row `v` | std/meta/build.charmi:44 |

- `lit(v)`: one literal token from a compile-time value: an integer in decimal keeping a typed suffix (`5u8`), a
  negative number as the group `( - 5 )`, a float as the shortest text that reads back as it, `true`/`false`, a
  `[]u8` as a string literal with escapes; the token's span is the call's.  A non-finite float, non-UTF-8 bytes
  or another kind of value is `M0004` [std doc std/meta.charmi:23, probe intr_meta_ok, intr_meta_e1].
  `ast.lit(v)` is `lit(v)` parsed as an expression [std doc std/meta/ast.charmi:15, probe intr_meta_ok].
- `ident(name)`: the identifier `name` with the hygiene context of the macro call being expanded (deliberate
  capture); `ident_at(name, like)` the same with `like`'s first token's context; `gensym(name)` with a fresh
  context of its own, shown as `name` in messages.  A name that is not `[A-Za-z_][A-Za-z0-9_]*` or is a keyword is
  `M0004` [std doc std/meta.charmi:38-52, probe intr_meta_e6, intr_meta_ok: `gensym("tmp")` prints `tmp`].
- `concat(a, b)`: `a` then `b`.  `fmt(f, args)`: `f` with each `{}` replaced by the next value of `args` (a
  tuple, one value, or `{}` for none); `{:spec}` as run-time `fmt` for integers and text (fill, align, `+`, `0`,
  width, `x X o b`); `{{`/`}}` are braces; a count mismatch, an unprintable value or an unknown spec is `C0101`.
  `name(T)`: `T`'s reflected name, not hidden by a member named `name`.  The three are evaluated at compile
  time wherever they are written, and their `[]u8` result may reach run time as a constant [std doc
  std/meta/text.charmi:3-38, probe intr_misc: `fmt("reg_{:02x} {} {}", (10, true, u8)) = "reg_0a true u8"`,
  `name(?[]u8) = "?[]u8"`; intr_meta_e3 (C0101), intr_meta_e4 (run-time argument: C0003)].
- `ast.binary(op, l, r)`: `l op r` for an operator of spec 2's binary table (`*` `/` `%` `*%` `+` `-` `+%` `-%`
  `<<` `>>` `&` `^` `|` `==` `!=` `<` `<=` `>` `>=` `and` `or` `??` `|>` `..`); other text is `M0004`.
  `ast.field(base, name)`: `base.name` for an identifier token or a decimal tuple index; another token is
  `M0004` [std doc std/meta/ast.charmi:34-42, probe intr_meta_e2, intr_meta_ok].
- `annotation.of_type(T, A)` / `of_field(T, field, A)`: the annotation of type `A` written on `T` / on its field
  (or variant) `field`, or `None`.  A `field` `T` does not have is `N0003`; an `A` not marked `@annotation` is
  `T0701` [std doc std/meta/annotation.charmi:26-39, probe intr_meta_ok, intr_meta_e7].
- `build(P, make)`: the struct (or tuple) literal of `P` whose field values are `make`'s body with its one
  `comptime` parameter bound to each `P.fields` row, expanded where the call is written (`?` and `return` in it
  leave the enclosing function).  `build_variant(v, payload)`: `E.V(payload)` (`E.V` with no payload) for the
  variant row `v`.  `P` not a struct or tuple, `make` not a closure written in place with one parameter, `v` not a
  variant row, or a missing/extra payload is `C0102` [std doc std/meta/build.charmi:1-43, probe intr_meta_ok,
  intr_meta_e5].  These two may appear in run-time code (they expand to a literal).
- In run-time code, a call of `lit`, `ast.*` whose result is not spliced by a macro is `I0002`, and of `ident`,
  `ident_at`, `gensym` is `C0003` ("makes a `Token`, which exists only at compile time") (*implementation-defined
  until now*).

## 10.x.14 `sys`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `sys.spawn_addchdir` | `fn(fa: *mut u8, path: *u8) i32` | U | C0003 | std/sys.charmi:232 |
| `sys.c_layout` | `fn() *usize` | | C0003 | std/sys.charmi:239 |
| `sys.errno_location` | `fn() *mut i32` | | C0003 | std/sys/errno_slot.charmi:12, std/rpc/scope.charmi:471 |

- `spawn_addchdir(fa, path)` calls the target's `posix_spawn_file_actions_addchdir` when its <spawn.h> declares
  it, else `posix_spawn_file_actions_addchdir_np` (macOS), and returns its result (0 or an error number)
  [std doc std/sys.charmi:226 (before edit)].  `fa` is an initialised file-actions object, `path`
  NUL-terminated.  Not available on WASI (*implementation-defined until now*).
- `c_layout()` points to six read-only words of the target's C layout: the byte offsets in `struct stat` of
  `st_mode`, `st_size`, `st_mtim.tv_sec`, `st_mtim.tv_nsec` (`st_mtimespec` on macOS), then
  `sizeof(pthread_mutex_t)`, `sizeof(pthread_cond_t)` [std doc std/sys.charmi:236 (before edit); probe
  intr_sp_rt: `16 48 72 80 24 24` on x86-64 Linux with LLVM-libc].  A target whose `struct stat` exceeds 256
  bytes or whose mutex/condition variable exceeds 64 bytes cannot be supported by std (see Judgements).
- `errno_location()` is the address of the calling thread's `errno`, valid for the thread's lifetime and unique
  per thread: a call of the C library's errno-address function as the target's <errno.h> defines `errno`
  (`__llvm_libc_errno` with LLVM-libc, `__error` on macOS) [std doc std/sys/errno_slot.charmi:1-6, std
  doc std/rpc/scope.charmi:502].
- When the target's C headers cannot answer one of these, a program that uses it fails to link with `F0103`
  (*implementation-defined until now*).

## 10.x.15 `target`

All are compile-time constants (CT: const), safe, resolved once from `--target`, `--cpu` and
`--target-features` [std doc std/target.charmi:4].

| Name | Signature | Value | Declared at |
|---|---|---|---|
| `target.arch` | `fn() TargetArch` | the architecture (`.X86_64`, `.Aarch64`, `.Wasm32`) | std/target.charmi:14 |
| `target.os` | `fn() TargetOs` | the OS (`linux`, `macos`, `windows`, `wasi`) | std/target.charmi:17 |
| `target.cpu` | `fn() []u8` | the CPU name, `generic` by default | std/target.charmi:20 |
| `target.is_static` | `fn() bool` | a static LLVM-libc executable (`--static`, `[build] static`, a `-llvm` target) | std/target.charmi:23 |
| `target.has_feature` | `fn(comptime name: []u8) bool` | the build may use CPU feature `name`, counting implied features | std/target.charmi:43 |

- `has_feature`: a name no supported architecture knows is `T1007` (the help lists the architecture's names);
  a feature of another architecture is `false` [std doc std/target.charmi:35, probe intr_target_bad,
  intr_target: `sse2` true, `avx2` false at `generic`, `neon` false on x86-64].  An unsupported target is
  `F0204`.
- [probe intr_target: `cpu = generic`, `is_static = true`, `arch` matches `.X86_64` on the host.]

## 10.x.16 `thread`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `thread.set_stack_low` | `fn(lo: usize) void` | U | C0003 | std/thread.charmi:150 |

- Sets the calling thread's `@recursive` stack limit to `lo` plus a reserve of 64 KiB; `lo` is the lowest usable
  address of the calling thread's own stack.  In a program with no `@recursive` function it does nothing
  (*implementation-defined until now*).  A wrong `lo` makes the `@recursive` stack check meaningless
  (undefined behaviour).

## 10.x.17 `valgrind`

| Name | Signature | U | CT | Declared at |
|---|---|---|---|---|
| `valgrind.request` | `fn(code: usize, a1: usize, a2: usize, a3: usize, a4: usize, a5: usize) usize` | U | 0 | std/valgrind.charmi:17 |

- Valgrind's client request `code` with five arguments (`VALGRIND_DO_CLIENT_REQUEST_EXPR`): Valgrind's answer,
  or 0 outside Valgrind [std doc std/valgrind.charmi:13].  Built without `--valgrind` it is the constant 0 and
  emits no instruction, so libraries may leave requests in [std doc std/valgrind.charmi:5, probe intr_misc:
  `layers() = 0`].  With `--valgrind` it emits Valgrind's magic sequence for x86-64 or aarch64 (Linux only;
  `--valgrind` elsewhere is `F0104`) (*implementation-defined until now*).  At compile time it is 0.

## 10.x.18 `x86` and `aarch64`

Each requires its CPU feature (`T1006` otherwise); none is `unsafe` (the `@target_features` requirement is what
makes a call well-defined); each is evaluated exactly at compile time [std doc std/arch/x86.charmi:3,
std/arch/aarch64.charmi:3; std's tests "pshufb and crc32c at compile time", "tbl1 and crc32 at compile time"].

| Name | Signature | Feature | Result | Declared at |
|---|---|---|---|---|
| `x86.pshufb` | `fn(a: Vector(16, u8), b: Vector(16, u8)) Vector(16, u8)` | `ssse3` | lane i: 0 if bit 7 of `b[i]`, else `a[b[i] & 15]` | std/arch/x86.charmi:11 |
| `x86.crc32c_u8` / `_u16` / `_u32` | `fn(crc: u32, x: u8/u16/u32) u32` | `crc32` | CRC-32C (Castagnoli, reflected poly 0x82F63B78) of x's 1/2/4 bytes, little endian, into state `crc` | std/arch/x86.charmi:16, 20, 24 |
| `x86.crc32c_u64` | `fn(crc: u64, x: u64) u64` | `crc32` | as above, 8 bytes; the state is the low 32 bits | std/arch/x86.charmi:28 |
| `aarch64.tbl1` | `fn(t: Vector(16, u8), idx: Vector(16, u8)) Vector(16, u8)` | `neon` | lane i: `t[idx[i]]`, 0 for an index ≥ 16 | std/arch/aarch64.charmi:10 |
| `aarch64.crc32b` / `h` / `w` / `x` | `fn(crc: u32, x: u8/u16/u32/u64) u32` | `crc` | CRC-32 (IEEE 802.3, reflected poly 0xEDB88320) of x's 1/2/4/8 bytes, little endian | std/arch/aarch64.charmi:15-27 |

- No inversion before or after: the caller does that (`!crc32c(!0, ..)`) [std doc std/arch/x86.charmi:5].
- [probe intr_misc: `crc32c_u8(0, 1) = 0xf26b8303` at compile time and at run time with `--cpu=x86-64-v3`.]

## Judgements

KEEP (recommended contracts; marked *implementation-defined until now* above):
- `@intrinsic` unknown name `T0001`; body-less module-level only (`I0002`); signature mismatch `T0001`: std's
  declarations must be checked or a std typo silently changes an operation.
- `atomic` add/sub/max/min integer-only: an arithmetic RMW on `bool`/pointer has no meaning.
- Atomics at compile time on a non-compile-time pointer `C0003`: the general comptime rule.
- `fiber.switch` fresh start (fresh cleared, limit installed, counts zeroed, fp/lr 0): std's scheduler relies on
  it; backtraces end cleanly.
- `fiber.switch` register sets: exactly the callee-saved set of each ABI plus MXCSR/x87 CW (x86-64); anything
  less breaks compiled code, more is free.  Saving FPCR on aarch64 is an open choice (FREE to add).
- `build.option` errors `K0003`, `gen_write` bad name `K0203`: diagnostics codes in the K family already
  documented by tooling.
- `heap.c_max_align` 16: correct for every supported target today; the contract is "what malloc guarantees".
- `hint.prefetch_at` locality unchecked: std's type checks it; the intrinsic is std-only.
- `math` counts refused on secret types: constant-time policy (spec 5.2 secrets).
- `mem.from_raw_parts` comptime bounds `C0004`: matches comptime UB detection elsewhere.
- run-time `lit`/`ast.*` `I0002`, `ident`/`gensym` `C0003`: tokens exist only at compile time.
- `sys.spawn_addchdir` absent on WASI, unresolved C facts `F0103` at link: fail at build, never at run time.
- `thread.set_stack_low` reserve 64 KiB, no-op without `@recursive`: the reserve is what `@recursive`'s
  stack-overflow guarantee is measured against.
- `valgrind.request` sequences / `F0104`: Valgrind's ABI, not ours.
- `@target_features` on a declaration only for `x86.*`/`aarch64.*` (`T0703`).

FREE (accidents the new design may change):
- Invalid ordering combinations reach the backend as `F0201`: the new compiler should reject them itself with a
  `T0001` naming the ordering (only std can write them; std.sync already rejects them).
- `cmpxchg_weak` never fails spuriously today (strong cmpxchg): allowed by the contract, not promised.
- NaN sign/payload of float results differs between compile time and run time: unspecified.
- `mem.uninit` read before write at compile time yields 0: the new interpreter should report `C0004` (undefined
  behaviour detected at compile time), as `hint.assume`.
- `build.gen_write` outside a running generator (run time or plain `comptime`) silently does nothing: should be a
  compile error (`gen.write` from a non-generator is a mistake).
- `sys.c_layout` on a target whose C layout does not fit std's buffers silently answers zeros: should be a build
  error naming the field.
- `value_barrier` removable when unused: harmless; the new design may make it side-effecting.
- Names accepted as intrinsics but never implemented (`math.min`, `max`, `abs`, `clamp`, `sign`, `pow`) and
  implemented ones std does not declare (`x86.aesenc`, `aesenclast`, `clmul`, `aarch64.aese`, `aesmc`,
  `pmull64`): not part of the contract; the new compiler implements exactly the 97 std declares.
- `--target-features=+crc32` (or `+sse4.2`) with an `x86.crc32c_*` call passes checking but aborts the backend
  ("Cannot select", exit 134); `--cpu=x86-64-v3` works [probe intr_misc].  A bug of the current implementation:
  the contract is that `--target-features` enables the instruction.
- `std.build.package_name()` outside a package: std's doc said `main`, the implementation answers "" (doc now
  says ""); either is acceptable, "" matches `program_name`/`package_version`.

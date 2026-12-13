### 10.2 Builtins and attributes

This section completes what chapters 2 to 7 say about the builtins and attributes std uses.  Where those chapters
define one fully (`@compile_error`, `@caller_span`, `@embed_file`, `@call`, `@in_comptime`, `@noescape`, `@export`,
`@target_features`, `@satisfies`, `@from`, `@release`, `@audited`, `@recursive`, `@annotation`, `@sealed`, `@cold`,
`@no_trap`), this section adds nothing.

**Attributes reserved for the standard library.**  `@intrinsic`, `@thread_spawn`, `@thread_start`, `@result_below`,
`@send` and `@sync` are accepted only in a module of package `std`; anywhere else each is `I0002` ("reserved for the
standard library").  They are std's side of the contract in this chapter, not user features.

- `@intrinsic("ns.name")` before a body-less module-level `fn` binds it to the operation `ns.name` of 10.1.  The
  argument is exactly one string literal (`T0001` otherwise); a name 10.1 does not list is `T0001` ("unknown
  intrinsic"), whose help lists the names; a body, or a declaration inside a type, is `I0002`.  The declaration's
  parameters and result are the signature callers are checked against, except where 10.1 says the compiler gives the
  result its real type.  An intrinsic declaration may use the parameter type `anytype` (any value; the operation
  decides what it accepts); `anytype` is not a type anywhere else (`N0001`).
- `@thread_spawn(kind, stack, f)` before a function marks it as a spawn function, and `@thread_start` before an
  `extern "c" fn` definition marks the C entry every thread starts in: 10.3, "Threads and fibers".
- `@result_below(s)` before a function returning `?usize` names one of its slice parameters: the result, when
  `Some(k)`, is promised to be below `s.len`, so a caller that matches `Some(k)` has `k` proven as an index of the
  argument passed for `s` (5.3).  The compiler trusts the promise and does not check the body; the function's author
  vouches for it (implementation-defined until now).  std uses it on `std.mem.index_of`.
- `@send(cond)` and `@sync(cond)` at the start of a type expression set the type's `T.send` / `T.sync` to the
  comptime `bool` `cond` instead of computing them from the fields (7.4).  `cond` may read the type's own comptime
  parameters (`@send(T.send)`).  `charmc audit` lists each one (7.1).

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
another size is `T0002`.  (So the enum layout that 3's "the stored tag is the index" describes is observed through a
raw pointer, not through `@bit_cast`.)

**`@comptime_alloc(T, n)` and `@comptime_slice(p, n)`** (6.1).  The block lives on the compile-time heap of the
evaluation and is not initialized: reading an element before it is written is `C0004` ("reads an uninitialized
cell"), and so is a `@comptime_slice` (or a pointer step) that leaves the block (`@comptime_slice` of 4 elements of a
3-element block).  `n` is a `usize`.  A slice that reaches run time is emitted as constant read-only data holding the
bytes it had when the evaluation that made it ended; writing through it at run time is undefined behaviour.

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

### 10.4 Layout and ABI facts std depends on

Sizes and alignments are observable through `T.size` and `T.align` (3.2), so they are part of the language where
this section states them.  Field offsets of a type that is not `@repr(c)` are not (3, "Structs"; 7.2): the compiler
may reorder fields, and nothing in std or a program may depend on their order.

| Type | Representation |
|---|---|
| `bool` | 1 byte, `0` or `1`; any other byte read through a raw pointer is undefined behaviour |
| `void`, `struct {}`, `[0]T`, a closure capturing nothing | 0 bytes (`[0]T` keeps `T`'s alignment) |
| `u128` / `i128` | 16 bytes, aligned 16 |
| `[N]T` | `N` elements, no padding between them; `T`'s alignment |
| `[]T`, `[]mut T` | two words: the pointer to the first element, then the length as a `usize` (16 bytes, aligned 8, on every target: on wasm32 the pointer occupies the low 4 bytes of its word) |
| `&T`, `&mut T`, `*T`, `*mut T` | one pointer (8 bytes; 4 on wasm32) |
| `fn(..) R`, `extern "c" fn(..) R` | one code pointer |
| a closure value | its captures only, as an anonymous struct (each closure literal has its own type; the code is not stored in the value): a closure capturing one `i32` is 4 bytes |
| `dyn I`, `dyn &I` | two pointers: the value, then the method table (16 bytes) |
| `linear dyn I` | three parts: the value's box pointer, the `Allocator` that owns the box, the table (40 bytes) |
| `Range(T, lo, hi)`, `distinct T` | `T`'s representation |
| `Vector(N, T)` | LLVM's `<N x T>`: `N` times `T`'s size, aligned to its size (16 bytes for `Vector(4, f32)`); a `bool` vector is a bit mask of `N` bits (`Vector(8, bool)` is 1 byte) |
| `struct` | fields in an order the compiler chooses, each at its alignment; size rounded up to the largest alignment |
| `@repr(c)` / `@repr(c, packed)` struct, `union` | 10.2 "`@repr`" |
| tuple | as a `struct` of its elements |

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

**String literals.**  A string literal's bytes are read-only static data and are not followed by a NUL byte: std writes `"wb\x00"` where C needs a terminated string.  Writing through a pointer into one
is undefined behaviour.

**Calling conventions.**  Between Charmi functions the convention is the compiler's (7.2) and nothing observes it:
`@bit_cast` refuses `fn` values, closures and `dyn` views, and C never calls a Charmi `fn` value.  The C convention
applies exactly where C is on one side: `extern "c"` declarations, `extern "c" fn` definitions (std's C entries: the thread
trampoline, callbacks it hands to C libraries), `@export` functions, and values of type
`extern "c" fn(..)`.  There, `bool` is C's `_Bool`, a `@repr(c)` enum its tag integer, `usize` / `isize` are
`size_t` / `ssize_t` (on wasm32 an argument saturates and a result is extended, 8.3), `?*T` and `?extern "c" fn` a
nullable pointer, and a `@repr(c)` aggregate is passed as the target's C ABI passes that C type.  The method table of
a `dyn` view, its slot order and the closure calling convention are the compiler's (no std code reads them).

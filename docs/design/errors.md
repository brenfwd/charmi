# Errors

## The rule

Safe code cannot panic or invoke undefined behavior.  An operation that can fail returns a value describing the
failure or needs a static proof (the one exception: plain `+ - *` that overflow trap, spec 5.2); there is no
unwinding, no `unwrap`, no `assert` in safe code.  See spec 5.1.

- **Errors are ordinary enums.**  `E!T` is `Result(T, E)`.  Variants may carry payloads, linear ones included.
- **Inferred sets.**  `!T` in a return type asks the compiler to infer `E` as the union of every error enum the body
  can propagate, plus every `error.Name` it writes.  The set is a generated, flattened enum named `fnname.Error`.
  A member is keyed by its source enum and variant name, so `A.Truncated(u32)` and `B.Truncated(u8)` are two
  members; the same variant reached by two paths is one.  A bare `.Truncated` pattern that fits two members is
  `T0902`; qualify it (`A.Truncated(n)`).  Only enums widen:
  a tuple or integer error does not.  `!T` is allowed only on a function or closure result, where there is a body to
  infer from (`I0002` elsewhere).  Mutually recursive functions share a fixpoint; using a set's variants before it
  is resolved is `T0903`.
- **`?` propagates.**  `e?` (alias `try e`) returns the `Err`, converting by widening into an inferred set, by a
  `@from` lift, or not at all when the types agree.  An unrelated error is `T0001` whose help names the `@from` to
  add.  On an option, `?` works in an `?U` function, or in an `E!U` function when `@from(None)` marks a payload-free
  variant.  `for try x in it` is `?` per step.
- **`@from` lifts.**  A marker before a variant says which source types become it: `@from Io(IoError)` (payload),
  `@from(AllocError) OutOfMemory` (payload-free: the free source is dropped).  Exactly one variant lifts a given
  source (`T0904`).  An inferred set lifts variant by variant: each of its errors is the target's own (same name and
  payload) or a variant of a source enum one `@from` names.  Lifting acts only at `?` and at `Err(e)` under an
  expected `E!T` (and a whole `E2!T` result coerces to an expected `E!T`), never on a bare `E2` value, and is one step
  unless the outer enum names a nested lift.
- **Boundaries.**  `let x = r else |e| { .. }` handles an error in place: `x` is the value, `e` the error, the block
  leaves, and `return Err(e)` lifts as `?` does.
- **Hand-back errors.**  An error that returns a value with it, `(E, T)!R`, propagates `E` through `?` when every
  handed-back part is free; a linear part makes `?` an error (`L0004`), so it must be taken back with `match`,
  `or_dispose()` or `or_else_back(f)`.
- **Closures** infer their error set the same way and may coerce to a `fn(..) E!T` when every inferred variant exists
  in `E` with the same payload or lifts into `E` through exactly one `@from` source.
- **Unused results.**  A free `E!T` in statement position warns (`T0905`), so a bare `xs.push(1)` cannot lose an
  allocation failure.
- **`??`** unwraps options lazily and is a type error on `E!T`, since it would discard the error.
- **Reporting.**  `main` returning `Err(e)` prints `error: ` and the value's `{}` form when its type has one (or the
  payload's, for an inferred set), else the variant name, and exits 1.  `IoError` carries the operation, target and
  errno of a named operation (`open "config.toml": no such file or directory (ENOENT)`) while staying a 16-byte
  copyable value: the target text lives in a fixed lock-free ring and the error holds a slot handle.
  `e.is(.NotFound)` tests the portable kind.
- **Compile-time errors** from libraries (`@compile_error`) report at the user's code (see macros.md).

## Why

**Errors are values because the language promises no panics.**  Every failure path must be visible in the type, so
an allocation failure, a parse error and an I/O error are the same kind of thing.  Because they are values, they may
own resources: a failed operation can hand back the buffer it was given, and the linearity rules see an error return
like any other return.

**Inferred sets** (Zig's idea) remove the declaration where the function is small and its callers only propagate.
Declared enums stay for public APIs, where the set of errors is a contract.

**`@from` exists because adapter code dominates.**  Without it, a large program fills with `oom(..)` calls and
module-private adapter functions that rewrap `IoError` by hand through `map_err`.  `@from` is explicit to declare and
implicit to use: one attribute on the variant says which errors may become it, and no code appears at the `?`.  The
reader of the enum sees every conversion; the reader of the function sees only the propagation.  Restricting lifting
to `?` and `Err(e)` is where Rust's `From` acts too, and keeps an `IoError` from silently passing as a `ConnError`
argument.  Lifting is one step so there is no search and no ambiguity.

**Errors carry their context.**  A bare errno reaches the user as `error: Os`, which is useless.  Go's `PathError`
names the operation and file; Rust's `io::Error` does not, and crates such as `fs-err` add it; Zig's error sets carry
no payload at all.  Charmi copies Go's message with a value that costs no allocation and no drop, so errors stay free
and `?` can propagate them anywhere.

**`main` prints through `{}`** because a type that wants its payload shown can write `format`; the compiler never
dumps internal structure to end users.

## Alternatives rejected

- **Exceptions and unwinding**: hidden control flow, incompatible with linearity (what runs the drop of a value in
  flight?) and with the no-panic promise.
- **Error-set unions as types** (`ConnError = IoError || ProtoError`): merges variants by name, so two `Truncated`
  variants clash and the source enum is lost.
- **A `from` function per source** (Rust's `impl From`): a body to write per pair and a global search for the reader.
- **Implicit conversion anywhere an error is expected**: hides where error types change.
- **Postfix `@from`** (`Io(IoError) @from`): reads as "made from", but would be the only postfix attribute; every
  other attribute goes before the thing it marks.
- **A separate `fs.Error` type** with path context: every `IoError!T` and every `@from Io(IoError)` would need a
  second variant, and an inferred set would see two `Os` variants.
- **A heap box, an interned table or a per-thread last-error slot** for `IoError` context: a box makes the error linear
  or leaks; an interned table is unbounded by distinct targets; a thread slot loses an earlier error in a fallback
  and breaks when a fiber migrates or an error crosses threads.  A ring of slots with a global lock serialises every
  failing operation; the lock-free ring does not.
- **Eager `unwrap_or(v)`**: it would create a linear value that must be dropped on the other branch; `??` is lazy.
- **Debug dump of a payload in `main`'s report**: prints internals to users.

## What would change the answer

- An error kept while 256 later operation errors reuse its slot prints `<target lost>` (never another error's
  target, short of 2^32 errors).  If real programs need the target kept, an `OpError` with an owned target would make
  the error linear, which is a large cost.
- If `@from` markers prove noisy in hierarchies deeper than two levels, nested lifts (already allowed when the outer
  enum names them) could become transitive, at the price of ambiguity rules.
- A need for backtraces would add them as an opt-in diagnostic mode, not as unwinding.

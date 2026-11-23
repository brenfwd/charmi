# Ownership and linearity

Spec: section 4 (4.1 to 4.8).  Checker: `charmc/src/checkers/linearity.charmi`, run on the mid-level IR after
monomorphization.

## The rule

A **linear** value must be consumed exactly once on every control-flow path.  The compiler never inserts a
destructor call, and never drops a value on its own.  A **free** value (the default for plain data) is copied
bitwise, ignored and overwritten like a Rust `Copy` type.  A struct or enum is linear when one of its fields is,
or when it is declared `linear` (a plain-data token such as an unanswered request id can be forced to be handled).

Consuming means: passing it by value, returning or yielding it, moving it into a struct, enum, array, tuple or
closure capture (the container then carries the obligation), destructuring it with a pattern that binds every
linear field, or assigning it to a `var` whose old value was already consumed.  Destructuring is allowed only in
the module that defines the type (or where it is `pub destructure`); that is how a destructor is written.

The checker keeps one state per linear local and program point: `Live`, `Moved`, `PartiallyMoved(fields)` or
`Uninit`.  It is a forward dataflow over the CFG.  A join of differing states is an error (`L0002`) unless one side
cannot be reached.  At every `return` and at the function end, every linear local must be moved or uninitialized.

## Why

- **Resources have an end that matters.**  A socket, a lock guard, a half-written file or an allocation is released
  by a call that can fail, takes arguments (an allocator, a flush policy) and has an order.  An implicit `Drop`
  cannot return an error, cannot take a parameter and hides when it runs.  Making the call explicit keeps the cost
  and the failure visible in the source, and lets `close()` return its error to a caller that wants it.
- **No leaks by accident, no double frees.**  "Exactly once" gives both guarantees from one rule, with no runtime
  flag.  A leak is only possible through `unsafe { std.mem.leak(T, x) }`.
- **It composes with no panics.**  There is no unwinding, so there is no path on which a destructor would run
  behind the programmer's back.  Every exit is an ordinary edge in the CFG, and the checker sees all of them.
- **Errors carry what they must give back.**  A function that fails while holding a linear value must consume it or
  return it inside the error type (`(IoError, Socket)!Socket`).  The value is never silently lost on the error path.

## `defer`, `errdefer` and releasing

Writing the release by hand on every path is noisy, so a `defer <call>` runs one call at every exit after it.  The
design keeps the explicitness and removes the repetition:

- The call *names* the linear values it moves.  At each exit, if all of them are still live the call consumes them;
  if all were consumed already (returned, moved into a struct or an error, released by hand) the call is skipped
  there: it is *disarmed*.  A mix, or a named value consumed in part, is `L0202`.  There is no run-time drop flag:
  the decision is made statically per exit.
- A `defer` that only mentions a linear value inside a block is `L0201`: a block can do anything to the value, so no
  per-exit rule fits it.  Blocks stay for code on free values.
- `errdefer <call>` is the same at the error exits only, for cleanup that must not run on success (a rollback).
- `defer let x = e` binds and defers the type's release method (`@release`, else `deinit`) in one line, the form
  most code wants.
- A hand-written release next to a `defer` of the same call is legal; it disarms the defer.  When it is dead (only a
  plain tail follows) the compiler warns, so the redundant line is found and deleted.

## Alternatives rejected

- **Rust-style `Drop`.**  Rejected for the reasons above: no errors, no arguments, hidden control flow, and a drop
  during unwinding.  It also makes the "no panics" story impossible to state simply.
- **Affine types (at most once) everywhere.**  Cheaper to use but cannot catch a forgotten `close`, which is the
  common resource bug.  `&mut` references are the one affine kind: they carry no obligation, because dropping a
  borrow loses nothing.
- **Implicit scope-end release for some types.**  Two rules for one language, and the visible `close()` is exactly
  what tests and reviews look for.
- **A destructor-or-leak default.**  Leaking by omission is the bug linearity exists to prevent; leaking is an
  `unsafe` call.
- **Generic code checked only after instantiation.**  A library would ship a body that fails for the first linear
  `T` a user tries.  Instead every `pub` generic gets a pre-check with each `comptime T: type` as an opaque linear
  type (`L0006` at the definition), unless it opens with `comptime assert_free(T)` or marks linear `T` as
  unavailable with `comptime if T.linear { @compile_error(..) }`.

## Consequences

- Containers of linear elements cannot offer a plain `push` or `clear` that would destroy an element.  The plain
  form exists only for *disposable* elements (a free value, or a linear type declaring `deinit(self) void` and
  `DISPOSABLE`).  `try_push` hands the element back on failure for every `T`; a list of non-disposable linear
  elements is released through `drain()`, which ends in a marker that `free_empty()` frees.
- A closure is linear when it captures a linear value by move; its call takes `self` and can happen once (`L0105`).
  Borrowing a linear value does not make a closure linear.
- A `for` loop over a linear iterator consumes it and releases it at every exit of the loop; `for x in &mut it`
  leaves it usable.
- Shared ownership is a library type (`std.sync.Shared(T)`): each handle is linear and released by its own
  `deinit()`, the last one destroys the value.  A cycle of counted handles through interior mutability is the one
  way safe code can lose a value, which `--leak-check` reports.
- Linear values may sit behind references and in temporaries only under the borrow rules; moving one out of a place
  you do not own is `L0106`.  Diagnostics for each path name the line where the value goes out of scope.

## What would change the answer

A real-world pattern where the explicit release is routinely wrong in the same way (for example every `defer` is
the same release, and a type has only one correct release) would justify a `@release` that runs implicitly.  The
`defer let` form is the intermediate step already taken; an implicit one would need a way to return the error.

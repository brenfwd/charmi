# Interfaces

Spec: 3.5.  Checker: `charmc/src/sema` (interface member tables, `satisfies`, `dyn` tables).

## The rule

- `interface { ... }` is a reserved keyword and a primary expression.  Members come in any order, separated by `,` or
  a newline: method signatures, default methods, `const NAME [: T] [= value]` (a required constant has no value), and
  embedded interfaces (any comptime expression: `Reader`, `io.Reader`, `Sink(u8)`).  Members take the interface's
  visibility; a field is not a member.
- An interface is a **type value**, nominal per evaluation.  A type constructor returning an `interface` is memoized,
  so `Sink(u8)` is one interface.  An alias names the same interface.
- It is usable only as a constraint (`comptime W: Writer`), in an embedding list, in `satisfies`, in `I.method(x)` and in
  `dyn I`.  Where a value's type is needed (`let x: Writer`, a field, a parameter) it is `N0005`, whose help names
  `comptime W: Writer` and `dyn Writer`.
- The **member table** lists embedded interfaces' members first in listing order (a name reached twice through a
  diamond is kept once, at its first position), then the interface's own in declaration order.
- An anonymous `interface { }` in a type position is `I0002`: bind it to a `const`.
- An interface may name its own views (`fn next(self: &Self) ?dyn &Node`), and two interfaces may name each other's
  views.  What needs the member table while it is being built (a constraint by the interface in its own signature, a
  `satisfies` question there) is `T0002`.
- **A `comptime S: Iface` parameter whose type a later parameter gives is inferred.**  A comptime parameter whose
  declared type is not `type` can be left out of a call when a later run-time parameter's type names it as `S`, `&S`,
  `&mut S`, `[]S`, `[]mut S`, `*S` or `*mut S`: `io.copy(&mut r, &mut w, &mut buf)`.  It counts in the all-or-none rule
  with `comptime T: type` parameters, and the inferred type must satisfy the interface (`T0301` at the argument, with
  the missing members listed).  With no deducible type (`area_of(None)`) the error is `T0101`.
- **Interface method macros.**  A function in an interface body that returns code and takes `comptime self:
  Ast(.Expr)` or `comptime self: Tokens` is no member: no type declares it, satisfaction ignores it and no `dyn` table
  holds it.  `x.m(..)` expands it when `x`'s type has no own `m` and is a `dyn I`, a type parameter constrained by `I`,
  or a concrete type satisfying a visible declaring interface.  A type's own `m` always wins.  The compiler passes the
  receiver borrowed (`&mut x`) unless it is already a reference or a `dyn` view, so the canonical expansion is
  `dyn I($self)`.  `io.Writer` uses this for `println` and `print`: `w.println("x = {}", x)` on every writer, format
  checked at compile time.
- A table whose making failed (a default method that reports a linearity error) is not listed, and a use through a
  view reports the same error the static call does.

## Why

- **Interfaces are constraints and views, not types**, so there is one meaning per use: static dispatch through a
  comptime parameter, dynamic dispatch through `dyn`.  The `N0005` help names both.
- **Not a contextual keyword.**  `interface { }` would be ambiguous with a struct literal of a type named `interface`;
  no identifier `interface` existed in the repository.
- **Inference only where a type is the only possibility.**  A constrained parameter can only be a type, so a declared
  type that is not `type` is a constraint.  A type constructor's argument alone does not make it one (`v: &Vec(u8,
  n)`), since there the parameter may be a value.  Before, `poller.register(TcpListener, &listener, ...)` named a type
  the next argument already said.
- **Method macros apply to concrete types**, unlike default methods (a plain call on a concrete type sees only its
  own methods).  A macro hides nothing: its expansion is ordinary code checked at the call site through the type's own
  members, so no instance is generated behind the reader's back.
- **Interface method macros compared**: Rust gets `write!(w, ..)` on any `W: Write` through a provided trait method;
  Swift gives every conforming type a method through a protocol extension (the closest model); Zig's `Writer.print` is
  a method of the generic wrapper, so a concrete stream calls `.writer().print(..)`.  Charmi: `w.println(..)` on every
  writer, no wrapper call and no import of a trait.

## Alternatives rejected

- **A closure type satisfying an interface.**  Not in v1; a boxed linear closure is wrapped in a named struct with a
  `self: Self` method.
- **Downcasts and in-place (stack) erasure of a `linear dyn`.**  Not in v1.
- **A linear upcast `linear dyn J(ld)`.**  `I0002` in v1.

See also: `macros.md` (method macros), `comptime.md`, `borrowing.md` (loans of a `linear dyn`), `allocators.md` (the
box's allocator), `errors.md`.

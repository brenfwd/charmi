# Interfaces and `dyn`

Spec: 3.5 (interfaces, constraints, `dyn`), 6.2 (definition checks).  Checker: `compiler/src/sema` (interface
tables, constraint checks, view conversions); codegen builds the function tables.

## The rule

`interface { ... }` is a type value with methods (required, or with a default body), constants (required, or with a
default) and embedded interfaces.  Every method takes `self: Self`, `&Self` or `&mut Self`; no method takes a
`comptime` parameter.  A type satisfies an interface by having the members.

An interface is only a constraint, an embedding, an argument of `satisfies`, a receiver in `I.method(x)`, or the
subject of `dyn`.  As the type of a value, field or parameter it is an error that names the two fixes: `comptime W:
Writer` (static dispatch) or `dyn Writer` (a view).

- **Constraints.**  `comptime W: Writer` makes `W` a type parameter that must satisfy `Writer`, checked at each call
  with the error at the argument.  A generic with constrained parameters is checked *once at its definition*, before
  any instance, with `W` opaque: inside the body only the interface's members exist.  Calling anything else is an
  error at the definition, so a generic cannot call an operation its interface lacks.  A constrained `T` is
  treated as linear unless the body begins with `comptime assert_free(T)`.
- **Default methods** are checked once at the interface, as a generic with an implicit `comptime Self: I`.  A call on
  a type uses the type's own method when it has one, else the default instantiated for that type (one instance per
  default and type, shared by static calls and function tables).
- **Member table.**  Embedded interfaces' members come first in listing order (a diamond keeps one copy), then the own
  members in declaration order.  A duplicate name in one body is N0002.  An own default with the signature of an
  embedded required member completes it as one entry.  A conflict (the same name with different signatures, a method
  and a constant of one name, two different default bodies) is an error at the later member with a "first declared
  here" label.  An interface with an error satisfies nothing, silently, to avoid cascades.
- **`dyn I`** is a view: two pointers (value and function table), made with `dyn I(&mut x)` (type `dyn I`) or
  `dyn I(&x)` (type `dyn &I`).  The receiver kind is part of the type: a view made from `&x` and one from `&mut x`
  call different methods.  `dyn I` is affine like `&mut T`; `dyn &I` is copyable.  The one implicit conversion is a
  call argument of reference type passed for a `dyn I`, `dyn &I` or `?dyn I` parameter (`&x` fits only `dyn &I`);
  everywhere else the view is written, and a view of a view is refused unless the view type itself satisfies `I`.
- **Upcasts.**  `dyn J(v)` for `v: dyn I` is allowed when `J` is `I` or is embedded in `I` at any depth; the table
  holds one pointer per embedded interface, so an upcast is one load per level.  Any other conversion names that `I`
  does not embed `J`.
- **Function tables** have a slot per method callable through a view, then one per readable constant, then one per
  embedded interface.  Methods taking `self: Self` have no slot (only `linear dyn` can call them); methods mentioning
  `Self` elsewhere and `Self`-dependent or comptime-only constants are refused through a view (T0303).  A `dyn I` does
  not satisfy `comptime T: I` (T0301).  Tables are made once per (interface, concrete type) after monomorphization.
- **Self-reference.**  An interface may name views of itself (`fn next(self: &Self) ?dyn &Node`), and two
  interfaces may name each other's views, since a view is two pointers whatever the interface.  What needs the
  members (a constraint by the interface in its own signature) is an error "used while it is being defined".
- **Interface method macros.**  A method in an interface body that returns code and takes `comptime self` is not a
  member: no type declares it, satisfaction ignores it and no table holds it.  `x.m(..)` expands it for any
  receiver whose type satisfies or is constrained by the interface (including concrete types and `dyn`), unless the
  type has its own `m`.  This is what gives every writer `w.println("x = {}", x)` with the format checked at compile
  time.  The compiler passes the receiver as `&mut x` unless it is already a reference or view, so one expansion
  works for every receiver.
- A generic interface is a type constructor memoized per argument (`Sink(u8)` is one interface); a view of one is
  written `dyn (Iter(u8))`.

## Why

- `interface` and `dyn` are reserved keywords rather than contextual ones: `interface { }` would be ambiguous with a
  struct literal of a type named `interface`, and `dyn Writer(&mut f)` would parse as a call of a function `dyn`.
- Checking constrained generics at the definition gives errors where the author wrote the code and keeps the set of
  usable operations equal to the stated interface.
- Conversions to views are explicit except for call arguments (spec 3.5), so a `let` or a struct field that wants a
  view writes `dyn Writer(&mut f)`, and the error for a bare `&mut f` there shows that call.
- Concrete receivers may use an interface macro (unlike default methods, which a plain call on a concrete type does
  not see) because the expansion is ordinary code checked at the call site through the type's own members: nothing
  is generated behind the reader's back.

## Alternatives rejected

- **Implicit conversion to `dyn` everywhere.**  Hides dynamic dispatch and the receiver kind where a view is stored;
  only call arguments, where the parameter type already says `dyn`, convert.
- **Interfaces as ordinary value types** (`let x: Writer`).  Refused (N0005); the error names `comptime W: Writer`
  and `dyn Writer` instead.
- **Library-only spellings of `println`.**  Compared: Rust's `write!` works on any `Write` because `write_fmt` is a
  provided trait method; Swift's protocol extensions are the closest model; Zig needs a wrapper call
  (`.writer().print`).  Charmi uses a method macro found on every satisfying receiver, with no wrapper and no trait
  import.

## Consequences

- A failed constraint names one note per missing member.
- A default method used through a view reports the same error as when called statically; a failed table is never
  built.

## What would change the answer

v1 has no `I.CONST` reflection on an interface.  An unsafe interface or implementation would be a new language
feature, which is why `Allocator.of` is an unsafe function instead.

# sema/tyexpr/: type expressions

Layer 5.  Depends on: layers 0-4, `sema/query`, `sema/resolve`, `sema/decl`, `sema/comptime` (queries).
Milestone 1.  Specification: chapter 3; inventory section 3 and the type forms of section 2.

Turns the syntax of a type into a `TypeId`.  In Charmi a type expression is an expression evaluated at compile
time, so this directory is small: it recognises the forms that are types by syntax and hands everything else to
compile-time evaluation.

## Surface

- `type_of_syntax(ctx, node, scope) Stop!TypeId`: primitive names, references, pointers, slices, arrays (the
  length is a compile-time value), tuples, options, error unions (with a named set, an inferred set marker, or
  a payload type), function types with parameter promises, `dyn` and `linear dyn`, vectors, ranges, and paths
  to declared types.  A call of a type function (`List(u8)`) is an `instance`-style query on the function and
  its interned arguments.  Any other expression in type position is evaluated by `comptime/` and must yield a
  type.
- The **well-formedness** rules of chapter 3 that do not need a body: what may be an array element, a vector
  lane, an option payload, a type argument; where a view type may appear; which types may not be instantiated at
  run time (compile-time-only types).
- `display` helpers used in messages are `types.display`; this directory adds nothing to how a type prints.

## Invariants

- The same type written two ways (through an alias, with redundant parentheses, with a default argument made
  explicit) yields the same `TypeId`.
- A type expression's diagnostics are attached to the declaration or body that contains it, once.

## Acceptance

- Fixtures: each type form, each well-formedness diagnostic, aliases and type functions with defaults.
- The reject cases the inventory assigns here.

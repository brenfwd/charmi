# sema/body/: checking a function body

Layer 5.  Depends on: layers 0-4, the other `sema/` directories.  Milestone 1 (core), extended through 3.
Specification: chapters 2-3 (expressions, statements, types, coercions), 5.1-5.2 (arithmetic), 7 (unsafe);
inventory sections 3, 5 and 6.

Owns the `body` query and the body job.  Given a function (or instance, closure body, constant initializer,
test block), it produces the typed tree and hands it to `lower/`.

## Checking is bidirectional

Each expression is checked either against an **expected type** (`check(node, expected)`) or without one
(`infer(node)`).  Expected types flow down: into literals (integer and float literals take the expected type;
the defaults of chapter 3 apply where there is none), into aggregate literals, closure literals, enum case
shorthands, the arms of `if` and `match`, call arguments from parameter types.  There are no global inference
variables: a `let` without a type takes the type of its initializer; where the specification lets a later use
decide (it lists the cases), the decision is local to the statement list.  The complete list of such rules is in
the inventory; implement them as a table in the module documentation first.

## Parts (one module each; each exhaustive over the syntax node kinds it accepts)

- **Expressions**: literals, names (through `index/` and `resolve/`), field and index access, operators
  (arithmetic kinds and their obligations, comparisons, logic, the wrapping and saturating operators), casts and
  conversions, ranges, aggregate literals, blocks and their value, `unsafe` blocks.
- **Calls**: argument checking against a signature, evaluation order, compile-time arguments (the call becomes
  an `instance`), named and default arguments where the language has them, calls of function values and
  closures, method calls through the `member` query, macro calls through `expansion`, calls of intrinsics and
  built-in methods through `builtin/`'s tables.
- **Coercions**: the complete table of the inventory (from, to, when), applied at the fixed set of coercion
  sites; each coercion is an explicit typed-tree node.
- **Statements**: `let` and `var` with patterns, assignment and compound assignment to places, expression
  statements and what may be discarded, `defer` forms (their resolved calls; the block form's rule), loops and
  labels, `return`, `break` and `continue` with values.
- **Places**: what is assignable, what is borrowable, mutability, moving out of a place.
- **Control flow typing**: `never`, the type of branches, unreachable code after a diverging expression.

Patterns, error sets, closures, generics, interfaces, compile-time regions and macros are sibling directories
that this one calls at the node kinds they own.

## Invariants

- One function checks a given node kind, in every mode (see `sema/TODO.md`).
- Evaluation order is fixed here, once, as the specification states it, and recorded in the typed tree's
  structure so that lowering cannot reorder.
- Every diagnostic of the type family carries the two types and the place the expected type came from.

## Acceptance

- Fixtures: source in, typed-tree dump and diagnostics out, per expression and statement form and per row of
  the coercion table and the literal-typing rules.
- The run and reject cases of the type family that need no standard library (M1); then all of them (M3).
- Speed: at least 300,000 lines of bodies per second per core, measured on the compiler's own sources.

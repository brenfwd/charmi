# sema/comptime/: compile-time evaluation in the language

Layer 5.  Depends on: layers 0-4, `interp`, `sema/query`, `sema/body`, `sema/decl`, `sema/generic`.
Milestone 3.  Specification: chapter 6; inventory section 9.

The interpreter (`interp/`) executes CIR and knows nothing about the language.  This directory decides *what*
is evaluated at compile time, prepares it, and implements the interpreter's `Host` interface.

## Owns

- The `const_value(constant)` query and the evaluation of every other compile-time position: type
  expressions that are not types by syntax, array lengths, compile-time arguments, `comptime` blocks,
  `comptime if` / `comptime for` / `comptime match`, constant folding of expressions the specification says are
  folded.  Each is: check the code as a body (same checker), lower it, run the analyses the specification
  requires for compile-time code, execute it, freeze the result into the pool.
- **Compile-time control flow in bodies**: only the taken branch is checked; the untaken branch gets exactly
  the checks the specification lists (names must resolve; nothing else).
- **Reflection**: every member of a type value and every reflection builtin the inventory lists (section 9.4):
  each is answered from `decl/` and `types/` queries and returned as an ordinary frozen value of the std type
  the specification names.  One table maps each reflection name to its implementation.
- **Creating types at compile time** (type functions returning struct or enum literals, `std.meta` builders):
  the result is a nominal type keyed by the evaluation that made it.
- **Compile-time-only types and functions**: the rules for values that cannot exist at run time.
- **Diagnostics from compile-time code**: `@compile_error` and its relatives (attribution to the user's call
  site as the specification describes), failures of evaluation with the compile-time call stack as notes, the
  quota diagnostics.
- The **`Host`** implementation: instantiating a generic function that compile-time code calls, type values,
  reflection, embed (`@embed_file`, `@embed_dir` through `source.Loader`, recorded in the input log), the
  build-setting queries of `std.build` and `std.target`.

## Invariants

- A compile-time result equals what the same code would compute at run time on the target (layout, integer
  widths, floating point), except for the operations the specification makes unavailable.
- Every evaluation is a function of the code it ran and the values it read; what it read is recorded for the
  fingerprint of the query that asked.  No evaluation observes the order of other evaluations.

## Acceptance

- Fixtures per item of inventory section 9.1-9.4 and 9.6, with expected values or diagnostics.
- The reject and run cases of the compile-time family; the standard library's compile-time tables evaluate to
  the same bytes as with the installed compiler (compared through program output and embedded data).

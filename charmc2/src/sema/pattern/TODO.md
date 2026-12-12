# sema/pattern/: patterns and exhaustiveness

Layer 5.  Depends on: layers 0-4, `sema/tt`, `sema/resolve`.  Milestone 1.
Specification: the pattern grammar and `match` rules of chapter 2 and 3; inventory section 5.4.

## Surface

- `check_pattern(ctx, node, scrutinee_type, mode) Pattern`: the checked pattern: literals, ranges, bindings
  (by value or by reference, following the scrutinee), wildcards, tuple, struct and enum case patterns, option
  and error cases, alternatives, rest patterns.  It reports type mismatches, duplicate bindings, bindings that
  differ between alternatives, and the destructuring-visibility rule for linear types.
- `exhaustive(patterns, type) Coverage`: whether a `match` covers every value, with **witnesses**: example
  values that no arm covers, for the diagnostic's help; and which arms are unreachable.  The algorithm is the
  usefulness algorithm (Maranget), specialised by constructor, with integer ranges handled as interval sets.
- `refutable(pattern, type) bool` for `let`, `let ... else`, `if ... is`, `while ... is`.
- `compile(arms) Decision`: a decision tree for lowering: tests ordered so that no test is repeated, bindings
  introduced at the leaves, each leaf naming its arm.

## Invariants

- Exhaustiveness and reachability depend only on the patterns and the type, never on the arms' bodies.
- Witnesses are printed in the language's syntax and are minimal (no more specific than needed).
- Work is polynomial for the patterns programs write; a blow-up guard reports a diagnostic instead of hanging.

## Acceptance

- Fixtures per pattern form; exhaustiveness tables for enums, nested enums, options of options, tuples of
  booleans, integer ranges with gaps and overlaps, slices if the language has slice patterns.
- Property test: for small generated types and pattern lists, `exhaustive` agrees with enumerating all values.
- The reject cases of the match family.

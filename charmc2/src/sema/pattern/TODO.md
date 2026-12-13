# sema/pattern/: patterns and exhaustiveness

Layer 5.  Depends on: layers 0-4, `sema/ctx`, `sema/tt`, `sema/resolve`, `sema/queries`.  Milestone 1.  One part,
in parallel with `body/`'s parts 2-4 once `body/` part 1 has landed.
Specification: the pattern grammar and `match` rules of chapter 2 and 3; inventory section 5.4.

## Surface

Every entry takes the check's `cx: &mut sema.ctx.cx.Cx`: patterns, decisions and binding locals are made with
`cx` (`cx.pat`, `cx.decision`, `cx.local`, `cx.bind`), diagnostics go to `cx`, and the constants and variants a
pattern names are found through `cx.lookup` / `cx.member` and `const_value`.  The scrutinee is checked by `body/`
before the call; a pattern needs no callback into the checker.

- `check_pattern(cx, node, scrutinee_type, mode) PatId`: the checked pattern: literals, ranges, bindings
  (by value or by reference, following the scrutinee), wildcards, tuple, struct and enum case patterns, option
  and error cases, alternatives, rest patterns.  It reports type mismatches, duplicate bindings, bindings that
  differ between alternatives, and the destructuring-visibility rule for linear types.
- `exhaustive(patterns, type) Coverage`: whether a `match` covers every value, with **witnesses**: example
  values that no arm covers, for the diagnostic's help; and which arms are unreachable.  The algorithm is the
  usefulness algorithm (Maranget), specialised by constructor, with integer ranges handled as interval sets.
- `refutable(pattern, type) bool` for `let`, `let ... else`, `if ... is`, `while ... is`.
- `compile(cx, subject, arms) DecId`: a decision tree for lowering: tests ordered so that no test is repeated, bindings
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

## Status

Done (commit by commit, files in this directory):
- `usefulness.charmi`: Maranget usefulness over `Dp` rows, integer interval splitting, witnesses worded as the
  installed compiler words them, unreachable arms and alternatives, work limit (`Blowup`) and depth limit.
  Tested by `usefulness_test.charmi` (variant and integer witnesses) against fake types.
- `check.charmi`: `check_pattern(cx, node, ty, mode) Stop!Checked` for wild, names (move/copy/ref modes,
  duplicate and per-alternative binding errors), literals, ranges, tuples, enum/option/result cases,
  alternatives, matching through references.  Diagnostics in `words.charmi` (T0001, T0201).
- `deconstruct.charmi`: `CxTypes` (the algorithm's view of real types) and `deconstruct` (checked `Pat` to `Dp`).

Left (acceptance items not met):
- `compile.charmi`: the decision tree (`Switch`, `SwitchInt`, `Guard`, `Leaf`) from checked patterns.
- `site.charmi`: `match`, `is`, `let` patterns, `let .. else`, `condition()` for `if`/`while` with `is`; reports
  T0202, T0203, T0204, T0205 and T0201 for a refutable `let`.  The body routes stay unimplemented:
  `body/dispatch.charmi` (`.Is | .Match`), `body/block.charmi` (`let` patterns, `let .. else`).
- Struct patterns, string patterns, constant patterns in `check.charmi` (each reports "unimplemented").
- The property test (exhaustive versus enumerating values), body fixtures, and the end-to-end enum `match` program.

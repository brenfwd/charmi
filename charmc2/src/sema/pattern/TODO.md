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

Done (files in this directory):
- `usefulness.charmi`: Maranget usefulness over `Dp` rows, integer interval splitting, witnesses worded as the
  installed compiler words them, unreachable arms and alternatives, work limit (`Blowup`) and depth limit.
  Tested by `usefulness_test.charmi`: witness tables and a property test against listing every value.
- `check.charmi`: `check_pattern` / `check_name` for wild, names (move/copy/ref modes, duplicate and
  per-alternative binding errors), literals, ranges, tuples, structs, enum/option/result cases (`Some`,
  `None`, `.V`, `E.V`), alternatives, matching through references.  Diagnostics in `words.charmi`.
- `deconstruct.charmi`, `known.charmi`: the algorithm's view of real types, flattened once per site.
- `compile.charmi`: the decision tree (`Switch`, `SwitchInt`, `Guard`, `Leaf`), places memoized per step.
- `site.charmi`: `match`, `is`, `let` patterns, `let .. else`, `condition()`; T0201 to T0205.  The body
  routes (`dispatch`, `flow`, `block`) call it.  Fixtures `body/fixtures/patterns` and `pattern_rejects`;
  the driver builds and runs an enum `match` program (`driver/build/compile_test.charmi`).

Left:
- String patterns are done (`Pat.Bytes`, a `Guard` on `==` in `compile.charmi`; fixture
  `body/fixtures/string_patterns`); constant-name patterns are done.  `null` matches the `None` of a
  nullable pointer; a type form where a value pattern is expected is S0001 (fixture
  `body/fixtures/pattern_form_rejects`).
- A type annotation on a `let` pattern reports "unimplemented".  `else |err|` on a result binds the error
  (`site.charmi`, `else_part`); on another pattern `else |other|` binds the whole value that did not match,
  narrowed (`Local.narrowed`): a `match` or `let` on it leaves out what the pattern matched (T0203 for an arm of
  those values or an `else` that never runs).  A `let .. else` whose pattern matches every value is T0203.
- Building an enum value with a payload (`Shape.Circle(2)`) stops a driver build with an internal error, with or
  without a `match` (lowering or backend, not patterns): the end-to-end program matches `Shape.Empty` and
  integers only.

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`charmc2/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "this form of pattern": not handled yet (check, the callee of a call pattern); owner: `sema/pattern`.
- "this kind of pattern in a match": not handled yet (compile); owner: `sema/pattern`.

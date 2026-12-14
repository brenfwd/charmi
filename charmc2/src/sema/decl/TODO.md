# sema/decl/: declarations

Layer 5.  Depends on: layers 0-4, `sema/query`, `sema/resolve`, `sema/tyexpr`, `sema/consteval` (through
queries).  Milestone 1 (functions, structs, enums, constants), 3 (the rest).
Specification: chapter 3 for type declarations, 7 for modules, attributes and visibility; inventory sections 2-4
and 13.

## Owns the queries

The queries are declared in `sema/queries` (key, result, codec, recovery); this directory gives their computes
(`sema.decl.provide.provide`).

- `module_items(module)` (`sema.decl.items`): the declarations of a module from its `module_index`: named items,
  unnamed items (tests, benches, fuzz blocks) and imports.  Items made by a module-level `comptime` block or
  macro call are produced by evaluating them through `expansion` and `const_value`; until `sema/consteval` exists
  such a module stops with `Unimplemented`.
- `signature(function)` (`sema.decl.sig`): parameters (names, types, by-value or reference, compile-time
  parameters, `@noescape` / `@escapes`), result type (including an inferred error set marker), the calling
  convention, `extern`, variadic, `failed` when the head could not be read.  A derived `eql` or `deinit` gets the
  signature the specification gives it (`derived_signature`).  Still `Unimplemented`: a method family.
- `type_of_decl(type)` (`sema.decl.typedecl`): keyed by the `TypeId` (a type made by a type function is keyed by
  that function and its interned arguments, so `List(u8)` written twice is one type).  The shape (fields, cases,
  interface members, distinct and unit shapes), the marks (`linear`, `@repr`, `DISPOSABLE`, derived release,
  section 4.9) and the member table.  Still `Unimplemented`: the parts of a type made by a type function, an
  inferred error set, a closure's type, an associated constant's default, a unit's scale, a niche or
  discriminant that needs evaluating.
- Attributes are not a query: `sema.decl.attrs.check_attrs` / `check_runs` check one place against the table of
  `sema.builtin.attributes` (where each may stand, its arguments, the package that may use it, the start-up
  module's intrinsics) and report into the buffer of the query that reads the place.  An argument that needs
  evaluating (`@send(T.send)`) is `Unimplemented` until `sema/consteval` exists.

## Notes

- Checking a declaration never checks a body.  Field types and signatures are type expressions (`tyexpr/`);
  default values and constants are `const_value` queries.
- Visibility as *declared* is recorded here; whether a use site may see an item is `resolve/`'s.
- Derived members (derived `deinit`, derived equality where the specification gives one) are added to the
  member table here, with a marker, so that every other part of the compiler and every tool sees them like
  written ones.
- Doc comments are kept with the declaration for tools.

## Acceptance

- Fixtures: source in, a dump of the declaration tables out, for every item form in the grammar and every
  attribute in the inventory, including the misuse diagnostics.
- The reject cases whose codes the inventory assigns to declarations.
- A cycle test: a struct that contains itself by value, a constant defined by itself, two type functions that
  call each other, each reported once with the chain.

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`charmc2/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "a niche literal of this form": not handled yet (distinct); owner: `sema/decl`.
- "a niche that needs evaluating": not handled yet (distinct); owner: `sema/decl`.
- "an `@recursive` depth that is computed": not handled yet (attrs); owner: `sema/decl`.
- "an `@send` or `@sync` condition that needs evaluating": not handled yet (attrs); owner: `sema/decl`.
- "items made by a module-level macro call": not handled yet (items); owner: `sema/decl`.
- "the layout of a type parameter in a generic's pre-check": not handled yet (layout); owner: `sema/decl`.
- "the methods of a method family": not handled yet (members, sig); owner: `sema/decl`.
- "the scale of a unit": not handled yet (distinct); owner: `sema/decl`.

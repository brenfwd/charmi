# sema/decl/: declarations

Layer 5.  Depends on: layers 0-4, `sema/query`, `sema/resolve`, `sema/tyexpr`, `sema/comptime` (through
queries).  Milestone 1 (functions, structs, enums, constants), 3 (the rest).
Specification: chapter 3 for type declarations, 7 for modules, attributes and visibility; inventory sections 2-4
and 13.

## Owns the queries

- `module_items(module)`: the declarations of a module.  Starts from `index.FileIndex`; items the index marked
  deferred (inside a compile-time conditional, produced by an item-level macro) are produced here by evaluating
  the condition or asking `expansion`, then indexing the result.  The answer is the module's name table.
- `signature(function)`: parameters (names, types, by-value or reference, compile-time parameters and their
  defaults, `@noescape` / `@escapes`), result type (including an inferred error set marker), attributes, the
  calling convention, whether it is a macro (takes or returns code), whether it is `extern`.
- `type_of_decl(declaration, arguments)`: for a struct, enum, interface, error set, distinct type or unit:
  its `TypeId` and its contents (fields with types, visibility, defaults and annotations; cases with payloads;
  methods and associated items; declared properties such as `linear`, `@repr`, `DISPOSABLE`, derived release,
  section 4.9).  A type made by a type function is keyed by that function and its interned arguments, so
  `List(u8)` written twice is one type.
- `attributes(declaration)`: the compiler attributes and user annotations on it, validated (which attribute is
  allowed where is a table here, from inventory section 13).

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

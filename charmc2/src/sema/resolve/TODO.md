# sema/resolve/: what a name means

Layer 5.  Depends on: layers 0-4, `sema/query`, `sema/decl` (through queries).  Milestone 1.
Specification: chapter 7 (modules, imports, visibility, prelude) and chapter 3 for members and methods;
inventory section 4.

Local names are bound by `index/` from syntax alone.  This directory answers everything else, as queries,
because the answer can depend on compile-time evaluation.

## Owns the queries

- `lookup(scope, name)`: the meaning of a name that is not a local: an item of the enclosing modules, an
  import, the prelude, a package.  The result is one declaration, or a set of candidates with the reason none
  applies (not visible from here, ambiguous, shadowed by an earlier source root), from which the diagnostic and
  its help ("did you mean", "import this") are built.
- `path(scope, segments)`: a dotted path, segment by segment: module, type, associated item, enum case.
- `member(type, name)`: **the one member lookup**.  For a receiver type and a name it returns, in the order
  the specification gives: a field; a declared method or associated item of the type; a method of an interface
  the type satisfies or is bounded by; a built-in method of the type's kind (from `builtin/`'s table); a method
  macro.  With auto-reference and auto-dereference steps recorded in the result.  Every construct that looks a
  member up (method calls, field access, reflection's `has`, completion in the language server) uses this query
  and nothing else.
- `visible(item, from)`: the visibility rule between an item and a use site (private, package, `pub`, and the
  destructuring rule for linear types).

## Hygiene

A name's identity includes the context of the macro expansion that wrote it.  Lookup of a name from a quoted
fragment starts in the macro definition's scope; a name from a macro argument in the caller's (section 6.4).
`index/` records contexts; this directory honours them.

## Invariants

- No lookup result depends on the order in which modules or bodies are checked.
- "Not found" always comes with the data for its help line; no caller builds suggestions on its own.

## Acceptance

- Fixtures for each import form, each visibility level, shadowing between locals, items, imports and the
  prelude, and each step of member lookup, including the ambiguous and invisible cases with their helps.
- The lookup order between locals, module items, imports and the prelude, and how `Some`, `None`, `Ok`, `Err`
  come into scope, are open points in the inventory: observe the installed compiler, have the answer added to
  chapter 7 of the specification, then implement it.
- The reject cases of the name family.

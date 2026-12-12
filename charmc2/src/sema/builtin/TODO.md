# sema/builtin/: what the compiler knows by name

Layer 5.  Depends on: `base`, `types`, `cir`.  Milestone 1 (the core set), 3 (all).
Sources: the specification's builtin and attribute lists (inventory section 13 and the built-in methods of
section 4.6) and `charmc2/inventory/std-contract.md`, which lists every builtin, intrinsic, attribute and
compiler-known library item that the standard library uses, with counts.

Everything the compiler recognises by name is declared here, once, as data.  No other directory compares a
name against a string.

## Tables

- **Builtins** (`@name(...)` expressions): for each, its enum variant, arity and argument kinds, how it is
  typed, whether it is compile-time only, and the function in `body/` or `comptime/` that implements it.
- **Intrinsics** (functions the standard library declares with the intrinsic attribute): the enum
  `cir.Intrinsic` variant each maps to, its signature for validation against the declaration, and its
  semantics in one sentence.  The inventory lists 97 names in namespaces (atomics, memory, bits, floats,
  vectors, threads, fibers, compile-time memory, ...); a declaration naming an intrinsic the table lacks is a
  diagnostic at the declaration.
- **Built-in methods** of primitive and structural types (integers, floats, slices, arrays, options, error
  unions, tuples, references, vectors): for each (type kind, name): signature as a function of the receiver
  type, how it is lowered (an intrinsic, a cast kind, an operator, or inline CIR).  `resolve/`'s `member` query
  reads this table.
- **Attributes**: each compiler attribute, where it may appear, its argument grammar.  `decl/` validates
  against it.
- **Known library items**: the standard-library declarations the language gives meaning to (the prelude's
  names, the entry environment, the allocator and iteration protocols, formatting, the test runner's entry,
  release methods, the items reflection returns).  Each is identified by an attribute on its declaration in
  `std/` where one exists, otherwise by its declaration path listed here; the table says which, and names every
  path-based entry so that it can move to an attribute later.

## Invariants

- The tables are complete: a test parses `std/` and fails on a builtin, intrinsic or attribute that is used
  there and absent here.
- Adding an entry is one row plus its implementation; nothing else in the compiler changes shape.
- No table entry is keyed by a formatted string at run time: names are interned once at start-up.

## Acceptance

- The completeness test above.
- A fixture per builtin and per built-in method: typing, the diagnostics for wrong arity or argument kinds.
- Every row has a one-line doc; `charmi doc` for the compiler's own package lists them.
- `std.target`'s enums are the standard library's (they name systems the compiler does not build for, such as
  Windows); the table maps `targets.Platform` to them by variant name and the completeness test covers it.
- The intrinsic table is checked one to one against section 10.1 of the specification: every name std declares
  with `@intrinsic` has a row, with the signature check, the compile-time rule and the edge behaviour written
  there.

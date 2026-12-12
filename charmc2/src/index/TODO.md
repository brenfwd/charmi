# index/: what a file declares, before anything is resolved

Layer 3.  Depends on: `base`, `source`, `diag`, `syntax`, `project`.  Milestone 1.
The language rules are chapter 7 of the specification (modules, imports, visibility, the prelude).

The index is everything that can be read off the syntax of one file without running code or looking at another
file's contents.  It is computed per file, in parallel, and cached by the file's content.

## Surface

- `FileIndex`, per file:
  - its **items** by name: kind (function, type, constant, interface, macro, test, ...), visibility as
    written, the item's node range and hashes (`syntax.item_hash`), its attributes as syntax, nested items
    (methods and associated items of a type body);
  - its **imports** as written: the path, the alias, what kind of import it is;
  - items whose existence or name is not evident from the syntax (inside a compile-time conditional, produced
    by a macro call at item level): recorded as *deferred* with the node that will produce them;
  - **lexical scopes** of each body: for every name use, the local it refers to, or "not a local" (to be
    resolved by `sema/resolve`).  Hygiene marks (which macro expansion introduced a name) are part of a name's
    identity here.
- A declaration's stable identity is its path: package, module path, the chain of nested item names (and a
  disambiguator for unnamed items such as tests and closures, by order within the parent).  The path table lives
  below this directory, in `base.decl` (`DeclId`, `Segment`, `Decls` with `intern`, `parent`, `segment`,
  `fingerprint`, `write_path`, `parse_path`), because `diag` and `types` name declarations too.  This directory
  fills it and owns everything about what a declaration is.
- `ModuleGraph`: from the project's source roots and every file's imports, which file each import path names
  (per the lookup rules of chapter 7), in which package; the diagnostics for an import that names nothing or is
  ambiguous or shadowed.  Built by following imports from the roots through a `source.Loader`, so only the
  files a program reaches are read.

## What is deliberately not here

- No resolution of a non-local name to a declaration in another module, no visibility check across modules, no
  member lookup: those are `sema/resolve` queries, because compile-time code can change the answer.
- No types.

## Invariants

- A file's index depends only on its bytes (and the hygiene context for expanded code).
- `DeclPath` of an item does not change when other items are added, removed or reordered around it, except for
  the order-based disambiguator of unnamed items.
- Deterministic module-graph order: by package, then module path.

## Acceptance

- Index fixtures: source in, index dump out, for every item kind and import form in chapter 7 and for shadowing
  and nested scopes in bodies.
- The module graph of `std/`, of each package under `pkg/` and of each example equals a stored listing.
- The reject cases of the import and module family that are decidable here report their codes.
- Indexing all of `std/` takes under 100 ms on 16 cores.

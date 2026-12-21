# sema/: what a program means

Layer 5.  Depends on: everything in layers 0-4 (`base`, `source`, `diag`, `targets`, `syntax`, `project`, `index`,
`types`, `cir`) and `interp` through the `Host` interface.  Milestones 1-4.  The language is chapters 2-7 of the
specification; `compiler/inventory/language.md` lists every rule with its section.  This file fixes the structure
that every subdirectory fits into.

## Two kinds of work

**Queries** answer facts about declarations.  A query is a pure function of its key and of other queries; the
engine (`query/`) memoizes it, detects cycles, records what it read, and fingerprints its result.

| Query | Key | Result | Owner |
|---|---|---|---|
| `module_items` | module | the module's declarations, after item-level macros and compile-time conditionals | `decl/` |
| `lookup` | (scope, name) | the declaration a non-local name means, or the candidates and why none fits | `resolve/` |
| `member` | (type, name) | a field, method, associated item, built-in method, interface member; with visibility | `resolve/` |
| `signature` | function | parameter and result types, compile-time parameters, attributes, promises | `decl/` |
| `type_of_decl` | type declaration + arguments | the `TypeId` and its fields, cases, methods | `decl/` |
| `const_value` | constant | its type and frozen value | `comptime/` |
| `satisfies` | (type, interface) | yes with the member mapping, or the first missing or mismatched member | `iface/` |
| `error_set` | function | the set its body can produce (inferred sets) | `errset/` |
| `layout_of` | type | size, alignment, niche and where the parts are, on the session's target; each type drafted once from its parts' answers | `decl/` |
| `instance` | (template, arguments) | the instance's identity and signature | `generic/` |
| `expansion` | macro call site | the syntax the call expands to, with its hygiene context | `macro/` |
| `body` | function or instance | its CIR function, diagnostics and facts for tools | `wire/` (`body/`'s tree, `lower/`) |

**Body jobs** are how the `body` query is computed: bind local names, check into the typed tree (`tt/`), lower to
CIR (`lower/`).  One job owns one arena and one `diag.Buf`; it reads other declarations only through queries.
A body job never writes to shared state.

## Rules that hold everywhere in this directory

- **One path per construct.**  A construct is checked by one function whether it appears in run-time code, in
  compile-time code, in a generic template being checked against its constraints, or in an instance.  The mode is
  data in the job's context, never a second copy of the checker.
- **Errors do not cascade.**  A failed sub-expression has the error type, which is compatible with everything
  and reports nothing further.  A failed query result is cached as failed; its users report nothing of their own
  for it.
- **Demand order.**  Nothing assumes that some other declaration was checked "earlier".  If a fact is needed,
  ask the query.  A cycle is reported by the engine with the chain of declarations.
- **Laziness is semantic** (the specification says what is checked when: bodies reachable from the roots and
  from `pub` items, taken branches only, instances on use).  The rules for what must be checked even though it
  is not reached are in `entry/`.
- **Message texts** are the specification's and the corpus's.  Each subdirectory owns the codes of its part of
  the language; `compiler/inventory/language.md` section 12 assigns them.
- **Facts for tools** (the type of each expression, what each name refers to, where an instance came from) are
  recorded by the job into a `Facts` table only when the session asks for them.

## Context types

- `Db`: the session's query engine plus the intern pool, the module graph, the settings.  Shared, read-mostly.
- `Cx` (`sema/ctx`): one check's state: the function being checked, its scopes, the expected result type, loop
  and label stacks, captures of the closure being checked, the mode, the typed-tree builder, the diagnostics
  buffer, and the views through which the siblings call back into the checker and regions are evaluated.
  Exclusive to the job; created and ended by `body/`.

## Acceptance for the directory

The milestone tables of `PLAN.md`: the corpus without the standard library (M1), the safety families (M2,
with `analysis/`), the whole corpus and the standard library's tests (M3), all through CIR.  Checking the
compiler's own sources on 16 cores: elaboration under 1.5 s.

## Decided with the query engine (read with the text above; where they differ, this wins)

- Names: `Engine(Host)` is the shared engine (tables, generations, the saved table); `Host` is this directory's
  shared context (pool, declarations, module graph, settings); `Db(Host)` is the per-job handle that holds the
  asking computation's frame stack.  A compute function is `fn(db: &Db(Host), key: &Q.Key) Stop!Q.Result` and
  asks through `db.get(Q, key)`.  It may not hand its `get`s to jobs it spawns.
- A query declaration is a type (`Key`, `Result`, `KeyCodec`, `INFO`, and the hooks `fingerprint`,
  `recover`, `save`/`load`; `sema.query.decl`).  All declarations live in `sema/queries/`
  (declarations only, no compute functions), which every stage may import; a stage registers its compute
  function with `engine.provide(Q, f)`.  This is how a stage asks for a result a later stage computes.
- Cycles: every member of a cycle gets the result of its declaration's `recover(db, &key, &Cycle)` and nothing
  else, whatever the entry point; the chain starts at the member with the least stable key, and a query that
  wants one diagnostic per cycle reports only when it is first in the chain.  `recover` may ask non-cyclic
  queries only.
- Depth is bounded by memory, not by a limit that programs can observe: the engine continues deep computations
  on fresh stack segments.  Limits the language defines (instantiation depth, compile-time evaluation steps)
  are counted by the stage that owns them, as a function of the key.
- Long-lived sessions reuse results by reference across revisions (immutable generations); a cold process
  reuses them through the saved table.  Both go through the same verification.
- Verification trusts a result whose recorded reads are unchanged, so every input is a `get`.  Two computations
  that exchange something outside the table both call `Db.untracked`: their records say `rerun`, and every later
  session computes them again, as it does a member of a cycle.  A closure type's parts are the one case: the
  check that holds the literal makes them, and what that check asks for (an instance with the closure as an
  argument) reads them while it runs.  Validating either would ask for the other in the middle of it (a false
  T0002), so both run again; their users are reused when the results are the same.  The cost is one check per
  session of every function that holds a closure.  Making the parts a part of the closure type's key (rustc's
  closure signature in the type's arguments) would let both be validated.
  `driver/build/warm_edits_test.charmi` holds one edit per input that was once missed.

## Decided with the typed tree and the query declarations (this wins over the text above)

- The queries are: four inputs (`item_head`, `item_body`, `module_index`, `settings`: they read the index and
  the settings and nothing else, and are what an edit changes), the eleven of the table above, and `checked`.
  `attributes`, `path` and `visible` are plain functions over them.
- **A function is checked exactly once per revision.**  `checked(item)` is the check; its result is small (the
  body's error sources, the callees whose inferred sets flow in, the failure flag).  `error_set` reads
  `checked`, never `body`.  `body` reads `checked` and `error_set`, then lowers.  The typed tree is in no
  result: the checker leaves it in the session's table of pending trees and `body` takes it from there (and
  checks again only in the rare case that it is gone).  That table can never change a result.
- `@in_comptime()` is a node of the tree; `body` holds the run-time CIR and, only for bodies that contain the
  node, a second CIR for the interpreter.  Checking is never done twice for it.
- Operators and cast kinds in the tree are `cir.inst`'s own enums; builtins are named by `sema/builtin`'s row
  ids.  A failed sub-expression has the type `ERROR` (a primitive of `types`), which never reaches CIR.
- Equality and ordering of aggregates are calls of derived members; a derived member is a real function whose
  tree is made without syntax.
- Closures are checked inside the enclosing body job; `body`'s result holds one CIR function per closure.
- `const_value`'s key is (item, `Slot`): `Value` (a constant's initializer, an instance's value),
  `Default(N)`, `Discriminant(N)`, `AttrArg(attr, arg)`, `Expr(node)` (any other compile-time position).
- The checker's context, and the interface through which `pattern`, `errset` and `closure` call back into the
  checker, live in a directory of their own below them, `sema/ctx` (contract to be written with `body`'s
  design).
- Every stage reaches two session tables through `Host` (`sema/queries`): the table of pending trees
  (`pending.Pending`: a typed tree the checker leaves for `body`, freed at the generation's end if not taken) and
  the parsed-tree cache (`items.ItemSource`: the driver provides the trees the index parsed; they stay, bounded
  and evictable, across generations; a miss is parsed on a sized job stack, since the parser needs more than a
  job segment).

## Decided with the body checker's design (this wins over the text above)

- `sema/ctx` holds the checker's context and the `Checker` / `Evaluator` interfaces; `sema/wire` is the top of
  `sema/`: it registers every compute function, computes `body` (the parked tree, lowered) and implements the
  `Evaluator` (a compile-time region of a body: lowered, run in `interp`, frozen).  `body/` owns `checked`.
- A template's compile-time type parameter is `types.key.TypeKey.Param`; `member` answers from its bound.
- A view (`dyn`) is never stored in `Host` or in anything shared: the checker's views live in the job's `Cx`.
- A check's nominal facts are a job-local `types.facts.Table` it fills through `Cx.ensure_facts` (`body/TODO.md`,
  Type facts).  Contract item: a generic facts source in `types/` that asks `type_of_decl` itself on a miss, as
  rustc's `tcx.adt_def` / `type_of` and rust-analyzer's salsa queries do, so that no reader has to ensure first;
  deferred (2026-12-13).

## Left by sema/resolve and sema/tyexpr (their TODO.md files are done)

- Hygiene: `lookup` does not yet start a name a macro wrote in the macro definition's scope
  (section 6.4); it waits for `index/`'s expansion contexts and the macro slice.
- `visible` has no destructuring rule for linear types yet (`TypeDecl.destructure` exists now); the
  pattern checker of `sema/body` asks it.
- `member` of a type on the type (`T.size`, `T.fields`): no reflection-member table exists in
  `sema/builtin`; until `sema/consteval` adds one these are `none missing`.
- `member` of a variant has no visibility of its own (`pub(test)` variants): `TypeDecl` has none.
- The well-formedness rules of chapter 3 that need the type's facts (what may be an array element,
  an option payload, a compile-time-only type at run time) are the checker's, with `types.facts`.
- A type nested deeper than `tyexpr.site.NESTING` (32) stops the computation (`Exhausted`) instead
  of a diagnostic at the type.

## Type bodies a macro expansion writes (`sema/queries/expanded`, `sema/macro/bodies`)

- Identity: `<macro module>::expansion#N`, `N` = low 32 bits of the fingerprint of the expansion's
  text and the body's offset in it (next free number on a collision).  One call key is one
  expansion, so every check that reads it names the same nominal type (`NominalKey`, no args).
- Kept: `body/macro_call` keeps each outermost body of an expansion it reads as `Derived` items
  (`const expansion = <body>`, one per declaration inside), so `Written`, `type_of_decl` and member
  checks read it like a written item; `tyexpr.declared.body_type` finds it again from the syntax.
- Diagnostics name it by that path.  Open: hygiene (the kept text is read with the user's mark in
  the macro's module, so a name an argument brought in is not found) and captures of the
  expansion's block locals (`const $Db = ..` named inside the body): both still N0001.

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`compiler/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "lower: a spawn of a closure made elsewhere": not handled yet (call); owner: `sema/lower`.
- "lower: this runtime builtin as a call": not handled yet (call); owner: `sema/lower`.
- "compiling on this host": not handled yet (target); owner: `sema/queries`.
- "the compile-time-only built-in types": not handled yet (names); owner: `sema/tyexpr`.
- "units of measure in a type": not handled yet (walk); owner: `sema/tyexpr`.

## Left by the std census (lane STD3, 2026-12-21)

Each blocks one std test file (`./x test std/<file>`); the design is what the fix needs.

- std/rpc: B0103 in `transport.identity_of`.  `x509.Chain.leaf()` gives an owned `?Cert` whose handle went
  through `pem.detached` (an integer round trip, which carries no loan), but the borrow analysis reads no summary
  for a callee in another module of the package and falls to the type-based rule: the raw pointer in `Cert` fits
  anything, so the result borrows `peer` and `leaf.deinit()` keeps it.  Repro: `fn f(@noescape chain: &x509.Chain) u32
  { let leaf = chain.leaf() ?? return 0; leaf.deinit(); 1 }` (a same-module copy of the types passes).  Owner:
  `analysis/borrow` (summaries across modules), not sema.
- std/units: `x.to(U)` (T1102) and the rounding forms `to_round`/`to_floor`/`to_ceil`/`checked_to`, plus
  product units in scale expressions (`*` of two types, T0006).  Adapt the old compiler's
  `charmc/src/sema/distinct.charmi` `check_to`/`to_target`/`exact_to`/`check_to_mode` (2d9c9721): resolve `U`
  as a type argument, require the same root quantity (`sema.body.units.same_quantity`), fold the scale ratio
  `num/den` of both units and emit a multiply-divide on the base number, rounding by mode; hooks:
  `sema.body.method.report_distinct_method`, `sema.body.units`, `sema.body.operand.Numbered.scale`.
- std/build: "compile-time builtins and reflection" (`sema/consteval/host.charmi`): the build script's
  comptime host calls.  Needs the host-call table to answer the `std.build` reflection rows; not contained.
- std/fiber/wake: "generic functions as values" (`sema/body/names.charmi` `decl_value`): taking a generic
  function as a value needs an instance chosen by the expected `fn` type (infer the comptime arguments from the
  parameter types, as a call does) and a function value of that instance.
- std/syntax: "a function value in a frozen object" (`driver/build/object.charmi`): a comptime table holding
  `fn` values needs the object writer to emit a relocation to the function's symbol for a `.Fn` value.
- A member of a later type body (after `return struct { .. }` in a `comptime if`) that reads a field of `Self`
  when the body has a field typed by a parameter (`tag: T`) ICEs in layout ("a type parameter of a template has no
  layout") while lowering the instance; the same member without the `T` field, or in the first body, works.
  `Self` in the instance is a generic (`sema.decl.sig.site_of`, `sema.tyexpr.declared.later_body_self`); the
  remaining `Param` comes from elsewhere in the instance body.

## Error tolerance (after the cutover; `compiler/ROADMAP.md` area 8)

1. A poison type: every error flows through one error type that suppresses cascades (rustc `TyKind::Error`); a lint,
   no baseline, that no diagnostic site returns a plain value.  2. Dev builds defer a broken item to a run-time trap
   (GHC `-fdefer-type-errors`) through `driver/build/traps`.  3. Marked holes make sema total (Hazel, POPL 2024),
   one directory at a time, every diagnostic site returning a marked result, zero findings per directory.
   Constraint-based blame (SHErrLoc) is skipped for now.  Item isolation (signature and body queries) exists.

## Gaps tests/unit skips

What tests/unit tests and this directory does not do yet: each row is skipped by `@gap` on the tests
that need it (tests/unit/gaps.py).  A row goes, with its decorators, when the work lands.
- gap: ICE: body
- gap: ICE: classify: `Self` outside the shape of an interface
- gap: ICE: closure: an undeclared parameter
- gap: ICE: interp: a place without a type
- gap: N0103 names the item a test-only member belongs to
- gap: `@embed_dir` options, links and depfiles
- gap: `@embed_file` options and diagnostics
- gap: a type that names itself through `List` (false T0002)
- gap: diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py
- gap: docs/by-example programs and `charmi test` names
- gap: examples/notes (N0001 `std`)
- gap: not implemented: `?` in a closure whose result is not written
- gap: not implemented: `@embed_dir` in a program that does not import `std.embed`
- gap: not implemented: a type body outside a declaration
- gap: not implemented: or_dispose of a generic type
- gap: std rules: SAFETY comments check of tests/unit/test_std.py
- gap: std.json `Formatted.write_to` (false T0101)
- gap: std.pipe layers of an `Io` stack (C0005)

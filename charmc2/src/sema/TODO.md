# sema/: what a program means

Layer 5.  Depends on: everything in layers 0-4 (`base`, `source`, `diag`, `targets`, `syntax`, `project`, `index`,
`types`, `cir`) and `interp` through the `Host` interface.  Milestones 1-4.  The language is chapters 2-7 of the
specification; `charmc2/inventory/language.md` lists every rule with its section.  This file fixes the structure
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
| `instance` | (template, arguments) | the instance's identity and signature | `generic/` |
| `expansion` | macro call site | the syntax the call expands to, with its hygiene context | `macro/` |
| `body` | function or instance | its CIR function, diagnostics and facts for tools | `body/` → `lower/` |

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
  the language; `charmc2/inventory/language.md` section 12 assigns them.
- **Facts for tools** (the type of each expression, what each name refers to, where an instance came from) are
  recorded by the job into a `Facts` table only when the session asks for them.

## Context types

- `Db`: the session's query engine plus the intern pool, the module graph, the settings.  Shared, read-mostly.
- `BodyCtx`: one job's state: the function being checked, its scopes, the expected result type, loop and
  label stacks, captures of the closure being checked, whether the code runs at compile time, the typed-tree
  arena, the diagnostics buffer.  Exclusive to the job; created and dropped by `body/`.

## Acceptance for the directory

The milestone tables of `PLAN.md`: the corpus without the standard library (M1), the safety families (M2,
with `analysis/`), the whole corpus and the standard library's tests (M3), all through CIR.  Checking the
compiler's own sources on 16 cores: elaboration under 1.5 s.

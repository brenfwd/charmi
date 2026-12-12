# sema/tt/: the typed tree

Layer 5.  Depends on: `base`, `source`, `types`, `syntax` (node identities only).  Milestone 1, with `body/`.

The typed tree is the checked form of one function body: every node has a type, every name is resolved, every
implicit step (coercion, auto-reference, an inserted release, a desugared operator) is explicit.  It exists
between checking and lowering of one body and is freed with the job.  Nothing outside `sema/` reads it; tools
get what they need from the `Facts` the job records.

## Shape

- Flat arrays in the job's arena.  A node: kind (one byte), `TypeId`, the syntax node it came from (relative
  to the declaration), and two 32-bit slots; wider payloads in a side array.  20 bytes.
- Node kinds are the *checked* constructs, fewer than the syntax's: literals and constants; local, parameter,
  capture and static references; field, case-payload, index and slice projections; unary and binary operations
  with a typed operator; coercions with a kind; calls with a resolved callee (function, instance, function
  value, interface method, built-in method, intrinsic); aggregate construction; blocks, `let`, assignment;
  `if`, `match` as a decision over patterns (from `pattern/`), loops, `break`, `continue`, `return`; `defer`
  and `errdefer` with their resolved call; error propagation (`?`, `??`, `try`) with the conversion applied;
  closures with their capture list; `unsafe` regions; compile-time-known values already folded to constants.
- Places and values are distinguished in the node kind, so lowering never guesses whether something is
  assigned to or read.
- Every node kind has a view type, as in `syntax/`; `match` over the kind enum is exhaustive everywhere.

## Surface

- `Builder` (used by `body/` and its sibling directories) and reader views (used by `lower/`, `pattern/` and
  the lints' body hook).
- `dump(tree)`: a text form for tests of checking (source in, typed tree out).  One direction only: nothing
  parses it.

## Invariants

- A finished tree contains no unresolved name, no inference variable and no error node on a path that lowering
  will take: a body with errors is not lowered.
- Size test: the node record is 20 bytes.

# sema/lower/: from the typed tree to CIR

Layer 5.  Depends on: layers 0-4, `sema/tt`, `sema/pattern`, `sema/builtin`.  Milestone 1.
Specification: section 8.2 (what CIR makes explicit), 4.6 (the `defer` rules), 5 (which operations carry
obligations); the target is `cir/`'s contract.

One function body in, one CIR function out, in a single walk of the typed tree.  A compile-time region's tree
(made by the checker, lowered by `sema/wire` for the `Evaluator`) is lowered like any tree: a nullary body whose
function is run by the interpreter and never emitted.  Lowering decides nothing about
the language: every decision was made by checking and is in the tree.

## What it makes explicit

- **Temporaries and places**: each value-producing node gets a local or writes into the destination it was
  given (destination-passing, so aggregates are built in place and never copied through a temporary).
- **Moves, copies, borrows**: each operand is tagged from the type's class and the context; reborrows and
  two-phase argument borrows (section 4.4) are emitted in the order the specification gives.
- **Control flow**: blocks and edges for `if`, loops, `match` (from `pattern/`'s decision tree), short-circuit
  operators, `break`/`continue` with values, early returns.
- **Scope exits**: at every exit of a scope (normal end, `return`, `break`, `continue`, propagation), the
  pending `defer` and `errdefer` calls of the scopes being left, innermost first, as `cir.Deferred`
  instructions; the releases of already-evaluated linear operands when a later operand of the same literal or
  call leaves early (section 4.6); `StorageDead` for the scope's locals.
- **Obligations**: every operation that chapter 5 gives an obligation gets one, with the kind and the source
  position that its diagnostic or trap message will show.
- **Calls**: the resolved callee, arguments in evaluation order, the result destination; calls that never
  return end their block.
- **Constants**: compile-time values become `Const` operands; constant aggregates become statics.
- **Source positions** for every instruction, relative to the declaration, and the mapping of locals to source
  names for debuggers.

## Invariants

- The output passes `cir.verify`.
- Evaluation order in CIR is exactly the typed tree's.
- No type checking, no name lookup, no diagnostics about the user's program (anything that would need one is a
  missing check upstream: ask).
- Linear in the size of the tree; allocation only in the job's arena and the CIR builder.

## Acceptance

- Fixtures: typed-tree dump in (produced from source by `body/`), CIR text out, per construct; each of the
  specification's `defer` examples; each obligation kind.
- Differential: every run case of the current milestone gives the same output when its CIR is executed by
  `interp/` as when compiled.
- Speed: at least 1 million typed-tree nodes per second per core.

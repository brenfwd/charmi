# analysis/callgraph/: checks over the whole program

Layer 6.  Depends on: `base`, `source`, `diag`, `targets`, `types`, `cir`.  Milestone 2.
The rules are section 5.5 of the specification (recursion and stack bounds), the `@no_trap` rule of chapter 5,
and the target rule of section 8.3 (a call that reaches a module the target cannot support).

## Input

Only summaries and frame sizes: never CIR.  The graph is built from each function's summary (what it calls,
directly; which function values and interface methods it may call, as sets).

## What it does

- Strongly connected components and their levels: the order in which `analysis/` summarizes functions, and the
  detection of recursion.  Unbounded recursion is the diagnostic of 5.5; a function marked with a recursion bound
  is checked at run time by its prologue.
- The stack bound of every entry point (main, each thread entry, each fiber entry): the longest path of frame
  sizes, with the bounded-recursion multiplier, compared with the stack the program was given (5.5).  Frame
  sizes arrive from the back end after code generation; the check runs then.
- Reachability from the program's roots: functions never reached are not emitted, and a reachable call into
  functionality the target lacks is reported at the call.
- Transitive facts: "may trap" for `@no_trap`, and any other property the specification defines over the call
  graph.

## Surface

- `Graph.build(summaries)`, `components()`, `levels()`, `check_recursion(out)`, `check_stack(frames, limits,
  out)`, `reachable(roots)`.

## Invariants

- Deterministic: components and levels are ordered by the functions' stable names.
- Incremental: adding or changing one function's summary updates the graph without rebuilding it.

## Acceptance

- Fixtures (summaries in a text form, expected components, levels and diagnostics): self-recursion, mutual
  recursion, recursion through a function value and through an interface method, bounded recursion, a deep
  non-recursive chain that exceeds a stack limit, an unreachable function.
- The reject cases of the recursion and stack codes pass once the pipeline exists.

# analysis/: what the compiler proves about a function

Layer 6.  Depends on: `base`, `source`, `diag`, `targets`, `types`, `cir`.  Milestone 2.  The rules are chapters 4
and 5 of the specification; this file fixes how the analyses are organized.  Subdirectories: `flow/`, `linearity/`,
`borrow/`, `ranges/`, `callgraph/`.

## One function, one job, three results

```
pub fn analyze(ctx: &Ctx, f: &cir.Function, env: &Env, out: &mut diag.Buf) Stop!Analyzed
```

- `Env` answers what the analyses need from outside the function, and nothing else: classification of types
  (from `types/`), and the **summary** of any function `f` calls (below).  It is an interface, so fixtures supply
  summaries by hand.
- `Analyzed` holds the function's side tables (`cir.Proofs`, `cir.Defers`), its own `Summary`, and the facts
  tools ask for (where a value was consumed, which borrow blocks a use).  The CIR itself is never modified.
- Inside, `flow` is built once and shared; then linearity, borrows and ranges run, each as a dataflow problem
  over it.  They are independent of each other except where the specification says one uses another's result
  (the resolution of `Deferred` instructions comes from linearity and is visible to the others).

## Summaries: what crosses a call

`Summary` is the only thing one function's analysis may know about another function:
- for each reference parameter, whether the result may hold it and whether it may be kept beyond the call, and
  the finer result relation of section 4.4 (into the referent's own memory, or only what the referent holds);
- the annotations `@noescape` and `@escapes` as given;
- whether the function may recurse, its frame size once known, and what it calls (for `callgraph/`).
  Nothing about `@no_trap` is transitive, so a summary carries no trap fact.

Summaries are computed bottom-up over the call graph.  Functions of one strongly connected component are
summarized together, to the smallest summaries that cover every body (4.4).  The scheduler in `driver/` runs the
components level by level; this directory provides `summarize_component(functions) List(Summary)`.
`callgraph/`'s `Graph.set` returns a `Change` (`Added | Positions | Structure`): `Positions` leaves the levels as
they were; `Structure` (what the function calls changed) recomputes the graph in one linear pass, and the next
question for the levels gives the fresh ones.  The scheduler uses it to decide what to re-summarize.
A summary has a fingerprint: a caller is analyzed again only when a callee's summary changed, not when its body
did.

## Invariants

- The result for a function depends only on its CIR and the summaries it asked for.  Diagnostics and tables are
  identical whatever the order or thread on which functions are analyzed.
- Every diagnostic text and code is the specification's; where the specification describes a message's content
  (what a linearity error names, 8.5), the fixture checks it.
- No analysis reads syntax or the typed tree; if it seems to need to, CIR is missing something: ask.
- Range analysis: a sequence's index is bounded by its `len(p)` term, and a copy loop into an array
  is proven through the chain `i < len(text) <= K <= array length`.  Every link is a difference row of
  `len(text)`, which also holds the iterator's copy, the narrowed result of `try_from`, and the loop
  counters; `ROW_MAX` (16) is the least that keeps the chain through a checked-length copy with an early
  return (`Cpu.init`, regression `compile_test`).  A relation the rows drop is lost, never invented:
  the cap only costs precision, so a program that needs more rows is rejected with P0001, not
  miscompiled.

## Acceptance

- Each subdirectory's fixture suite (CIR text in, diagnostics and tables out), written from the specification
  rule by rule before the implementation.
- Every reject case of the linearity, borrow and no-panic families passes once `sema/` produces CIR; until then
  the cases that need no standard library are translated to CIR fixtures by hand for the rules they cover.
- Analysis of the compiler's own functions on 16 cores takes under 1.5 s, and a body edit re-analyzes that
  function and only the callers whose summaries changed (measured, recorded).

## Gaps tests/unit skips

What tests/unit tests and this directory does not do yet: each row is skipped by `@gap` on the tests
that need it (tests/unit/gaps.py).  A row goes, with its decorators, when the work lands.
- gap: false P0201 (recursion) and P0001 (index range) in the std and examples sweeps of tests/unit/test_discarded_error_union.py
- gap: recursion and stack checks (P0202) of tests/unit/test_callgraph.py

## Open refusals

- A server whose state holds a `web.Push` is refused in `std/http/server.charmi` (L0104 and B0101 at `stop_all`,
  B0001 and B0101 at `decoded`): the summaries of the calls that serve a connection say that borrows of the stop
  channel and of the body buffer may be stored behind the state, which the code does not do.  The same server
  without the `web.Push` field is accepted.  It is what `charmi check` of fridgie ends with.

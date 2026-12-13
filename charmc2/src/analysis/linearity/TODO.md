# analysis/linear/: linear values are consumed exactly once

Layer 6.  Depends on: `base`, `source`, `diag`, `types`, `cir`, `analysis/flow`.  Milestone 2.
The rules are sections 4.1-4.3 and 4.5-4.9 of the specification.  Implement them from the text, rule by rule;
each rule gets fixtures before code.

## What it computes

- Per program point, for every local of a linear type and every tracked path into it, a state: live, consumed,
  consumed in part (which fields), not yet initialized; and for places of type `?T` with linear `T`, whether the
  place is known to hold `None` (4.1 rule 5, 4.3).  A forward dataflow problem over `flow`.
- The resolution of every `cir.Deferred`: at that exit, are the call's named values all live (the call runs and
  consumes them), all consumed (skip), or mixed (the diagnostic of 4.6)?  The result is the `Defers` table.
- The diagnostics of the linearity family, with what section 8.5 requires them to name: the value, where it was
  created, and the path on which it escapes.  The path is reconstructed from the solution, not searched for by a
  second analysis.
- For tools: where each linear value is consumed, and for each unconsumed value the methods that would consume
  it (the names come through `Env`).

## Design notes

- The state of a struct is the join of its fields' states; a field path is tracked only when some instruction
  moves or assigns that field separately.
- Joins: differing states at a merge are the diagnostic of 4.3 unless one side cannot be reached.  A value
  consumed inside a loop but defined outside it is found at the loop header's join.
- The analysis reads operand tags (`Move`, `Copy`) as the truth about consumption; it never re-derives them from
  types.
- Warnings about releases that are redundant or never run (4.6) come from the same solution.

## Acceptance

- A fixture per diagnostic code of the family and per numbered rule of 4.1, plus the specification's own
  examples in 4.6-4.9 translated to CIR, each with expected diagnostics and `Defers` table.
- The reject and run cases of the family (the test inventory lists them by code) pass once CIR for them exists.
- Property test: for generated straight-line CIR, the analysis accepts exactly the programs in which every
  linear local is moved exactly once on every path (checked by brute-force path enumeration in the test).

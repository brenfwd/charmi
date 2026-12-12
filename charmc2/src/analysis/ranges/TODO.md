# analysis/ranges/: proofs instead of panics

Layer 6.  Depends on: `base`, `source`, `diag`, `types`, `cir`, `analysis/flow`.  Milestone 2.
The rules are chapter 5 of the specification: which operations carry an obligation, what counts as a proof, and
what happens to an obligation that is not proven (a trap at run time for overflow of `+ - *`; a compile error for
the others, and for every unproven overflow inside a `@no_trap` function).

## What it computes

- For each integer-valued place at each point, what is known about its value, as far as chapter 5 requires the
  compiler to know it.  A forward dataflow problem with widening at loop headers, refined on branch edges by the
  condition tested.
- For each obligation in the function: proven, or not.  The `Proofs` table records the result; the diagnostics
  of the no-panic family are reported for those that must be proven.
- The facts the LLVM back end may assert (range metadata, no-wrap flags, in-bounds): exactly the proven ones.

## The abstract domain is the specification's

The set of facts the analysis tracks and the ways they flow (comparisons with constants and with other values,
lengths of slices and arrays and what indexing them requires, loop counters, `min`/`max` and masks, results of
conversions, facts carried by range types and by function results) is whatever chapter 5 says the compiler
proves: no more, so that programs do not depend on an implementation's cleverness, and no less.  Before coding,
write the chapter's rules down as a list of inference rules in the module documentation, each with its section,
and get any rule the chapter leaves open decided by the design owner.

## Design notes

- Represent a value's knowledge as an interval plus a small set of relations to other places (`x < len(s)`,
  `x <= y + c`); keep relation sets bounded so that a block's transfer is near-linear.
- Function calls: a callee's result facts come from its signature and range types, never from its body, so that
  a change inside one function cannot break a proof in another.
- Widening must terminate on any loop within a fixed number of rounds; narrowing afterwards is one pass.

## Acceptance

- A fixture per diagnostic code of the family and per rule of the list above, including every example in
  chapter 5.
- The reject and run cases of the family pass once CIR for them exists.
- Soundness test: generated CIR functions over small integers are executed by the interpreter on all inputs of a
  bounded domain; no obligation the analysis marked proven ever fails.
- Stability test: a proof that holds in a fixture still holds when unrelated instructions are added before and
  after it.

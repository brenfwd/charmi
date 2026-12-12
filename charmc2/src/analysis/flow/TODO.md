# analysis/flow/: control flow and the dataflow solver

Layer 6.  Depends on: `base`, `cir`.  Milestone 2, first in the directory.

## Surface

- `FnFlow`: computed once per function and shared by every analysis: predecessors and successors, reverse
  post-order, dominators, loops (headers, bodies, exits, nesting), reachability, and per-local liveness.
- A generic forward and backward **solver**:

  ```
  pub const Problem = interface {
      type Fact
      fn bottom(self: &Self) Fact
      fn entry(self: &Self) Fact
      /// Joins `from` into `into`; true when `into` changed.
      fn join(self: &Self, into: &mut Fact, from: &Fact) bool
      fn transfer(self: &Self, fact: &mut Fact, at: cir.InstId) void
      /// A fact may differ per outgoing edge (a branch that tests a condition).
      fn edge(self: &Self, fact: &Fact, from: cir.BlockId, to: cir.BlockId) Fact
  }
  pub fn solve(comptime P: Problem, p: &P, flow: &FnFlow, ctx: &Ctx) Stop!Solution(P)
  ```

  The solver is instantiated per problem at compile time (no dynamic dispatch), iterates in reverse post-order
  with a work list, and supports widening at loop headers for problems that need it (`ranges/`).
- `Solution`: the fact at each block entry, and a cursor that replays a block to give the fact before any
  instruction, so analyses store one fact per block, not per instruction.

## Invariants

- Linear in blocks plus edges for the structures; the solver's cost is the problem's.
- Iteration order is a function of the CFG alone, so results never depend on scheduling.

## Acceptance

- Structures tested on fixture CFGs: straight line, diamonds, nested and irreducible loops, unreachable blocks,
  a function of one block, 10,000 blocks in a chain.
- The solver tested with two textbook problems implemented in the tests (reaching definitions, liveness) against
  expected facts.

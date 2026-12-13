# backend/native: global register allocation

The contract of a later lane.  Today `alloc.charmi` allocates each block alone: LIR's virtual registers never
cross a block (`backend/lir`'s block-local rule), so the lowering keeps every value that is live across a block
boundary in a slot, and every loop-carried value costs a store and a load on each iteration.  This file says
what replaces that.  Nothing here changes the `Machine` interface: `constrain`, `encode`, `move`, `spill`,
`reload` and `RegFile` stay as they are.

## Precedent

- Cranelift's regalloc2 (the "ion" backtracking allocator: live ranges grouped into bundles, a priority queue
  by spill weight, eviction and splitting, a parallel-move resolver, and a symbolic checker), itself modelled
  on LLVM's greedy allocator (`RegAllocGreedy`: live-range splitting around calls and loops, spill weight by
  loop depth).
- Wimmer and Franz, "Linear Scan Register Allocation on SSA Form" (CGO 2010), as V8 and HotSpot C1 use it: the
  fallback if the speed target below is missed, at the cost of coarser splitting.
- Cranelift's CLIF and MLIR for block parameters; Braun et al., "Simple and Efficient Construction of SSA
  Form" (CC 2013), as Cranelift's frontend builds SSA while it lowers.

## Steps

1. LIR (`backend/lir`, its contract first): blocks take parameters and branches pass arguments; a value may be
   used in any block its definition dominates.  The verifier checks dominance (Cooper, Harvey and Kennedy's
   iterative dominators) and argument counts and classes.  The lowering keeps a CIR local of register
   representation in values across blocks, placing block parameters on the fly (Braun et al.), instead of a
   slot; `eval` and the toy machine follow.
2. Liveness: live-in and live-out sets per block by backward dataflow over the reverse postorder, and the loop
   depth of every block from the dominator tree's back edges.
3. Live ranges: the instructions numbered in block layout order, two points each (uses, then results); every
   value's live range is a sorted list of `[from, to)` point ranges, its uses carrying the `Use` and `Def`
   constraints `Machine.constrain` gives today (`Fixed`, `Reg`, `RegOrStack`, `Tied`, `Out`).
4. Bundles: the values joined by a block-parameter move or a `Tied` result are merged into one bundle when
   their ranges do not overlap, so that the move disappears.
5. Allocation: bundles in a priority queue by spill weight (uses weighted by 10 to the loop depth, over the
   range's length); each physical register keeps its allocated ranges in an ordered map.  A bundle takes a free
   register in the `RegFile` order, or evicts bundles of lower weight, or is split: before its first conflict,
   around a call that clobbers its register, at a loop's entry and exit.  What no register takes goes to a
   spill slot, one per spilled bundle, never reused within a live range.
6. Resolution: on each edge the values whose location differs between the two ends, and the block arguments,
   become one parallel move (critical edges split first); cycles are broken through the machine's scratch
   register (x86-64 `r11`, `xmm15`), or a spill slot where a bank has none.
7. Emission: `Emit` keeps giving `encode` the location of each use and result per instruction, so the target
   directories do not change.

## Acceptance

- Every fixture of `backend/lir`, `backend/native` (`stress.lir`, the allocator fixture) and `backend/x86_64`
  runs as today on the toy machine and on the processor (`backend.x86_64.run_test`), with every optional group
  and with none.
- A checker in the style of regalloc2's runs on every fixture and on the LIR fuzzer's output: for each use, the
  location the allocation gives holds the value the use names, by a symbolic forward dataflow over the
  allocated code.
- A loop that carries values (`for i in 0..n { sum += i }` lowered from CIR) has no load or store in its body
  on x86-64.
- Code: on `backend.native.speed_test`'s sample the loads and stores the allocator adds (`Traffic`) fall by half or
  more against the block-local allocator, measured with the same sample in the same run.
- Speed: at least 1 million LIR instructions a second on one core for that sample (the block-local allocator
  measures about 2.6 million: `backend.x86_64.speed_test`), recorded with the command, the load and the
  minimum of the runs.  Missing it is a reason to switch step 5 to Wimmer's linear scan, not to drop splitting.
- Determinism: the same function, target and options give the same bytes whatever the thread count.

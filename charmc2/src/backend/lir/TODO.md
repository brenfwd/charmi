# backend/lir/: the low-level IR of the native back end

Layer 7.  Depends on: `base`, `targets`, `types`, `cir`, `backend/abi`.  Milestone 1.  Surface frozen before
`backend/native`, `backend/x86_64` and `backend/arm64` start.

LIR is a portable assembly language: what a simple register machine would execute, with no machine named.  A
target is an encoder for it; adding one must not require a change here.  Its purpose is fast, debuggable code for
development builds, not optimized code: release builds go through `backend/llvm`.

## The machine it describes

- **Virtual registers** (`VReg`), unlimited, each with a class: integer of 8, 16, 32 or 64 bits, or floating
  point of 32 or 64 bits.  A 128-bit integer is two 64-bit registers; a vector is lowered to scalars or to a
  stack slot here (full-quality vector code is the LLVM back end's job).
- **Every virtual register is local to one basic block.**  A value that lives across blocks is kept in a stack
  slot by the lowering.  This is the baseline-compiler design: named variables are always in memory, where a
  debugger finds them, and register allocation needs no liveness analysis across blocks.
- **Stack slots**: size and alignment; addressed by `slot + offset`.  The frame is laid out by `backend/native`.
- **Memory** is explicit: `load` and `store` name a width, an extension and an address; an address is a base
  register or slot, an optional index register with a scale of 1, 2, 4 or 8, and a constant displacement, or a
  symbol plus addend.  Targets that lack a form legalize it.
- **No flags.**  Comparison is fused with its use: `cmp_branch(cond, a, b, then, else)`, `cmp_set(cond, a, b)`,
  `select(cond, a, b, x, y)`.  Checked arithmetic is one instruction that traps on overflow
  (`add_trap`, `sub_trap`, `mul_trap`, `neg_trap`, signed or unsigned), so each target uses its own cheapest
  sequence.
- **Calls** are explicit about the ABI but not about registers: a call lists its arguments as ABI parts computed
  by `backend/abi` (the k-th integer register argument, the k-th float register argument, a stack argument at an
  offset, an indirect result pointer) and its results likewise.  Which machine register is "the k-th" is the
  target's knowledge.  Function entry receives parameters the same way.

## Instructions (complete list; additions go through the design owner)

Constants and moves: integer and float constants, symbol address, slot address, thread-local address, move,
sign and zero extension, truncation, integer-float conversions, bit casts.
Integer: add, sub, mul, the unsigned high multiply, signed and unsigned divide and remainder, and, or, xor, shifts,
rotate, negate, not, count leading and trailing zeros, population count, byte swap; add-with-carry and
subtract-with-borrow for wide integers; the trapping forms above.
Floating point: add, sub, mul, div, negate, absolute value, square root, fused multiply-add where the target has
one (otherwise a call), comparisons, min and max with the language's semantics.
Memory: load, store, block copy, block fill (constant or register length).
Atomics: load, store, exchange, compare-exchange, fetch-and-op, each with an ordering; fence.
Control: jump, `cmp_branch`, jump table switch, return, trap (with a kind), unreachable.
Calls: direct, indirect, and the context switch that fibers need.
Stack: the bounded-recursion check, the stack probe for large frames.
Debug: a source position marker.

Each instruction is one 16-byte record in a flat array, with side runs for call parts and switch tables.

## Lowering from CIR (`lir/lower`)

One pass per function, in block order, reading the CIR function with its `Proofs` and `Defers` tables:
- a CIR local becomes a stack slot unless it is marked as a non-addressed scalar temporary that lives within one
  block, which becomes a virtual register;
- an operation whose obligation is proven lowers to the plain instruction, an unproven overflow obligation to the
  trapping one; an obligation that had to be proven and was not never reaches the back end;
- aggregates are moved by block copy; fields by offset from `types.layout`;
- a `Deferred` that the analysis resolved to "run" lowers to its call, one resolved to "skip" to nothing;
- calls follow `backend/abi`.

## Surface

- `Function`, `Builder`, reader views, `verify`, and a **text form** with exact round trip, documented in the
  text module with a complete example, since the target directories' fixtures are written in it.
- `lower(ctx, cir function, tables, target) Stop!Function`.
- `eval`: a small reference interpreter of LIR (integers, floats, memory in a byte array, calls to other LIR
  functions and to a table of host functions).  It exists for tests: lowering is checked against the CIR
  interpreter without any machine, and each encoder is checked against it by running generated code.

## Invariants

- Nothing in this directory names a machine register, an instruction encoding or an object format.
- Lowering is linear in the size of the function and allocates only in the job's arena.
- The same CIR and tables give the same LIR bytes on every host.

## Acceptance

- Round trip of the text form; verifier and parser fuzz targets.
- For every CIR fixture of `cir/` and `analysis/`: `eval(lower(f))` agrees with the CIR interpreter on results,
  traps and memory effects (differential test; no machine code involved).
- Size test for the instruction record.  Lowering speed recorded: at least 2 million CIR instructions per second
  on one core.

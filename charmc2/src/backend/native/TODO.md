# backend/native/: what the native targets share

Layer 7.  Depends on: `base`, `targets`, `backend/abi`, `backend/lir`.  Milestone 1.

Everything between LIR and bytes that does not depend on the machine: the register allocator, the frame, the
driver loop that walks a function once.  A target directory supplies a `Machine`.

## The `Machine` interface (implemented by `x86_64/` and `arm64/`)

- Register sets per class, the mapping from ABI argument numbers to registers, caller-saved and callee-saved
  sets, the registers an instruction fixes (for example the division registers on x86-64).
- For each LIR instruction: its **constraints** (which operands must be in registers, which may be immediates or
  memory, whether the result reuses an operand's register) and `encode(inst, assigned operands, sink)`, which
  appends machine code and relocations.  Legalization is part of `encode`: an immediate that does not fit, an
  addressing mode the machine lacks, a three-operand form on a two-operand machine are handled there with a
  scratch register the allocator reserved.
- Prologue, epilogue, the trap stubs, the stack check, the call sequence, branch fix-ups (short and long forms).
- The unwind description of the frame, as abstract rows for `dwarf/`.

## Register allocation: one forward pass per block

Virtual registers never cross blocks (LIR's rule), so each block is allocated alone:
1. one backward scan of the block records each virtual register's last use;
2. one forward walk: operands are in registers or reloaded from their spill slot; a result gets a free register
   of its class, or evicts the register whose next use is furthest; a register is freed at its value's last
   use; registers an instruction fixes are vacated first; across a call, caller-saved registers holding live
   values are spilled.
The walk calls `Machine.encode` as it goes: selection, allocation and emission are one pass.  There is no
interference graph and no liveness across blocks.

## Frames

Slots are laid out once per function: locals, spill slots, outgoing arguments, the callee-saved area.  The frame
size is known before the first byte is emitted, or fixed up at the end, whichever the machine makes cheaper.
Large frames probe the stack.  Every named local has a fixed frame offset for its whole scope, which is what
makes debug information for this back end simple and always correct.

## Surface

- `compile(ctx, lir function, machine) Stop!MachFunction`: code bytes, relocations, line rows, frame
  description, frame size.
- `Sink`: the byte buffer with labels and fix-ups that machines write into.

## Invariants

- Linear in the size of the function.  No allocation outside the job's arena.
- Deterministic: the same LIR gives the same bytes.
- No knowledge of any particular machine here; no machine directory imports another.

## Acceptance

- With a toy `Machine` defined in the tests (a made-up register machine with an interpreter), every LIR fixture
  compiles and runs to the same result as `lir.eval`: this tests the allocator and the frame without a real CPU.
- Allocation stress fixtures: more live values than registers, fixed-register instructions, calls in the middle
  of expressions, 128-bit arithmetic.
- Speed recorded: at least 1 million LIR instructions per second per core through the toy machine.

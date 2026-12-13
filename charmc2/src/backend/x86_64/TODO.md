# backend/x86_64/: the x86-64 machine

Layer 7.  Depends on: `base`, `targets`, `backend/abi`, `backend/lir`, `backend/native`.  Milestone 1.

Implements `native.Machine` for x86-64: the baseline instruction set every x86-64 CPU has (SSE2 for floating
point), plus the features a build enables through `targets.Features` where an instruction needs them.

## Contents

- The register file and its ABI mapping (System V; nothing here assumes Linux beyond that).
- An **encoder**: a typed description of each instruction form used (operands, prefixes, opcode, ModRM/SIB,
  immediate) and one function that writes it.  No instruction is emitted by pushing raw bytes elsewhere.
- `encode` for every LIR instruction, with the constraints the allocator needs (two-operand forms, the fixed
  registers of multiply-high, divide and variable shifts).
- Trapping arithmetic through the flags and a branch to a per-function trap stub; fused compare-and-branch;
  position-independent addressing of symbols; local-exec thread-locals; the call sequences; jump tables.
- Atomics, the fiber context switch, the stack check and stack probe.
- Prologue and epilogue with a frame pointer always kept (development builds favour debuggers and profilers).

## Invariants

- Only instructions the encoder table describes are emitted, and the table is tested against a reference.
- The code never depends on the host: it is generated the same on any machine.

## Acceptance

- Encoder tests: every form in the table, with operand combinations that exercise each prefix and addressing
  mode, compared with a reference assembler's bytes.  The expected bytes are stored in the test; a helper
  regenerates them with the vendored LLVM's assembler, and the test fails on any difference.
- Every LIR fixture, compiled and executed on an x86-64 host, gives the result of `lir.eval`.
- The run corpus cases of the current milestone pass on x86-64 Linux with this back end.
